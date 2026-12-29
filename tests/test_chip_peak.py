"""Tests for CYQ chip peak algorithm (static/chip-peak.js) and api_kline turnover/float_shares fields."""

import asyncio
import json
from pathlib import Path
import shutil
import subprocess

import pandas as pd
import pytest

import db
import sync
import web_server


def _asgi_get(path, query_string=""):
    sent = {"done": False}
    out = {"status": 0, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": "GET", "scheme": "http", "path": path,
        "raw_path": path.encode("ascii"), "query_string": query_string.encode("utf-8"),
        "headers": [(b"host", b"127.0.0.1:8506")], "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8506),
    }
    asyncio.run(web_server.web_app(scope, receive, send))
    return out["status"], json.loads(out["body"].decode("utf-8"))


def test_cyq_js_algorithm_invariants():
    node = shutil.which("node")
    if not node:
        pytest.skip("node not available")
    js_path = Path(__file__).resolve().parents[1] / "static" / "chip-peak.js"
    script = f"""
const cp = require({json.dumps(str(js_path))});

// 1. Missing turnover + missing floatShares -> must refuse to fabricate
const noTurn = cp.computeCYQ([{{ time: '2026-12-24', open: 10, high: 11, low: 9, close: 10.5, volume: 1000 }}], 0);
if (noTurn.available !== false) throw new Error('expected unavailable without turn/floatShares');

// 2. Single bar closing at high -> ~100% profit ratio and probability conservation = 1.0
const single = cp.computeCYQ([{{ time: '2026-12-24', open: 10, high: 12, low: 10, close: 12, volume: 100000, amount: 1100000, turn: 5.0 }}], 0);
if (!single.available || single.basis !== 'exact') throw new Error('expected exact single bar');
let sum = 0;
for (let i = 0; i < single.chips.length; i++) sum += single.chips[i];
if (Math.abs(sum - 1.0) > 1e-6) throw new Error('probability not conserved: ' + sum);
if (single.profitRatio < 99.0) throw new Error('expected ~100% profit at high: ' + single.profitRatio);
if (Math.abs(single.avgCost - 11.0) > 0.25) throw new Error('unexpected avgCost: ' + single.avgCost);

// 3. 100% turnover on day 2 completely replaces day 1 chips
const fullSwap = cp.computeCYQ([
  {{ time: '2026-12-23', open: 10, high: 10.5, low: 9.5, close: 10, volume: 100000, turn: 10.0 }},
  {{ time: '2026-12-24', open: 20, high: 21, low: 19, close: 20, volume: 1000000, turn: 100.0 }},
], 1);
if (!fullSwap.available || Math.abs(fullSwap.avgCost - 20.0) > 0.35) throw new Error('100% turn did not replace old chips: ' + fullSwap.avgCost);

// 4. Mixed verified + floatShares estimated turnover reports basis='mixed'
const mixed = cp.computeCYQ([
  {{ time: '2026-12-23', open: 10, high: 11, low: 9.5, close: 10.5, volume: 100000, turn: null }},
  {{ time: '2026-12-24', open: 10.5, high: 11.5, low: 10.2, close: 11.0, volume: 120000, turn: 3.0 }},
], 1, {{ floatShares: 4000000 }});
if (!mixed.available || mixed.basis !== 'mixed' || mixed.verifiedCount !== 1 || mixed.estimatedCount !== 1) {{
  throw new Error('expected mixed basis: ' + JSON.stringify({{ basis: mixed.basis, v: mixed.verifiedCount, e: mixed.estimatedCount }}));
}}
// 5. avgCost follows industry-standard COST(50) median rather than skewed arithmetic mean
const skewed = cp.computeCYQ([
  {{ time: '2026-12-22', open: 20, high: 21, low: 19, close: 20, volume: 100000, turn: 100.0 }},
  {{ time: '2026-12-23', open: 10, high: 10.6, low: 9.6, close: 10, volume: 100000, turn: 80.0 }},
], 1);
if (!skewed.available || !(skewed.avgCost < skewed.meanCost - 0.5)) {{
  throw new Error('expected COST(50) median below right-skewed mean: ' + JSON.stringify({{ avg: skewed.avgCost, mean: skewed.meanCost }}));
}}

// 6. local_turn counts as verified exchange turnover and low-turnover stocks dynamically look back > 260 bars
const longLowTurn = [];
for (let i = 0; i < 400; i++) {{
  const p = i < 100 ? 20 : 10;
  longLowTurn.push({{ time: '2025-01-01', open: p, high: p + 0.5, low: p - 0.5, close: p, volume: 1000, local_turn: 0.25 }});
}}
const lowRes = cp.computeCYQ(longLowTurn, 399);
if (!lowRes.available || lowRes.basis !== 'exact' || lowRes.verifiedCount !== 400) {{
  throw new Error('expected 400 verified bars via local_turn & dynamic lookback: ' + JSON.stringify({{ basis: lowRes.basis, v: lowRes.verifiedCount }}));
}}
if (lowRes.profitRatio > 85) {{
  throw new Error('low-turnover old locked chips should not be truncated at 260 bars: ' + lowRes.profitRatio);
}}
// 7. findDailyIndex returns -1 before first daily bar, and isIndexCode detects major indices
if (cp.findDailyIndex([{{ time: '2025-01-02' }}, {{ time: '2025-01-03' }}], '2024-12-31') !== -1) {{
  throw new Error('expected -1 when targetDate precedes dailyBars[0]');
}}
if (cp.findDailyIndex([{{ time: '2025-01-02' }}, {{ time: '2025-01-06' }}], '2025-01-05') !== 0) {{
  throw new Error('expected index 0 for mid-week date');
}}
if (!cp.isIndexCode('sh.000001') || !cp.isIndexCode('sz.399001') || cp.isIndexCode('sh.603122')) {{
  throw new Error('unexpected isIndexCode classification');
}}
// 8. diagnoseCYQ produces structured regimes for breakout, full-trapped, and single-peak cases
const diagBull = cp.diagnoseCYQ(single);
if (!diagBull || diagBull.tone !== 'bull' || !diagBull.label) {{
  throw new Error('expected bull diagnosis at bar high: ' + JSON.stringify(diagBull));
}}
const trapped = cp.computeCYQ([
  {{ time: '2026-12-23', open: 10, high: 10.5, low: 9.8, close: 10.2, volume: 100000, turn: 50.0 }},
  {{ time: '2026-12-24', open: 8.1, high: 8.2, low: 8.0, close: 8.0, volume: 10000, turn: 2.0 }},
], 1);
const diagBear = cp.diagnoseCYQ(trapped);
if (!diagBear || diagBear.tone !== 'bear' || !diagBear.label.includes('套牢')) {{
  throw new Error('expected bear trapped diagnosis: ' + JSON.stringify(diagBear));
}}
console.log('CYQ_JS_OK');
"""
    proc = subprocess.run([node, "-e", script], capture_output=True, text=True, check=False)
    assert proc.returncode == 0, f"node failed: {proc.stderr}\n{proc.stdout}"
    assert "CYQ_JS_OK" in proc.stdout


def test_api_kline_exposes_float_shares_and_weekly_turns(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "cyq_api.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    db._cache_write(pd.DataFrame([
        {"code": "sh.600519", "date": "2026-12-21", "open": 1500.0, "high": 1520.0, "low": 1490.0, "close": 1510.0, "volume": 1000000.0, "amount": 1510000000.0, "turn": 1.0, "pctChg": 0.5, "isST": "0", "turn_source": "腾讯行情"},
        {"code": "sh.600519", "date": "2026-12-22", "open": 1510.0, "high": 1530.0, "low": 1505.0, "close": 1525.0, "volume": 2000000.0, "amount": 3040000000.0, "turn": 2.0, "pctChg": 0.99, "isST": "0", "turn_source": "腾讯行情"},
    ]))
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a, **k: {})
    monkeypatch.setattr(web_server, "_verified_daily_close", lambda *a, **k: None)

    st, payload = _asgi_get("/api/kline/sh.600519", "interval=%E6%97%A5%E7%BA%BF&end=2026-12-22")
    assert st == 200
    assert payload["float_shares"] == 100000000
    assert payload["bars"][-1]["turn"] == 2.0
    assert payload["bars"][-1]["amount"] == 3040000000.0

    st_w, payload_w = _asgi_get("/api/kline/sh.600519", "interval=%E5%91%A8%E7%BA%BF&end=2026-12-22")
    assert st_w == 200
    assert payload_w["float_shares"] == 100000000
    assert payload_w["bars"][-1]["turn"] == pytest.approx(3.0, abs=0.01)
    assert payload_w["bars"][-1]["turn_source"] == "本地日线聚合"

    # Index codes must never expose fabricated float_shares
    db._cache_write(pd.DataFrame([
        {"code": "sh.000001", "date": "2026-12-22", "open": 3500.0, "high": 3560.0, "low": 3490.0, "close": 3550.0, "volume": 50000000000.0, "amount": 500000000000.0, "turn": 1.0, "pctChg": 0.5, "isST": "0", "turn_source": "腾讯行情"},
    ]))
    st_idx, payload_idx = _asgi_get("/api/kline/sh.000001", "interval=%E6%97%A5%E7%BA%BF&end=2026-12-22")
    assert st_idx == 200
    assert payload_idx["float_shares"] is None


def test_api_kline_limit_truncates_payload_preserving_total_count(tmp_path, monkeypatch):
    import math
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "kline_limit.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    dates = pd.bdate_range("2026-04-01", periods=150)
    db._cache_write(pd.DataFrame([
        {"code": "sh.600519", "date": d.strftime("%Y-%m-%d"),
         "open": round(100.0 + 12.0 * math.sin(i * 0.25), 2),
         "high": round(102.0 + 12.0 * math.sin(i * 0.25), 2),
         "low": round(98.0 + 12.0 * math.sin(i * 0.25), 2),
         "close": round(100.5 + 12.0 * math.sin(i * 0.25), 2),
         "volume": 1000000.0 + (i % 7) * 150000.0, "amount": 101000000.0, "turn": 1.0, "pctChg": 0.5, "isST": "0",
         "turn_source": "腾讯行情"}
        for i, d in enumerate(dates)
    ]))
    monkeypatch.setattr(sync, "fetch_kline_history", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_intraday_minute", lambda *a, **k: None)
    monkeypatch.setattr(sync, "fetch_kline_daily_stats", lambda *a, **k: {})
    monkeypatch.setattr(web_server, "_verified_daily_close", lambda *a, **k: None)
    end = dates[-1].strftime("%Y-%m-%d")

    st, payload = _asgi_get("/api/kline/sh.600519", f"interval=%E6%97%A5%E7%BA%BF&end={end}&limit=60")
    assert st == 200
    assert payload["bar_count"] == 60
    assert payload["total_bar_count"] == 150
    assert payload["truncated"] is True
    assert payload["bars"][-1]["time"] == end

    # Every drawing/chanlun bar index in analysis must be strictly within [0, bar_count - 1]
    strict_keys = {"idx", "start_idx", "end_idx", "i1", "i2", "low_idx", "high_idx", "pole_start_idx", "pole_end_idx"}
    checked = [0]
    def walk(obj):
        if isinstance(obj, dict):
            for k, v in obj.items():
                if k in strict_keys and isinstance(v, (int, float)):
                    assert 0 <= v < 60, f"analysis index out of bounds: {k}={v} for bar_count=60"
                    checked[0] += 1
                elif k == "proj_idx" and isinstance(v, (int, float)):
                    assert 0 <= v < 85, f"proj_idx out of bounds: {v} for bar_count=60"
                    checked[0] += 1
                else:
                    walk(v)
        elif isinstance(obj, list):
            for it in obj:
                walk(it)
    walk(payload["analysis"])
    assert checked[0] > 0, "expected oscillating sample to emit analysis coordinates"

    st_bad, _ = _asgi_get("/api/kline/sh.600519", f"interval=%E6%97%A5%E7%BA%BF&end={end}&limit=10")
    assert st_bad == 400


def test_fetch_kline_history_max_bars_skips_extra_pagination(monkeypatch):
    pages = []
    dates = pd.bdate_range("2024-01-02", periods=650)
    page1 = [[d.strftime("%Y-%m-%d"), "10.0", "10.5", "10.8", "9.9", "1000"] for d in dates]
    def fake_ifzq(path, params, **kw):
        pages.append(params)
        return {"data": {"sh600519": {"qfqday": page1}}}
    monkeypatch.setattr(sync, "_KLINE_EXT_CACHE", sync.OrderedDict())
    monkeypatch.setattr(sync, "_KLINE_EXT_OFFLINE_UNTIL", 0.0)
    monkeypatch.setattr(sync, "_ifzq_json", fake_ifzq)
    monkeypatch.setattr(sync.hithink, "is_available", lambda: False)
    df = sync.fetch_kline_history("sh.600519", "日线", "2026-12-22", 600)
    assert df is not None and len(df) == 650 and len(pages) == 1
    # Second call hits fast cache with zero network requests
    df2 = sync.fetch_kline_history("sh.600519", "日线", "2026-12-22", 600)
    assert df2 is not None and len(pages) == 1


def test_fetch_kline_live_quote_exposes_prev_close_for_live_kline_verification(monkeypatch):
    from datetime import datetime
    monkeypatch.setattr(sync, "_KLINE_QUOTE_CACHE", sync.OrderedDict())
    monkeypatch.setattr(sync, "_RADAR_SINGLETON", None)
    monkeypatch.setattr(sync, "_quote_now", lambda: datetime(2026, 12, 22, 10, 30, tzinfo=sync._CHINA_TZ))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda codes, **kw: {
        "sh.600519": {
            "date": "2026-12-22", "name": "贵州茅台", "open": 1512.0, "high": 1530.0, "low": 1505.0,
            "close": 1525.0, "prev_close": 1510.0, "pctChg": 0.99, "turn": 2.0, "volume": 2000000.0,
            "amount": 3040000000.0, "limit_up": 1661.0, "limit_down": 1359.0, "no_price_limit": False,
            "quote_ts": "20261222103005",
        }
    })
    info = sync.fetch_kline_live_quote("sh.600519")
    assert info is not None and info["is_live"] is True and info["prev_close"] == 1510.0
    local = pd.DataFrame([{"date": pd.Timestamp("2026-12-21"), "open": 1500.0, "high": 1520.0, "low": 1490.0, "close": 1510.0, "volume": 1e6}])
    assert web_server._live_kline_error(local, None, "日线", info) == ""
