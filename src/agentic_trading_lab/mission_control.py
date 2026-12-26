"""Durable standing missions, Autonomous/Assisted focus modes, and unverified human leads (M3)."""

from __future__ import annotations

from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime, timedelta
import json
import re
from typing import Any, Literal
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from pydantic import Field, field_validator, model_validator

from .event_journal import ReplayScope, read_window
from .llm_reader import ReaderUnavailableError
from .market import market_digest, market_json
from .market_records import IST
from .research_contracts import Digest, Identifier, Instant, Text, _Record
from .research_pool import Database, transaction
from .simulator import IdempotencyConflictError, ValidationError

_STOPWORDS = frozenset({
    "the", "and", "for", "with", "that", "this", "from", "into", "what", "when", "where",
    "which", "how", "does", "affect", "affects", "about", "would", "could", "should",
    "have", "has", "had", "our", "their", "holdings", "holding", "portfolio", "company",
    "companies", "stock", "stocks", "proposed", "rumor", "rumour", "check", "impact",
})


def _as_tuple(value: object) -> object:
    return tuple(value) if isinstance(value, list) else value


def _as_instant(value: object) -> object:
    return datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value


class MissionSpec(_Record):
    mission_id: Identifier
    experiment_id: Identifier
    scope_id: Identifier
    replay_id: Identifier
    calendar_version: Identifier = "nse-bse-v1"
    data_class: Literal["fictional", "historical"] = "fictional"
    objective: Text
    allowed_issuers: tuple[Identifier, ...] = ()
    max_actions: int = Field(default=10, gt=0, le=1000)
    max_model_calls: int = Field(default=40, ge=0, le=4000)

    _normalize_issuers = field_validator("allowed_issuers", mode="before")(_as_tuple)

    def objective_digest(self) -> str:
        return market_digest((
            "mission-spec.v1",
            self.mission_id,
            self.experiment_id,
            self.scope_id,
            self.replay_id,
            self.calendar_version,
            self.data_class,
            self.objective.strip(),
            sorted(set(self.allowed_issuers)),
            self.max_actions,
            self.max_model_calls,
        ))


class MissionActionItem(_Record):
    action_key: Digest
    action_kind: Literal["event_investigation", "held_risk_review", "assisted_focus"]
    work_id: Digest | None = None
    affected_ids: tuple[Identifier, ...] = ()
    summary: Text


class MissionCommand(_Record):
    action: Literal["register", "arm", "pause", "resume", "stop", "step"]
    mission_id: Identifier
    spec: MissionSpec | None = None
    expected_generation: int | None = Field(default=None, ge=0)
    cutoff: Instant | None = None
    held_issuers: tuple[Identifier, ...] = ()
    max_steps: int | None = Field(default=None, gt=0, le=500)
    reason: str = ""

    _normalize_held = field_validator("held_issuers", mode="before")(_as_tuple)
    _normalize_cutoff = field_validator("cutoff", mode="before")(_as_instant)

    @model_validator(mode="after")
    def _check_fields(self) -> "MissionCommand":
        if self.action == "register":
            if self.spec is None or self.spec.mission_id != self.mission_id:
                raise ValueError("register requires spec matching mission_id.")
        elif self.action in ("arm", "pause", "resume", "stop"):
            if self.expected_generation is None:
                raise ValueError(f"{self.action} requires expected_generation.")
        elif self.action == "step":
            if self.cutoff is None:
                raise ValueError("step requires a timezone-aware cutoff.")
        return self


class SessionRefresh(_Record):
    action: Literal["refresh_session"]
    mission_id: Identifier
    expected_generation: int = Field(ge=0)


class MissionTick(_Record):
    action: Literal["tick"]
    mission_id: Identifier
    expected_generation: int = Field(ge=0)
    calendar_version: Identifier
    observed_at: Instant
    market_status: Literal["open", "closed", "holiday", "halted", "unknown"]
    opens_at: Instant | None = None
    closes_at: Instant | None = None

    _times = field_validator("observed_at", "opens_at", "closes_at", mode="before")(_as_instant)

    @model_validator(mode="after")
    def _check_session(self) -> "MissionTick":
        if self.opens_at is None and self.closes_at is None and self.market_status not in ("open", "closed"):
            return self
        if not self.opens_at or not self.closes_at or self.opens_at >= self.closes_at:
            raise ValueError("Supply an ordered opening and closing time for a trading session.")
        if any(t.astimezone(IST).date() != self.observed_at.astimezone(IST).date()
               for t in (self.opens_at, self.closes_at)):
            raise ValueError("Session times must match the observed Indian trading date.")
        return self

    def next_activity(self, now: datetime) -> str:
        if self.market_status == "halted":
            return "protective_halt"
        if (not timedelta(0) <= now - self.observed_at <= timedelta(seconds=60)
                or self.observed_at.astimezone(IST).date() != now.astimezone(IST).date()
                or self.market_status == "unknown"):
            return "await_fresh_session"
        if self.market_status == "holiday":
            return "standby"
        assert self.opens_at and self.closes_at
        if self.market_status == "open":
            if self.opens_at <= self.observed_at <= now < self.closes_at:
                return "monitor_market"
            return "await_fresh_session"
        if now < self.opens_at:
            return "prepare_research"
        if self.observed_at >= self.closes_at:
            return "review_session"
        return "await_fresh_session"


class AssistedCommand(_Record):
    action: Literal["start", "complete", "cancel"]
    mission_id: Identifier
    assignment_id: Identifier
    expected_generation: int | None = Field(default=None, ge=0)
    origin: Text = "operator_api"
    prompt: str = ""
    target_issuers: tuple[Identifier, ...] = ()
    created_at: Instant | None = None
    expires_at: Instant | None = None

    _normalize_targets = field_validator("target_issuers", mode="before")(_as_tuple)
    _normalize_times = field_validator("created_at", "expires_at", mode="before")(_as_instant)

    @model_validator(mode="after")
    def _check_assisted(self) -> "AssistedCommand":
        if self.action == "start":
            if self.expected_generation is None:
                raise ValueError("Assisted start requires expected_generation.")
            if not self.prompt.strip():
                raise ValueError("Assisted start requires a non-empty prompt.")
            if self.created_at is None or self.expires_at is None or self.expires_at <= self.created_at:
                raise ValueError("Assisted start requires expires_at strictly after created_at.")
        return self


class LeadQueryRequest(_Record):
    mode: Literal["lead", "explain_only"] = "lead"
    lead_id: Identifier | None = None
    mission_id: Identifier | None = None
    origin: Literal["operator_api", "operator_ui", "obsidian_vault"] = "operator_api"
    author: Text = "operator"
    prompt: Text
    as_of: Instant
    target_issuers: tuple[Identifier, ...] = ()
    experiment_id: Identifier | None = None
    book_id: Identifier | None = None
    run_id: Identifier | None = None
    source_path: str | None = None

    _normalize_targets = field_validator("target_issuers", mode="before")(_as_tuple)
    _normalize_as_of = field_validator("as_of", mode="before")(_as_instant)

    @model_validator(mode="after")
    def _check_lead_or_explain(self) -> "LeadQueryRequest":
        if self.mode == "explain_only":
            if not (self.experiment_id and self.book_id and self.run_id):
                raise ValueError("explain_only requires experiment_id, book_id, and run_id.")
        return self


def _load_mission_in(conn: psycopg.Connection, mission_id: str) -> tuple[MissionSpec, dict[str, Any]] | None:
    row = conn.execute(
        "SELECT objective_digest, spec FROM research_v1.missions WHERE mission_id = %s",
        (mission_id,),
    ).fetchone()
    if row is None:
        return None
    obj_digest, raw_spec = row
    spec_dict = raw_spec if isinstance(raw_spec, dict) else json.loads(market_json(raw_spec))
    spec = MissionSpec.model_validate(spec_dict)
    ctrl_row = conn.execute(
        """
        SELECT generation, lifecycle_state, interaction_mode, active_assignment_id,
               current_work_id, next_action, reason, recorded_at
        FROM research_v1.mission_controls
        WHERE mission_id = %s
        ORDER BY generation DESC LIMIT 1
        """,
        (mission_id,),
    ).fetchone()
    if ctrl_row is None:
        raise RuntimeError(f"Mission {mission_id} is missing initial control record.")
    counts = conn.execute(
        """
        SELECT count(*) FILTER (WHERE status = 'completed'),
               COALESCE(sum(model_calls), 0)
        FROM research_v1.mission_action_receipts
        WHERE mission_id = %s
        """,
        (mission_id,),
    ).fetchone()
    receipts = conn.execute(
        """
        SELECT action_key, action_kind, status, model_calls, work_id, recorded_at, receipt
        FROM research_v1.mission_action_receipts
        WHERE mission_id = %s
        ORDER BY recorded_at ASC, receipt_id ASC
        """,
        (mission_id,),
    ).fetchall()
    state = {
        "mission_id": spec.mission_id,
        "objective_digest": obj_digest,
        "generation": int(ctrl_row[0]),
        "lifecycle_state": ctrl_row[1],
        "interaction_mode": ctrl_row[2],
        "active_assignment_id": ctrl_row[3],
        "current_work_id": ctrl_row[4],
        "next_action": ctrl_row[5],
        "reason": ctrl_row[6],
        "updated_at": ctrl_row[7].isoformat(),
        "actions_completed": int(counts[0]),
        "actions_remaining": max(0, spec.max_actions - int(counts[0])),
        "model_calls_used": int(counts[1]),
        "model_calls_remaining": max(0, spec.max_model_calls - int(counts[1])),
        "spec": spec.model_dump(mode="json"),
        "receipts": [
            {
                "action_key": r[0],
                "action_kind": r[1],
                "status": r[2],
                "model_calls": int(r[3]),
                "work_id": r[4],
                "recorded_at": r[5].isoformat(),
                "detail": r[6] if isinstance(r[6], dict) else json.loads(market_json(r[6])),
            }
            for r in receipts
        ],
    }
    return spec, state


def mission_status(reader_dsn: Database, mission_id: str | None = None) -> dict[str, Any]:
    """Read-only mission inspection. Performs zero writes or background work."""
    with transaction(reader_dsn, read_only=True) as conn:
        if mission_id is not None:
            loaded = _load_mission_in(conn, mission_id)
            if loaded is None:
                return {
                    "configured": False,
                    "mission_id": mission_id,
                    "lifecycle_state": "unarmed",
                    "interaction_mode": None,
                }
            _, state = loaded
            return {"configured": True, **state}

        ids = [
            r[0] for r in conn.execute(
                "SELECT mission_id FROM research_v1.missions ORDER BY recorded_at ASC, mission_id ASC"
            ).fetchall()
        ]
        if not ids:
            return {
                "configured": False,
                "lifecycle_state": "unarmed",
                "interaction_mode": None,
                "missions": [],
            }
        items = [_load_mission_in(conn, mid)[1] for mid in ids]  # type: ignore[index]
        active = next((m for m in items if m["lifecycle_state"] == "armed"), items[-1])
        return {
            "configured": True,
            "lifecycle_state": active["lifecycle_state"],
            "interaction_mode": active["interaction_mode"],
            "missions": items,
        }


def register_mission(dsn: Database, spec: MissionSpec) -> dict[str, Any]:
    """Persist a mission in the default unarmed state; reject conflicting mutations."""
    digest = spec.objective_digest()
    with transaction(dsn) as conn:
        existing = _load_mission_in(conn, spec.mission_id)
        if existing is not None:
            saved_spec, state = existing
            if saved_spec.objective_digest() != digest:
                raise IdempotencyConflictError(
                    f"Mission {spec.mission_id} already exists with a different objective or scope; create a new mission_id."
                )
            return {"configured": True, "idempotent_replay": True, **state}

        conn.execute(
            """
            INSERT INTO research_v1.missions (
                mission_id, experiment_id, scope_id, replay_id, calendar_version,
                data_class, objective, allowed_issuers, max_actions, max_model_calls,
                objective_digest, spec
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                spec.mission_id,
                spec.experiment_id,
                spec.scope_id,
                spec.replay_id,
                spec.calendar_version,
                spec.data_class,
                spec.objective,
                list(spec.allowed_issuers),
                spec.max_actions,
                spec.max_model_calls,
                digest,
                Jsonb(spec.model_dump(mode="json")),
            ),
        )
        conn.execute(
            """
            INSERT INTO research_v1.mission_controls (
                mission_id, generation, lifecycle_state, interaction_mode,
                active_assignment_id, next_action, reason
            ) VALUES (%s, 0, 'unarmed', NULL, NULL, 'await_explicit_arm', 'registered_unarmed')
            """,
            (spec.mission_id,),
        )
        _, state = _load_mission_in(conn, spec.mission_id)  # type: ignore[misc]
        return {"configured": True, "idempotent_replay": False, **state}


def control_mission(
    dsn: Database,
    *,
    mission_id: str,
    action: Literal["arm", "pause", "resume", "stop"],
    expected_generation: int,
    reason: str = "",
) -> dict[str, Any]:
    """Explicitly arm, pause, resume, or stop a standing mission with generation fencing."""
    with transaction(dsn) as conn:
        conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"mission:{mission_id}",))
        loaded = _load_mission_in(conn, mission_id)
        if loaded is None:
            raise ValidationError(f"Unknown mission_id {mission_id!r}.")
        _, state = loaded
        cur_gen = state["generation"]
        cur_life = state["lifecycle_state"]
        if cur_gen != expected_generation:
            raise IdempotencyConflictError(
                f"Mission generation mismatch: expected {expected_generation}, current is {cur_gen}."
            )
        if cur_life == "stopped":
            raise IdempotencyConflictError("Stopped mission is terminal and cannot be resumed or modified.")

        if action == "arm":
            if cur_life != "unarmed":
                raise IdempotencyConflictError(f"Cannot arm mission in state {cur_life!r}.")
            new_life, new_mode, next_act = "armed", "autonomous", "process_eligible_events"
        elif action == "pause":
            if cur_life != "armed":
                raise IdempotencyConflictError(f"Cannot pause mission in state {cur_life!r}.")
            new_life, new_mode, next_act = "paused", None, "await_explicit_resume"
        elif action == "resume":
            if cur_life != "paused":
                raise IdempotencyConflictError(f"Cannot resume mission in state {cur_life!r}.")
            new_life, new_mode, next_act = "armed", "autonomous", "resume_incomplete_actions"
        elif action == "stop":
            new_life, new_mode, next_act = "stopped", None, None
        else:
            raise ValidationError(f"Unsupported control action {action!r}.")

        conn.execute(
            """
            INSERT INTO research_v1.mission_controls (
                mission_id, generation, lifecycle_state, interaction_mode,
                active_assignment_id, actions_completed, model_calls_used,
                next_action, reason
            ) VALUES (%s, %s, %s, %s, NULL, %s, %s, %s, %s)
            """,
            (
                mission_id,
                cur_gen + 1,
                new_life,
                new_mode,
                state["actions_completed"],
                state["model_calls_used"],
                next_act,
                reason or action,
            ),
        )
        _, updated = _load_mission_in(conn, mission_id)  # type: ignore[misc]
        return {"configured": True, **updated}


def session_control_in(
    conn: psycopg.Connection, command: MissionTick | SessionRefresh, armed_generation: int | None,
) -> tuple[MissionSpec, dict[str, Any]]:
    conn.execute("SELECT pg_advisory_xact_lock(hashtext(%s))", (f"mission:{command.mission_id}",))
    loaded = _load_mission_in(conn, command.mission_id)
    if loaded is None:
        raise ValidationError("Unknown mission.")
    spec, state = loaded
    if state["generation"] != command.expected_generation or (
        isinstance(command, MissionTick) and spec.calendar_version != command.calendar_version
    ):
        raise IdempotencyConflictError("Mission generation or session calendar changed.")
    if state["lifecycle_state"] == "armed":
        last_idle = conn.execute(
            """SELECT max(generation) FROM research_v1.mission_controls
               WHERE mission_id = %s AND lifecycle_state <> 'armed'""", (command.mission_id,),
        ).fetchone()[0]
        if armed_generation != last_idle + 1:
            raise IdempotencyConflictError("Worker restart: pause and explicitly resume the mission.")
    return spec, state


def tick_mission(dsn: Database, tick: MissionTick, *, armed_generation: int | None) -> dict[str, Any]:
    """Record a phase transition, never a completed research action or a fill."""
    with transaction(dsn) as conn:
        _, state = session_control_in(conn, tick, armed_generation)
        if state["lifecycle_state"] != "armed":
            return {"configured": True, "transitioned": False, **state}
        activity = tick.next_activity(datetime.now(UTC))
        halt = activity == "protective_halt"
        if state["interaction_mode"] == "assisted" and not halt:
            return {"configured": True, "transitioned": False, **state}
        reason = f"session:{tick.observed_at.astimezone(IST).date()}:{tick.market_status}"
        if state["next_action"] == activity and state["reason"] == reason:
            return {"configured": True, "transitioned": False, **state}
        conn.execute(
            """
            INSERT INTO research_v1.mission_controls (
                mission_id, generation, lifecycle_state, interaction_mode,
                actions_completed, model_calls_used, next_action, reason
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (tick.mission_id, tick.expected_generation + 1, "paused" if halt else "armed",
             None if halt else "autonomous", state["actions_completed"], state["model_calls_used"],
             activity, reason),
        )
        updated = _load_mission_in(conn, tick.mission_id)
        assert updated is not None
        return {"configured": True, "transitioned": True, **updated[1]}


def start_assisted_focus(dsn: Database, cmd: AssistedCommand) -> dict[str, Any]:
    """Enter temporary Assisted focus linked to an armed Autonomous parent mission."""
    if cmd.action != "start":
        raise ValidationError("Expected AssistedCommand(action='start').")
    with transaction(dsn) as conn:
        existing_assign = conn.execute(
            "SELECT assignment FROM research_v1.assisted_assignments WHERE assignment_id = %s",
            (cmd.assignment_id,),
        ).fetchone()
        if existing_assign is not None:
            saved = existing_assign[0] if isinstance(existing_assign[0], dict) else json.loads(market_json(existing_assign[0]))
            if saved.get("prompt") != cmd.prompt or saved.get("mission_id") != cmd.mission_id:
                raise IdempotencyConflictError("Conflicting Assisted assignment under existing assignment_id.")
            _, state = _load_mission_in(conn, cmd.mission_id)  # type: ignore[misc]
            return {"configured": True, "idempotent_replay": True, **state}

        loaded = _load_mission_in(conn, cmd.mission_id)
        if loaded is None:
            raise ValidationError(f"Unknown mission_id {cmd.mission_id!r}.")
        _, state = loaded
        if state["generation"] != cmd.expected_generation:
            raise IdempotencyConflictError("Parent mission generation mismatch for Assisted focus.")
        if state["lifecycle_state"] != "armed" or state["interaction_mode"] != "autonomous":
            raise IdempotencyConflictError("Assisted focus requires an armed Autonomous parent mission.")

        parent_gen = state["generation"]
        assisted_gen = parent_gen + 1
        conn.execute(
            """
            INSERT INTO research_v1.mission_controls (
                mission_id, generation, lifecycle_state, interaction_mode,
                active_assignment_id, actions_completed, model_calls_used,
                next_action, reason
            ) VALUES (%s, %s, 'armed', 'assisted', %s, %s, %s, 'assisted_focus_and_held_risk', %s)
            """,
            (
                cmd.mission_id,
                assisted_gen,
                cmd.assignment_id,
                state["actions_completed"],
                state["model_calls_used"],
                f"assisted:{cmd.assignment_id}",
            ),
        )
        payload = cmd.model_dump(mode="json")
        conn.execute(
            """
            INSERT INTO research_v1.assisted_assignments (
                assignment_id, parent_mission_id, parent_generation, assisted_generation,
                origin, prompt, target_issuers, created_at, expires_at, assignment
            ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            """,
            (
                cmd.assignment_id,
                cmd.mission_id,
                parent_gen,
                assisted_gen,
                cmd.origin,
                cmd.prompt,
                list(cmd.target_issuers),
                cmd.created_at,
                cmd.expires_at,
                Jsonb(payload),
            ),
        )
        _, updated = _load_mission_in(conn, cmd.mission_id)  # type: ignore[misc]
        return {"configured": True, "idempotent_replay": False, **updated}


def _resolve_assisted_in(
    conn: psycopg.Connection,
    *,
    mission_id: str,
    assignment_id: str,
    resolution: Literal["completed", "cancelled", "expired"],
) -> tuple[bool, dict[str, Any]]:
    already = conn.execute(
        "SELECT restored_parent FROM research_v1.assisted_resolutions WHERE assignment_id = %s",
        (assignment_id,),
    ).fetchone()
    if already is not None:
        _, state = _load_mission_in(conn, mission_id)  # type: ignore[misc]
        return bool(already[0]), state

    assign_row = conn.execute(
        """
        SELECT parent_mission_id, assisted_generation
        FROM research_v1.assisted_assignments
        WHERE assignment_id = %s
        """,
        (assignment_id,),
    ).fetchone()
    if assign_row is None or assign_row[0] != mission_id:
        raise ValidationError(f"Unknown Assisted assignment {assignment_id!r} for mission {mission_id!r}.")
    assisted_gen = int(assign_row[1])

    loaded = _load_mission_in(conn, mission_id)
    if loaded is None:
        raise ValidationError(f"Unknown mission_id {mission_id!r}.")
    _, state = loaded

    restored = False
    resolved_gen: int | None = None
    if (
        state["lifecycle_state"] == "armed"
        and state["interaction_mode"] == "assisted"
        and state["active_assignment_id"] == assignment_id
        and state["generation"] == assisted_gen
    ):
        resolved_gen = state["generation"] + 1
        conn.execute(
            """
            INSERT INTO research_v1.mission_controls (
                mission_id, generation, lifecycle_state, interaction_mode,
                active_assignment_id, actions_completed, model_calls_used,
                next_action, reason
            ) VALUES (%s, %s, 'armed', 'autonomous', NULL, %s, %s, 'process_eligible_events', %s)
            """,
            (
                mission_id,
                resolved_gen,
                state["actions_completed"],
                state["model_calls_used"],
                f"restore_autonomous:{assignment_id}:{resolution}",
            ),
        )
        restored = True

    conn.execute(
        """
        INSERT INTO research_v1.assisted_resolutions (
            assignment_id, resolution, restored_parent, resolved_generation
        ) VALUES (%s, %s, %s, %s)
        """,
        (assignment_id, resolution, restored, resolved_gen),
    )
    _, updated = _load_mission_in(conn, mission_id)  # type: ignore[misc]
    return restored, updated


def resolve_assisted_focus(
    dsn: Database,
    *,
    mission_id: str,
    assignment_id: str,
    resolution: Literal["completed", "cancelled", "expired"],
) -> dict[str, Any]:
    with transaction(dsn) as conn:
        restored, updated = _resolve_assisted_in(
            conn,
            mission_id=mission_id,
            assignment_id=assignment_id,
            resolution=resolution,
        )
        return {"configured": True, "restored_parent": restored, "resolution": resolution, **updated}


def _candidate_actions_in(
    conn: psycopg.Connection,
    spec: MissionSpec,
    state: Mapping[str, Any],
    *,
    cutoff: datetime,
    held_issuers: Sequence[str],
    history_events: Sequence[Any],
) -> list[MissionActionItem]:
    rscope = ReplayScope(
        experiment_id=spec.experiment_id,
        book_id=spec.scope_id,
        replay_id=spec.replay_id,
        calendar_version=spec.calendar_version,
    )
    held_set = set(held_issuers)
    allowed_set = set(spec.allowed_issuers)

    completed_keys = {
        r[0] for r in conn.execute(
            "SELECT action_key FROM research_v1.mission_action_receipts WHERE mission_id = %s AND status = 'completed'",
            (spec.mission_id,),
        ).fetchall()
    }

    held_risk_items: list[MissionActionItem] = []
    event_items: list[MissionActionItem] = []

    for ev in history_events:
        aff = tuple(ev.affected_ids)
        ev_digest = ev.event_id(rscope)
        src_ev_id = ev.delivery.event_id
        is_held_risk = bool(held_set and any(i in held_set for i in aff))
        if is_held_risk:
            akey = market_digest(("mission-action.v1", spec.mission_id, "held_risk_review", ev_digest))
            if akey not in completed_keys:
                held_risk_items.append(
                    MissionActionItem(
                        action_key=akey,
                        action_kind="held_risk_review",
                        work_id=ev_digest,
                        affected_ids=aff,
                        summary=f"Held-position risk review for {','.join(aff)} ({src_ev_id})",
                    )
                )
        if state["interaction_mode"] == "autonomous":
            in_scope = (not allowed_set) or any(i == "GLOBAL" or i in allowed_set for i in aff)
            if in_scope:
                ekey = market_digest(("mission-action.v1", spec.mission_id, "event_investigation", ev_digest))
                if ekey not in completed_keys:
                    event_items.append(
                        MissionActionItem(
                            action_key=ekey,
                            action_kind="event_investigation",
                            work_id=ev_digest,
                            affected_ids=aff,
                            summary=f"Autonomous investigation for {','.join(aff)} ({src_ev_id})",
                        )
                    )

    assisted_items: list[MissionActionItem] = []
    if state["interaction_mode"] == "assisted" and state.get("active_assignment_id"):
        aid = state["active_assignment_id"]
        arow = conn.execute(
            "SELECT prompt, target_issuers FROM research_v1.assisted_assignments WHERE assignment_id = %s",
            (aid,),
        ).fetchone()
        if arow is not None:
            akey = market_digest(("mission-action.v1", spec.mission_id, "assisted_focus", aid))
            if akey not in completed_keys:
                assisted_items.append(
                    MissionActionItem(
                        action_key=akey,
                        action_kind="assisted_focus",
                        work_id=market_digest(("assisted-work", aid)),
                        affected_ids=tuple(arow[1] or ()),
                        summary=f"Assisted focus ({aid}): {arow[0][:120]}",
                    )
                )

    return [*held_risk_items, *assisted_items, *event_items]


ActionRunner = Callable[[MissionActionItem], Mapping[str, Any]]


def _default_action_runner(item: MissionActionItem) -> Mapping[str, Any]:
    return {
        "action_kind": item.action_kind,
        "affected_ids": list(item.affected_ids),
        "summary": item.summary,
        "model_calls": 0 if item.action_kind == "held_risk_review" else 1,
        "risk_exposure_increased": False,
    }


def step_mission(
    dsn: Database,
    *,
    mission_id: str,
    cutoff: datetime,
    ingest_dsn: Database | None = None,
    held_issuers: Sequence[str] = (),
    max_steps: int | None = None,
    action_runner: ActionRunner | None = None,
) -> dict[str, Any]:
    """Execute bounded eligible mission actions without duplicating completed receipts."""
    runner = action_runner or _default_action_runner
    executed: list[dict[str, Any]] = []

    j_target = ingest_dsn if ingest_dsn is not None else dsn
    with transaction(dsn) as conn:
        loaded = _load_mission_in(conn, mission_id)
        if loaded is None:
            raise ValidationError(f"Unknown mission_id {mission_id!r}.")
        spec, state = loaded
        if state["lifecycle_state"] != "armed":
            return {"configured": True, "executed": [], **state}

        if state["interaction_mode"] == "assisted" and state["active_assignment_id"]:
            exp_row = conn.execute(
                "SELECT expires_at FROM research_v1.assisted_assignments WHERE assignment_id = %s",
                (state["active_assignment_id"],),
            ).fetchone()
            if exp_row is not None and exp_row[0] <= cutoff:
                _, state = _resolve_assisted_in(
                    conn,
                    mission_id=mission_id,
                    assignment_id=state["active_assignment_id"],
                    resolution="expired",
                )
                if state["lifecycle_state"] != "armed":
                    return {"configured": True, "executed": [], **state}

    rscope = ReplayScope(
        experiment_id=spec.experiment_id,
        book_id=spec.scope_id,
        replay_id=spec.replay_id,
        calendar_version=spec.calendar_version,
    )
    with transaction(j_target, read_only=True) as jconn:
        history_events = read_window(jconn, rscope, cutoff).history
    with transaction(dsn, read_only=True) as mconn:
        candidates = _candidate_actions_in(
            mconn, spec, state, cutoff=cutoff, held_issuers=held_issuers, history_events=history_events,
        )

    limit = max_steps if max_steps is not None else len(candidates)
    for item in candidates[:limit]:
        with transaction(dsn) as conn:
            loaded = _load_mission_in(conn, mission_id)
            if loaded is None:
                break
            spec, current = loaded
            if current["lifecycle_state"] != "armed":
                break
            already_done = conn.execute(
                "SELECT 1 FROM research_v1.mission_action_receipts WHERE mission_id = %s AND action_key = %s AND status = 'completed'",
                (mission_id, item.action_key),
            ).fetchone()
            if already_done is not None:
                continue

            # Mandatory held-risk review remains active even when action/model budgets are tight;
            # non-risk investigations defer explicitly when budgets are exhausted.
            if item.action_kind != "held_risk_review" and (
                current["actions_remaining"] <= 0 or current["model_calls_remaining"] <= 0
            ):
                rec_id = market_digest(("mission-receipt.v1", mission_id, item.action_key, "deferred_budget", current["generation"]))
                detail = {"reason": "budget_exhausted", "summary": item.summary}
                conn.execute(
                    """
                    INSERT INTO research_v1.mission_action_receipts (
                        receipt_id, mission_id, action_key, action_kind, generation,
                        work_id, status, model_calls, receipt
                    ) VALUES (%s, %s, %s, %s, %s, %s, 'deferred_budget', 0, %s)
                    ON CONFLICT (receipt_id) DO NOTHING
                    """,
                    (rec_id, mission_id, item.action_key, item.action_kind, current["generation"], item.work_id, Jsonb(detail)),
                )
                executed.append({"action_key": item.action_key, "action_kind": item.action_kind, "status": "deferred_budget"})
                continue

        try:
            outcome = dict(runner(item))
            status_val: Literal["completed", "unavailable"] = "completed"
            calls_used = max(0, int(outcome.get("model_calls", 0)))
        except ReaderUnavailableError as exc:
            outcome = {
                "error_category": exc.category,
                "summary": item.summary,
                "risk_exposure_increased": False,
            }
            status_val = "unavailable"
            calls_used = 1

        with transaction(dsn) as conn:
            loaded = _load_mission_in(conn, mission_id)
            if loaded is None:
                break
            _, current = loaded
            if current["lifecycle_state"] != "armed":
                break
            rec_id = market_digest((
                "mission-receipt.v1",
                mission_id,
                item.action_key,
                status_val,
                current["generation"],
                uuid4().hex if status_val == "unavailable" else "final",
            ))
            conn.execute(
                """
                INSERT INTO research_v1.mission_action_receipts (
                    receipt_id, mission_id, action_key, action_kind, generation,
                    work_id, status, model_calls, receipt
                ) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)
                ON CONFLICT DO NOTHING
                """,
                (
                    rec_id,
                    mission_id,
                    item.action_key,
                    item.action_kind,
                    current["generation"],
                    item.work_id,
                    status_val,
                    calls_used,
                    Jsonb(outcome),
                ),
            )
            executed.append({
                "action_key": item.action_key,
                "action_kind": item.action_kind,
                "status": status_val,
                "model_calls": calls_used,
            })

    final_state = mission_status(dsn, mission_id)
    return {**final_state, "executed": executed}


def _extract_keywords(prompt: str) -> list[str]:
    tokens = [
        tok.lower()
        for tok in re.findall(r"[A-Za-z][A-Za-z0-9_-]{2,}", prompt)
        if tok.lower() not in _STOPWORDS
    ]
    seen: list[str] = []
    for tok in tokens:
        if tok not in seen:
            seen.append(tok)
    return seen[:8]


def submit_lead_or_explanation(
    dsn: Database,
    req: LeadQueryRequest,
    *,
    reader_dsn: Database | None = None,
) -> dict[str, Any]:
    """Handle attributed unverified human leads or zero-mutation checkpoint explanations."""
    rdsn = reader_dsn or dsn

    if req.mode == "explain_only":
        with transaction(rdsn, read_only=True) as conn:
            f_row = conn.execute(
                """
                SELECT frozen FROM research_v1.frozen_runs
                WHERE experiment_id = %s AND book_id = %s AND run_id = %s
                """,
                (req.experiment_id, req.book_id, req.run_id),
            ).fetchone()
            if f_row is None:
                raise ValidationError("Unknown saved run for explanation-only query.")
            dec_row = conn.execute(
                """
                SELECT decision_id, receipt FROM research_v1.decisions
                WHERE experiment_id = %s AND book_id = %s AND run_id = %s
                ORDER BY decision_id ASC LIMIT 1
                """,
                (req.experiment_id, req.book_id, req.run_id),
            ).fetchone()
            adv_rows = conn.execute(
                """
                SELECT assessment_id, cutoff, assessment FROM research_v1.advisory_assessments
                WHERE experiment_id = %s AND book_id = %s AND run_id = %s AND cutoff <= %s
                ORDER BY cutoff ASC, assessment_id ASC
                """,
                (req.experiment_id, req.book_id, req.run_id, req.as_of),
            ).fetchall()

        frozen_obj = f_row[0] if isinstance(f_row[0], dict) else json.loads(market_json(f_row[0]))
        decision_id = dec_row[0] if dec_row is not None else None
        advisory_ids = [r[0] for r in adv_rows]
        return {
            "mode": "explain_only",
            "mutated": False,
            "experiment_id": req.experiment_id,
            "book_id": req.book_id,
            "run_id": req.run_id,
            "snapshot_hash": frozen_obj.get("snapshot_hash"),
            "decision_id": decision_id,
            "advisory_ids": advisory_ids,
            "explanation": (
                f"Saved checkpoint {req.run_id} (snapshot {str(frozen_obj.get('snapshot_hash'))[:12]}) "
                f"has {'decision ' + decision_id[:12] if decision_id else 'no paper decision'} and "
                f"{len(advisory_ids)} pre-cutoff advisory assessment(s)."
            ),
        }

    keywords = _extract_keywords(req.prompt)
    content_sha = market_digest((
        "human-lead.v1",
        req.origin,
        req.author.strip(),
        req.prompt.strip(),
        req.as_of.isoformat(),
        sorted(set(req.target_issuers)),
        req.source_path or "",
    ))
    lead_id = req.lead_id or f"lead-{content_sha[:16]}"

    with transaction(rdsn, read_only=True) as conn:
        issuer_filter = list(set(req.target_issuers) | {"GLOBAL"}) if req.target_issuers else None
        if keywords:
            ts_terms = " | ".join(keywords[:6])
            if issuer_filter is not None:
                doc_rows = conn.execute(
                    """
                    SELECT d.evidence_id, d.revision_id, d.issuer_id, d.available_from, p.passage
                    FROM research_v1.evidence_documents d
                    JOIN research_v1.evidence_passages p USING (document_id)
                    WHERE d.publication_status = 'approved'
                      AND d.available_from < %s
                      AND d.issuer_id = ANY(%s)
                      AND to_tsvector('english', coalesce(p.heading, '') || ' ' || p.passage)
                          @@ to_tsquery('english', %s)
                    ORDER BY d.available_from DESC, d.revision_id ASC
                    LIMIT 10
                    """,
                    (req.as_of, issuer_filter, ts_terms),
                ).fetchall()
            else:
                doc_rows = conn.execute(
                    """
                    SELECT d.evidence_id, d.revision_id, d.issuer_id, d.available_from, p.passage
                    FROM research_v1.evidence_documents d
                    JOIN research_v1.evidence_passages p USING (document_id)
                    WHERE d.publication_status = 'approved'
                      AND d.available_from < %s
                      AND to_tsvector('english', coalesce(p.heading, '') || ' ' || p.passage)
                          @@ to_tsquery('english', %s)
                    ORDER BY d.available_from DESC, d.revision_id ASC
                    LIMIT 10
                    """,
                    (req.as_of, ts_terms),
                ).fetchall()
        else:
            doc_rows = []

        rel_rows = conn.execute(
            """
            SELECT origin_id, revision, record
            FROM research_v1.exposure_relationships
            WHERE available_from < %s
            ORDER BY available_from DESC
            """,
            (req.as_of,),
        ).fetchall()

    # Require ALL topic keywords (up to first 2 distinctive terms) to appear in a primary passage to count as confirmed/contradicted
    core_terms = keywords[:2] if len(keywords) >= 2 else keywords
    matched_refs: list[str] = []
    contradicted = False
    for ev_id, rev_id, _iss, _avail, passage_txt in doc_rows:
        low_p = passage_txt.lower()
        if core_terms and all(t in low_p for t in core_terms):
            matched_refs.append(rev_id)
            if any(neg in low_p for neg in ("denied", "refuted", "rejected", "withdrawn", "no import duty", "false")):
                contradicted = True

    if matched_refs:
        verdict: Literal["confirmed", "contradicted", "unknown"] = "contradicted" if contradicted else "confirmed"
    else:
        verdict = "unknown"

    covered_targets: set[str] = set()
    for _oid, _rev, raw_rel in rel_rows:
        rel_obj = raw_rel if isinstance(raw_rel, dict) else json.loads(market_json(raw_rel))
        rationale_low = str(rel_obj.get("rationale", "")).lower()
        src_node = rel_obj.get("source_node", {})
        tgt_node = rel_obj.get("target_node", {})
        if core_terms and any(t in rationale_low or t in str(src_node.get("node_id", "")).lower() for t in core_terms):
            if tgt_node.get("node_id"):
                covered_targets.add(str(tgt_node["node_id"]))

    evidence_gaps: list[str] = []
    if verdict == "unknown":
        evidence_gaps.append(
            f"No eligible pre-cutoff primary filing (< {req.as_of.isoformat()}) confirms {' '.join(core_terms) or 'the queried lead'}."
        )
    supplier_gaps = [
        f"No dated pre-cutoff supplier/factor exposure link for {iss} covering {' '.join(core_terms) or 'the queried topic'} as of {req.as_of.isoformat()}."
        for iss in req.target_issuers
        if iss not in covered_targets
    ]

    record_payload = {
        "lead_id": lead_id,
        "mission_id": req.mission_id,
        "origin": req.origin,
        "author": req.author,
        "trust_level": "unverified_lead",
        "prompt": req.prompt,
        "as_of": req.as_of.isoformat(),
        "target_issuers": list(req.target_issuers),
        "verdict": verdict,
        "matched_revisions": matched_refs,
        "evidence_gaps": evidence_gaps,
        "supplier_gaps": supplier_gaps,
        "source_path": req.source_path,
        "content_sha256": content_sha,
        "facts_created": 0,
        "orders_created": 0,
    }

    with transaction(dsn) as conn:
        if req.source_path is not None:
            existing = conn.execute(
                """
                SELECT lead_id, payload FROM research_v1.human_leads
                WHERE origin = %s AND source_path = %s AND content_sha256 = %s
                """,
                (req.origin, req.source_path, content_sha),
            ).fetchone()
            if existing is not None:
                saved = existing[1] if isinstance(existing[1], dict) else json.loads(market_json(existing[1]))
                return {**saved, "idempotent_replay": True}

        existing_by_id = conn.execute(
            "SELECT content_sha256, payload FROM research_v1.human_leads WHERE lead_id = %s",
            (lead_id,),
        ).fetchone()
        if existing_by_id is not None:
            if existing_by_id[0] != content_sha:
                raise IdempotencyConflictError(f"Conflicting human lead content for {lead_id!r}.")
            saved = existing_by_id[1] if isinstance(existing_by_id[1], dict) else json.loads(market_json(existing_by_id[1]))
            return {**saved, "idempotent_replay": True}

        conn.execute(
            """
            INSERT INTO research_v1.human_leads (
                lead_id, mission_id, origin, author, trust_level, prompt,
                as_of, verdict, source_path, content_sha256, payload
            ) VALUES (%s, %s, %s, %s, 'unverified_lead', %s, %s, %s, %s, %s, %s)
            """,
            (
                lead_id,
                req.mission_id,
                req.origin,
                req.author,
                req.prompt,
                req.as_of,
                verdict,
                req.source_path,
                content_sha,
                Jsonb(record_payload),
            ),
        )
    return {**record_payload, "idempotent_replay": False}


def list_human_leads(reader_dsn: Database, *, mission_id: str | None = None) -> list[dict[str, Any]]:
    with transaction(reader_dsn, read_only=True) as conn:
        if mission_id is not None:
            rows = conn.execute(
                "SELECT payload FROM research_v1.human_leads WHERE mission_id = %s ORDER BY recorded_at ASC, lead_id ASC",
                (mission_id,),
            ).fetchall()
        else:
            rows = conn.execute(
                "SELECT payload FROM research_v1.human_leads ORDER BY recorded_at ASC, lead_id ASC"
            ).fetchall()
    return [r[0] if isinstance(r[0], dict) else json.loads(market_json(r[0])) for r in rows]
