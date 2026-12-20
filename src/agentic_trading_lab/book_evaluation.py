"""Read-only, fictional V2 book comparisons. No research, storage or tracking calls."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from decimal import Decimal
import json

from . import multi_position as multi
from .fictional_market import CALENDAR, SESSIONS, market_day, opening_observations
from .market import NOTIONAL_INR, Listing, market_digest, market_json
from .retrieval import session_cutoff_ist
from .simulator import (
    Balance, EntryIntent, ReconciliationError, ValidationError, _q2, simulate_portfolio_open,
)


_SINGLE = "single_exit_first"
_MULTI = "multi_position_v1"
_ZERO = Decimal(0)
_NOTIONAL = Decimal(NOTIONAL_INR)
_Key = tuple[str, str]


def _key(row: dict) -> _Key:
    return row["code"], row["venue"]


def _orders(plan: dict) -> dict:
    """A reservation specifies notional, not a quantity at a future price."""
    orders = {}
    for row in plan.get("reviews", plan["positions"]):
        quantity = row.get("quantity", row.get("shares"))
        if quantity:
            orders["SELL", _key(row)] = quantity
    for row in plan.get("reservations", [plan.get("intent")]):
        if row:
            orders["BUY", _key(row)] = Decimal(row["notional"])
    return orders


@dataclass(frozen=True)
class _Lot:
    shares: int
    price: Decimal
    basis: Decimal


@dataclass
class _Account:
    start: Decimal
    buys: Decimal = _ZERO
    sales: Decimal = _ZERO
    fees: Decimal = _ZERO
    slippage: Decimal = _ZERO
    realized: Decimal = _ZERO
    unsettled: Decimal = _ZERO
    lots: dict[_Key, _Lot] = field(default_factory=dict)
    events: set[str] = field(default_factory=set)
    missed: list[dict] = field(default_factory=list)
    unpriced: list[dict] = field(default_factory=list)
    marks: list[dict] = field(default_factory=list)

    @property
    def cash(self) -> Decimal:
        return self.start + self.sales - self.buys - self.fees

    def execute(self, at: str, orders: dict, fills: list[dict]) -> None:
        before = self.lots.copy()
        filled = dict.fromkeys(orders, 0)
        wanted = {k: n if k[0] == "SELL" else None for k, n in orders.items()}
        for row in fills:
            key = _key(row)
            fill = row.get("step", row)
            action, quantity = fill["action"], fill["quantity"]
            charges = Decimal(fill["charges"])
            buying = action in ("BUY", "PARTIAL BUY", "NO FILL")
            order = ("BUY" if buying else "SELL", key)
            if (order not in orders or type(quantity) is not int or quantity < 0 or charges < 0
                    or not buying and action not in ("EXIT", "PARTIAL EXIT", "EXIT BLOCKED")):
                raise ReconciliationError("Invalid or unplanned execution.")
            if not quantity:
                if charges or fill["price"] is not None:
                    raise ReconciliationError("An absent fill cannot move cash.")
                continue
            if event := row.get("event_id"):
                if event in self.events:
                    raise ReconciliationError("Duplicate economic fill.")
                self.events.add(event)

            price = Decimal(fill["price"])
            reference = Decimal(fill.get("reference_price", price))
            turnover = price * quantity
            slip = _q2(abs(price - reference) * quantity)
            if (price <= 0 or reference <= 0 or turnover != Decimal(fill.get("turnover", turnover))
                    or slip != Decimal(fill.get("slippage", 0))):
                raise ReconciliationError("Execution turnover or slippage does not reconcile.")
            if "assessment" in fill and charges != multi.Assessment(
                **{k: Decimal(v) for k, v in fill["assessment"].items()}
            ).total:
                raise ReconciliationError("Execution charges do not reconcile.")
            filled[order] += quantity
            self.slippage += slip
            self.fees += charges
            if buying:
                if key in self.lots:
                    raise ReconciliationError("Unexpected addition to a held listing.")
                wanted[order] = int(orders[order] // reference)
                self.buys += turnover
                # Only multi_position_v1 capitalizes the entry fee in its saved basis.
                basis = turnover if "step" in row else turnover + charges
                self.lots[key] = _Lot(quantity, price, basis)
            else:
                lot = self.lots.get(key)
                if not lot or quantity > lot.shares:
                    raise ReconciliationError("Sale exceeds held shares.")
                self.sales += turnover
                self.unsettled += max(turnover - charges, _ZERO)
                self.realized += quantity * (price - lot.price)
                left = lot.shares - quantity
                if left:
                    # Two bid depths can execute one sale. Prorate once from the opening lot.
                    basis = _q2(before[key].basis * left / before[key].shares)
                    self.lots[key] = _Lot(left, lot.price, basis)
                else:
                    del self.lots[key]
            if "step" in row and (Decimal(fill["cash"]) != self.cash
                                  or fill["shares"] != (self.lots[key].shares if key in self.lots else 0)):
                raise ReconciliationError("Fill cash or remaining shares do not reconcile.")

        for order, actual in filled.items():
            requested = wanted[order]
            if requested is not None and actual > requested:
                raise ReconciliationError("Execution exceeds the frozen intent.")
            if requested is None or actual < requested:
                side, (code, venue) = order
                self.missed.append({
                    "as_of": at, "side": side, "code": code, "venue": venue,
                    "notional": orders[order] if side == "BUY" else None,
                    "filled_quantity": actual, "requested_quantity": requested,
                    "unfilled_quantity": requested - actual if requested is not None else None,
                })

    def check(self, row: dict) -> None:
        if ((self.cash, self.fees, self.unsettled) != tuple(Decimal(row[k]) for k in ("cash", "fees", "unsettled"))
                or not self.cash >= self.unsettled >= 0):
            raise ReconciliationError("Book cash, fees or unsettled proceeds differ from actual fills.")
        positions = {_key(p): (p["shares"], Decimal(p["basis_inr"])) for p in row["positions"]}
        if (len(positions) != len(row["positions"])
                or positions != {key: (lot.shares, lot.basis) for key, lot in self.lots.items()}):
            raise ReconciliationError("Position quantities or basis differ from actual fills.")
        if "shares" in row and ({_key(row): row["shares"]} if row["shares"] else {}) != {
            key: lot.shares for key, lot in self.lots.items()
        }:
            raise ReconciliationError("Single holding differs from the position record.")

    def observe(self, at: str, equity: Decimal | None, missing: list[_Key]) -> None:
        if missing or equity is None:
            if not self.lots:
                raise ReconciliationError("A flat book must reconcile to cash.")
            for key in missing or self.lots:
                self.unpriced.append({"as_of": at, "code": key[0], "venue": key[1], "shares": self.lots[key].shares})
            equity = value = unrealized = None
        else:
            value = equity - self.cash
            if value < 0 or bool(value) != bool(self.lots):
                raise ReconciliationError("Marked exposure does not match open positions.")
            unrealized = value - sum(lot.price * lot.shares for lot in self.lots.values())
            if equity != self.start + self.realized + unrealized - self.fees:
                raise ReconciliationError("Realized and unrealized changes do not reconcile.")
        self.marks.append({
            "as_of": at, "net_equity": equity, "cash": self.cash, "fees": self.fees, "slippage": self.slippage,
            "realized_pnl": self.realized, "unrealized_pnl": unrealized, "exposure_inr": value,
            "exposure": value / equity if equity else None,
        })

    def performance(self, multiplier: Decimal, limit: Decimal) -> dict:
        peak, drawdown = self.start, _ZERO
        equity = None
        for mark in self.marks:
            equity = mark["net_equity"]
            if equity is not None:
                # Slippage is already in executed prices. Stress only the increment.
                equity -= _q2((multiplier - 1) * (mark["fees"] + mark["slippage"]))
                peak = max(peak, equity)
                drawdown = max(drawdown, (peak - equity) / peak)
        pnl = equity - self.start if equity is not None else None
        complete = bool(self.marks) and not self.unpriced
        return {
            "net_equity": equity, "net_pnl": pnl, "net_return": pnl / self.start if pnl is not None else None,
            "max_drawdown": drawdown if complete else None, "drawdown_limit_breached": drawdown > limit if complete else None,
        }

    def report(self, stresses: tuple[Decimal, ...], limit: Decimal) -> dict:
        final = self.marks[-1] if self.marks else {}
        return {
            "cash_start": self.start, "cash": self.cash, "cash_change": self.cash - self.start,
            "unsettled": self.unsettled, "settled_cash": self.cash - self.unsettled,
            "buy_turnover": self.buys, "sell_turnover": self.sales, "turnover": self.sales + self.buys,
            "turnover_fraction": (self.sales + self.buys) / self.start,
            "realized_pnl": self.realized, "unrealized_pnl": final.get("unrealized_pnl"),
            "fees": self.fees, "slippage": self.slippage,
            "exposure": final.get("exposure"), "exposure_inr": final.get("exposure_inr"),
            "positions": [{"code": code, "venue": venue, "shares": lot.shares, "basis_inr": lot.basis}
                          for (code, venue), lot in sorted(self.lots.items())],
            "unfilled_intents": self.missed, "unresolved_holdings": self.unpriced, "observations": self.marks,
            **self.performance(Decimal(1), limit),
            "stress": [{"multiplier": m, **self.performance(m, limit)} for m in stresses],
        }


def _information(row: dict, limitations: list[str], *, expected_class: str = "fictional") -> str:
    audit = row.get("pre_decision") or {}
    request, manifest = audit.get("request", {}), audit.get("manifest", {})
    if audit.get("data_class", "fictional") != expected_class or manifest.get("data_class", "fictional") != expected_class:
        raise ValidationError(f"Expected {expected_class} book evaluation records.")
    if (not audit.get("snapshot_hash") or not manifest.get("content_hash") or not request.get("batch_id")
            or request["batch_id"] != manifest.get("batch_id") or request.get("session") != row["as_of"][:10]
            or request.get("market") != row["market"] or "paper" not in manifest.get("permitted_uses", ())):
        limitations.append("Missing or inconsistent eligible information at a decision.")
    if request.get("horizon") != "next_session":
        limitations.append("Missing or mismatched decision horizon.")
    if request.get("policy_version") != row["policy_version"]:
        limitations.append("The frozen policy differs from the book policy.")
    # Run, packet and retrieval times are scope-specific. Compare the actual evidence revisions, not retries.
    evidence = {market_digest((a["subject"], a["role"], e))
                for a in audit.get("attempts", ()) for e in a.get("evidence", ())}
    return market_digest((audit.get("snapshot_hash"), {k: v for k, v in manifest.items() if k != "retrieved_at"},
                          sorted(evidence)))


def _apply_receipt(account: _Account, row: dict, previous: dict | None) -> None:
    if row["step"] % 2:
        if previous is None:
            raise ReconciliationError("Missing plan for opening.")
        account.execute(row["as_of"], _orders(previous), row["fills"])
    else:
        if row["fills"]:
            raise ReconciliationError("A plan cannot contain executions.")
        account.unsettled = _ZERO
    account.check(row)


def _observe_receipt(account: _Account, row: dict) -> None:
    equity = Decimal(row["equity"]) if row["equity"] is not None else None
    missing = []
    if row["book_mode"] == _MULTI:
        missing = [_key(p) for p in row["positions"] if p.get("mark") is None]
        if not missing and equity is not None:
            marked = sum(p["shares"] * Decimal(p["mark"]) for p in row["positions"])
            if _q2(account.cash + marked) != equity:
                raise ReconciliationError("Holding marks do not reconcile to equity.")
    account.observe(row["as_of"], equity, missing)


def checkpoint_performance(rows: list[dict]) -> list[dict]:
    """Reconcile a committed book prefix without running quotes, research or a benchmark simulation."""
    if not rows:
        return []
    account = _Account(Decimal(rows[0]["cash"]))
    peak = account.start
    for index, row in enumerate(rows):
        _apply_receipt(account, row, rows[index - 1] if index else None)
        # A 09:00 plan can retain yesterday's risk inputs. It has no new opening mark.
        if index % 2 == 0 and account.lots:
            account.observe(row["as_of"], None, list(account.lots))
        else:
            _observe_receipt(account, row)
        point = account.marks[-1]
        equity = point["net_equity"]
        if equity is not None:
            peak = max(peak, equity)
            if row["book_mode"] == _MULTI:
                # The simulator also marks after exits, before paying for new entries.
                saved_peak = Decimal(row["peak_equity"])
                if saved_peak < peak or Decimal(row["drawdown"]) != saved_peak - equity:
                    raise ReconciliationError("Saved drawdown does not reconcile to the book peak.")
                peak = saved_peak
        point.update(
            settled_cash=account.cash - account.unsettled,
            net_pnl=equity - account.start if equity is not None else None,
            drawdown=peak - equity if equity is not None else None,
        )
    return account.marks


def _measure(
    rows: list[dict], listings: dict[_Key, Listing], limitations: list[str], *, data_class: str = "fictional",
) -> tuple[_Account, dict]:
    first = rows[0]
    scope = first["experiment_id"], first["book_id"]
    mode, policy, market = first["book_mode"], first["policy_version"], first["market"]
    account = _Account(Decimal(first["cash"]))
    if mode not in (_SINGLE, _MULTI) or account.start <= 0:
        raise ValidationError("Expected a funded V2 paper book.")
    information = []
    for step, row in enumerate(rows):
        at = row["as_of"]
        if (step != row["step"]
                or (data_class == "fictional" and step >= 2 * (len(CALENDAR) - 1))
                or (row["experiment_id"], row["book_id"]) != scope):
            raise ReconciliationError("Expected one consecutive committed book prefix.")
        if data_class == "fictional":
            day = CALENDAR[1 + step // 2]
            if datetime.fromisoformat(at) != session_cutoff_ist(day, "09:16" if step % 2 else "09:00"):
                limitations.append("Checkpoint dates differ from the fictional sessions.")
        else:
            day = at[:10]
            if datetime.fromisoformat(at) != session_cutoff_ist(day, "09:16" if step % 2 else "09:00"):
                limitations.append("Checkpoint timestamps differ from 09:00/09:16 IST cutoffs.")
        if (row["book_mode"], row["policy_version"], row["market"]) != (mode, policy, market):
            limitations.append("Market or portfolio policy changed within a book.")
        if step % 2 == 0:
            if data_class == "historical":
                if row.get("pre_decision"):
                    information.append(_information(row, limitations, expected_class="historical"))
            elif day in SESSIONS:
                information.append(_information(row, limitations, expected_class="fictional"))
            if intent := row.get("intent"):
                listing = listings.get(_key(intent))
                if not listing or Decimal(intent["costs"]) != listing.security.cost_inr:
                    limitations.append("Single-position costs differ from the fictional round-trip terms.")
            for order in (*row.get("reviews", ()), *row.get("reservations", ())):
                if order.get("quantity") == 0:
                    continue
                schedule = multi._schedule(day, order["venue"], "SELL" if "quantity" in order else "BUY")
                if not schedule or order.get("schedule") != asdict(schedule):
                    limitations.append("Missing or different dated cost assumptions.")
        else:
            if mode == _MULTI:
                for fill in row["fills"]:
                    schedule = multi._schedule(day, fill["venue"], "SELL" if "EXIT" in fill["action"] else "BUY")
                    if not schedule or fill["schedule_version"] != schedule.version:
                        limitations.append("Execution cost schedule differs from the fictional fixture.")
        _apply_receipt(account, row, rows[step - 1] if step else None)
        # The intervening 09:00 single-position plan has no new mark by design.
        if step % 2 or step == len(rows) - 1:
            _observe_receipt(account, row)
    audit = first.get("pre_decision") or {}
    return account, {
        "experiment_id": scope[0], "book_id": scope[1], "book_mode": mode, "policy_version": policy,
        "market": market, "reader": audit.get("reader"), "horizon": audit.get("request", {}).get("horizon"),
        "cost_model": "dated equity delivery with volume impact" if mode == _MULTI else "fixed round-trip by security",
        "eligible_information": information, "sample_size": len(rows) // 2,
        "sessions": [r["as_of"] for r in rows[1::2]], "pending_opening": bool(len(rows) % 2),
    }


def _holding_entry(cash: Decimal, listing: Listing, mode: str, at: datetime, quotes: dict) -> list[dict]:
    """Submit one pre-funded notional to the incumbent's existing opening simulator."""
    day = at.date().isoformat()
    cutoff = session_cutoff_ist(day, "09:00")
    stock, venue = listing.security, listing.venue
    if stock.cost_inr is None or listing.exclusion(session_cutoff_ist(CALENDAR[0], "00:00")):
        return []
    costs = Decimal(stock.cost_inr)
    if mode == _SINGLE:
        if _NOTIONAL + costs > cash:
            return []
        intent = EntryIntent(stock.code, venue, _NOTIONAL, costs)
        _, fills, _ = simulate_portfolio_open(Balance(cash), intent, quotes, cutoff, at)
    else:
        schedule = multi._schedule(day, venue, "BUY")
        balance = multi.Balance(cash)
        if not schedule:
            return []
        reserve = _NOTIONAL + max(costs, multi._assess(schedule, _NOTIONAL).total)
        if reserve > balance.available:
            return []
        order = multi.Reservation(stock.code, venue, stock.issuer, stock.industry, 1, _NOTIONAL, reserve, schedule)
        plan = {"equity": cash, "peak_equity": cash, "reviews": [], "reservations": [asdict(order)]}
        _, _, fills, _, _ = multi._open(plan, cutoff, at, balance, [], quotes)
    return [asdict(f) for f in fills]


def _benchmarks(
    cash_start: Decimal, book: dict, key: _Key, listing: Listing | None,
    *, data_class: str = "fictional", observations_override: dict | None = None,
) -> tuple[_Account, _Account]:
    cash, holding = _Account(cash_start), _Account(cash_start)
    observations = observations_override if observations_override is not None else (
        opening_observations() if data_class == "fictional" else {}
    )
    for i, stamp in enumerate(book["sessions"]):
        cash.observe(stamp, cash_start, [])
        day_str = CALENDAR[1 + i] if data_class == "fictional" else stamp[:10]
        at = session_cutoff_ist(day_str, "09:16")
        if datetime.fromisoformat(stamp) != at:
            continue
        quote = observations.get((at.date(), *key))
        if quote and not session_cutoff_ist(day_str, "09:00") < quote.known_at <= at:
            quote = None
        if not i and listing and book["market"] in ("BOTH", key[1]):
            fills = _holding_entry(cash_start, listing, book["book_mode"], at, {key: quote} if quote else {})
            holding.execute(stamp, {("BUY", key): _NOTIONAL}, fills)
        if key in holding.lots:
            equity = None
            if quote and quote.comparable:
                equity = _q2(holding.cash + holding.lots[key].shares * quote.price)
            holding.observe(stamp, equity, [])
    return cash, holding


def compare_books(
    incumbent: list[dict], challenger: list[dict], *, cash_start: Decimal, holding_code: str, holding_venue: str,
    stress_multipliers: tuple[Decimal, ...], max_drawdown: Decimal,
    data_class: str = "fictional", listings_override: dict[_Key, Listing] | None = None,
    observations_override: dict | None = None,
) -> dict:
    """Compare committed V2 prefixes; returns and peak-to-trough drawdowns are fractions."""
    if (not incumbent or not challenger or not cash_start.is_finite() or cash_start <= 0
            or not max_drawdown.is_finite() or not 0 <= max_drawdown <= 1
            or data_class not in ("fictional", "historical")
            or any(not m.is_finite() or m < 0 for m in stress_multipliers)):
        raise ValidationError("Require two book prefixes, positive cash, a drawdown fraction and valid costs.")
    listings = listings_override if listings_override is not None else (
        {(r.security.code, r.venue): r for r in market_day(SESSIONS[0]).listings}
        if data_class == "fictional" else {}
    )
    limitations = []
    old, baseline = _measure(incumbent, listings, limitations, data_class=data_class)
    new, candidate = _measure(challenger, listings, limitations, data_class=data_class)
    if ((baseline["experiment_id"], baseline["book_id"]) == (candidate["experiment_id"], candidate["book_id"])
            or old.events & new.events):
        limitations.append("Separate book scopes and economic fills are required.")
    if old.start != cash_start or new.start != cash_start:
        limitations.append("Starting cash differs from the declared comparison balance.")
    if baseline["pending_opening"] or candidate["pending_opening"]:
        limitations.append("Pending opening; the latest plan is not an execution.")
    if [r["as_of"] for r in incumbent] != [r["as_of"] for r in challenger]:
        limitations.append("Different checkpoint dates or periods.")
    if baseline["market"] != candidate["market"] or baseline["eligible_information"] != candidate["eligible_information"]:
        limitations.append("Different markets or eligible information.")
    if baseline["policy_version"] != candidate["policy_version"] or baseline["book_mode"] != candidate["book_mode"]:
        limitations.append("Different portfolio policies; allocation effects cannot be attributed to research.")
    if baseline["cost_model"] != candidate["cost_model"]:
        limitations.append("Different execution and cost assumptions.")

    key = holding_code, holding_venue
    cash, holding = _benchmarks(
        cash_start, baseline, key, listings.get(key),
        data_class=data_class, observations_override=observations_override,
    )
    if not holding.lots:
        limitations.append("Declared holding benchmark was not investable at the first opening.")
    if old.unpriced or new.unpriced or holding.unpriced:
        limitations.append("Missing required holding marks; incomplete equity path.")
    scope_desc = (
        "paper only; authorized historical sample"
        if data_class == "historical" else "paper only; fixed fictional sample"
    )
    verdict = "historical paper" if data_class == "historical" else "engineering only"
    return json.loads(market_json({
        "data_class": data_class, "scope": scope_desc, "verdict": verdict,
        "comparable": not limitations, "limitations": list(dict.fromkeys(limitations)),
        "pnl_method": "Realized + unrealized at execution prices minus fees. Slippage is embedded in prices.",
        "stress_method": "Fixed executions, multiplying fees and slippage together; no repricing or resizing.",
        "drawdown_limit": max_drawdown,
        "incumbent": {**baseline, **old.report(stress_multipliers, max_drawdown)},
        "challenger": {**candidate, **new.report(stress_multipliers, max_drawdown)},
        "cash": cash.report(stress_multipliers, max_drawdown),
        "holding": {"code": holding_code, "venue": holding_venue, "notional": _NOTIONAL,
                    "investable": bool(holding.lots), "cost_model": baseline["cost_model"],
                    **holding.report(stress_multipliers, max_drawdown)},
    }))
