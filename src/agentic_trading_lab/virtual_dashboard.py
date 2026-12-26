"""Broker-Style Live Cognitive Trading Terminal (http://127.0.0.1:18510).

Features:
- Universal Instant Search Bar across ~5,700+ NSE Equities, BSE Equities & MCX Commodities
- Live Interactive HTML5 Candlestick + EMA-9 / EMA-21 / VWAP + Volume + GTT Stop/Target Chart (1m/5m/15m/1D)
- Live 5-Level L2 Bid/Ask Order Book Depth Panel (Upstox-style)
- Continuous 2.5-Second Live Radar Stream & Clickable Whole-Market Leaderboard
- Agent Mind Panel: Why Chosen, 60-Day Stability Regime, LightGBM Prob, Bull vs. Bear Debate & Critic Verdict
- Connected Self-Evaluation Scoreboard: Filter Saved vs. Missed Movers, LinUCB Bandit Arm & Evolved Playbook
"""

from __future__ import annotations

from pathlib import Path
from typing import Literal

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
import httpx
from pydantic import BaseModel, Field

_OP_TOKEN_PATH = Path("/run/market/operator/token")
_NODERED_BASE = "http://node-red:1880"


class DashboardAction(BaseModel):
    action: Literal["arm", "pause", "refresh_session"]


class AnalyzeSymbolReq(BaseModel):
    instrument_key: str = Field(min_length=3, max_length=64)


def _read_token() -> str:
    try:
        tok = _OP_TOKEN_PATH.read_text(encoding="utf-8").strip()
    except OSError as exc:
        raise HTTPException(503, "Operator token mount unavailable.") from exc
    if not tok:
        raise HTTPException(503, "Operator token empty.")
    return tok


_TERMINAL_HTML = """<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8"/>
<meta name="viewport" content="width=device-width,initial-scale=1"/>
<title>Agentic Trading Lab — Live Open-World NSE/BSE/MCX Terminal</title>
<style>
  :root {
    --bg: #080d1a; --panel: #10182b; --panel2: #152039; --border: #223255;
    --text: #e6eefc; --muted: #8ea1c7; --green: #16c784; --red: #ea3943;
    --blue: #3b82f6; --cyan: #22d3ee; --amber: #f59e0b; --purple: #a855f7;
  }
  * { box-sizing: border-box; font-family: Inter, system-ui, -apple-system, sans-serif; }
  body { margin: 0; background: var(--bg); color: var(--text); padding: 14px 20px; font-size: 13px; }
  .topbar {
    display: flex; justify-content: space-between; align-items: center; gap: 12px;
    flex-wrap: wrap; padding-bottom: 12px; border-bottom: 1px solid var(--border); margin-bottom: 14px;
  }
  .brand { display: flex; align-items: center; gap: 8px; flex-wrap: wrap; font-weight: 700; font-size: 17px; }
  .badge { padding: 3px 9px; border-radius: 999px; font-size: 11px; font-weight: 700; letter-spacing: .25px; }
  .b-safe { background: rgba(22,199,132,.14); color: var(--green); border: 1px solid rgba(22,199,132,.4); }
  .b-ai { background: rgba(168,85,247,.16); color: #d8b4fe; border: 1px solid rgba(168,85,247,.45); }
  .b-pulse { background: rgba(34,211,238,.14); color: var(--cyan); border: 1px solid rgba(34,211,238,.4); }
  .b-armed { background: rgba(59,130,246,.2); color: #93c5fd; border: 1px solid rgba(59,130,246,.5); }
  .b-unarmed { background: rgba(245,158,11,.18); color: var(--amber); border: 1px solid rgba(245,158,11,.45); }

  /* Broker Search Bar */
  .search-wrap { position: relative; flex: 1; min-width: 280px; max-width: 460px; display: flex; gap: 6px; }
  .search-input {
    width: 100%; background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    padding: 8px 12px; border-radius: 8px; font-size: 13px; outline: none;
  }
  .search-input:focus { border-color: var(--cyan); }
  .seg-select {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    border-radius: 8px; padding: 0 8px; font-size: 12px; font-weight: 600;
  }
  .search-dd {
    position: absolute; top: 40px; left: 0; right: 0; background: #0d1528;
    border: 1px solid var(--cyan); border-radius: 10px; max-height: 340px; overflow-y: auto;
    z-index: 999; display: none; box-shadow: 0 14px 32px rgba(0,0,0,.65);
  }
  .s-item {
    padding: 9px 12px; display: flex; justify-content: space-between; align-items: center;
    border-bottom: 1px solid rgba(255,255,255,.06); cursor: pointer;
  }
  .s-item:hover { background: rgba(59,130,246,.18); }

  .controls { display: flex; gap: 7px; align-items: center; flex-wrap: wrap; }
  button {
    background: var(--panel2); color: var(--text); border: 1px solid var(--border);
    padding: 7px 12px; border-radius: 7px; cursor: pointer; font-weight: 600; font-size: 12px;
  }
  button:hover { border-color: #4b659b; }
  button.primary { background: var(--blue); border-color: var(--blue); color: #fff; }
  button.success { background: #0d9488; border-color: #0d9488; color: #fff; }
  button.purple { background: #7e22ce; border-color: #7e22ce; color: #fff; }
  button.warn { background: #b45309; border-color: #b45309; color: #fff; }
  button.tf-active { background: var(--cyan); color: #06101e; border-color: var(--cyan); }

  .kpis { display: grid; grid-template-columns: repeat(auto-fit, minmax(155px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .card { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 11px 13px; }
  .card .lbl { color: var(--muted); font-size: 11px; text-transform: uppercase; letter-spacing: .4px; }
  .card .val { font-size: 19px; font-weight: 700; margin-top: 4px; }
  .card .sub { font-size: 11px; color: var(--muted); margin-top: 2px; }

  /* Broker Chart + L2 Depth + Watchlist Split */
  .terminal-grid { display: grid; grid-template-columns: 270px 1fr 290px; gap: 12px; margin-bottom: 14px; }
  @media (max-width: 1200px) { .terminal-grid { grid-template-columns: 1fr; } }
  .panel { background: var(--panel); border: 1px solid var(--border); border-radius: 10px; padding: 12px; overflow: hidden; }
  .panel-hdr { display: flex; justify-content: space-between; align-items: center; margin-bottom: 9px; gap: 8px; flex-wrap: wrap; }
  .panel-hdr h3 { margin: 0; font-size: 13px; text-transform: uppercase; letter-spacing: .4px; color: #cbd5e1; }

  .watch-list { max-height: 365px; overflow-y: auto; }
  .w-row {
    padding: 7px 8px; border-bottom: 1px solid rgba(255,255,255,.05); cursor: pointer;
    display: flex; justify-content: space-between; align-items: center; border-radius: 6px;
  }
  .w-row:hover, .w-row.active { background: rgba(34,211,238,.12); }

  canvas#candleChart { width: 100%; height: 325px; background: #090f1f; border-radius: 8px; display: block; cursor: crosshair; }
  .chart-legend { font-size: 11px; color: var(--muted); display: flex; gap: 12px; flex-wrap: wrap; margin-bottom: 6px; }

  .depth-grid { display: grid; grid-template-columns: 1fr 1fr; gap: 8px; font-size: 12px; margin-top: 8px; }
  .depth-tbl { width: 100%; border-collapse: collapse; }
  .depth-tbl th, .depth-tbl td { padding: 4px 5px; border-bottom: 1px solid rgba(255,255,255,.05); }

  /* Thesis Cards */
  .thesis-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 10px; margin-bottom: 14px; }
  .t-card { background: var(--panel2); border: 1px solid var(--border); border-radius: 10px; padding: 12px; }
  .t-card .t-top { display: flex; justify-content: space-between; align-items: center; margin-bottom: 6px; }
  .t-line { font-size: 12px; margin: 4px 0; line-height: 1.4; }

  table.data-tbl { width: 100%; border-collapse: collapse; font-size: 12px; }
  table.data-tbl th, table.data-tbl td { text-align: left; padding: 7px 8px; border-bottom: 1px solid rgba(255,255,255,.06); white-space: nowrap; }
  table.data-tbl th { color: var(--muted); font-size: 11px; text-transform: uppercase; }
  .pos { color: var(--green); font-weight: 600; }
  .neg { color: var(--red); font-weight: 600; }
  .pill { padding: 2px 7px; border-radius: 5px; font-size: 11px; font-weight: 700; }
  .p-buy { background: rgba(22,199,132,.2); color: var(--green); }
  .p-sell { background: rgba(234,57,67,.2); color: var(--red); }
  .p-hold { background: rgba(59,130,246,.22); color: #93c5fd; }
  .p-skip { background: rgba(142,161,199,.15); color: var(--muted); }
</style>
</head>
<body>

<div class="topbar">
  <div class="brand">
    <span>⚡ Open-World Cognitive Algo Terminal</span>
    <span class="badge b-safe">VIRTUAL INR · LIVE ORDERS OFF</span>
    <span class="badge b-pulse" id="radarBadge">2.5s RADAR: CONNECTING...</span>
    <span class="badge b-ai" id="aiBadge">AI: LOADING...</span>
    <span class="badge b-unarmed" id="stateBadge">LOADING...</span>
  </div>

  <div class="search-wrap">
    <select id="segFilter" class="seg-select" onchange="triggerSearch()">
      <option value="ALL">ALL (NSE+BSE+MCX)</option>
      <option value="NSE">NSE Equity</option>
      <option value="BSE">BSE Equity</option>
      <option value="MCX">MCX Commodity</option>
    </select>
    <input id="searchBox" class="search-input" type="text" placeholder="🔍 Search 5,700+ NSE, BSE, MCX (e.g. HAL, ETERNAL, GOLD, SILVER, SUZLON)..." oninput="onSearchInput()"/>
    <div id="searchDropdown" class="search-dd"></div>
  </div>

  <div class="controls">
    <span id="toast" style="color:var(--muted);font-size:12px">2.5s Live Stream</span>
    <button class="success" onclick="sendCmd('arm')">Arm Agent</button>
    <button class="primary" onclick="sendCmd('refresh_session')">Run Deep Scan Now</button>
    <button class="warn" onclick="sendCmd('pause')">Pause</button>
  </div>
</div>

<div class="kpis">
  <div class="card"><div class="lbl">Settled Virtual Cash</div><div class="val" id="kCash">₹—</div><div class="sub" id="kT1">T+1 Unsettled: ₹0.00</div></div>
  <div class="card"><div class="lbl">Open-World Master</div><div class="val" id="kCat">0</div><div class="sub" id="kSweep">Swept: 0 live quotes</div></div>
  <div class="card"><div class="lbl">LightGBM + Bandit</div><div class="val" id="kBandit" style="font-size:14px">—</div><div class="sub" id="kLgbm">Model warming up...</div></div>
  <div class="card"><div class="lbl">Secondary Brain (1024-D)</div><div class="val" id="kBrain">0 docs</div><div class="sub" id="kPlaybook">Playbook v1</div></div>
  <div class="card"><div class="lbl">Self-Eval: Filter Saved</div><div class="val pos" id="kSaved">₹0.00</div><div class="sub" id="kMissed">Missed Movers: ₹0.00</div></div>
  <div class="card"><div class="lbl">Positions / Blotter</div><div class="val" id="kPos">0 / 0</div><div class="sub" id="kPhase">Phase: —</div></div>
</div>

<!-- 3-Column Broker Terminal: Live Radar Movers | Live Candlestick Chart | L2 Order Book & Position -->
<div class="terminal-grid">
  <div class="panel">
    <div class="panel-hdr">
      <h3>📡 Live Market Radar (2.5s)</h3>
      <span style="font-size:11px;color:var(--muted)">Click to Chart</span>
    </div>
    <div class="watch-list" id="radarList">Loading whole-market sweep...</div>
  </div>

  <div class="panel">
    <div class="panel-hdr">
      <div>
        <span id="chartTitle" style="font-weight:700;font-size:15px">LT · NSE_EQ|INE018A01030</span>
        <span id="chartPrice" style="margin-left:10px;font-weight:700;font-size:15px;color:var(--cyan)">—</span>
      </div>
      <div style="display:flex;gap:5px;align-items:center">
        <button id="tf1m" onclick="setTf('1m')">1m</button>
        <button id="tf5m" onclick="setTf('5m')">5m</button>
        <button id="tf15m" class="tf-active" onclick="setTf('15m')">15m</button>
        <button id="tf1D" onclick="setTf('1D')">1D</button>
        <button class="purple" onclick="analyzeSelected()">🧠 AI Deep Analyze</button>
      </div>
    </div>
    <div class="chart-legend" id="chartLegend">
      <span style="color:#16c784">▮ Bull/Bear Candles</span>
      <span style="color:#22d3ee">— EMA-9</span>
      <span style="color:#f59e0b">— EMA-21</span>
      <span style="color:#a855f7">-- VWAP</span>
      <span id="hoverOhlc" style="color:var(--text)">Hover candles for OHLCV</span>
    </div>
    <canvas id="candleChart" width="900" height="325"></canvas>
  </div>

  <div class="panel">
    <div class="panel-hdr"><h3>📊 Live L2 Depth & GTT</h3><span id="depthTs" style="font-size:11px;color:var(--muted)"></span></div>
    <div id="ohlcMini" style="font-size:12px;color:var(--muted);margin-bottom:8px">Open / High / Low / Vol: —</div>
    <div class="depth-grid">
      <div>
        <div style="color:var(--green);font-weight:700;margin-bottom:4px">BID (Buyers)</div>
        <table class="depth-tbl"><tbody id="bidDepth"><tr><td>—</td></tr></tbody></table>
      </div>
      <div>
        <div style="color:var(--red);font-weight:700;margin-bottom:4px">ASK (Sellers)</div>
        <table class="depth-tbl"><tbody id="askDepth"><tr><td>—</td></tr></tbody></table>
      </div>
    </div>
    <div style="margin-top:12px;padding-top:10px;border-top:1px solid var(--border)">
      <div style="font-weight:700;font-size:12px;margin-bottom:6px;color:#cbd5e1">OPEN VIRTUAL POSITIONS</div>
      <div id="openPosMini" style="font-size:12px;color:var(--muted)">No open positions</div>
    </div>
  </div>
</div>

<!-- Agent Mind: Why Chosen + Bull vs Bear + Horizon Choice -->
<div class="panel" style="margin-bottom:14px">
  <div class="panel-hdr">
    <h3>🧠 Agent Mind — Autonomous Discovery Thesis, Bull vs. Bear Debate & Horizon Decisions</h3>
    <span id="playbookBanner" style="font-size:11px;color:#d8b4fe"></span>
  </div>
  <div class="thesis-grid" id="thesisGrid">
    <div style="color:var(--muted)">Autonomous cognitive loop is evaluating live market leaders — or search any symbol above and click "🧠 AI Deep Analyze".</div>
  </div>
</div>

<!-- Dynamic Shortlist & Self-Evaluation Shadow Table -->
<div class="panel" style="margin-bottom:14px;overflow-x:auto">
  <div class="panel-hdr">
    <h3>📋 Dynamic Market Shortlist (60-Day Stability + LightGBM + Statutory Cost Hurdle)</h3>
    <span id="lastScanTs" style="font-size:11px;color:var(--muted)"></span>
  </div>
  <table class="data-tbl">
    <thead>
      <tr>
        <th>Symbol / Issuer</th><th>Venue</th><th>LTP (₹)</th><th>60D Stability Regime</th>
        <th>RSI / RVOL / LGBM</th><th>Gross (₹)</th><th>Fees (₹)</th><th>Net Edge (₹)</th>
        <th>Horizon</th><th>Action</th><th>AI Critic / Gate Verdict</th>
      </tr>
    </thead>
    <tbody id="shortlistBody"><tr><td colspan="11" style="color:var(--muted)">Scanning market...</td></tr></tbody>
  </table>
</div>

<div class="terminal-grid" style="grid-template-columns: 1fr 1fr;">
  <div class="panel" style="overflow-x:auto">
    <div class="panel-hdr"><h3>🧾 Virtual OMS Order Blotter</h3></div>
    <table class="data-tbl">
      <thead><tr><th>Time</th><th>Side</th><th>ID/Venue</th><th>Qty</th><th>Fill (₹)</th><th>Fees</th><th>Horizon</th><th>Status</th></tr></thead>
      <tbody id="blotterBody"><tr><td colspan="8" style="color:var(--muted)">No orders yet</td></tr></tbody>
    </table>
  </div>

  <div class="panel" style="overflow-x:auto">
    <div class="panel-hdr"><h3>🔬 Self-Evaluation: Counterfactual Shadow Tracker (Skipped vs Live Price)</h3></div>
    <table class="data-tbl">
      <thead><tr><th>Symbol</th><th>Source</th><th>Skipped @</th><th>Live Mark</th><th>Hypo Net (₹)</th><th>Verdict</th></tr></thead>
      <tbody id="shadowBody"><tr><td colspan="6" style="color:var(--muted)">Tracking skipped candidates against live market movement (`>=60s`)...</td></tr></tbody>
    </table>
  </div>
</div>

<script>
let selectedKey = 'NSE_EQ|INE018A01030';
let selectedTf = '15m';
let chartCandles = [];
let chartActivePos = null;
let searchTimer = null;

function fmtInr(v) {
  const n = Number(v || 0);
  return '₹' + n.toLocaleString('en-IN', {minimumFractionDigits: 2, maximumFractionDigits: 2});
}

function selectInstrument(ikey, sym) {
  selectedKey = ikey;
  document.getElementById('searchDropdown').style.display = 'none';
  if (sym) document.getElementById('chartTitle').textContent = sym + ' · ' + ikey;
  loadChart();
}

function setTf(tf) {
  selectedTf = tf;
  ['1m','5m','15m','1D'].forEach(t => {
    document.getElementById('tf' + t).className = (t === tf) ? 'tf-active' : '';
  });
  loadChart();
}

function onSearchInput() {
  clearTimeout(searchTimer);
  searchTimer = setTimeout(triggerSearch, 180);
}

async function triggerSearch() {
  const q = document.getElementById('searchBox').value.trim();
  const seg = document.getElementById('segFilter').value;
  const dd = document.getElementById('searchDropdown');
  if (!q) { dd.style.display = 'none'; return; }
  try {
    const r = await fetch(`/api/search?q=${encodeURIComponent(q)}&segment=${encodeURIComponent(seg)}`);
    const d = await r.json();
    const items = d.results || [];
    if (!items.length) {
      dd.innerHTML = '<div class="s-item" style="color:var(--muted)">No matching NSE/BSE/MCX instrument</div>';
    } else {
      dd.innerHTML = items.map(it => {
        const ltpTxt = it.ltp ? `₹${it.ltp} (${it.change_pct >= 0 ? '+' : ''}${it.change_pct || 0}%)` : it.asset_class;
        return `<div class="s-item" onclick="selectInstrument('${it.instrument_key}', '${it.symbol}')">
          <div><strong>${it.symbol}</strong> <span style="color:var(--muted);font-size:11px">${it.name}</span></div>
          <div style="text-align:right"><span class="pill p-hold">${it.venue}</span> <span style="font-size:12px;margin-left:6px">${ltpTxt}</span></div>
        </div>`;
      }).join('');
    }
    dd.style.display = 'block';
  } catch (_) {}
}

document.addEventListener('click', (e) => {
  if (!e.target.closest('.search-wrap')) document.getElementById('searchDropdown').style.display = 'none';
});

async function analyzeSelected() {
  document.getElementById('toast').textContent = 'Running AI Bull/Bear Debate on ' + selectedKey + '...';
  try {
    const r = await fetch('/api/analyze', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({instrument_key: selectedKey})
    });
    const card = await r.json();
    if (!r.ok) throw new Error(card.detail || 'Failed');
    document.getElementById('toast').textContent = 'Analyzed ' + (card.symbol || selectedKey) + ': ' + (card.approved ? 'BUY APPROVED' : 'SKIP');
    await loadLiveState();
  } catch (e) {
    document.getElementById('toast').textContent = 'AI Analyze error: ' + e.message;
  }
}

async function sendCmd(action) {
  document.getElementById('toast').textContent = 'Dispatching ' + action + '...';
  try {
    const r = await fetch('/api/command', {
      method: 'POST', headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({action})
    });
    const b = await r.json();
    if (!r.ok) throw new Error(b.detail || 'Failed');
    document.getElementById('toast').textContent = 'OK: ' + action + ' (gen ' + b.generation + ')';
    await loadLiveState();
  } catch (e) {
    document.getElementById('toast').textContent = 'Cmd error: ' + e.message;
  }
}

async function loadChart() {
  try {
    const r = await fetch(`/api/chart?instrument_key=${encodeURIComponent(selectedKey)}&interval=${selectedTf}`, {cache: 'no-store'});
    if (!r.ok) return;
    const d = await r.json();
    const inst = d.instrument || {};
    document.getElementById('chartTitle').textContent = `${inst.symbol || selectedKey} (${inst.venue || ''}) · ${inst.name || ''}`;
    chartCandles = d.candles || [];
    chartActivePos = d.active_position || null;

    const qd = d.quote_depth || {};
    if (qd.ltp) document.getElementById('chartPrice').textContent = fmtInr(qd.ltp);
    const o = qd.ohlc || {};
    document.getElementById('ohlcMini').textContent =
      `O: ${o.open || '—'} · H: ${o.high || '—'} · L: ${o.low || '—'} · Vol: ${(qd.volume || 0).toLocaleString('en-IN')}`;
    document.getElementById('depthTs').textContent = qd.updated_at ? qd.updated_at.slice(11, 19) + ' IST' : '';

    const buys = ((qd.depth || {}).buy) || [];
    const sells = ((qd.depth || {}).sell) || [];
    document.getElementById('bidDepth').innerHTML = buys.length
      ? buys.slice(0, 5).map(b => `<tr><td class="pos">${b.price}</td><td style="text-align:right">${b.quantity}</td></tr>`).join('')
      : '<tr><td style="color:var(--muted)">No L2 bids</td></tr>';
    document.getElementById('askDepth').innerHTML = sells.length
      ? sells.slice(0, 5).map(a => `<tr><td class="neg">${a.price}</td><td style="text-align:right">${a.quantity}</td></tr>`).join('')
      : '<tr><td style="color:var(--muted)">No L2 asks</td></tr>';

    drawCandles();
  } catch (_) {}
}

function drawCandles(hoverIdx = -1) {
  const cvs = document.getElementById('candleChart');
  const ctx = cvs.getContext('2d');
  const W = cvs.width, H = cvs.height;
  ctx.clearRect(0, 0, W, H);

  if (!chartCandles.length) {
    ctx.fillStyle = '#8ea1c7';
    ctx.font = '13px sans-serif';
    ctx.fillText('Loading live candles from Upstox...', 24, 40);
    return;
  }

  const padL = 12, padR = 66, padT = 14, padB = 58;
  const plotW = W - padL - padR, plotH = H - padT - padB;
  let minP = Infinity, maxP = -Infinity, maxV = 1;
  chartCandles.forEach(c => {
    minP = Math.min(minP, c.low, c.ema9, c.ema21, c.vwap);
    maxP = Math.max(maxP, c.high, c.ema9, c.ema21, c.vwap);
    maxV = Math.max(maxV, c.volume || 1);
  });
  if (chartActivePos) {
    if (chartActivePos.stop_loss) minP = Math.min(minP, Number(chartActivePos.stop_loss));
    if (chartActivePos.target) maxP = Math.max(maxP, Number(chartActivePos.target));
  }
  const span = Math.max(0.5, maxP - minP);
  minP -= span * 0.04; maxP += span * 0.04;
  const yOf = p => padT + plotH * (1 - (p - minP) / (maxP - minP));
  const step = plotW / chartCandles.length;
  const bw = Math.max(2, Math.min(11, step * 0.68));

  // Price grid
  ctx.strokeStyle = 'rgba(255,255,255,0.06)';
  ctx.fillStyle = '#8ea1c7';
  ctx.font = '10px sans-serif';
  for (let i = 0; i <= 4; i++) {
    const p = minP + (maxP - minP) * (i / 4);
    const y = yOf(p);
    ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
    ctx.fillText('₹' + p.toFixed(1), W - padR + 5, y + 3);
  }

  // Volume + Candles
  chartCandles.forEach((c, i) => {
    const x = padL + i * step + step / 2;
    const up = c.close >= c.open;
    const col = up ? '#16c784' : '#ea3943';
    // Volume bar at bottom
    const vh = (c.volume / maxV) * 38;
    ctx.fillStyle = up ? 'rgba(22,199,132,0.28)' : 'rgba(234,57,67,0.28)';
    ctx.fillRect(x - bw / 2, H - 14 - vh, bw, vh);

    // Wick & body
    ctx.strokeStyle = col;
    ctx.lineWidth = 1.2;
    ctx.beginPath(); ctx.moveTo(x, yOf(c.high)); ctx.lineTo(x, yOf(c.low)); ctx.stroke();
    const yO = yOf(c.open), yC = yOf(c.close);
    ctx.fillStyle = col;
    ctx.fillRect(x - bw / 2, Math.min(yO, yC), bw, Math.max(1.5, Math.abs(yC - yO)));
  });

  function drawLine(key, color, dashed = false) {
    ctx.strokeStyle = color; ctx.lineWidth = 1.5;
    ctx.setLineDash(dashed ? [4, 4] : []);
    ctx.beginPath();
    chartCandles.forEach((c, i) => {
      const x = padL + i * step + step / 2, y = yOf(c[key]);
      if (i === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y);
    });
    ctx.stroke(); ctx.setLineDash([]);
  }
  drawLine('ema9', '#22d3ee');
  drawLine('ema21', '#f59e0b');
  drawLine('vwap', '#a855f7', true);

  // Active Position Entry / Stop / Target lines
  if (chartActivePos) {
    [['entry_price', '#3b82f6', 'ENTRY'], ['stop_loss', '#ea3943', 'STOP'], ['target', '#16c784', 'TARGET']].forEach(([k, col, lbl]) => {
      const v = Number(chartActivePos[k] || 0);
      if (v > 0) {
        const y = yOf(v);
        ctx.strokeStyle = col; ctx.setLineDash([6, 3]);
        ctx.beginPath(); ctx.moveTo(padL, y); ctx.lineTo(W - padR, y); ctx.stroke();
        ctx.setLineDash([]); ctx.fillStyle = col;
        ctx.fillText(`${lbl} ₹${v}`, padL + 6, y - 4);
      }
    });
  }

  if (hoverIdx >= 0 && hoverIdx < chartCandles.length) {
    const c = chartCandles[hoverIdx];
    const x = padL + hoverIdx * step + step / 2;
    ctx.strokeStyle = 'rgba(255,255,255,0.3)';
    ctx.beginPath(); ctx.moveTo(x, padT); ctx.lineTo(x, H - 14); ctx.stroke();
    document.getElementById('hoverOhlc').textContent =
      `${c.ts.slice(0, 16).replace('T', ' ')} · O:${c.open} H:${c.high} L:${c.low} C:${c.close} V:${c.volume}`;
  }
}

document.getElementById('candleChart').addEventListener('mousemove', (e) => {
  if (!chartCandles.length) return;
  const rect = e.target.getBoundingClientRect();
  const scaleX = e.target.width / rect.width;
  const mx = (e.clientX - rect.left) * scaleX;
  const plotW = e.target.width - 12 - 66;
  const idx = Math.floor(((mx - 12) / plotW) * chartCandles.length);
  drawCandles(idx);
});

async function loadLiveState() {
  try {
    const r = await fetch('/api/live-state', {cache: 'no-store'});
    if (!r.ok) return;
    const d = await r.json();
    const s = d.summary || {};

    document.getElementById('kCash').textContent = fmtInr(s.settled_cash_inr);
    document.getElementById('kT1').textContent = 'T+1 Unsettled: ' + fmtInr(s.unsettled_t1_cash_inr);
    document.getElementById('kCat').textContent = (s.catalog_instruments_count || 0).toLocaleString('en-IN') + ' symbols';
    document.getElementById('kSweep').textContent = `Swept: ${(s.radar_pulsed_instruments || 0).toLocaleString('en-IN')} live quotes`;
    document.getElementById('kBandit').textContent = `${s.active_bandit_arm || 'standard'} (${fmtInr(s.active_order_notional_inr)})`;
    document.getElementById('kLgbm').textContent = s.lgbm_model_version || 'LightGBM warming up';
    document.getElementById('kBrain').textContent = (s.secondary_brain_docs || 0) + ' vector docs';
    document.getElementById('kPlaybook').textContent = s.active_playbook_version || 'playbook-v1';

    const sh = d.shadow_scoreboard || {};
    document.getElementById('kSaved').textContent = fmtInr(sh.filter_saved_inr || 0);
    document.getElementById('kMissed').textContent = `Missed: ${fmtInr(sh.missed_winner_inr || 0)} (${sh.evaluated_count || 0} checked)`;

    const held = s.held_positions || {};
    const heldKeys = Object.keys(held);
    document.getElementById('kPos').textContent = `${heldKeys.length} open / ${s.blotter_count || 0} fills`;
    document.getElementById('kPhase').textContent = 'Phase: ' + (s.last_phase || '—');

    document.getElementById('radarBadge').textContent = `2.5s RADAR TICK #${s.radar_tick_count || 0}`;
    document.getElementById('aiBadge').textContent = 'AI: ' + (s.ai_route || 'deterministic');
    const sb = document.getElementById('stateBadge');
    sb.textContent = (s.lifecycle_state || 'unarmed').toUpperCase() + ' · GEN ' + (s.generation || 0);
    sb.className = 'badge ' + (s.lifecycle_state === 'armed' ? 'b-armed' : 'b-unarmed');

    if (d.playbook && d.playbook.rules) {
      document.getElementById('playbookBanner').textContent = `${d.playbook.version}: ${d.playbook.rules.slice(0, 125)}...`;
    }

    // Live Radar Movers
    const leaders = d.radar_leaders || [];
    if (leaders.length) {
      document.getElementById('radarList').innerHTML = leaders.map(p => {
        const cls = p.change_pct >= 0 ? 'pos' : 'neg';
        const actCls = p.instrument_key === selectedKey ? 'w-row active' : 'w-row';
        return `<div class="${actCls}" onclick="selectInstrument('${p.instrument_key}', '${p.symbol}')">
          <div>
            <strong>${p.symbol}</strong> <span style="font-size:10px;color:var(--muted)">${p.venue}</span>
            <div style="font-size:10px;color:var(--muted)">₹${p.turnover_cr} Cr vol</div>
          </div>
          <div style="text-align:right">
            <div><strong>₹${p.ltp.toFixed(2)}</strong></div>
            <div class="${cls}" style="font-size:11px">${p.change_pct >= 0 ? '+' : ''}${p.change_pct}%</div>
          </div>
        </div>`;
      }).join('');
    }

    // Open Positions Mini
    const gtt = s.active_gtt_brackets || {};
    document.getElementById('openPosMini').innerHTML = heldKeys.length
      ? heldKeys.map(k => {
          const b = gtt[k] || {};
          return `<div style="padding:5px 0;border-bottom:1px solid rgba(255,255,255,.06)">
            <strong>${k}</strong> · ${held[k]} sh (${b.horizon || 'swing'})<br/>
            <span class="neg">SL ₹${b.stop_loss || '—'}</span> · <span class="pos">TG ₹${b.target || '—'}</span>
          </div>`;
        }).join('')
      : 'No open positions (virtual cash protected)';

    // Agent Mind Thesis Cards
    const cards = d.thesis_cards || [];
    if (cards.length) {
      document.getElementById('thesisGrid').innerHTML = cards.slice(0, 6).map(c => {
        const pCls = c.approved ? 'p-buy' : 'p-skip';
        return `<div class="t-card" onclick="selectInstrument('${c.instrument_key}', '${c.symbol}')" style="cursor:pointer">
          <div class="t-top">
            <div><strong>${c.symbol}</strong> <span style="color:var(--muted);font-size:11px">${c.venue} · ₹${c.ltp_inr}</span></div>
            <div><span class="pill ${pCls}">${c.approved ? 'BUY APPROVED' : 'SKIP'} · ${c.confidence_pct}%</span></div>
          </div>
          <div style="font-size:11px;color:var(--cyan);margin-bottom:5px">
            ${c.stability_regime} (Score ${c.stability_score}) · LGBM WinProb ${c.lgbm_win_prob} · Horizon: <strong>${c.chosen_horizon}</strong> · RAG(${c.rag_hits})
          </div>
          <div class="t-line"><strong>Why Chosen:</strong> ${c.why_chosen}</div>
          <div class="t-line"><strong class="pos">Bull:</strong> ${c.bull_case}</div>
          <div class="t-line"><strong class="neg">Bear:</strong> ${c.bear_case}</div>
          <div class="t-line" style="color:#d8b4fe"><strong>Critic:</strong> ${c.critic_verdict}</div>
        </div>`;
      }).join('');
    }

    // Shortlist Table
    const rows = d.analysis_table || [];
    if (rows.length) {
      document.getElementById('lastScanTs').textContent = 'Last cognitive cycle: ' + rows[0].decision_ts.slice(11, 19) + ' IST';
      document.getElementById('shortlistBody').innerHTML = rows.map(r => {
        const net = Number(r.expected_net_inr || 0);
        const pCls = r.proposal_action === 'BUY' ? 'p-buy' : (r.proposal_action === 'HOLD' ? 'p-hold' : (r.proposal_action === 'EXIT' ? 'p-sell' : 'p-skip'));
        const ik = r.instrument_key || `${r.venue}_EQ|${r.security_id}`;
        return `<tr onclick="selectInstrument('${ik}', '${r.symbol || r.issuer}')" style="cursor:pointer">
          <td><strong>${r.symbol || r.issuer}</strong></td>
          <td>${r.venue}</td>
          <td><strong>${fmtInr(r.ltp_inr)}</strong></td>
          <td>${r.trend_regime || '—'} ${r.stability_score ? '(' + r.stability_score + ')' : ''}</td>
          <td style="font-size:11px">RSI ${r.rsi14 || '—'} · ${r.rvol || '1.0'}x · P=${r.lgbm_prob || '—'}</td>
          <td class="${Number(r.expected_gross_inr) >= 0 ? 'pos' : 'neg'}">${fmtInr(r.expected_gross_inr)}</td>
          <td>${fmtInr(r.round_trip_cost_inr)}</td>
          <td class="${net > 0 ? 'pos' : 'neg'}">${fmtInr(net)}</td>
          <td>${r.horizon}</td>
          <td><span class="pill ${pCls}">${r.proposal_action}</span></td>
          <td style="color:var(--muted);max-width:340px;overflow:hidden;text-overflow:ellipsis">${r.exclusion_reason || r.critic_note || ''}</td>
        </tr>`;
      }).join('');
    }

    // Blotter
    const blot = (d.blotter || []).slice().reverse();
    if (blot.length) {
      document.getElementById('blotterBody').innerHTML = blot.slice(0, 15).map(b => `<tr>
        <td>${(b.decision_ts || '').slice(11, 19)}</td>
        <td><span class="pill ${b.side === 'BUY' ? 'p-buy' : 'p-sell'}">${b.side}</span></td>
        <td>${b.security_id} · ${b.venue}</td>
        <td>${b.filled_quantity}/${b.quantity}</td>
        <td>${b.average_fill_price ? fmtInr(b.average_fill_price) : '—'}</td>
        <td>${fmtInr(b.charges_inr)}</td>
        <td>${b.horizon || '—'}</td>
        <td><strong>${b.status}</strong></td>
      </tr>`).join('');
    }

    // Shadow Scoreboard
    const recSh = (sh.recent || []);
    if (recSh.length) {
      document.getElementById('shadowBody').innerHTML = recSh.map(x => {
        const net = Number(x.hypothetical_net_pnl_inr || 0);
        return `<tr>
          <td><strong>${x.symbol || x.security_id}</strong></td>
          <td>${x.rejection_source}</td>
          <td>₹${x.entry_price}</td>
          <td>₹${x.mark_price}</td>
          <td class="${net > 0 ? 'pos' : 'neg'}">${fmtInr(net)} (${x.hypothetical_net_bps}bps)</td>
          <td><span class="pill ${x.filter_helped ? 'p-buy' : 'p-sell'}">${x.filter_helped ? 'SAVED LOSS' : 'MISSED MOVE -> LEARNED'}</span></td>
        </tr>`;
      }).join('');
    }
  } catch (_) {}
}

loadLiveState();
loadChart();
setInterval(loadLiveState, 2500);
setInterval(loadChart, 3500);
</script>
</body>
</html>
"""


def create_virtual_dashboard_app() -> FastAPI:
    app = FastAPI(title="Open-World Cognitive Trading Terminal", docs_url=None, redoc_url=None, openapi_url=None)
    http = httpx.Client(timeout=65.0, trust_env=False)

    @app.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/", response_class=HTMLResponse)
    def index() -> HTMLResponse:
        return HTMLResponse(_TERMINAL_HTML, headers={"Cache-Control": "no-store"})

    @app.get("/api/live-state")
    def live_state() -> JSONResponse:
        token = _read_token()
        resp = http.get(
            f"{_NODERED_BASE}/market/v2/virtual-portfolio",
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code >= 400:
            raise HTTPException(resp.status_code, resp.text)
        return JSONResponse(resp.json(), headers={"Cache-Control": "no-store"})

    @app.get("/api/search")
    def search(q: str = Query(default="", max_length=64), segment: str = Query(default="ALL", max_length=16)) -> JSONResponse:
        token = _read_token()
        resp = http.get(
            f"{_NODERED_BASE}/market/v2/search",
            params={"q": q, "segment": segment, "limit": 25},
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code >= 400:
            raise HTTPException(resp.status_code, resp.text)
        return JSONResponse(resp.json(), headers={"Cache-Control": "no-store"})

    @app.get("/api/chart")
    def chart(instrument_key: str = Query(min_length=3, max_length=64), interval: str = Query(default="15m")) -> JSONResponse:
        token = _read_token()
        resp = http.get(
            f"{_NODERED_BASE}/market/v2/chart",
            params={"instrument_key": instrument_key, "interval": interval},
            headers={"Authorization": f"Bearer {token}"},
        )
        if resp.status_code >= 400:
            raise HTTPException(resp.status_code, resp.text)
        return JSONResponse(resp.json(), headers={"Cache-Control": "no-store"})

    @app.post("/api/analyze")
    def analyze(body: AnalyzeSymbolReq, request: Request) -> JSONResponse:
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "Cross-site command rejected.")
        token = _read_token()
        resp = http.post(
            f"{_NODERED_BASE}/market/v2/analyze-instrument",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={"instrument_key": body.instrument_key},
        )
        if resp.status_code >= 400:
            raise HTTPException(resp.status_code, resp.text)
        return JSONResponse(resp.json(), headers={"Cache-Control": "no-store"})

    @app.post("/api/command")
    def run_command(cmd: DashboardAction, request: Request) -> JSONResponse:
        if request.headers.get("sec-fetch-site", "same-origin") not in ("same-origin", "none"):
            raise HTTPException(403, "Cross-site command rejected.")
        token = _read_token()
        st_resp = http.get(
            f"{_NODERED_BASE}/market/v2/status",
            headers={"Authorization": f"Bearer {token}"},
        )
        if st_resp.status_code >= 400:
            raise HTTPException(st_resp.status_code, st_resp.text)
        gen = int(st_resp.json().get("generation", 0))
        post_resp = http.post(
            f"{_NODERED_BASE}/market/v2/missions",
            headers={"Authorization": f"Bearer {token}", "Content-Type": "application/json"},
            json={
                "action": cmd.action,
                "mission_id": "virtual-nse-live",
                "expected_generation": gen,
            },
        )
        if post_resp.status_code >= 400:
            raise HTTPException(post_resp.status_code, post_resp.text)
        return JSONResponse(post_resp.json(), headers={"Cache-Control": "no-store"})

    return app
