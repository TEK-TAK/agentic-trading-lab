"""Standalone view of one completed offline experiment; no scripts or external assets."""

from html import escape


def forecast_rows(report: dict) -> list[dict[str, str]]:
    """Use the same labels, units and precision in Streamlit and the standalone download."""
    rows = []
    for ranked, estimate in zip(report["decision"]["ranked"], report["estimates"], strict=True):
        candidate = ranked["candidate"]
        indicators = estimate["features"]
        rows.append({
            "Company": f"{candidate['security']['issuer']} · {candidate['chosen_venue']}",
            "Last move": f"{indicators['last_pct']:+.2f}%",
            "5-day trend": f"{indicators['momentum_5_pct']:+.2f}%",
            "5-day volatility": f"{indicators['volatility_5_pct']:.2f}%",
            "vs sector (pp)": f"{indicators['sector_excess_5_pp']:+.2f}",
            "20-day rate": f"{estimate['frequency_20']:.0%}",
            "5-day rate": f"{estimate['frequency_5']:.0%}",
            "Logistic": f"{estimate['logistic']:.1%}",
            "Net INR": f"{ranked['forecast']['expected_net_inr']:+.2f}",
            "Rule": ranked["action"],
        })
    return rows


def render_report(report: dict) -> str:
    decision = report["decision"]
    comparison = report["comparison"]
    sources = {s["ref"]: s for s in report["sources"]}
    table = forecast_rows(report)
    headers = "".join(f"<th>{escape(label)}</th>" for label in table[0])
    rows = []
    for row in table:
        company, *values = row.values()
        cells = "".join(f"<td>{escape(value)}</td>" for value in values)
        rows.append(f"<tr><th>{escape(company)}</th>{cells}</tr>")
    panels = []
    for finding in report["findings"]:
        items = []
        for ref in finding["citations"]:
            source = sources[ref]
            items.append(f"<li>{escape(source['text'])}<small>{escape(ref)} · "
                         f"{escape(source['issuer'])} · {escape(source['known_at'])}</small></li>")
        panels.append(f"<article><h3>{escape(finding['role'].title())}</h3><ul>{''.join(items)}</ul></article>")
    scores = comparison["brier"]
    score_line = ("No earlier comparable results were available at this cutoff." if scores is None else
                  f"20 observations: {scores['frequency_20']:.4f} · 5 observations: {scores['frequency_5']:.4f}"
                  f" · Logistic regression: {scores['logistic']:.4f}")
    return f"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Offline research | {decision['cutoff'].date()}</title>
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta http-equiv="Content-Security-Policy" content="default-src 'none'; style-src 'unsafe-inline'">
<style>
*{{box-sizing:border-box}}body{{margin:auto;padding:3%;max-width:1280px;background:#f3f6fa;color:#163148;
font:16px/1.5 system-ui,sans-serif}}header,article,section{{padding:1.2rem;border-radius:14px;background:white}}
header{{background:#10283d;color:white}}header b{{color:#7de8cf}}h1,h2,h3,p{{margin:.35em 0}}
section{{margin:1rem 0}}.scroll{{overflow-x:auto}}table{{border-collapse:collapse;width:100%}}
td,th{{white-space:nowrap;padding:.6rem;text-align:right;border-bottom:1px solid #dae4ee}}
th:first-child{{text-align:left}}thead{{background:#e1f6f2}}main{{display:grid;gap:1rem;
grid-template-columns:repeat(auto-fit,minmax(min(100%,310px),1fr))}}
article{{border-top:5px solid #078677}}article:nth-child(2){{border-color:#296bcd}}
article:nth-child(3){{border-color:#cf8014}}ul{{list-style:none;padding:0}}li{{margin:1rem 0}}
small{{display:block;font-size:.8rem;color:#52677c;overflow-wrap:anywhere}}footer{{padding:1rem 0}}
</style></head><body>
<header><b>FICTIONAL ONLY · NO LIVE DATA · SIMULATED READER</b>
<h1>Market research · {decision['cutoff'].date()}</h1>
<p>{escape(decision['market'])} · Before 09:00 IST · {decision['coverage']['listings']} listings →
{decision['coverage']['eligible']} eligible · Scanner: {escape(decision['action'])} {escape(decision['selected'] or '')}</p>
</header><section><h2>What was known before the open?</h2>
<div class="scroll"><table><thead><tr>{headers}</tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
<p>Rise rates use 20 or 5 settled moves. The logistic model uses {report['estimates'][0]['training_rows']} training
examples per share. Only the existing cost and risk rules determine the shortlist.</p></section>
<section><h2>Earlier forecasts only · Brier score (lower is better)</h2>
<p><strong>{score_line}</strong></p><p>{comparison['scored']} comparable forecasts · {comparison['unscored']}
unscored. This tiny fictional sample cannot establish an advantage. No model was promoted.</p></section>
<h2>Evidence review</h2><p>Three simulated roles select citations. The text comes from approved fixtures
and Python calculations, not a live AI model. These observations do not authorize trades.</p>
<main>{''.join(panels)}</main><footer><small>Decision: {escape(decision['decision_id'])}
<br>Market snapshot: {escape(decision['snapshot_hash'])}</small></footer></body></html>"""
