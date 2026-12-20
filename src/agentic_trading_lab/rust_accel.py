"""Optional native Rust acceleration bridge (PyO3 + rust_decimal + quick-xml) with pure-Python fallback."""

from __future__ import annotations

from collections.abc import Sequence
from decimal import Decimal, ROUND_HALF_UP
from hashlib import sha256
import os
import xml.etree.ElementTree as ET

from .simulator import ValidationError

_DISABLE_RUST = os.getenv("ATL_DISABLE_RUST", "").strip().lower() in ("1", "true", "yes")

try:
    if _DISABLE_RUST:
        raise ImportError("ATL_DISABLE_RUST set")
    import atl_rust_core as _rust_mod  # type: ignore[import-not-found]
    RUST_ACCEL_AVAILABLE = True
    RUST_ACCEL_VERSION: str | None = getattr(_rust_mod, "__version__", "0.1.0")
except ImportError:
    _rust_mod = None
    RUST_ACCEL_AVAILABLE = False
    RUST_ACCEL_VERSION = None

_PAISE = Decimal("0.01")


def _q2(val: Decimal) -> Decimal:
    return val.quantize(_PAISE, rounding=ROUND_HALF_UP)


def assess_charges_python(
    turnover: Decimal,
    stt_rate: int,
    exchange_rate: int,
    sebi_rate: int,
    stamp_rate: int,
    brokerage_rate: int,
    gst_percent: int,
    dp_inr: int,
    debit_dp: bool = False,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    unit = turnover / 1_000_000
    stt = (unit * stt_rate).quantize(Decimal(1), rounding=ROUND_HALF_UP)
    exchange = _q2(unit * exchange_rate)
    sebi = _q2(unit * sebi_rate)
    stamp = _q2(unit * stamp_rate)
    brokerage = _q2(unit * brokerage_rate)
    dp = Decimal(dp_inr if debit_dp else 0)
    gst_base = exchange + sebi + brokerage + dp
    gst = _q2(gst_base * gst_percent / 100)
    return stt, exchange, sebi, stamp, brokerage, dp, gst_base, gst


def assess_charges(
    turnover: Decimal,
    stt_rate: int,
    exchange_rate: int,
    sebi_rate: int,
    stamp_rate: int,
    brokerage_rate: int,
    gst_percent: int,
    dp_inr: int,
    debit_dp: bool = False,
) -> tuple[Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal]:
    if _rust_mod is not None:
        stt, exch, sebi, stamp, brok, dp, gst_base, gst, _ = _rust_mod.assess_charges_str(
            str(turnover),
            stt_rate,
            exchange_rate,
            sebi_rate,
            stamp_rate,
            brokerage_rate,
            gst_percent,
            dp_inr,
            debit_dp,
        )
        return (
            Decimal(stt),
            Decimal(exch),
            Decimal(sebi),
            Decimal(stamp),
            Decimal(brok),
            Decimal(dp),
            Decimal(gst_base),
            Decimal(gst),
        )
    return assess_charges_python(
        turnover, stt_rate, exchange_rate, sebi_rate, stamp_rate, brokerage_rate, gst_percent, dp_inr, debit_dp
    )


def assess_charges_batch_totals(
    turnovers: Sequence[Decimal],
    debit_dps: Sequence[bool],
    stt_rate: int,
    exchange_rate: int,
    sebi_rate: int,
    stamp_rate: int,
    brokerage_rate: int,
    gst_percent: int,
    dp_inr: int,
) -> list[Decimal]:
    if _rust_mod is not None:
        totals = _rust_mod.assess_charges_batch_totals(
            [str(t) for t in turnovers],
            list(debit_dps),
            stt_rate,
            exchange_rate,
            sebi_rate,
            stamp_rate,
            brokerage_rate,
            gst_percent,
            dp_inr,
        )
        return [Decimal(v) for v in totals]
    out: list[Decimal] = []
    for t, deb in zip(turnovers, debit_dps, strict=True):
        stt, exch, sebi, stamp, brok, dp, _, gst = assess_charges_python(
            t, stt_rate, exchange_rate, sebi_rate, stamp_rate, brokerage_rate, gst_percent, dp_inr, deb
        )
        out.append(stt + exch + sebi + stamp + brok + dp + gst)
    return out


def parse_xbrl_facts_python(xml_content: str | bytes) -> tuple[dict[str, str], str]:
    text = xml_content.decode("utf-8") if isinstance(xml_content, bytes) else str(xml_content)
    upper = text.upper()
    if "<!DOCTYPE" in upper or "<!ENTITY" in upper:
        raise ValidationError("DTD and XML entity declarations are forbidden in XBRL inputs.")
    digest = sha256(text.encode("utf-8")).hexdigest()
    try:
        root = ET.fromstring(text)
    except ET.ParseError as exc:
        raise ValidationError("Malformed or truncated XBRL XML document.") from exc

    extracted: dict[str, str] = {}
    for elem in root.iter():
        local_name = elem.tag.split("}", 1)[-1] if "}" in elem.tag else elem.tag
        if list(elem):
            continue
        val = (elem.text or "").strip()
        if not val:
            continue
        unit_ref = elem.attrib.get("unitRef", "").strip()
        context_ref = elem.attrib.get("contextRef", "").strip()
        key = local_name if not context_ref else f"{local_name}[{context_ref}]"
        extracted[key] = f"{val} ({unit_ref})" if unit_ref else val
    if not extracted:
        raise ValidationError("XBRL XML contained no extractable fact elements.")
    return extracted, digest


def parse_xbrl_facts(xml_content: str | bytes) -> tuple[dict[str, str], str]:
    text = xml_content.decode("utf-8") if isinstance(xml_content, bytes) else str(xml_content)
    if _rust_mod is not None:
        try:
            facts, digest = _rust_mod.parse_xbrl_facts_xml(text)
            return dict(facts), str(digest)
        except ValueError as exc:
            raise ValidationError(str(exc)) from exc
    return parse_xbrl_facts_python(text)
