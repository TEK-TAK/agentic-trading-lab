"""Bounded, isolated CPU-only learning harness (1 job, 2 threads, 2 GiB cap, no network or book writes)."""

from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
import gc
import json
import os
from pathlib import Path
import resource
from threading import Event, Lock
from time import perf_counter
from typing import Any, Literal

from .market import market_digest, market_json
from .simulator import ValidationError

TWO_GIB_BYTES = 2 * 1024 * 1024 * 1024

FORBIDDEN_TRAINING_ENV_VARS = (
    "DATABASE_URL",
    "RESEARCH_CHECKPOINT_URL",
    "RESEARCH_INGEST_URL",
    "RESEARCH_REVIEW_URL",
    "OMNIROUTE_URL",
    "READER_API_URL",
    "EMBEDDING_API_URL",
    "UPSTOX_ACCESS_TOKEN_FILE",
)

FORBIDDEN_WRITE_TABLES = (
    "research_v1.books",
    "research_v1.portfolio_steps",
    "research_v1.positions",
    "research_v1.decisions",
    "research_v1.trial_reviews",
    "research_v1.drift_reviews",
    "research_v1.evidence_documents",
)

_ACTIVE_JOB_LOCK = Lock()


class TrainingCancelled(RuntimeError):
    """Raised internally when a bounded CPU training job is cancelled."""


class ResourceLimitExceeded(RuntimeError):
    """Raised when a training job hits its single-job, time, memory, or trial ceiling."""

    def __init__(
        self,
        limit_kind: Literal["concurrent_jobs", "memory", "wall_time", "trial_count"],
        message: str,
    ) -> None:
        super().__init__(message)
        self.limit_kind = limit_kind


@dataclass(frozen=True)
class ResourceSample:
    sampled_at: datetime
    process_rss_bytes: int
    cgroup_current_bytes: int | None = None
    cgroup_max_bytes: int | None = None
    guest_mem_total_bytes: int | None = None
    guest_mem_available_bytes: int | None = None
    guest_swap_used_bytes: int | None = None

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        raw = asdict(self)
        if mode == "json":
            raw["sampled_at"] = self.sampled_at.isoformat()
        return raw


@dataclass(frozen=True)
class TrainingBudget:
    max_concurrent_jobs: Literal[1] = 1
    cpu_threads: int = 2
    memory_limit_bytes: int = TWO_GIB_BYTES
    max_wall_seconds: float = 60.0
    max_steps: int = 500

    def __post_init__(self) -> None:
        if self.max_concurrent_jobs != 1:
            raise ValidationError("max_concurrent_jobs must be 1.")
        if not (1 <= self.cpu_threads <= 2):
            raise ValidationError("cpu_threads must be between 1 and 2.")
        if not (0 < self.memory_limit_bytes <= TWO_GIB_BYTES):
            raise ValidationError("memory_limit_bytes must be within (0, 2 GiB].")
        if not (0.0 < self.max_wall_seconds <= 600.0):
            raise ValidationError("max_wall_seconds must be within (0, 600].")
        if self.max_steps <= 0:
            raise ValidationError("max_steps must be positive.")

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class TrainingJobReceipt:
    receipt_id: str
    job_id: str
    seed: int
    status: Literal["completed", "cancelled", "budget_exceeded"]
    judgement: Literal["inconclusive", "incomplete_evidence", "review_required"]
    steps_completed: int
    cpu_threads_configured: int
    wall_ms: float
    budget: TrainingBudget
    before_resources: ResourceSample
    peak_resources: ResourceSample
    after_resources: ResourceSample
    dependency_versions: dict[str, str]
    metrics: dict[str, float | int | str | None] = field(default_factory=dict)
    limit_kind: Literal["concurrent_jobs", "memory", "wall_time", "trial_count"] | None = None
    stop_reason: str | None = None
    version: Literal["cpu-training-job.v1"] = "cpu-training-job.v1"
    data_class: Literal["fictional"] = "fictional"
    verdict: Literal["engineering only"] = "engineering only"
    active_policy_changed: Literal[False] = False
    operational_book_writes: Literal[0] = 0
    wsl_settings_changed: Literal[False] = False

    def model_dump(self, *, mode: str = "python") -> dict[str, Any]:
        data = json.loads(market_json(asdict(self))) if mode == "json" else asdict(self)
        return data

    def model_dump_json(self, *, indent: int | None = None) -> str:
        return json.dumps(self.model_dump(mode="json"), indent=indent)


def _read_int_file(path: Path) -> int | None:
    try:
        raw = path.read_text(encoding="utf-8").strip()
    except OSError:
        return None
    if not raw or raw == "max":
        return None
    try:
        return int(raw)
    except ValueError:
        return None


def _read_proc_meminfo() -> tuple[int | None, int | None, int | None]:
    meminfo = Path("/proc/meminfo")
    if not meminfo.exists():
        return None, None, None
    kv: dict[str, int] = {}
    try:
        for line in meminfo.read_text(encoding="utf-8").splitlines():
            parts = line.split()
            if len(parts) >= 2 and parts[0].endswith(":"):
                kv[parts[0][:-1]] = int(parts[1]) * 1024
    except (OSError, ValueError):
        return None, None, None
    total = kv.get("MemTotal")
    avail = kv.get("MemAvailable")
    swap_total = kv.get("SwapTotal")
    swap_free = kv.get("SwapFree")
    swap_used = max(0, swap_total - swap_free) if swap_total is not None and swap_free is not None else None
    return total, avail, swap_used


def _current_rss_bytes() -> int:
    statm = Path("/proc/self/statm")
    if statm.exists():
        try:
            fields = statm.read_text(encoding="utf-8").split()
            if len(fields) >= 2:
                page_size = os.sysconf("SC_PAGE_SIZE")
                return int(fields[1]) * int(page_size)
        except (OSError, ValueError):
            pass
    # Fallback to ru_maxrss (kilobytes on Linux)
    return int(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss) * 1024


def sample_resources() -> ResourceSample:
    """Capture guest /proc/meminfo, process RSS, and cgroup v2 memory counters without host writes."""
    rss = _current_rss_bytes()
    cg_cur = _read_int_file(Path("/sys/fs/cgroup/memory.current"))
    cg_max = _read_int_file(Path("/sys/fs/cgroup/memory.max"))
    m_tot, m_avail, s_used = _read_proc_meminfo()
    return ResourceSample(
        sampled_at=datetime.now(UTC),
        process_rss_bytes=rss,
        cgroup_current_bytes=cg_cur,
        cgroup_max_bytes=cg_max,
        guest_mem_total_bytes=m_tot,
        guest_mem_available_bytes=m_avail,
        guest_swap_used_bytes=s_used,
    )


def verify_training_isolation(*, trial_dsn: str | None = None, environ: dict[str, str] | None = None) -> None:
    """Fail closed if any gateway credential, operational DB URL, or book-write privilege is present."""
    env = environ if environ is not None else os.environ
    present = [k for k in FORBIDDEN_TRAINING_ENV_VARS if env.get(k, "").strip()]
    if present:
        raise PermissionError(
            f"CPU training target forbids gateway and operational credentials: {', '.join(present)}"
        )

    if trial_dsn is not None and trial_dsn.strip():
        import psycopg

        with psycopg.connect(trial_dsn) as conn:
            conn.execute("SET TRANSACTION READ ONLY")
            cur_role, inet_addr = conn.execute(
                "SELECT current_user, inet_server_addr() IS NOT NULL"
            ).fetchone()
            if inet_addr:
                raise PermissionError("CPU training database access must use a local Unix socket, never TCP.")
            for table in FORBIDDEN_WRITE_TABLES:
                can_write, = conn.execute(
                    "SELECT has_table_privilege(current_user, %s, 'INSERT, UPDATE, DELETE, TRUNCATE')",
                    (table,),
                ).fetchone()
                if can_write:
                    raise PermissionError(
                        f"Role {cur_role!r} has operational write access on {table}; CPU training allows at most r2p_trial."
                    )


def require_training_packages() -> tuple[Any, Any, Any]:
    """Lazily import CPU training libraries only inside the isolated cpu-training target."""
    try:
        import gymnasium
        import stable_baselines3
        import torch
    except ImportError as exc:
        raise RuntimeError(
            "PyTorch, Gymnasium, and Stable-Baselines3 are excluded from default images; "
            "run inside the isolated cpu-training target."
        ) from exc
    if torch.cuda.is_available():
        raise RuntimeError("GPU execution is disabled for reproducible CPU-only paper experiments.")
    return torch, gymnasium, stable_baselines3


class BudgetMonitor:
    """Step-level budget and cancellation monitor for isolated CPU training runs."""

    def __init__(
        self,
        budget: TrainingBudget,
        *,
        cancel_event: Event | None = None,
        memory_probe: Callable[[], ResourceSample] = sample_resources,
    ) -> None:
        self.budget = budget
        self.cancel_event = cancel_event
        self._memory_probe = memory_probe
        self._started = perf_counter()
        self.steps_completed = 0
        self.peak_sample = self._memory_probe()

    def _effective_bytes(self, sample: ResourceSample) -> int:
        if sample.cgroup_current_bytes is not None:
            return max(sample.process_rss_bytes, sample.cgroup_current_bytes)
        return sample.process_rss_bytes

    def check_step(self, *, count_step: bool = True) -> ResourceSample:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise TrainingCancelled("Training cancelled by operator signal.")
        elapsed = perf_counter() - self._started
        if elapsed > self.budget.max_wall_seconds:
            raise ResourceLimitExceeded(
                "wall_time",
                f"Training wall time {elapsed:.3f}s exceeded ceiling {self.budget.max_wall_seconds:.3f}s.",
            )
        cur = self._memory_probe()
        if self._effective_bytes(cur) > self._effective_bytes(self.peak_sample):
            self.peak_sample = cur
        used = self._effective_bytes(cur)
        if used > self.budget.memory_limit_bytes:
            raise ResourceLimitExceeded(
                "memory",
                f"Training memory {used} bytes exceeded ceiling {self.budget.memory_limit_bytes} bytes.",
            )
        if count_step:
            if self.steps_completed >= self.budget.max_steps:
                raise ResourceLimitExceeded(
                    "trial_count",
                    f"Training step count reached ceiling {self.budget.max_steps}.",
                )
            self.steps_completed += 1
        return cur


def run_bounded_cpu_job(
    *,
    job_id: str,
    seed: int,
    budget: TrainingBudget | None = None,
    cancel_event: Event | None = None,
    trial_dsn: str | None = None,
    environ: dict[str, str] | None = None,
    memory_probe: Callable[[], ResourceSample] = sample_resources,
    workload: Callable[[BudgetMonitor, Any], dict[str, float | int | str | None]],
) -> TrainingJobReceipt:
    """Execute one seeded CPU-only training workload under 1-job, 2-thread, and 2 GiB limits."""
    active_budget = budget or TrainingBudget()
    verify_training_isolation(trial_dsn=trial_dsn, environ=environ)

    if not _ACTIVE_JOB_LOCK.acquire(blocking=False):
        raise ResourceLimitExceeded(
            "concurrent_jobs",
            "Only one isolated CPU training job may run at a time.",
        )

    before = memory_probe()
    t0 = perf_counter()
    monitor = BudgetMonitor(active_budget, cancel_event=cancel_event, memory_probe=memory_probe)
    status: Literal["completed", "cancelled", "budget_exceeded"] = "completed"
    judgement: Literal["inconclusive", "incomplete_evidence", "review_required"] = "inconclusive"
    limit_kind: Literal["concurrent_jobs", "memory", "wall_time", "trial_count"] | None = None
    stop_reason: str | None = None
    metrics: dict[str, float | int | str | None] = {}
    deps: dict[str, str] = {}
    threads_used = active_budget.cpu_threads

    try:
        torch, gymnasium, sb3 = require_training_packages()
        torch.manual_seed(seed)
        torch.set_num_threads(active_budget.cpu_threads)
        torch.use_deterministic_algorithms(True, warn_only=True)
        threads_used = int(torch.get_num_threads())
        deps = {
            "torch": str(torch.__version__),
            "gymnasium": str(gymnasium.__version__),
            "stable_baselines3": str(sb3.__version__),
        }
        monitor.check_step(count_step=False)
        metrics = dict(workload(monitor, torch))
    except TrainingCancelled as exc:
        status = "cancelled"
        judgement = "incomplete_evidence"
        stop_reason = str(exc)
    except ResourceLimitExceeded as exc:
        status = "budget_exceeded"
        judgement = "incomplete_evidence"
        limit_kind = exc.limit_kind
        stop_reason = str(exc)
    finally:
        gc.collect()
        after = memory_probe()
        _ACTIVE_JOB_LOCK.release()

    wall_ms = round((perf_counter() - t0) * 1000.0, 3)
    receipt_id = market_digest((
        "cpu-training-job.v1",
        job_id,
        seed,
        status,
        limit_kind,
        monitor.steps_completed,
        threads_used,
        deps,
        metrics,
    ))
    return TrainingJobReceipt(
        receipt_id=receipt_id,
        job_id=job_id,
        seed=seed,
        status=status,
        judgement=judgement,
        limit_kind=limit_kind,
        stop_reason=stop_reason,
        steps_completed=monitor.steps_completed,
        cpu_threads_configured=threads_used,
        wall_ms=wall_ms,
        budget=active_budget,
        before_resources=before,
        peak_resources=monitor.peak_sample,
        after_resources=after,
        dependency_versions=deps,
        metrics=metrics,
    )
