use pyo3::exceptions::PyValueError;
use pyo3::prelude::*;
use pyo3::types::PyDict;
use quick_xml::events::Event;
use quick_xml::Reader;
use rust_decimal::{Decimal, RoundingStrategy};
use sha2::{Digest, Sha256};
use std::collections::BTreeMap;
use std::str::FromStr;

fn parse_dec(raw: &str, field: &str) -> PyResult<Decimal> {
    Decimal::from_str(raw.trim())
        .map_err(|_| PyValueError::new_err(format!("Invalid decimal for {field}: {raw}")))
}

#[inline]
fn round_inr(val: Decimal) -> Decimal {
    val.round_dp_with_strategy(0, RoundingStrategy::MidpointAwayFromZero)
}

#[inline]
fn round_paise(val: Decimal) -> Decimal {
    val.round_dp_with_strategy(2, RoundingStrategy::MidpointAwayFromZero)
}

#[inline]
fn compute_assessment(
    turnover: Decimal,
    stt_rate: i64,
    exchange_rate: i64,
    sebi_rate: i64,
    stamp_rate: i64,
    brokerage_rate: i64,
    gst_percent: i64,
    dp_inr: i64,
    debit_dp: bool,
) -> (Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal, Decimal) {
    let million = Decimal::from(1_000_000_i64);
    let hundred = Decimal::from(100_i64);
    let unit = turnover / million;

    let stt = round_inr(unit * Decimal::from(stt_rate));
    let exchange = round_paise(unit * Decimal::from(exchange_rate));
    let sebi = round_paise(unit * Decimal::from(sebi_rate));
    let stamp = round_paise(unit * Decimal::from(stamp_rate));
    let brokerage = round_paise(unit * Decimal::from(brokerage_rate));
    let dp = if debit_dp {
        Decimal::from(dp_inr)
    } else {
        Decimal::ZERO
    };
    let gst_base = exchange + sebi + brokerage + dp;
    let gst = round_paise((gst_base * Decimal::from(gst_percent)) / hundred);
    let total = stt + exchange + sebi + stamp + brokerage + dp + gst;
    (stt, exchange, sebi, stamp, brokerage, dp, gst_base, gst, total)
}

#[pyfunction]
#[pyo3(signature = (turnover, stt_rate, exchange_rate, sebi_rate, stamp_rate, brokerage_rate, gst_percent, dp_inr, debit_dp=false))]
#[allow(clippy::too_many_arguments)]
fn assess_charges_str(
    turnover: &str,
    stt_rate: i64,
    exchange_rate: i64,
    sebi_rate: i64,
    stamp_rate: i64,
    brokerage_rate: i64,
    gst_percent: i64,
    dp_inr: i64,
    debit_dp: bool,
) -> PyResult<(String, String, String, String, String, String, String, String, String)> {
    let t = parse_dec(turnover, "turnover")?;
    let (stt, exch, sebi, stamp, brok, dp, gst_base, gst, total) = compute_assessment(
        t,
        stt_rate,
        exchange_rate,
        sebi_rate,
        stamp_rate,
        brokerage_rate,
        gst_percent,
        dp_inr,
        debit_dp,
    );
    Ok((
        format!("{:.0}", stt),
        format!("{:.2}", exch),
        format!("{:.2}", sebi),
        format!("{:.2}", stamp),
        format!("{:.2}", brok),
        dp.to_string(),
        format!("{:.2}", gst_base),
        format!("{:.2}", gst),
        format!("{:.2}", total),
    ))
}

#[pyfunction]
#[allow(clippy::too_many_arguments)]
fn assess_charges_batch_totals(
    py: Python<'_>,
    turnovers: Vec<String>,
    debit_dps: Vec<bool>,
    stt_rate: i64,
    exchange_rate: i64,
    sebi_rate: i64,
    stamp_rate: i64,
    brokerage_rate: i64,
    gst_percent: i64,
    dp_inr: i64,
) -> PyResult<Vec<String>> {
    if turnovers.len() != debit_dps.len() {
        return Err(PyValueError::new_err("turnovers and debit_dps length mismatch"));
    }
    let parsed: Vec<Decimal> = turnovers
        .iter()
        .map(|s| parse_dec(s, "turnover"))
        .collect::<PyResult<_>>()?;

    let out = py.allow_threads(|| {
        parsed
            .into_iter()
            .zip(debit_dps.into_iter())
            .map(|(t, deb)| {
                let (_, _, _, _, _, _, _, _, total) = compute_assessment(
                    t,
                    stt_rate,
                    exchange_rate,
                    sebi_rate,
                    stamp_rate,
                    brokerage_rate,
                    gst_percent,
                    dp_inr,
                    deb,
                );
                total.to_string()
            })
            .collect::<Vec<String>>()
    });
    Ok(out)
}

#[pyfunction]
fn stress_sweep_curves(
    py: Python<'_>,
    start_cash: &str,
    marks: Vec<(Option<String>, String, String)>,
    multipliers: Vec<String>,
    drawdown_limit: &str,
    complete: bool,
) -> PyResult<Vec<(String, Option<String>, Option<String>, Option<String>, Option<bool>)>> {
    let start = parse_dec(start_cash, "start_cash")?;
    let limit = parse_dec(drawdown_limit, "drawdown_limit")?;
    let mut parsed_marks = Vec::with_capacity(marks.len());
    for (eq_opt, fees_s, slip_s) in marks {
        let eq = match eq_opt {
            Some(s) => Some(parse_dec(&s, "net_equity")?),
            None => None,
        };
        let fees = parse_dec(&fees_s, "fees")?;
        let slip = parse_dec(&slip_s, "slippage")?;
        parsed_marks.push((eq, fees, slip));
    }
    let parsed_mults: Vec<(String, Decimal)> = multipliers
        .into_iter()
        .map(|m| {
            let d = parse_dec(&m, "multiplier")?;
            Ok((m, d))
        })
        .collect::<PyResult<_>>()?;

    let results = py.allow_threads(|| {
        let mut out = Vec::with_capacity(parsed_mults.len());
        for (m_str, mult) in parsed_mults {
            let mut peak = start;
            let mut max_dd = Decimal::ZERO;
            let mut last_eq: Option<Decimal> = None;
            for (eq_opt, fees, slip) in &parsed_marks {
                last_eq = *eq_opt;
                if let Some(mut eq) = last_eq {
                    let extra = round_paise((mult - Decimal::ONE) * (*fees + *slip));
                    eq -= extra;
                    last_eq = Some(eq);
                    if eq > peak {
                        peak = eq;
                    }
                    if peak > Decimal::ZERO {
                        let dd = (peak - eq) / peak;
                        if dd > max_dd {
                            max_dd = dd;
                        }
                    }
                }
            }
            let pnl = last_eq.map(|eq| eq - start);
            let dd_str = if complete { Some(max_dd.to_string()) } else { None };
            let breached = if complete { Some(max_dd > limit) } else { None };
            out.push((
                m_str,
                last_eq.map(|v| v.to_string()),
                pnl.map(|v| v.to_string()),
                dd_str,
                breached,
            ));
        }
        out
    });
    Ok(results)
}

struct ElementFrame {
    local_name: String,
    context_ref: String,
    unit_ref: String,
    text: String,
    has_child_element: bool,
}

#[pyfunction]
fn parse_xbrl_facts_xml<'py>(py: Python<'py>, xml_input: &str) -> PyResult<(Bound<'py, PyDict>, String)> {
    let upper = xml_input.to_ascii_uppercase();
    if upper.contains("<!DOCTYPE") || upper.contains("<!ENTITY") {
        return Err(PyValueError::new_err(
            "DTD and XML entity declarations are forbidden in XBRL inputs.",
        ));
    }

    let digest_hex = {
        let mut hasher = Sha256::new();
        hasher.update(xml_input.as_bytes());
        hex::encode(hasher.finalize())
    };

    let mut reader = Reader::from_str(xml_input);
    reader.config_mut().trim_text(false);

    let mut stack: Vec<ElementFrame> = Vec::new();
    let mut facts: Vec<(String, String)> = Vec::new();

    loop {
        match reader.read_event() {
            Ok(Event::Start(e)) => {
                if let Some(parent) = stack.last_mut() {
                    parent.has_child_element = true;
                }
                let qname = e.name();
                let raw_tag = std::str::from_utf8(qname.as_ref())
                    .map_err(|_| PyValueError::new_err("Malformed UTF-8 in XBRL tag."))?;
                let local = raw_tag.rsplit(':').next().unwrap_or(raw_tag).to_string();
                let mut ctx = String::new();
                let mut unit = String::new();
                for attr_res in e.attributes() {
                    let attr = attr_res.map_err(|_| PyValueError::new_err("Malformed or truncated XBRL XML document."))?;
                    let akey = std::str::from_utf8(attr.key.as_ref()).unwrap_or("");
                    let aval = attr
                        .unescape_value()
                        .map_err(|_| PyValueError::new_err("Malformed or truncated XBRL XML document."))?;
                    if akey == "contextRef" {
                        ctx = aval.trim().to_string();
                    } else if akey == "unitRef" {
                        unit = aval.trim().to_string();
                    }
                }
                stack.push(ElementFrame {
                    local_name: local,
                    context_ref: ctx,
                    unit_ref: unit,
                    text: String::new(),
                    has_child_element: false,
                });
            }
            Ok(Event::Empty(_)) => {
                if let Some(parent) = stack.last_mut() {
                    parent.has_child_element = true;
                }
            }
            Ok(Event::Text(t)) => {
                let decoded = t
                    .unescape()
                    .map_err(|_| PyValueError::new_err("Malformed or truncated XBRL XML document."))?;
                if let Some(top) = stack.last_mut() {
                    top.text.push_str(&decoded);
                }
            }
            Ok(Event::CData(c)) => {
                let raw = std::str::from_utf8(c.as_ref())
                    .map_err(|_| PyValueError::new_err("Malformed UTF-8 in XBRL CDATA."))?;
                if let Some(top) = stack.last_mut() {
                    top.text.push_str(raw);
                }
            }
            Ok(Event::End(_)) => {
                let Some(frame) = stack.pop() else {
                    return Err(PyValueError::new_err("Malformed or truncated XBRL XML document."));
                };
                if !frame.has_child_element {
                    let val = frame.text.trim();
                    if !val.is_empty() {
                        let key = if frame.context_ref.is_empty() {
                            frame.local_name
                        } else {
                            format!("{}[{}]", frame.local_name, frame.context_ref)
                        };
                        let formatted = if frame.unit_ref.is_empty() {
                            val.to_string()
                        } else {
                            format!("{val} ({})", frame.unit_ref)
                        };
                        facts.push((key, formatted));
                    }
                }
            }
            Ok(Event::DocType(_)) => {
                return Err(PyValueError::new_err(
                    "DTD and XML entity declarations are forbidden in XBRL inputs.",
                ));
            }
            Ok(Event::Eof) => break,
            Ok(_) => {}
            Err(_) => {
                return Err(PyValueError::new_err("Malformed or truncated XBRL XML document."));
            }
        }
    }

    if !stack.is_empty() {
        return Err(PyValueError::new_err("Malformed or truncated XBRL XML document."));
    }
    if facts.is_empty() {
        return Err(PyValueError::new_err(
            "XBRL XML contained no extractable fact elements.",
        ));
    }

    let mut ordered_keys: Vec<String> = Vec::new();
    let mut latest: BTreeMap<String, String> = BTreeMap::new();
    for (k, v) in facts {
        if !latest.contains_key(&k) {
            ordered_keys.push(k.clone());
        }
        latest.insert(k, v);
    }

    let dict = PyDict::new_bound(py);
    for k in ordered_keys {
        if let Some(v) = latest.get(&k) {
            dict.set_item(k, v)?;
        }
    }
    Ok((dict, digest_hex))
}

#[pymodule]
fn atl_rust_core(m: &Bound<'_, PyModule>) -> PyResult<()> {
    m.add("__version__", "0.1.0")?;
    m.add_function(wrap_pyfunction!(assess_charges_str, m)?)?;
    m.add_function(wrap_pyfunction!(assess_charges_batch_totals, m)?)?;
    m.add_function(wrap_pyfunction!(stress_sweep_curves, m)?)?;
    m.add_function(wrap_pyfunction!(parse_xbrl_facts_xml, m)?)?;
    Ok(())
}
