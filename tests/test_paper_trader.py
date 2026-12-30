"""全自动模拟测试盘、3 层精选好票、零未来函数历史回放与微信推送回归测试。"""
import asyncio
from datetime import datetime
from concurrent.futures import ThreadPoolExecutor, TimeoutError
import json
from pathlib import Path
import shutil
import sys
import threading
import uuid

import numpy as np
import pandas as pd
import pytest

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import db
import paper_trader as pt
import web_server as web


@pytest.fixture
def paper_db(monkeypatch):
    tmp_dir = ROOT / ".pytest_tmp" / uuid.uuid4().hex
    tmp_dir.mkdir(parents=True)
    monkeypatch.setattr(db, "CACHE_DB", tmp_dir / "paper.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    monkeypatch.setattr(pt, "_MANAGER", pt.PaperTradingManager())
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_kline_history", lambda *a, **kw: None)
    try:
        yield
    finally:
        db._invalidate_status_cache()
        shutil.rmtree(tmp_dir, ignore_errors=True)


def _seed_synthetic_market(days=110):
    dates = pd.bdate_range("2026-06-01", periods=days).strftime("%Y-%m-%d").tolist()
    rows = []
    names = []
    for idx, (code, name, base, drift) in enumerate([
        ("sh.600519", "测试龙头", 20.0, 0.004),
        ("sz.002361", "测试突破", 10.0, 0.003),
        ("sh.600036", "测试稳健", 30.0, 0.001),
    ]):
        names.append({"code": code, "code_name": name})
        rng = np.random.default_rng(100 + idx)
        px = base
        for i, d in enumerate(dates):
            step = drift + rng.normal(0.0, 0.015)
            # 在后半段制造几次放量突破，便于回放触发真实买卖信号
            if i in (75, 85, 95) and idx < 2:
                step = 0.045
            op = round(px * (1.0 + rng.normal(0.0, 0.004)), 2)
            cl = round(max(1.0, px * (1.0 + step)), 2)
            hi = round(max(op, cl) * 1.015, 2)
            lo = round(min(op, cl) * 0.985, 2)
            vol = 3_000_000.0 * (2.6 if i in (75, 85, 95) else 1.0)
            pct = round((cl / px - 1.0) * 100.0, 2) if i > 0 else 0.0
            rows.append({
                "date": d, "code": code, "open": op, "high": hi, "low": lo, "close": cl,
                "volume": vol, "amount": round(vol * cl, 2), "turn": 4.2, "pctChg": pct, "isST": "0",
                "turn_source": "测试数据",
            })
            px = cl
    db._cache_write(pd.DataFrame(rows))
    db.cache_universe_save(pd.DataFrame(names))
    return dates


def _seed_policy_market(days=110, count=101, weak_background=False):
    """Synthetic breakouts, optionally surrounded by declining stocks."""
    dates = pd.bdate_range("2026-06-01", periods=days).strftime("%Y-%m-%d").tolist()
    rows, names = [], []
    for k in range(count):
        code = f"sh.{600001+k}"
        names.append({"code": code, "code_name": "趋势测试"})
        prev = 10.
        for i, day in enumerate(dates):
            jumps = sum(i >= d for d in (75, 85, 95))
            close = round(10 + .008*i + .02*np.sin(i*.65+k) + .12*jumps, 2)
            if weak_background and k:
                close = round(20 - close, 2)
            op = round(prev + .005, 2)
            volume = 20e6 * (2.6 if i in (75, 85, 95) else 1)
            rows.append(dict(date=day, code=code, open=op, high=round(max(op, close)+.03, 2),
                             low=round(min(op, close)-.03, 2), close=close, volume=volume,
                             amount=volume*close, turn=4., pctChg=(close/prev-1)*100, isST="0", turn_source="测试数据"))
            prev = close
    db._cache_write(pd.DataFrame(rows))
    db.cache_universe_save(pd.DataFrame(names))
    return dates


def _ledger_approval(item, quote, cfg, cash, remaining):
    """Isolate ledger/T+1 tests from selection; use the real configured cash sizing."""
    price = quote["price"]
    return pt._size_buy(price, cfg, cash, remaining, round(price*.97, 2), round(price*1.066, 2),
                        quote.get("limit_up"), quote.get("limit_down"))


def test_fees_round_half_cents_up_after_combining_charges():
    assert pt.calc_buy_fee(9500., {}) == 5.10
    assert pt.calc_sell_fee(9500., {}) == 9.85
    assert pt.calc_sell_fee(9499., {}) == 9.84
    assert pt.calc_sell_fee(20900., {}) == 15.88


def test_ashare_fees_t1_and_limit_guards(paper_db, monkeypatch):
    cfg = pt.save_config({"initial_cash": 100000.0, "max_pos_pct": 20.0, "slippage_bps": 0.0})
    db.paper_account_reset(100000.0)
    mgr = pt.get_manager()
    monkeypatch.setattr(pt, "_buy_approval", _ledger_approval)
    monkeypatch.setattr(mgr, "refresh_picks", lambda **kw: {"items": [dict(code="sz.002361", name="服务端名称", strategy_main="趋势测试", score=1., reason="测试")]})
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 8, 10, 0, tzinfo=pt._CHINA_TZ))

    # 1. 超出实际涨跌停区间的报价仍不得成交。
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 11.01, "pctChg": 10.1, "date": "2026-12-08", "limit_up": 11.0, "limit_down": 9.0,
                      "source": "腾讯行情", "quote_ts": "20261208100000", "tradable": True}
    })
    ok, msg = mgr.manual_buy("sz.002361", "神剑股份")
    assert not ok and "价格越界" in msg

    # 2. 按设置的仓位预算精确扣款；客户端参数不能替代服务端候选。
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 10.0, "pctChg": 7.88, "date": "2026-12-08", "limit_up": 10.20, "limit_down": 8.34,
                      "source": "腾讯行情", "quote_ts": "20261208100000", "tradable": True}
    })
    ok, msg = mgr.manual_buy("sz.002361", "神剑股份", stop_loss=10.5)
    assert ok, msg
    positions = db.paper_positions_load()
    assert len(positions) == 1 and positions[0]["shares"] == 1900 and positions[0]["shares"] % 100 == 0
    assert positions[0]["stop_loss"] == 9.7 and positions[0]["name"] == "服务端名称"
    assert len(db.paper_equity_load()) == 1  # 手动买入同步写入净值快照
    expected_fee = pt.calc_buy_fee(19000.0, cfg)
    assert expected_fee == 5.19
    acct = db.paper_account_get()
    assert acct["cash"] == pytest.approx(100000.0 - 19000.0 - expected_fee, abs=1e-6)

    # 3. 当日卖出必须被 T+1 拦截
    ok_same, msg_same = mgr.manual_sell("sz.002361")
    assert not ok_same and "T+1" in msg_same

    # 4. 次日跌停不得卖出
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 9, 10, 0, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 9.0, "pctChg": -10.0, "date": "2026-12-09", "limit_up": 11.0, "limit_down": 9.0,
                      "source": "腾讯行情", "quote_ts": "20261209100000", "tradable": True}
    })
    ok_ld, msg_ld = mgr.manual_sell("sz.002361")
    assert not ok_ld and "跌停" in msg_ld

    # 5. 次日正常卖出：含卖出印花税（万5）与佣金过户费，净盈亏准确
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 11.0, "pctChg": 5.0, "date": "2026-12-09", "limit_up": 11.5, "limit_down": 9.4,
                      "source": "腾讯行情", "quote_ts": "20261209100000", "tradable": True}
    })
    ok_s, _ = mgr.manual_sell("sz.002361")
    assert ok_s
    assert db.paper_positions_load() == []
    trades = db.paper_trades_load()
    sell_t = trades[0]
    assert sell_t["action"] == "SELL"
    sell_fee = pt.calc_sell_fee(20900.0, cfg)
    assert sell_fee == pytest.approx(5.23 + .21 + 10.45, abs=.01)
    assert sell_t["pnl"] == pytest.approx(20900.0 - sell_fee - (19000.0 + expected_fee), abs=1e-2)


def test_wechat_ssrf_and_token_masking(paper_db):
    cfg = pt.save_config({"notify_channel": "wecom", "notify_token": "https://127.0.0.1:8506/api/health"})
    pub = pt.public_config(cfg)
    assert "notify_token" not in pub and pub["has_notify_token"] is True
    ok, msg = pt.send_wechat_notify("test", "body", cfg)
    assert not ok and "企业微信 Webhook 地址无效" in msg
    assert pt._validate_wecom_url("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc123")
    assert not pt._validate_wecom_url("http://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abc123")
    assert not pt._validate_wecom_url("https://evil.example/cgi-bin/webhook/send?key=abc123")
    md = pt.PaperTradingManager._format_buy_wechat_md(10.0, 1000, 10000.0, 5.1, 20.0, "海龟突破", 9.5, 11.2, cfg, "箱体突破", name="测试股", code="sz.002361", score=95)
    assert "9.50" in md and "10.80" in md and "11.20" in md and "买三/买五价" in md
    merged = pt.PaperTradingManager._format_cycle_wechat_md(
        bought_items=[
            {"code": "sh.600930", "name": "华电新能", "price": 4.17, "shares": 400, "amount": 1668.0, "fee": 5.02, "pos_pct": 16.7, "strategy": "海龟突破", "sl": 3.96, "tp": 4.36, "score": 99, "reason": "箱体突破"},
            {"code": "sh.600623", "name": "华谊集团", "price": 8.46, "shares": 200, "amount": 1692.0, "fee": 5.02, "pos_pct": 16.9, "strategy": "趋势加速", "sl": 8.10, "tp": 8.83, "score": 97, "reason": "贴近支撑"},
        ],
        sold_items=[{"code": "sz.002242", "name": "九阳股份", "price": 19.36, "cost": 17.63, "pnl": 162.09, "pnl_pct": 9.17, "reason": "移动止盈"}],
        total_eq=10162.09, ret_pct=1.62, cash=6802.09, pos_pct=33.1, cfg=cfg, now_str="2026-12-09 17:25",
    )
    assert "华电新能" in merged and "华谊集团" in merged and "九阳股份" in merged and "本轮精选买入" in merged and "本轮卖出明细" in merged


def test_drawing_filter_blocks_overhead_resistance(monkeypatch):
    dates = pd.bdate_range("2026-01-01", periods=60)
    df = pd.DataFrame({
        "date": dates, "open": np.full(60, 10.0), "high": np.full(60, 10.2),
        "low": np.full(60, 9.8), "close": np.full(60, 10.0), "volume": np.full(60, 1e6),
    })
    monkeypatch.setattr(pt.patterns, "analyze_kline", lambda kdf, interval="日线", **_: {
        "sr": [{"price": 10.15}, {"price": 9.65}],
        "divergences": [], "channel": None, "box": None, "chan": {"signals": []},
    })
    res = pt._evaluate_drawing_context(df, price=10.0, stop_loss_pct=5.0)
    assert res["reject"] is True and "阻力位" in res["reject_reason"]

    monkeypatch.setattr(pt.patterns, "analyze_kline", lambda kdf, interval="日线", **_: {
        "sr": [{"price": 11.50}, {"price": 9.50}],
        "divergences": [], "channel": {"kind": "up"}, "box": {"status": "向上突破", "bot": 9.70, "target": 11.20},
        "chan": {"signals": []},
    })
    res2 = pt._evaluate_drawing_context(df, price=10.0, stop_loss_pct=5.0)
    assert res2["reject"] is False and res2["score_delta"] > 15
    assert res2["stop_loss"] == round(9.70 * 0.985, 2)
    assert res2["support"] == 9.70 and res2["take_profit"] == 11.20

    monkeypatch.setattr(pt.patterns, "analyze_kline", lambda *a, **kw: {
        "channel": {"kind": "down", "high_end": 10.10, "high_proj": 9.20},
    })
    assert pt._evaluate_drawing_context(df, 10., 5.)["reject_reason"] == "受下降通道上轨压制"
    assert not pt._evaluate_drawing_context(df, 9.70, 5.)["reject"]


def test_backtest_zero_lookahead_and_paper_api(paper_db):
    _seed_synthetic_market(days=110)
    pt.save_config({
        "initial_cash": 100000.0,
        "min_amount_yi": 0.1,
        "use_drawing_filter": False,
        "strategies": ["海龟突破策略", "阻力位突破策略", "多金叉共振", "2560战法"],
    })
    bt = pt.run_backtest(days=30)
    assert bt["risk_locked"] is False and bt["account_lock_enabled"] is False
    assert bt["metrics"]["days"] == 30
    assert len(bt["equity"]) == 30
    for row in bt["equity"]:
        assert row["total_equity"] == pytest.approx(row["cash"] + row["market_value"], abs=0.05)

    # 验证每个卖出交易都严格晚于买入日期（T+1）
    buy_dates = {}
    for t in reversed(bt["trades"]):
        if t["action"] == "BUY":
            buy_dates[t["code"]] = t["trade_date"]
        elif t["action"] == "SELL" and t["code"] in buy_dates:
            assert t["trade_date"] > buy_dates[t["code"]]

    # ASGI 接口冒烟：/api/paper/state + /api/paper/config + /api/paper/reset
    async def _asgi(method, path, body=None):
        raw = json.dumps(body or {}).encode()
        sent = False
        async def receive():
            nonlocal sent
            if not sent:
                sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.disconnect"}
        scope = {
            "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1", "scheme": "http",
            "method": method, "path": path, "raw_path": path.encode(), "query_string": b"live=0",
            "headers": [(b"host", b"localhost:8506"), (b"content-type", b"application/json")],
            "server": ("127.0.0.1", 8506), "client": ("127.0.0.1", 1),
        }
        msgs = []
        async def send(m):
            msgs.append(m)
        await web.web_app(scope, receive, send)
        st_code = next(m["status"] for m in msgs if m["type"] == "http.response.start")
        content = b"".join(m.get("body", b"") for m in msgs)
        return st_code, json.loads(content) if st_code != 404 else content.decode()

    code_st, data_st = asyncio.run(_asgi("GET", "/api/paper/state"))
    assert code_st == 200 and data_st["metrics"]["initial_cash"] == 100000.0
    code_cfg_bad, _ = asyncio.run(_asgi("POST", "/api/paper/config", {"enabled": "invalid_bool"}))
    assert code_cfg_bad == 400
    # 空白账户修改 initial_cash 与 max_positions 应立即同步到账户与返回 state
    code_cfg_ok, data_cfg_ok = asyncio.run(_asgi("POST", "/api/paper/config", {"initial_cash": 10000, "max_positions": 2,
                                                                           "use_fundamental_filter": True}))
    assert code_cfg_ok == 200
    assert data_cfg_ok["state"]["metrics"]["initial_cash"] == 10000.0
    assert data_cfg_ok["state"]["metrics"]["cash"] == 10000.0
    assert data_cfg_ok["state"]["config"]["max_positions"] == 2
    assert "use_fundamental_filter" not in data_cfg_ok["state"]["config"]
    # 精选好票接口必须正常跑通 engine.screen + 画线评估，不报 AttributeError
    code_pk, data_pk = asyncio.run(_asgi("POST", "/api/paper/picks", {"live": False}))
    assert code_pk == 200 and "items" in data_pk and "summary" in data_pk
    code_rst, data_rst = asyncio.run(_asgi("POST", "/api/paper/reset", {"initial_cash": 200000}))
    assert code_rst == 200 and data_rst["state"]["metrics"]["initial_cash"] == 200000.0
    code_lock, data_lock = asyncio.run(_asgi("POST", "/api/paper/risk/lock"))
    assert code_lock == 404
    code_caps, caps = asyncio.run(_asgi("GET", "/api/capabilities"))
    assert code_caps == 200 and caps["paper_account_lock"] is False
    assert caps["paper_market_filter"] is False
    assert caps["paper_fundamental_filter"] is False
    assert caps["paper_near_limit_filter"] is False
    assert caps["paper_algorithm"] is False and caps["paper_execution"] == pt.EXECUTION_VERSION
    assert "paper_risk" not in caps and "paper_validation" not in caps
    assert data_rst["state"]["risk"]["account_lock_enabled"] is False
    assert data_rst["state"]["risk"]["broker_connected"] is False


@pytest.mark.parametrize("day,old_rule", [("2026-07-03", True), ("2026-07-06", False)])
def test_st_limit_detection_uses_quote_trade_date(day, old_rule):
    assert pt.is_limit_up("sh.600001", "ST测试", 5., trade_date=day) is old_rule
    assert pt.is_limit_down("sh.600001", "ST测试", -5., trade_date=day) is old_rule
    # An above-band percentage by itself does not prove the stock hit its limit.
    assert pt.is_limit_up("sh.600001", "ST测试", 10., trade_date=day) is (not old_rule)
    assert pt.is_limit_down("sh.600001", "ST测试", -10., trade_date=day) is (not old_rule)


@pytest.mark.parametrize("detect,side", [(pt.is_limit_up, 1), (pt.is_limit_down, -1)])
def test_price_limit_needs_actual_boundary_and_obeys_unrestricted_session(detect, side):
    code = "sz.301661"
    actual = 100. + side * 20.
    assert not detect(code, "C测试", 20. * side, actual, actual, no_price_limit=True)
    assert not detect(code, "C测试", 55. * side)
    assert not detect(code, "测试", 19.99 * side, actual - side * .01, actual)
    assert not detect(code, "测试", 20.01 * side, actual + side * .01, actual)
    assert detect(code, "测试", 20. * side, actual, actual)
    assert detect(code, "测试", 20. * side, actual, prev_close=100.)
    assert not detect(code, "测试", 19.99 * side, actual - side * .01, prev_close=100.)


def test_unrestricted_live_quote_stays_visible_and_never_creates_price_bands(paper_db, monkeypatch):
    dates = _seed_policy_market(count=1)
    code = "sh.600001"
    now = (pd.Timestamp(dates[-1]) + pd.offsets.BDay()).to_pydatetime().replace(hour=10, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    prev = db._cache_read(code, dates[-1], dates[-1]).close.iloc[0]
    price = round(prev * 1.25, 2)
    snap = dict(code=code, name="测试", isST="0", open=prev, close=price, high=price, low=prev, prev_close=prev,
                pctChg=round((price / prev - 1) * 100, 2), volume=30e6, amount=30e6 * price, turn=5.,
                date=now.date().isoformat(), quote_ts=now.strftime("%Y%m%d%H%M%S"), no_price_limit=True,
                limit_up=None, limit_down=None)
    monkeypatch.setattr(pt.sync, "_live_history_day", lambda *a: dates[-1])
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **k: {code: snap})
    for key in ("fetch_hot_ranks", "fetch_market_leaders", "fetch_market_flow"):
        monkeypatch.setattr(pt.sync, key, lambda *a, **k: {})
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", lambda *a, **k: [("2560战法", "信号")])
    cfg = pt._normalize_config({"strategies": ["2560战法"], "use_drawing_filter": False})
    item, = pt.select_good_stocks(cfg=cfg, live=True)["items"]
    q = pt.get_manager()._latest_prices_for([code])[code]
    assert q["no_price_limit"] is item["no_price_limit"] is True
    assert q["limit_up"] is q["limit_down"] is None and q["price"] == item["price"] == price
    denied = pt._buy_approval(item, q, cfg, 100000., [])
    assert not denied["allowed"] and "无涨跌幅限制" in denied["reasons"][0]
    snap.update(isST="1")
    assert not pt.select_good_stocks(cfg=cfg, live=True)["items"]


def test_picks_rank_only_the_signal_session_and_use_its_st_status(paper_db, monkeypatch):
    dates = pd.bdate_range(end="2026-07-03", periods=130).strftime("%Y-%m-%d").tolist()
    rows, names = [], []
    for code, name, gain, n_days in [("sh.600001", "ST后改名", 1.05, 130), ("sh.600002", "旧报价", 1.8, 129),
                                     ("sh.600003", "已摘帽", 1.9, 130)]:
        names.append({"code": code, "code_name": name})
        for i, day in enumerate(dates[:n_days]):
            price = 10. * gain if i == n_days - 1 else 10.
            rows.append(dict(code=code, date=day, open=price, high=price, low=price, close=price, volume=30e6,
                             amount=299999999., turn=5., turn_source="观察", pctChg=(price / 10 - 1) * 100,
                             isST="1" if code == "sh.600003" and day == dates[-1] else "0"))
    db.cache_universe_save(pd.DataFrame(names))
    db._cache_write(pd.DataFrame(rows))
    cfg = pt._normalize_config({"strategies": ["RPS强势突破"], "use_drawing_filter": False, "exclude_st": True})
    result = pt.select_good_stocks(cfg=cfg, as_of_date="2026-07-04", live=False)
    item, = result["items"]
    assert result["analysis"]["skipped"] == {"当日缺少日线": 1}
    assert item["code"] == "sh.600001" and item["signal_date"] == result["date"] == dates[-1]
    assert item["amount_yi"] < 3 and "成交额≥3亿" not in str(item["score_components"])
    assert "RPS 100.0" in item["reason"]


def test_picks_cannot_publish_or_cache_mixed_market_revisions(paper_db, monkeypatch):
    _seed_synthetic_market()
    mgr = pt.get_manager()
    def changed(*a, **kw):
        db._setting_set("cache_rev", uuid.uuid4().hex)
        return pd.DataFrame([{"代码": "sh.600519", "名称": "测试", "收盘": 10., "涨跌幅%": 3., "换手率%": 4.,
                              "成交额(亿)": 3., "策略": "2560战法", "信号说明": "信号"}]), {}
    monkeypatch.setattr(pt.engine, "screen", changed)
    pt.save_config({"use_drawing_filter": False})
    for result in (pt.select_good_stocks(live=False), mgr.refresh_picks(live=False)):
        assert result["stale"] and not result["items"] and "行情" in result["summary"]
    assert mgr._last_picks is mgr._picks_key is None


@pytest.mark.parametrize("patch", [None, {"turn": None}, {"turn": .2}, {"amount": 9e6}, {"volume": 0},
                                   {"close": 9.9, "pctChg": -1.}, {"close": 11., "pctChg": 10.}])
def test_replay_rps_cannot_bypass_signal_filters(paper_db, patch):
    dates = _seed_policy_market(days=140, count=1)
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=10,high=10,low=10,close=10,volume=30000000,amount=300000000,"
                     "pctChg=0,turn=NULL")
        values = dict(close=10.3, pctChg=3., turn=4., amount=309e6, volume=30e6)
        values.update(patch or {})
        conn.execute("UPDATE daily SET close=:close,open=:close,high=:close,low=:close,turn=:turn,"
                     "pctChg=:pctChg,amount=:amount,volume=:volume WHERE date=:date", dict(values, date=dates[-10]))
    cfg = pt._normalize_config({"strategies": ["RPS强势突破"], "use_drawing_filter": False,
                                "min_amount_yi": 1., "max_hold_days": 1, "min_score": 55 if patch is None else 0})
    result = pt.run_backtest(10, cfg)
    buys = [(t["code"], t["trade_date"]) for t in result["trades"] if t["action"] == "BUY"]
    assert buys == ([("sh.600001", dates[-9])] if patch is None else [])
    if patch is None:
        assert any(t["action"] == "SELL" and t["trade_date"] == dates[-8] for t in result["trades"])


def test_backtest_turnover_coverage_counts_the_window_before_strategy_filters(paper_db):
    dates = _seed_policy_market(days=80, count=4)
    with db.connect() as conn:
        # Warmup bars and no-volume days do not enter the ratio. Exactly half is not a low day.
        conn.execute("UPDATE daily SET turn_source=NULL WHERE date<? OR (date=? AND code IN ('sh.600001','sh.600002'))",
                     (dates[-10], dates[-10]))
        conn.execute("UPDATE daily SET turn=CASE code WHEN 'sh.600001' THEN -1 WHEN 'sh.600002' THEN 101 "
                     "WHEN 'sh.600003' THEN NULL ELSE turn END WHERE date=?", (dates[-9],))
        conn.execute("UPDATE daily SET volume=0 WHERE date=? OR (date=? AND code='sh.600004')", (dates[-8], dates[-9]))
        # Valid rates outside the strategy band, ST and a newly listed GEM stock still count.
        conn.execute("UPDATE daily SET turn=0, isST='1' WHERE code='sh.600001' AND date=?", (dates[-7],))
        conn.execute("UPDATE daily SET turn=45, code='sz.301000' WHERE code='sh.600002' AND date=?", (dates[-1],))
    result = pt.run_backtest(10, {"exclude_st": True, "exclude_gem_star": True, "use_drawing_filter": False})
    assert result["turnover_coverage"] == {"traded_rows": 35, "verified_rows": 30, "percent": 85.71, "low_days": 1}
    json.dumps(result["turnover_coverage"], allow_nan=False)


def test_backtest_turnover_coverage_has_no_percentage_without_traded_rows(paper_db, monkeypatch):
    dates = _seed_policy_market(days=80, count=1)
    with db.connect() as conn:
        conn.execute("UPDATE daily SET volume=NULL WHERE date>=?", (dates[-10],))
    monkeypatch.setattr(pt, "_completed_market_day", lambda: dates[-1])
    result = pt.run_backtest(10, {"use_drawing_filter": False})
    assert result["turnover_coverage"] == {"traded_rows": 0, "verified_rows": 0, "percent": None, "low_days": 0}


def test_backtest_uses_each_sessions_st_flag_and_rule_date_including_warmup(paper_db, monkeypatch):
    dates = pd.bdate_range(end="2026-07-10", periods=100).strftime("%Y-%m-%d").tolist()
    st_dates = {"2026-06-25", "2026-07-01", "2026-07-02", "2026-07-06"}
    board_dates = {"2026-06-25", "2026-07-02"}
    records, price_days = [], {}
    previous = 10.
    for day in dates:
        pct = 5. if day in board_dates else .1
        close = round(previous * (1 + pct / 100), 2)
        price_days[close] = day
        records.append(dict(code="sh.600001", date=day, open=previous, high=close + .01,
                            low=previous - .01, close=close, volume=10e6, amount=close * 10e6,
                            turn=4., pctChg=pct, isST="1" if day in st_dates else "0", turn_source="测试"))
        previous = close
    db._cache_write(pd.DataFrame(records))
    db.cache_universe_save(pd.DataFrame([{"code": "sh.600001", "code_name": "ST未来名称"}]))
    observed = {}
    def evaluate(feat, strategies, **kwargs):
        observed[price_days[round(float(feat[3][-1]), 2)]] = kwargs
        return []
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", evaluate)
    cfg = pt._normalize_config({"exclude_st": False, "use_drawing_filter": False,
                                "min_amount_yi": .1, "strategies": ["2560战法"]})
    pt.run_backtest(10, cfg)
    assert observed["2026-06-29"]["recent_limit"] is True  # June 25 is before the replay start.
    assert observed["2026-07-01"]["limit_pct"] == 4.5
    assert "2026-07-02" not in observed  # Its old-rule limit-up close is excluded before signals.
    assert observed["2026-07-03"]["limit_pct"] == 9.5  # Delabelled that day; no stale ST scalar.
    assert observed["2026-07-03"]["previous_limit_pct"] == 4.5
    assert observed["2026-07-06"]["limit_pct"] == 9.5
    assert observed["2026-07-06"]["previous_limit_pct"] == 9.5
    assert observed["2026-07-06"]["recent_limit"] is True  # July 2 remains a real old-rule board.


@pytest.mark.parametrize("market", ["small", "weak"])
def test_backtest_signal_price_is_previous_close_and_cache_invalidates(paper_db, monkeypatch, market):
    dates = _seed_policy_market(days=110, count=1 if market == "small" else 101, weak_background=market == "weak")
    cfg = pt._normalize_config({"use_drawing_filter": False, "min_amount_yi": .1, "max_hold_days": 1, "min_score": 0,
                                "strategies": ["2560战法"]})
    def evaluate(feat, strategies, limit_pct=9.5, **kwargs):
        return [("2560战法", f"signal_close={feat[3][-1]}")]
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", evaluate)
    result = pt.run_backtest(30, cfg)
    assert result["market_filter_enabled"] is False
    assert result["fundamental_filter_enabled"] is False
    assert result["near_limit_filter_enabled"] is False
    buys = [t for t in result["trades"] if t["action"] == "BUY"]
    assert buys
    timed_exits = [t for t in result["trades"] if "交易日轮动" in t["reason"]]
    assert timed_exits and all(t["trade_time"] == "15:00:00" for t in timed_exits)
    with db.connect() as conn:
        for trade in buys:
            previous = conn.execute("SELECT close FROM daily WHERE code=? AND date<? ORDER BY date DESC LIMIT 1",
                                    (trade["code"], trade["trade_date"])).fetchone()[0]
            assert float(trade["reason"].split("signal_close=")[1]) == previous
    hits_before = pt._run_backtest_cached.cache_info().hits
    cached = pt.run_backtest(30, cfg)
    assert cached == result and cached is not result and pt._run_backtest_cached.cache_info().hits == hits_before + 1
    cutoff = dates[-15]
    with db.connect() as conn:
        # Future candles, future ST flags and today's name cannot change earlier signals or fills.
        conn.execute("UPDATE daily SET open=open*2,high=high*2,low=low*2,close=close*2,isST='1' WHERE date>?", (cutoff,))
        conn.execute("UPDATE stock_names SET name='ST现在改名'")
        conn.execute("UPDATE app_settings SET value='future-perturbed' WHERE key='cache_rev'")
    changed_future = pt.run_backtest(30, cfg)
    assert [t for t in result["trades"] if t["trade_date"] <= cutoff]
    for key, date_key in (("trades", "trade_date"), ("equity", "day")):
        before = [{k: v for k, v in r.items() if k != "name"} for r in result[key] if r[date_key] <= cutoff]
        after = [{k: v for k, v in r.items() if k != "name"} for r in changed_future[key] if r[date_key] <= cutoff]
        assert before == after
    result = changed_future
    altered = dict(cfg, stop_loss_pct=7.0)
    assert pt.run_backtest(30, altered) is not result
    with db.connect() as conn:
        conn.execute("UPDATE app_settings SET value='changed-bars' WHERE key='cache_rev'")
    assert pt.run_backtest(30, cfg) is not result


@pytest.fixture
def replay_market(paper_db, monkeypatch):
    dates = _seed_policy_market(days=110, count=2)[-10:]
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=10,close=10,high=10,low=10,pctChg=0,turn=4")
        # The second stock supplies market dates during gaps in the first stock's bars.
        conn.execute("UPDATE daily SET turn=NULL WHERE code='sh.600002'")
        conn.execute("UPDATE daily SET open=10.5,close=10.5,high=10.5,low=10.3,pctChg=5 "
                     "WHERE code='sh.600001' AND date=?", (dates[1],))
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", lambda *a, **kw: [("2560战法", "信号")])
    cfg = pt._normalize_config({"use_drawing_filter": False, "min_amount_yi": .1, "max_hold_days": 15,
                                "min_score": 0, "max_positions": 1, "slippage_bps": 10, "strategies": ["2560战法"]})
    return dates, cfg


def test_replay_slippage_report_does_not_charge_twice_or_use_later_extremes(replay_market):
    dates, cfg = replay_market
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=9.90,low=9.90,high=10.3,close=10.1,pctChg=-3.81 "
                     "WHERE code='sh.600001' AND date=?", (dates[2],))
    result = pt.run_backtest(10, cfg)
    buy, sell = list(reversed(result["trades"]))[:2]
    assert (buy["trade_date"], buy["reference_price"], buy["price"]) == (dates[1], 10.50, 10.51)
    assert (sell["trade_date"], sell["reference_price"], sell["price"]) == (dates[2], 9.90, 9.89)
    for trade in (buy, sell):
        assert trade["reference_source"] == "open" and trade["trade_time"] == "09:30:00"
        assert trade["slippage_cost"] == trade["shares"] / 100
    assert result["metrics"]["total_slippage_cost"] == round(sum(t["slippage_cost"] for t in result["trades"]), 2)
    expected = cfg["initial_cash"] - buy["amount"] - buy["fee"] + sell["amount"] - sell["fee"]
    assert result["equity"][2]["cash"] == round(expected, 2)
    assert result["valuation_summary"]["affected_days"] == 0
    with db.connect() as conn:
        conn.execute("UPDATE daily SET low=9.60,high=10.60 WHERE code='sh.600001' AND date IN (?,?)", dates[1:3])
        conn.execute("UPDATE app_settings SET value='wider-ranges' WHERE key='cache_rev'")
    assert list(reversed(pt.run_backtest(10, cfg)["trades"]))[:2] == [buy, sell]


@pytest.mark.parametrize("price,expected", [(9.46, True), (9.45, False), (7.20, False)])
def test_replay_exit_requires_an_actual_executable_price(replay_market, price, expected):
    dates, cfg = replay_market
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=?,low=?,high=?,close=?,pctChg=? WHERE code='sh.600001' AND date=?",
                     (price, price, price, price, 100 * (price / 10.50 - 1), dates[2]))
    result = pt.run_backtest(10, dict(cfg, slippage_bps=0))
    exits = [t["price"] for t in result["trades"] if t["action"] == "SELL" and t["trade_date"] == dates[2]]
    assert exits == ([price] if expected else [])
    if price < 9.45:
        assert result["rejections"]["卖出参考价超出可核验范围"] == 1


@pytest.mark.parametrize("case,opening,low,expected,time", [
    ("trailing_open", 10.60, 9.90, 10.60, "09:30:00"),
    ("trailing_intraday", 10.90, 9.90, 10.73, None),
    ("partial_open", 11.15, 9.90, 11.15, "09:30:00"),
    ("target_open", 11.40, 10.80, 11.40, "09:30:00"),
    ("target_below_floor", 10.80, 10.70, 10.80, "09:30:00"),
    ("target_first", 10.75, 10.70, 10.80, None),
])
def test_replay_exits_follow_opening_time_and_first_crossed_price(
        replay_market, monkeypatch, case, opening, low, expected, time):
    dates, cfg = replay_market
    cfg.update(slippage_bps=0, trailing_activate_pct=4 if case.startswith("trailing") else 30,
               partial_tp_enabled=case in {"partial_open", "target_first"})
    if case.startswith("target"):
        cfg["use_drawing_filter"] = True
        target = 10.80 if case in {"target_below_floor", "target_first"} else 11.20
        monkeypatch.setattr(pt, "_evaluate_drawing_arrays", lambda *a: {
            "reject": False, "score_delta": 0, "stop_loss": None, "take_profit": target, "note": ""})
    with db.connect() as conn:
        if case.startswith("trailing"):
            conn.execute("UPDATE daily SET high=11,close=10.9 WHERE code='sh.600001' AND date=?", (dates[1],))
        conn.execute("UPDATE daily SET open=?,high=?,low=?,close=10.9 WHERE code='sh.600001' AND date=?",
                     (opening, max(opening, 11.2), low, dates[2]))
    result = pt.run_backtest(10, cfg)
    sells = [t for t in reversed(result["trades"]) if t["action"] == "SELL" and t["trade_date"] == dates[2]]
    assert sells and (sells[0]["price"], sells[0]["trade_time"]) == (expected, time)
    if case == "partial_open":
        assert [t["price"] for t in sells] == [11.15, 10.53], "开盘减仓后，剩余仓位当天仍须执行保本止损"
        buy = next(t for t in result["trades"] if t["action"] == "BUY" and t["trade_date"] == dates[1])
        assert sum(t["shares"] for t in sells) == buy["shares"]
        assert result["equity"][2]["cash"] == round(cfg["initial_cash"] + sum(t["pnl"] for t in sells), 2)


@pytest.mark.parametrize("close,prices", [(10.90, [11.13]), (10.40, [11.13, 10.53])])
def test_replay_does_not_reuse_a_low_that_may_precede_partial_exit(replay_market, close, prices):
    dates, cfg = replay_market
    cfg.update(slippage_bps=0, partial_tp_enabled=True, trailing_activate_pct=30)
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=10.8,high=11.3,low=10,close=? WHERE code='sh.600001' AND date=?",
                     (close, dates[2]))
    result = pt.run_backtest(10, cfg)
    assert [t["price"] for t in reversed(result["trades"]) if t["action"] == "SELL" and t["trade_date"] == dates[2]] == prices


def test_replay_drawing_uses_the_same_history_window_as_historical_picks(paper_db, monkeypatch):
    dates = _seed_policy_market(days=270, count=1)
    monkeypatch.setattr(pt, "_now_cn", lambda: pd.Timestamp(dates[-1] + " 16:00", tz=pt._CHINA_TZ).to_pydatetime())
    seen, pattern_windows = [], []
    def evaluate(feat, strategies, **kw):
        if kw.get("pattern_bars") is not None:
            pattern_windows.append(kw["pattern_bars"][2].copy())
        return [("2560战法", "信号")]
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", evaluate)
    def draw(o, h, l, c, v, *args):
        seen.append(c.copy())
        return {"reject": False, "score_delta": 0, "stop_loss": None, "take_profit": None,
                "support": None, "resistance": None, "tags": [], "note": ""}
    monkeypatch.setattr(pt, "_evaluate_drawing_arrays", draw)
    cfg = pt._normalize_config({"min_amount_yi": 0, "min_score": 0, "strategies": ["2560战法", "下降楔形策略"]})
    assert pt.select_good_stocks(cfg, as_of_date=dates[-10], live=False)["items"]
    expected, = seen
    expected_pattern, = pattern_windows
    seen.clear()
    pattern_windows.clear()
    assert pt.run_backtest(10, cfg)["trades"]
    np.testing.assert_array_equal(seen[0], expected)
    np.testing.assert_array_equal(pattern_windows[0], expected_pattern)


def test_replay_cooldown_orders_unknown_intraday_exits_after_opening_exits():
    cfg = dict(loss_streak_limit=1, week_drawdown_limit=0, cooldown_days=2)
    trades = [{"action": "SELL", "trade_date": "2026-12-10", "trade_time": time, "pnl": pnl}
              for time, pnl in [("09:30:00", 100), (None, -50)]]
    assert "连续 1 笔亏损" in pt._check_account_cooldown(cfg, trades, [], "2026-12-11",
                                                       known_days=["2026-12-10", "2026-12-11"])


def test_replay_applies_volume_filter_at_the_same_selection_stage(paper_db, monkeypatch):
    dates = _seed_policy_market(days=110, count=30)
    with db.connect() as conn:
        conn.execute("UPDATE daily SET open=10,high=10,low=10,close=10,pctChg=0,amount=400000000,volume=20000000")
        conn.execute("UPDATE daily SET volume=10000000 WHERE code<='sh.600028' AND date=?", (dates[-10],))
        conn.execute("UPDATE daily SET volume=30000000 WHERE code>'sh.600028' AND date=?", (dates[-10],))
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", lambda *a, **kw: [("2560战法", "信号")])
    cfg = pt._normalize_config({"min_amount_yi": 0, "min_score": 0, "min_vol_ratio": 1.2,
                                "use_drawing_filter": False, "strategies": ["2560战法"]})
    assert not pt.select_good_stocks(cfg, as_of_date=dates[-10], live=False)["items"]
    result = pt.run_backtest(10, cfg)
    assert not any(t["action"] == "BUY" and t["trade_date"] == dates[-9] for t in result["trades"])


def test_replay_carries_last_known_mark_only_until_quote_returns(replay_market):
    dates, cfg = replay_market
    with db.connect() as conn:
        conn.execute("DELETE FROM daily WHERE code='sh.600001' AND date=?", (dates[2],))
        conn.execute("UPDATE daily SET volume=NULL WHERE code='sh.600001' AND date=?", (dates[3],))
        conn.execute("UPDATE daily SET volume=0 WHERE code='sh.600001' AND date=?", (dates[9],))
    result = pt.run_backtest(10, dict(cfg, slippage_bps=0))
    rows = result["equity"]
    assert [i for i, row in enumerate(rows) if row["carried_positions"]] == [2, 3, 9]
    shares = result["trades"][-1]["shares"]
    for idx, price_day, price in [(2, 1, 10.5), (3, 1, 10.5), (9, 8, 10.)]:
        carried, = rows[idx]["carried_positions"]
        assert carried["source"] == "last_available_close" and carried["price_date"] == dates[price_day]
        assert carried["code"] == "sh.600001" and carried["shares"] == shares and carried["price"] == price
        assert carried["market_value"] == rows[idx]["market_value"] == shares * price
    assert result["valuation_summary"] == {"affected_days": 3, "affected_codes": 1, "ending_count": 1,
                                             "ending_market_value": shares * 10.}
    assert result["metrics"]["total_slippage_cost"] == 0
    assert any("缺少当日收盘价" in w for w in result["data_warnings"])


def test_picks_skip_financials_and_keep_quote_provenance(paper_db, monkeypatch):
    dates = _seed_synthetic_market(days=110)
    now = (pd.Timestamp(dates[-1]) + pd.offsets.BDay(1)).to_pydatetime().replace(hour=10, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    monkeypatch.setattr(pt.sync, "_live_history_day", lambda *a: dates[-1])
    with db.connect() as conn:
        previous = conn.execute("SELECT close FROM daily WHERE code='sh.600519' AND date=?", (dates[-1],)).fetchone()[0]
    price = round(previous * 1.03, 2)
    snapshot = {"code": "sh.600519", "date": now.date().isoformat(), "quote_ts": now.strftime("%Y%m%d%H%M%S"),
                "name": "测试股", "open": previous, "high": price, "low": previous, "close": price,
                "prev_close": previous, "volume": 30e6, "amount": 30e6 * price, "turn": 4.,
                "pctChg": round((price / previous - 1) * 100, 2)}
    db._setting_set("paper_config", json.dumps({"use_drawing_filter": False, "use_fundamental_filter": True, "min_amount_yi": .1}))
    cfg = pt.get_config()
    assert "use_fundamental_filter" not in cfg
    row = {"代码": "sh.600519", "名称": "测试股", "收盘": 10., "涨跌幅%": 3., "换手率%": 4.,
           "成交额(亿)": 3., "策略": "2560战法", "信号说明": "测试信号"}
    monkeypatch.setattr(pt.engine, "screen", lambda *a, **kw: (pd.DataFrame([row]), {}))
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {"sh.600519": snapshot})
    monkeypatch.setattr(pt.sync, "fetch_hot_ranks", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_market_leaders", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_market_flow", lambda *a, **kw: {})
    monkeypatch.setattr(pt, "run_backtest", lambda *a, **kw: pytest.fail("精选不得隐式运行历史检验"))
    financial_calls = []
    def no_financials(*a, **kw):
        financial_calls.append(a)
        raise AssertionError("Trading selection must not request financials")
    monkeypatch.setattr(pt.sync, "fetch_stock_fundamentals", no_financials)
    result = pt.select_good_stocks(cfg=cfg, live=True)
    assert result["items"][0]["code"] == row["代码"]
    assert "fundamental_status" not in result["items"][0]
    assert "financial_source" not in result["items"][0]
    assert not result["rejected"]
    assert result["items"][0]["signal_date"] == result["items"][0]["quote_date"] == snapshot["date"]
    assert result["items"][0]["quote_ts"] == result["items"][0]["signal_ts"] == snapshot["quote_ts"]
    assert result["data_warnings"]
    assert "validation" not in result and "algorithm" not in result
    assert all("decision" not in item for item in result["items"])
    snapshot_calls = []
    def must_not_fetch(*a, **kw):
        snapshot_calls.append(a)
        raise AssertionError("Historical selection must not request today's data")
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", must_not_fetch)
    historical = pt.select_good_stocks(cfg=cfg, as_of_date=dates[-1], live=True)
    assert historical["items"][0]["quote_source"] == "本地日线"
    assert not snapshot_calls
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {"sh.600519": {"date": "2099-01-01", "close": 99.}})
    mismatched = pt.select_good_stocks(cfg=cfg, live=True)
    assert not mismatched["items"] and not mismatched["analysis"]["available"]
    assert mismatched["data_warnings"]
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    unavailable = pt.select_good_stocks(cfg=cfg, live=True)
    assert not unavailable["items"] and not unavailable["analysis"]["available"]
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {
        "sh.600519": dict(snapshot, close=previous, pctChg=0.)})
    flat = pt.select_good_stocks(cfg=cfg, live=True)["items"][0]
    assert flat["pctChg"] == 0. and flat["quote_source"] == "腾讯行情"
    assert not financial_calls


def test_picks_reuse_only_matching_config_account_and_revision(paper_db, monkeypatch):
    calls = []
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: calls.append(kw) or {"items": [], "date": "2026-12-09"})
    mgr = pt.get_manager()
    first = mgr.refresh_picks(live=False)
    assert mgr.refresh_picks(live=False) is first and len(calls) == 1
    pt.save_config({"stop_loss_pct": 7.0})
    mgr.refresh_picks(live=False)
    assert len(calls) == 2
    db.paper_account_reset(200000)
    mgr.refresh_picks(live=False)
    assert len(calls) == 3
    mgr.refresh_picks(live=False, force=True)
    assert len(calls) == 4
    assert pt._normalize_config({"strategies": [[], {}, "2560战法", "2560战法"], "max_positions": float("inf")})["strategies"] == ["2560战法"]


def test_candidates_survive_restart_and_failed_refresh_without_becoming_execution_signals(paper_db, monkeypatch):
    selected = {"items": [{"code": "sh.600519", "price": 13.25, "signal_ts": "20261216134100"}],
                "analysis": {"available": True, "generated_at": "2026-12-16 13:41:00"}}
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: selected)
    mgr = pt.get_manager()
    assert mgr.refresh_picks() == selected
    restarted = pt.PaperTradingManager()
    restored = restarted.get_state(False)["picks"]
    assert restored["items"] == selected["items"] and restored["analysis"] == selected["analysis"]
    assert restored["display_only"] and restarted._last_picks is None

    failed = {"items": [], "analysis": {"available": False}, "summary": "行情暂不可用"}
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: failed)
    assert restarted.refresh_picks(force=True) is failed  # Execution never receives the saved display fallback.
    retained = restarted.get_display_picks()
    assert retained["items"] == selected["items"] and retained["display_only"]
    assert retained["refresh_error"] == "行情暂不可用"

    empty = {"items": [], "analysis": {"available": True}, "summary": "无符合条件的候选"}
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: empty)
    restarted.refresh_picks(force=True)
    assert restarted.get_display_picks() is empty
    assert pt.PaperTradingManager().get_display_picks()["items"] == []


@pytest.mark.parametrize("change", ["configure", "reset"])
def test_saved_candidates_clear_with_selection_config_or_account(paper_db, monkeypatch, change):
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"items": [{"code": "sh.600519"}], "analysis": {"available": True}})
    mgr = pt.get_manager()
    mgr.refresh_picks()
    assert pt.PaperTradingManager().get_display_picks()
    if change == "configure":
        mgr.configure({"strategies": ["RPS强势突破"]})
    else:
        mgr.reset_account(100000.)
    assert mgr.get_display_picks() is None
    assert pt.PaperTradingManager().get_display_picks() is None


@pytest.mark.parametrize("change", ["strategies", "reset"])
def test_picks_does_not_publish_old_scan_after_configuration_change(paper_db, monkeypatch, change):
    mgr = pt.get_manager()
    def scan(**kw):
        if change == "reset":
            mgr.reset_account(100000.)
        else:
            mgr.configure({"strategies": ["RPS强势突破"]})
        return {"date": "2026-12-11", "items": [{"code": "sz.000001"}]}
    monkeypatch.setattr(pt, "select_good_stocks", scan)
    result = mgr.refresh_picks(live=False)
    assert not result["items"] and result["stale"]
    assert "已改变" in result["summary"]
    assert mgr._last_picks is None and mgr._picks_key is None


def test_drawing_failure_and_reported_divergence_do_not_pass_risk_filter(monkeypatch):
    frame = pd.DataFrame({"date": pd.bdate_range("2026-01-01", periods=60), "open": 10., "close": 10.,
                          "high": 10.5, "low": 9.5, "volume": 1e6})
    monkeypatch.setattr(pt.patterns, "analyze_kline", lambda *a, **kw: {"volume": {"divergence": "bearish"}})
    assert pt._evaluate_drawing_context(frame, 10., 5.)["reject_reason"] == "近期出现顶背离"
    def fail(*a, **kw):
        raise ValueError("invalid series")
    monkeypatch.setattr(pt.patterns, "analyze_kline", fail)
    assert pt._evaluate_drawing_context(frame, 10., 5.)["reject"]


def test_metrics_without_losses_does_not_invent_profit_ratio():
    metrics = pt._compute_metrics(100., 110., [], [{"action": "SELL", "pnl": 10., "fee": 0.}])
    assert metrics["win_rate"] == 100. and metrics["profit_factor"] is None
    metrics = pt._compute_metrics(100., 0., [{"total_equity": 0.}],
                                  [{"action": "SELL", "pnl": pnl} for pnl in (10., -10., 0.)])
    assert metrics["max_drawdown_pct"] == 100. and metrics["profit_factor"] == 1.
    assert metrics["closed_trades"] == 3 and metrics["win_rate"] == 33.3


def test_pick_scores_keep_raw_points_and_explain_every_component(paper_db, monkeypatch):
    dates = _seed_synthetic_market()
    cfg = pt._normalize_config({"min_amount_yi": .1})
    rows = []
    for code, price, amount in [("sh.600519", 10., 100.), ("sz.002361", 11., 3.), ("sh.600036", 12., 20.)]:
        with db.connect() as conn:
            conn.execute("UPDATE daily SET amount=? WHERE code=? AND date=?", (amount * 1e8, code, dates[-1]))
        for strategy in ["2560战法", "阻力位突破策略"]:
            rows.append({"代码": code, "名称": "测试", "收盘": price, "涨跌幅%": 3., "换手率%": 4.,
                         "成交额(亿)": amount, "策略": strategy, "信号说明": "测试信号"})
    monkeypatch.setattr(pt.engine, "screen", lambda *a, **kw: (pd.DataFrame(rows), {}))
    monkeypatch.setattr(pt, "_evaluate_drawing_context", lambda df, price, pct: {
        "reject": False, "score_delta": {10.: 35., 11.: 60., 12.: 50.}[price], "tags": [],
        "support": None, "resistance": None, "stop_loss": price * .95, "take_profit": None, "note": "测试"})
    result = pt.select_good_stocks(cfg=cfg, live=False)
    assert {item["code"]: item["score"] for item in result["items"]} == {"sz.002361": 128., "sh.600036": 118., "sh.600519": 103.}
    assert result["items"] == sorted(result["items"], key=pt._pick_sort_key)
    assert result["score_version"] == "paper-rules-v2"
    for rank, item in enumerate(result["items"], 1):
        assert item["rank"] == rank
        assert item["score"] == sum(p["value"] for p in item["score_components"])
        assert item["quote_source"] == "本地日线"
    tied = [dict(code=code, score=110., strategies=["a"] * count, amount_yi=amount)
            for code, count, amount in [("sz.002361", 2, 3.00001), ("sh.600519", 2, 3.),
                                         ("sh.600036", 1, 999.), ("sh.600001", 2, 3.00001)]]
    assert [x["code"] for x in sorted(tied, key=pt._pick_sort_key)] == ["sh.600001", "sz.002361", "sh.600519", "sh.600036"]
    assert result["ranking_rule"] == pt.PICK_RANKING_RULE
    policy_tied = [dict(code=code, score=points, strategies=["a"], amount_yi=1., decision=dict(allowed=allowed, strength=strength))
                   for code, points, allowed, strength in [("sh.600003", 999, False, 100), ("sh.600002", 999, True, 2),
                                                           ("sh.600001", 1, True, 3), ("sh.600000", 99, True, 3)]]
    assert [x["code"] for x in sorted(policy_tied, key=pt._pick_sort_key)] == ["sh.600002", "sh.600003", "sh.600000", "sh.600001"]


@pytest.mark.parametrize("stale_first, expected", [(False, "sh.600519"), (True, "sz.002361")])
def test_cycle_uses_shared_ranking_fresh_execution_quote_and_saves_audit(paper_db, monkeypatch, stale_first, expected):
    now = datetime(2026, 12, 10, 10, 0, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    pt.save_config({"max_positions": 1, "slippage_bps": 0., "min_score": 100})
    mgr = pt.get_manager()
    monkeypatch.setattr(pt, "_buy_approval", _ledger_approval)
    items = [dict(code=code, name=code, price=10., score=score, strategies=["a", "b"], amount_yi=amount,
                  strategy_main="a", reason="测试信号", stop_loss=9., take_profit=None, draw_note="",
                  signal_date="2026-12-09", score_components=[{"label": "测试规则", "value": score}],
                  decision=dict(allowed=True, strength=strength))
             for code, score, amount, strength in [("sh.600519", 110., 100., 2), ("sz.002361", 110., 3., 3),
                                                   ("sh.600001", 99., 999., 999)]]
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"date": "2026-12-09", "items": items})
    def quotes(codes, live=True):
        return {code: {"price": 12., "pctChg": 2., "date": "2026-12-10", "limit_up": 13., "limit_down": 10.,
                       "source": "腾讯行情", "quote_ts": "20261210095000" if stale_first and code == "sh.600519" else "20261210100000",
                       "tradable": True} for code in codes}
    monkeypatch.setattr(mgr, "_latest_prices_for", quotes)
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    mgr.run_cycle(manual=True)
    trade, = db.paper_trades_load()
    assert trade["code"] == expected and trade["price"] == 12.
    assert "手动运行" in trade["reason"] and "报价腾讯行情 20261210100000" in trade["reason"]
    assert ("候选#2" if stale_first else "候选#1") in trade["reason"]
    assert "积分明细：测试规则+" in trade["reason"] and pt.PICK_RANKING_RULE in trade["reason"]


@pytest.mark.parametrize("hour, minute", [(9, 20), (11, 30), (12, 0), (14, 57), (17, 31)])
def test_noncontinuous_session_never_records_paper_fills(paper_db, monkeypatch, hour, minute):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, hour, minute, tzinfo=pt._CHINA_TZ))
    mgr = pt.get_manager()
    def must_not_fetch(*a, **kw):
        raise AssertionError("Out-of-session action must stop before fetching or trading")
    monkeypatch.setattr(mgr, "_latest_prices_for", must_not_fetch)
    assert not mgr.manual_buy("sh.600519")[0]
    assert not mgr.manual_sell("sh.600519")[0]
    assert mgr.run_cycle(manual=True)["actions"] == []
    assert db.paper_positions_load() == [] and db.paper_trades_load() == []


@pytest.mark.parametrize("patch", [{"source": "本地日线"}, {"quote_ts": "20261210095000"},
                                   {"quote_ts": "20261210095944"},
                                   {"quote_ts": "20261210100001"}, {"date": "2026-12-09"},
                                   {"quote_ts": None}, {"tradable": False}, {"price": float("nan")}])
def test_unverified_quotes_cannot_buy_or_liquidate_positions(paper_db, monkeypatch, patch):
    pt.save_config({"enabled": True})
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, 0, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    mgr = pt.get_manager()
    quote = dict(price=10., pctChg=2., date="2026-12-10", source="腾讯行情", quote_ts="20261210100000", tradable=True)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {code: dict(quote) for code in codes})
    pos = dict(code="sh.600519", name="已有持仓", shares=100, cost_price=10., buy_fee=5.01, buy_date="2026-12-09",
               high_water=10., stop_loss=9.5, take_profit=12.)
    trade = dict(trade_date="2026-12-09", trade_time="10:00:00", code=pos["code"], name=pos["name"], price=10.,
                 shares=100, amount=1000., fee=5.01)
    db.paper_account_get()
    db.paper_execute_buy(pos, trade, 98994.99)
    before_cash = db.paper_account_get()["cash"]
    quote.update({"price": 8., **patch})
    assert not mgr.manual_buy("sz.002361")[0]
    assert not mgr.manual_sell("sh.600519")[0]
    mgr.run_cycle(allow_buy=False)
    assert len(db.paper_positions_load()) == 1
    assert len(db.paper_trades_load()) == 1
    assert db.paper_account_get()["cash"] == before_cash


@pytest.mark.parametrize("clock, stamp", [("09:30:01", "092959"), ("13:00:01", "125959")])
def test_execution_rejects_fresh_tick_from_outside_session(clock, stamp):
    now = datetime.fromisoformat(f"2026-12-10T{clock}+08:00")
    q = dict(source="腾讯行情", date="2026-12-10", quote_ts="20261210" + stamp,
             price=10., pctChg=0., tradable=True)
    assert pt._execution_quote_error(q, now)
    assert not pt._execution_quote_error(dict(q, quote_ts=now.strftime("%Y%m%d%H%M%S")), now)


@pytest.mark.parametrize("age, allowed", [(-1, False), (0, True), (15, True), (16, False), (120, False)])
def test_execution_quote_must_be_within_fifteen_seconds(age, allowed):
    now = datetime.fromisoformat("2026-12-10T10:00:00+08:00")
    q = dict(source="腾讯行情", date="2026-12-10",
             quote_ts=(now - pt.timedelta(seconds=age)).strftime("%Y%m%d%H%M%S"),
             price=10., pctChg=0., tradable=True)
    assert (not pt._execution_quote_error(q, now)) is allowed


def test_intraday_fill_must_follow_the_signal_quote(paper_db, monkeypatch):
    now = datetime.fromisoformat("2026-12-10T10:00:05+08:00")
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    with db.connect() as conn:
        conn.execute("INSERT INTO daily(code,date,close) VALUES ('sh.600001','2026-12-09',10)")
    item = dict(code="sh.600001", name="测试", analysis_mode="intraday", history_date="2026-12-09",
                signal_date="2026-12-10", signal_ts="20261210100003", price=10.)
    q = dict(price=10., prev_close=10., pctChg=0., date="2026-12-10", source="腾讯行情",
             quote_ts=item["signal_ts"], tradable=True, is_st=False, limit_up=11., limit_down=9.)
    def allowed(**patch):
        return pt._buy_approval(item, {**q, **patch}, pt.DEFAULT_CONFIG, 100000., [])["allowed"]
    assert allowed() and allowed(quote_ts="20261210100004", price=10.1)
    assert not allowed(quote_ts="20261210100002")
    assert not allowed(price=10.1)


@pytest.mark.parametrize("signal_age, allowed", [(120, True), (121, False)])
def test_analysis_age_is_separate_from_fresh_execution_quote(paper_db, monkeypatch, signal_age, allowed):
    now = datetime.fromisoformat("2026-12-10T10:00:00+08:00")
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    with db.connect() as conn:
        conn.execute("INSERT INTO daily(code,date,close) VALUES ('sh.600001','2026-12-09',10)")
    item = dict(code="sh.600001", name="测试", price=10., analysis_mode="intraday",
                history_date="2026-12-09", signal_date="2026-12-10",
                signal_ts=(now - pt.timedelta(seconds=signal_age)).strftime("%Y%m%d%H%M%S"))
    q = dict(price=10., prev_close=10., pctChg=0., date="2026-12-10", source="腾讯行情",
             quote_ts=now.strftime("%Y%m%d%H%M%S"), tradable=True, is_st=False, limit_up=11., limit_down=9.)
    assert pt._buy_approval(item, q, pt.get_config(), 100000., [])["allowed"] is allowed


@pytest.mark.parametrize("patch", [{"code": "sz.000002"}, {"pctChg": 8.}, {"close": 10.005}, {"low": 10.1}])
def test_invalid_live_price_never_reaches_valuation_or_fills(paper_db, monkeypatch, patch):
    code = "sh.600001"
    now = datetime.fromisoformat("2026-12-10T10:00:05+08:00")
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    snap = dict(code=code, date="2026-12-10", quote_ts="20261210100005", prev_close=10.,
                open=10., low=9.95, high=10.2, close=10., pctChg=0., volume=1000., limit_up=11., limit_down=9.)
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **k: {code: snap})
    assert pt.get_manager()._latest_prices_for([code])[code]["price"] == 10.
    snap.update(patch)
    assert not pt.get_manager()._latest_prices_for([code])


def test_near_limit_prices_are_allowed_and_simulated_slippage_is_capped(paper_db):
    cfg = pt.get_config()
    for price in (10.77, 10.78, 10.99, 11.):
        plan = pt._size_buy(price, cfg, 100000., [], limit_up=11., limit_down=9.)
        assert plan["allowed"] and plan["entry_price"] <= 11.
        assert plan["amount"] == round(plan["shares"] * plan["entry_price"], 2)
    for price, upper, lower in [(11.01, 11., 9.), (8.99, 11., 9.), (10., None, 9.),
                                (True, 11., 9.), (float("nan"), 11., 9.), (10., 9., 11.)]:
        assert not pt._size_buy(price, cfg, 100000., [], limit_up=upper, limit_down=lower)["allowed"]
    plan = pt._size_buy(11., cfg, 100000., [], limit_up=11., limit_down=9.)
    assert plan["entry_price"] == 11.


def test_atomic_ledger_rejects_duplicate_fills_and_stale_balances(paper_db):
    db.paper_account_get()
    def buy(code):
        pos = dict(code=code, name="测试", shares=100, cost_price=10., buy_fee=5.01,
                   buy_date="2026-12-09", high_water=10.)
        trade = dict(code=code, name="测试", shares=100, price=10., amount=1000., fee=5.01,
                     trade_date="2026-12-09", trade_time="10:00:00")
        return pos, trade
    def submit(code):
        try:
            db.paper_execute_buy(*buy(code), 98994.99)
            return True
        except ValueError:
            return False
    with ThreadPoolExecutor(max_workers=2) as pool:
        assert sorted(pool.map(submit, ["sh.600001", "sz.000001"])) == [False, True]
    held, = db.paper_positions_load()
    assert not submit(held["code"])
    assert db.paper_account_get()["cash"] == 98994.99 and len(db.paper_trades_load()) == 1
    sell = dict(code=held["code"], name="测试", shares=100, price=11., amount=1100., fee=5.56,
                pnl=89.43, pnl_pct=8.9, trade_date="2026-12-10", trade_time="10:00:00")
    with pytest.raises(ValueError, match="资金"):
        db.paper_execute_sell(held["code"], sell, 100000.)
    assert db.paper_positions_load() and len(db.paper_trades_load()) == 1
    with pytest.raises(ValueError, match="费率"):
        db.paper_execute_sell(held["code"], dict(sell, fee=5.55), 100089.44)
    with pytest.raises(ValueError, match="净盈亏"):
        db.paper_execute_sell(held["code"], dict(sell, pnl=89.44), 100089.43)
    db.paper_execute_sell(held["code"], sell, 100089.43)
    with pytest.raises(ValueError, match="不存在"):
        db.paper_execute_sell(held["code"], sell, 101183.87)
    assert not db.paper_positions_load() and len(db.paper_trades_load()) == 2
    assert db.paper_account_get()["cash"] == 100089.43

    pos, trade = buy(held["code"])
    pos["buy_date"] = trade["trade_date"] = "2026-12-10"
    with pytest.raises(ValueError, match="今日已卖出"):
        db.paper_execute_buy(pos, trade, 99084.42)
    assert not db.paper_positions_load() and len(db.paper_trades_load()) == 2
    assert db.paper_account_get()["cash"] == 100089.43
    pos["buy_date"] = trade["trade_date"] = "2026-12-11"
    db.paper_execute_buy(pos, trade, 99084.42)
    assert len(db.paper_positions_load()) == 1 and len(db.paper_trades_load()) == 3


@pytest.mark.parametrize("order_path", ["manual", "auto"])
@pytest.mark.parametrize("code", ["sh.600001", "sh.688001"])
def test_sell_slippage_respects_one_cent_tick_and_lower_limit(paper_db, monkeypatch, order_path, code):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    cfg = pt.save_config({"slippage_bps": 100., "enabled": True})
    db.paper_account_get()
    pos = dict(code=code, name="测试", shares=100, cost_price=10., buy_fee=5.01,
               buy_date="2026-12-09", high_water=10., stop_loss=9.5)
    trade = dict(code=pos["code"], name="测试", shares=100, price=10., amount=1000., fee=5.01,
                 trade_date=pos["buy_date"], trade_time="10:00:00")
    db.paper_execute_buy(pos, trade, 98994.99)
    mgr = pt.get_manager()
    quote = dict(price=9.01, pctChg=-9.9, date="2026-12-10", source="腾讯行情", quote_ts="20261210100000",
                 tradable=True, limit_up=11., limit_down=9.)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(quote) for c in codes})
    if order_path == "manual":
        assert mgr.manual_sell(pos["code"])[0]
    else:
        mgr.run_cycle(allow_buy=False)
    sold = db.paper_trades_load()[0]
    assert sold["action"] == "SELL" and sold["price"] == 9. and sold["amount"] == 900.
    assert sold["fee"] == pt.calc_sell_fee(900., cfg)
    assert pt._slippage_price(10., 5.) == 10.01
    assert pt._slippage_price(10., -5.) == 10.


def test_state_metrics_use_complete_history_but_response_stays_bounded(paper_db, monkeypatch):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    db.paper_account_get()
    with db.connect() as conn:
        conn.executemany("INSERT INTO paper_trades(trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct) "
                         "VALUES ('2026-12-09','10:00:00','SELL','sh.600001','测试',10,100,1000,.01,1,.1)", [()] * 220)
        conn.executemany("INSERT INTO paper_equity(day,cash,market_value,total_equity,return_pct,positions_cnt) VALUES (?,?,0,?,0,0)",
                         [(day.strftime("%Y-%m-%d"), value, value)
                          for i, day in enumerate(pd.bdate_range(end="2026-12-09", periods=400))
                          for value in [200000. if i == 0 else 100000.]])
    state = pt.get_manager().get_state(False)
    assert len(state["trades"]) == 200 and len(state["equity"]) == 365
    assert state["metrics"]["realized_pnl"] == 220.
    assert state["metrics"]["closed_trades"] == 220 and state["metrics"]["total_fees"] == 2.2
    assert state["metrics"]["max_drawdown_pct"] == 50. and state["risk"]["drawdown_pct"] == 50.
    original = db.paper_trades_load
    reads = []
    def load(limit=200, **kwargs):
        reads.append(limit)
        return original(limit, **kwargs)
    monkeypatch.setattr(db, "paper_trades_load", load)
    with monkeypatch.context() as cache_hit:
        cache_hit.setattr(pt, "_trade_metrics", lambda *a: pytest.fail("recalculated unchanged trade history"))
        assert pt.get_manager().get_state(False)["metrics"]["closed_trades"] == 220
    assert reads == [200]  # Unchanged fills reuse accurate cumulative statistics.
    with db.connect() as conn:
        conn.execute("INSERT INTO paper_trades(trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct) "
                     "VALUES ('2026-12-10','10:00:00','SELL','sh.600001','测试',10,100,1000,.01,-2,-.2)")
    assert pt.get_manager().get_state(False)["metrics"]["realized_pnl"] == 218.
    assert reads[-2:] == [200, None]
    db.paper_account_reset()
    assert pt.get_manager().get_state(False)["metrics"]["closed_trades"] == 0


def test_holding_days_use_observed_market_sessions_not_weekdays(paper_db):
    with db.connect() as conn:
        conn.executemany("INSERT INTO daily(code,date,close) VALUES ('sh.600001',?,10)",
                         [(day,) for day in ("2026-09-30", "2026-10-09", "2026-10-12")])
    assert pt._count_trade_days_between("2026-09-30", "2026-10-08") == 0
    assert pt._count_trade_days_between("2026-09-30", "2026-10-09") == 1
    assert pt._count_trade_days_between("2026-09-30", "2026-10-11") == 1
    assert pt._count_trade_days_between("2026-09-30", "2026-10-13", current_session=True) == 3
    assert pt._count_trade_days_between("2026-10-13", "2026-10-13", current_session=True) == 0


def test_cycle_stale_quotes_preserve_prior_equity_and_empty_account_records_today(paper_db, monkeypatch):
    pt.save_config({"enabled": True})
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {"price": 3500., "date": "2026-12-09"})
    db.paper_account_get()
    pos = dict(code="sh.600001", name="测试", shares=100, cost_price=10., buy_fee=5.01,
               buy_date="2026-12-09", high_water=10.)
    trade = dict(code=pos["code"], name="测试", shares=100, price=10., amount=1000., fee=5.01,
                 trade_date=pos["buy_date"], trade_time="10:00:00")
    db.paper_execute_buy(pos, trade, 98994.99)
    db.paper_equity_upsert("2026-12-09", 98994.99, 1200., 100194.99, .19, 1, 3400.)
    before = db.paper_equity_load()
    mgr = pt.get_manager()
    quote = dict(price=10., pctChg=0., date="2026-12-09", source="本地日线", quote_ts=None, tradable=False)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(quote) for c in codes})
    result = mgr.run_cycle(allow_buy=False)
    assert db.paper_equity_load() == before and "不保存净值" in result["message"]
    quote.update(date="2026-12-10", source="腾讯行情", quote_ts="20261210100000", tradable=True, limit_up=11., limit_down=9.)
    mgr.run_cycle(allow_buy=False)
    assert db.paper_equity_load()[0] == before[0]
    today = db.paper_equity_load()[-1]
    assert today["day"] == "2026-12-10" and today["benchmark_close"] is None
    db.paper_account_reset()
    mgr.run_cycle(allow_buy=False)
    assert db.paper_equity_load()[-1]["day"] == "2026-12-10"
    assert db.paper_equity_load()[-1]["total_equity"] == 100000.


def test_all_equity_writes_require_fresh_matching_remaining_valuations(paper_db, monkeypatch):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    mgr = pt.get_manager()
    pos = {"code": "sh.600001", "shares": 100}
    quote = dict(price=10., pctChg=0., date="2026-12-10", source="腾讯行情", quote_ts="20261210100000", tradable=True)
    def record(q, price=10., day="2026-12-10"):
        return mgr._record_equity_snapshot(100000., [(pos, price)], 100000., day, q)
    assert not record({})
    assert not record({pos["code"]: dict(quote, source="本地日线", date="2026-12-09")})
    assert not record({pos["code"]: quote}, price=9.)
    assert not record({pos["code"]: quote}, day="2026-12-09")
    assert db.paper_equity_load() == []
    assert record({pos["code"]: quote})
    assert db.paper_equity_load()[-1]["total_equity"] == 101000.
    # A cash-only remainder after selling needs no stock-price estimate.
    assert mgr._record_equity_snapshot(100000., [], 100000., "2026-12-10", {})


@pytest.mark.parametrize("channel", [None, "pushplus", "serverchan"])
def test_sell_with_stale_other_position_never_saves_or_notifies_estimated_equity(paper_db, monkeypatch, channel):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    mgr = pt.get_manager()
    db.paper_account_get()
    cash = 100000.
    for code in ("sh.600001", "sz.000001"):
        pos = dict(code=code, name="fixture", shares=100, cost_price=10., buy_fee=5.01,
                   buy_date="2026-12-09", high_water=10., stop_loss=9.5)
        trade = dict(code=code, name="fixture", shares=100, price=10., amount=1000., fee=5.01,
                     trade_date=pos["buy_date"], trade_time="10:00:00")
        cash = round(cash - 1005.01, 2)
        db.paper_execute_buy(pos, trade, cash)
    quotes = {"sh.600001": dict(price=9.4, pctChg=-6., date="2026-12-10", source="腾讯行情",
                               quote_ts="20261210100000", tradable=True, limit_up=11., limit_down=9.),
              "sz.000001": dict(price=10., pctChg=0., date="2026-12-09", source="本地日线", tradable=False)}
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: quotes)
    notices = []
    monkeypatch.setattr(mgr, "_dispatch_notify_async", lambda title, body, cfg: notices.append(body))
    if channel:
        pt.save_config({"notify_channel": channel})
        mgr.run_cycle(manual=True, allow_buy=False)
        assert "持仓估值待核验" in notices[0] and "可用现金" in notices[0]
        assert "总资产" not in notices[0] and "仓位" not in notices[0]
    else:
        assert mgr.manual_sell("sh.600001")[0]
    assert db.paper_equity_load() == []
    assert [p["code"] for p in db.paper_positions_load()] == ["sz.000001"]


def test_position_sizing_uses_config_cash_fees_and_existing_exit_settings():
    cfg = pt._normalize_config({"slippage_bps": 0.})
    def size(cash, remaining=(), settings=None, **kw):
        return pt._size_buy(10., settings or cfg, cash, remaining, limit_up=11., limit_down=9., **kw)
    plan = size(100000.)
    assert plan["allowed"] and plan["shares"] == 1900
    assert plan["amount"] + plan["fee"] <= 20000.
    assert plan["stop_loss"] == 9.5 and plan["take_profit"] is None
    # A small account can buy a lot, without a fixed ATR/RR threshold.
    assert size(10000.)["allowed"] and size(10000.)["shares"] == 100
    assert not size(100.)["allowed"]
    held = [(dict(shares=5000, stop_loss=1.), 10.)]
    assert size(50000., held)["shares"] == 1900  # No fixed 60% total or 2% planned-risk cap.
    large = size(100000., settings=dict(cfg, max_pos_pct=80.))
    assert large["shares"] == 7900 and large["amount"] + large["fee"] <= 80000.
    available = size(1010., held, settings=dict(cfg, max_pos_pct=100.))
    assert available["shares"] == 100 and available["amount"] + available["fee"] <= 1010.
    exits = size(100000., stop_loss=9.7, take_profit=11.2)
    assert exits["stop_loss"] == 9.7 and exits["take_profit"] == 11.2
    fallback = size(100000., stop_loss=10.1, take_profit=9.)
    assert fallback["stop_loss"] == 9.5 and fallback["take_profit"] is None
    for cash, positions in [(-1., []), (float("nan"), []), (float("inf"), []),
                            (100000., [(dict(shares=100), float("nan"))]),
                            (100000., [(dict(shares=-100), 10.)])]:
        denied = size(cash, positions)
        assert not denied["allowed"]
        json.dumps(denied, allow_nan=False)


def test_star_board_new_entries_require_200_shares_and_cap_single_order():
    cfg = pt._normalize_config({"slippage_bps": 0., "max_pos_pct": 100.})
    def size(cash, code):
        return pt._size_buy(10., cfg, cash, [], limit_up=12., limit_down=8., code=code)
    for code in ("sh.688001", "sh.689009"):
        assert not size(1010., code)["allowed"]
        assert "200股" in size(1010., code)["reasons"][0]
        assert not size(2000., code)["allowed"]  # Commission is part of the minimum budget.
        assert size(2010., code)["shares"] == 200
        assert size(1e8, code)["shares"] == 100000
    for code in ("sh.600001", "sz.000001", "sz.300001", "bj.920001"):
        assert size(1010., code)["shares"] == 100
        assert size(1e8, code)["shares"] == 100000


def test_account_loss_and_legacy_locks_are_informational(paper_db, monkeypatch):
    cfg = pt.get_config()
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    db.paper_equity_upsert("2026-12-09", 110000., 0., 110000., 10., 0, None)
    for raw in ('{"reason":"旧版紧急锁"}', "broken", "[]", "null", "{}", '{"reason":123}'):
        db._setting_set("paper_risk_lock", raw)
        db._setting_set("paper_risk_tracking", "broken")
        state = pt._account_risk(cfg, 100000., [])
        assert not state["locked"] and not state["latched"] and not state["account_lock_enabled"]
        assert state["daily_loss_pct"] > 2 and state["drawdown_pct"] > 6
        assert state["reasons"] == []
        assert db._setting_get("paper_risk_lock") == raw
        json.dumps(state, allow_nan=False)
    state = pt._account_risk(cfg, float("nan"), [])
    assert not state["locked"] and state["daily_loss_pct"] is None and state["exposure_pct"] is None
    json.dumps(state, allow_nan=False)


def test_legacy_lock_cannot_block_ledger_or_selling(paper_db, monkeypatch):
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 10, 10, tzinfo=pt._CHINA_TZ))
    mgr = pt.get_manager()
    pos = dict(code="sh.600001", name="既有持仓", shares=100, cost_price=10., buy_fee=5.01,
               buy_date="2026-12-09", high_water=10., stop_loss=9.5, take_profit=12.)
    trade = dict(trade_date="2026-12-09", trade_time="10:00:00", code=pos["code"], name=pos["name"],
                 price=10., shares=100, amount=1000., fee=5.01)
    db.paper_account_get()
    db._setting_set("paper_risk_lock", json.dumps({"reason": "旧版紧急锁"}))
    db.paper_execute_buy(pos, trade, 98994.99)
    assert len(db.paper_trades_load()) == 1 and db.paper_account_get()["cash"] == 98994.99
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {code: dict(price=10., pctChg=0.,
                        date="2026-12-10", source="腾讯行情", quote_ts="20261210100000", tradable=True,
                        limit_up=11., limit_down=9.) for code in codes})
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    assert mgr.manual_sell(pos["code"])[0]
    assert not db.paper_positions_load() and len(db.paper_trades_load()) == 2
    assert not mgr.get_state(False)["risk"]["locked"]


@pytest.mark.parametrize("order_path", ["manual", "auto"])
@pytest.mark.parametrize("market", ["small", "weak"])
def test_paper_orders_validate_data_without_global_locks(paper_db, monkeypatch, order_path, market):
    dates = _seed_policy_market(62, count=1 if market == "small" else 101, weak_background=market == "weak")
    next_day = (pd.Timestamp(dates[-1]) + pd.offsets.BDay()).strftime("%Y-%m-%d")
    now = datetime.fromisoformat(next_day + "T10:00:00").replace(tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    cfg = pt.save_config({"use_drawing_filter": False, "max_positions": 1, "min_score": 0, "max_pos_pct": 80.})
    frame = pt.engine.load_market_arrays(dates[0], dates[-1], *db._cache_version())["sh.600001"]
    close = float(frame[4][-1])
    item = dict(code="sh.600001", name="服务端核查", signal_date=dates[-1],
                strategy_main="2560战法", score=1., reason="服务端原因", strategies=["2560战法"], amount_yi=2., draw_note="")
    q = dict(price=close, prev_close=close, pctChg=0., date=next_day, source="腾讯行情",
             quote_ts=now.strftime("%Y%m%d%H%M%S"), tradable=True, is_st=False, name=item["name"],
             limit_up=round(close*1.1, 2), limit_down=round(close*.9, 2))
    monkeypatch.setattr(pt, "run_backtest", lambda *a, **kw: pytest.fail("买入不得隐式运行历史检验"))
    db.paper_account_get()
    with db.connect() as conn:
        conn.execute("UPDATE paper_account SET cash=92000 WHERE id=1")
    db._setting_set("paper_risk_lock", json.dumps({"reason": "旧版紧急锁"}))
    db._setting_set("paper_risk_tracking", "broken")
    account = pt._account_risk(cfg, 92000., [])
    assert account["daily_loss_pct"] >= 8 and account["drawdown_pct"] >= 8 and not account["locked"]
    plan = pt._buy_approval(item, q, cfg, 92000., [])
    assert plan["allowed"], plan
    for price in (q["limit_up"], q["limit_up"]*.98):
        assert pt._buy_approval(item, {**q, "price": price}, cfg, 100000., [])["allowed"]
    for patch in ({"limit_up": None}, {"price": q["limit_up"]+.01},
                  {"prev_close": close*1.05}, {"quote_ts": "20000101100000"}, {"is_st": True},
                  {"is_st": None}, {"name": "*ST新风险警示"}, {"name": "退市整理"}):
        denied = pt._buy_approval(item, {**q, **patch}, cfg, 100000., [])
        assert not denied["allowed"], patch
    assert pt._buy_approval(item, {**q, "is_st": True, "name": "ST测试"}, dict(cfg, exclude_st=False), 100000., [])["allowed"]
    assert not pt._buy_approval({**item, "signal_date": dates[-2]}, q, cfg, 100000., [])["allowed"]
    assert not pt._buy_approval({**item, "data_revision": "stale"}, q, cfg, 100000., [])["allowed"]
    assert pt._buy_approval({**item, "fundamental_status": "not_checked"}, q, cfg, 100000., [])["allowed"]
    assert not pt._buy_approval(None, q, cfg, 100000., [])["allowed"]
    for cash in (-1., float("nan"), float("inf")):
        assert not pt._buy_approval(item, q, cfg, cash, [])["allowed"]
    mgr = pt.get_manager()
    picks = dict(items=[item], validation=dict(passed=False, version="old", reasons=["样本不足"]), date=dates[-1])
    monkeypatch.setattr(mgr, "refresh_picks", lambda **kw: picks)
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: picks)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {code: dict(q) for code in codes})
    monkeypatch.setattr(mgr, "_dispatch_notify_async", lambda *a, **kw: None)
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})
    assert not mgr.manual_buy("sh.600002", score=99999, stop_loss=close-.01)[0]
    assert not db.paper_trades_load()
    if order_path == "manual":
        assert mgr.manual_buy(item["code"], name="伪造名称", strategy="伪造策略", score=99999, stop_loss=close-.01)[0]
    else:
        pt.save_config({"enabled": True})
        result = mgr.run_cycle()
        assert any("买入" in action for action in result["actions"]), result
    pos, = db.paper_positions_load()
    assert pos["name"] == item["name"] and pos["score"] == 1. and pos["stop_loss"] == plan["stop_loss"]
    assert pos["shares"] == plan["shares"] and pos["shares"]*pos["cost_price"] > 60000.
    assert pt.PICK_RANKING_RULE in pos["buy_reason"] and "算法批准" not in pos["buy_reason"]
    assert len(db.paper_trades_load()) == 1
    state = mgr.get_state(False)
    assert state["risk"]["algorithm_enabled"] is False and state["risk"]["version"] == pt.EXECUTION_VERSION
    assert "validation" not in state and "limits" not in state["risk"]
    assert state["risk"]["real_trading_locked"] and not state["risk"]["broker_connected"]
    assert state["risk"]["account_lock_enabled"] is False
    assert state["risk"]["market_filter_enabled"] is False
    assert state["risk"]["fundamental_filter_enabled"] is False
    assert state["risk"]["near_limit_filter_enabled"] is False
    assert state["risk"]["limit_up_mode"] == "paper_simulation"
    assert not state["risk"]["locked"] and not state["risk"]["latched"]


def test_reset_and_configuration_wait_for_inflight_trades(paper_db):
    mgr = pt.get_manager()
    db.paper_account_get()
    for operation in (lambda: mgr.configure({"initial_cash": 200000.}), lambda: mgr.reset_account(300000.)):
        started = threading.Event()
        def change_account():
            started.set()
            return operation()
        before = db.paper_account_get()
        with ThreadPoolExecutor(max_workers=1) as pool:
            with mgr._lock:
                future = pool.submit(change_account)
                assert started.wait(1)
                with pytest.raises(TimeoutError):
                    future.result(timeout=.2)
                assert db.paper_account_get() == before
            future.result(timeout=5)
    assert db.paper_account_get()["initial_cash"] == 300000.


@pytest.mark.parametrize("change", ["strategies", "reset"])
def test_manual_buy_rejects_candidate_if_settings_change_during_scan(paper_db, monkeypatch, change):
    mgr = pt.get_manager()
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 11, 10, tzinfo=pt._CHINA_TZ))
    def picks(**kw):
        if change == "reset":
            mgr.reset_account(100000.)
        else:
            mgr.configure({"strategies": ["RPS强势突破"]})
        return {"items": [{"code": "sz.000001"}]}
    monkeypatch.setattr(mgr, "refresh_picks", picks)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda *a, **kw: pytest.fail("old candidate reached execution"))
    ok, message = mgr.manual_buy("sz.000001")
    assert not ok and "已改变" in message
    assert not db.paper_positions_load() and not db.paper_trades_load()


def test_live_position_refresh_revalues_one_snapshot_without_writing(paper_db, monkeypatch):
    now = datetime(2026, 12, 11, 14, 0, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    monkeypatch.setattr(pt.time, "monotonic", lambda: now.timestamp())
    db.paper_account_get()
    pos = dict(code="sh.600519", name="测试持仓", shares=100, cost_price=10., buy_fee=5.01,
               buy_date="2026-12-10", high_water=10., stop_loss=9., take_profit=12.)
    trade = dict(trade_date="2026-12-10", trade_time="10:00:00", code=pos["code"], name=pos["name"],
                 price=10., shares=100, amount=1000., fee=5.01)
    db.paper_execute_buy(pos, trade, 98994.99)
    db.paper_equity_upsert("2026-12-10", 98994.99, 1000., 99994.99, -.01, 1)
    db.paper_equity_upsert("2026-12-11", 98994.99, 1100., 100094.99, .09, 1)
    before = (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load(), db.paper_equity_load())
    mgr = pt.get_manager()
    quote = dict(price=11., pctChg=10., date="2026-12-11", source="腾讯行情", quote_ts="20261211140000", tradable=True)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {pos["code"]: dict(quote)})
    monkeypatch.setattr(mgr, "run_cycle", lambda *a, **kw: pytest.fail("行情刷新不能执行交易"))
    monkeypatch.setattr(mgr, "_dispatch_notify_async", lambda *a, **kw: pytest.fail("行情刷新不能推送交易"))
    # A background cycle may hold this lock during network I/O; the read path must stay responsive.
    with ThreadPoolExecutor(max_workers=1) as pool:
        with mgr._lock:
            first = pool.submit(mgr.get_state).result(timeout=3)
    quote.update(price=10.5, pctChg=5., quote_ts="20261211140005")
    now += pt.timedelta(seconds=5)
    second = mgr.get_state()
    for state, price in [(first, 11.), (second, 10.5)]:
        p, = state["positions"]
        assert p["sellable"] and p["hold_days"] == 1
        assert p["current_price"] == price and p["market_value"] == price * 100
        assert p["unrealized_pnl"] == round(price * 100 - 1005.01, 2)
        assert p["quote_status"] == "live" and p["quote_source"] == "腾讯行情"
        assert state["metrics"]["total_equity"] == round(98994.99 + price * 100, 2)
        assert state["equity"][-1]["total_equity"] == state["metrics"]["total_equity"]
        assert state["equity"][-1]["return_pct"] == state["metrics"]["total_return_pct"]
        assert state["quotes"]["live_count"] == 1
    assert second["quotes"]["updated_at"] == "2026-12-11 14:00:05"
    # Stale, daily and missing data must not acquire a fresh timestamp or a fictitious 0% daily change.
    now += pt.timedelta(minutes=3)
    assert mgr.get_state()["positions"][0]["quote_status"] == "delayed"
    quote.update(source="本地日线", quote_ts=None, price=10.2)
    now += pt.timedelta(seconds=1)
    interrupted = mgr.get_state()
    assert interrupted["quotes"]["delayed_count"] == 1
    assert interrupted["positions"][0]["current_price"] == 10.5
    assert "更新中断" in interrupted["positions"][0]["quote_label"]
    mgr._valuation_cache = ((), 0., {})
    assert mgr.get_state()["quotes"]["estimated_count"] == 1
    quote.update(source="腾讯行情", quote_ts="20261211150000", price=99.)
    now += pt.timedelta(seconds=1)
    invalid = mgr.get_state()
    assert invalid["positions"][0]["current_price"] == 10.
    assert invalid["positions"][0]["quote_status"] == "invalid"
    assert invalid["positions"][0]["day_pct"] is None
    # A bad upstream timestamp cannot poison the cache and block the next valid tick.
    now += pt.timedelta(seconds=1)
    quote.update(price=10.6, quote_ts=now.strftime("%Y%m%d%H%M%S"))
    assert mgr.get_state()["positions"][0]["current_price"] == 10.6
    now += pt.timedelta(seconds=1)
    quote.update(price=9., quote_ts="20261211140000")
    regressed = mgr.get_state()["positions"][0]
    assert regressed["current_price"] == 10.6 and regressed["quote_status"] == "delayed"
    quote.update(quote_ts=regressed["quote_ts"], price=9., pctChg=-10.)
    now += pt.timedelta(seconds=1)
    conflict = mgr.get_state()["positions"][0]
    assert conflict["current_price"] == 10.6 and conflict["quote_status"] == "delayed"
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda *a, **kw: {})
    mgr._valuation_cache = ((), 0., {})
    now += pt.timedelta(seconds=1)
    missing = mgr.get_state()["positions"][0]
    assert missing["quote_status"] == "cost" and missing["quote_time"] is None and missing["day_pct"] is None
    assert not missing["sellable"] and missing["hold_days"] == 0
    assert before == (db.paper_account_get(), db.paper_positions_load(), db.paper_trades_load(), db.paper_equity_load())


@pytest.mark.parametrize("hm,tick,status", [
    ("10:00", "20261211095959", "live"),
    ("10:00", "20261211095000", "delayed"),
    ("10:00", "20261210150000", "delayed"),
    ("12:00", "20261211113000", "paused"),
    ("12:00", "20261211093000", "delayed"),
    ("12:00", "20261211115500", "delayed"),
    ("15:00", "20261211145959", "delayed"),
    ("15:01", "20261211150000", "closed"),
    ("15:01", "20261211100000", "delayed"),
    ("10:00", "20261211100100", "invalid"),
    ("10:00", "20261311100000", "invalid"),
])
def test_position_quote_time_is_not_request_time(hm, tick, status):
    now = datetime.fromisoformat(f"2026-12-11T{hm}:00+08:00")
    quote = dict(source="腾讯行情", date=f"{tick[:4]}-{tick[4:6]}-{tick[6:8]}", quote_ts=tick)
    assert pt._valuation_quote_status(quote, now)["quote_status"] == status


def test_position_refresh_reads_atomic_ledger_during_background_fill(paper_db, monkeypatch):
    db.paper_account_get()
    mgr = pt.get_manager()
    original = db.paper_positions_load
    filled = False
    def fill_between_account_and_positions(*, connection=None):
        nonlocal filled
        if not filled:
            filled = True
            pos = dict(code="sh.600519", name="并发成交", shares=100, cost_price=10., buy_fee=5.01,
                       buy_date="2026-12-10", high_water=10.)
            trade = dict(trade_date="2026-12-10", trade_time="10:00:00", code=pos["code"], name=pos["name"],
                         price=10., shares=100, amount=1000., fee=5.01)
            db.paper_execute_buy(pos, trade, 98994.99)
        return original(connection=connection)
    monkeypatch.setattr(db, "paper_positions_load", fill_between_account_and_positions)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda *a, **kw: {})
    snapshot = mgr.get_state()
    assert snapshot["metrics"]["cash"] == 100000.
    assert snapshot["positions"] == snapshot["trades"] == []
    following = mgr.get_state()
    assert following["metrics"]["cash"] == 98994.99
    assert len(following["positions"]) == len(following["trades"]) == 1
    assert following["metrics"]["total_equity"] == 99994.99


def test_load_market_arrays_superset_slice_matches_raw_query(paper_db):
    _seed_synthetic_market(days=110)
    ver = db._cache_version()
    full = pt.engine.load_market_arrays("2025-01-01", "2026-12-31", *ver)
    assert full
    any_dates = next(iter(full.values()))[0]
    sub_start, sub_end = any_dates[20], any_dates[-10]
    sliced = pt.engine.load_market_arrays(sub_start, sub_end, *ver)
    direct = pt.engine._load_market_arrays_raw(sub_start, sub_end)
    assert set(sliced.keys()) == set(direct.keys())
    for code in direct:
        assert sliced[code][0] == direct[code][0]
        for col_i in range(1, 9):
            np.testing.assert_allclose(sliced[code][col_i], direct[code][col_i], equal_nan=True)


def test_drawing_arrays_fast_path_matches_dataframe_path():
    rng = np.random.default_rng(42)
    n = 160
    dates = pd.bdate_range("2026-01-01", periods=n)
    close = 10.0 + np.cumsum(rng.normal(0.02, 0.25, n))
    close = np.maximum(close, 2.0)
    open_ = close * (1.0 + rng.normal(0.0, 0.01, n))
    high = np.maximum(open_, close) * (1.0 + rng.uniform(0.002, 0.025, n))
    low = np.minimum(open_, close) * (1.0 - rng.uniform(0.002, 0.025, n))
    vol = rng.uniform(5e5, 5e6, n)
    vol[10] = np.nan  # Exercise NaN-volume OBV parity
    df = pd.DataFrame({"date": dates, "open": open_, "high": high, "low": low, "close": close, "volume": vol})
    fast = pt._evaluate_drawing_arrays(open_, high, low, close, vol, float(close[-1]), 5.0)
    slow = pt._evaluate_drawing_context(df, float(close[-1]), 5.0)
    assert fast == slow


def test_advanced_guards_atr_sizing_partial_tp_calibration_and_regimes(paper_db, monkeypatch):
    # 1. 大盘弱势择时熔断
    cfg_mg = {**pt.DEFAULT_CONFIG, "market_guard_enabled": True, "market_min_up_ratio": 30.0, "market_max_idx_drop": 1.2}
    assert "上涨占比" in pt._check_market_guard(cfg_mg, {"up_cnt": 1000, "down_cnt": 4000})
    assert "上证跌幅" in pt._check_market_guard(cfg_mg, {"up_cnt": 3000, "down_cnt": 2000}, idx_pct=-1.5)
    assert pt._check_market_guard(cfg_mg, {"up_cnt": 3000, "down_cnt": 2000}, idx_pct=-0.3) == ""

    # 2. 账户连亏与5日回撤冷静期
    cfg_cd = {**pt.DEFAULT_CONFIG, "loss_streak_limit": 3, "week_drawdown_limit": 5.0, "cooldown_days": 2}
    trades_loss = [
        {"id": 1, "action": "SELL", "trade_date": "2026-12-08", "trade_time": "10:00:00", "pnl": -100.0},
        {"id": 2, "action": "SELL", "trade_date": "2026-12-09", "trade_time": "10:00:00", "pnl": -80.0},
        {"id": 3, "action": "SELL", "trade_date": "2026-12-10", "trade_time": "10:00:00", "pnl": -50.0},
    ]
    assert "连续 3 笔亏损" in pt._check_account_cooldown(cfg_cd, trades_loss, [], "2026-12-11", known_days=["2026-12-10", "2026-12-11"])
    assert "连续 3 笔亏损" in pt._check_account_cooldown(cfg_cd, trades_loss, [], "2026-12-14", known_days=["2026-12-10", "2026-12-11", "2026-12-14"])
    assert pt._check_account_cooldown(cfg_cd, trades_loss, [], "2026-12-15", known_days=["2026-12-10", "2026-12-11", "2026-12-14", "2026-12-15"]) == ""
    cfg_cd1 = {**cfg_cd, "cooldown_days": 1}
    assert "连续 3 笔亏损" in pt._check_account_cooldown(cfg_cd1, trades_loss, [], "2026-12-11", known_days=["2026-12-10", "2026-12-11"])
    assert pt._check_account_cooldown(cfg_cd1, trades_loss, [], "2026-12-14", known_days=["2026-12-10", "2026-12-11", "2026-12-14"]) == ""
    eq_dd = [{"total_equity": 100000.0}, {"total_equity": 94000.0}]
    assert "近5日回撤" in pt._check_account_cooldown(cfg_cd, [], eq_dd, "2026-12-14")

    # 3. 分时均价(VWAP) + 防冲高回落
    q = dict(price=10.20, high=10.60, low=10., amount=10350000, volume=1000000)
    guard = dict(vwap_guard_enabled=True, max_intraday_pullback_pct=2.)
    assert "低于分时均价" in pt._check_vwap_pullback(q, guard)
    assert "冲高回落" in pt._check_vwap_pullback(q, {"max_intraday_pullback_pct": 2.})
    assert pt._check_vwap_pullback(dict(q, price=10.50), guard) == ""
    for change in (dict(amount=None), dict(volume=0), dict(amount=1035), dict(high=None)):
        assert pt._check_vwap_pullback(dict(q, **change), guard)

    # 4. ATR 动态止损 & 以损定仓（高波动自动降仓位）
    cfg_atr = {**pt.DEFAULT_CONFIG, "max_pos_pct": 50.0, "atr_sizing_enabled": True, "atr_stop_mult": 2.0, "risk_per_trade_pct": 1.0, "slippage_bps": 0.0}
    hi_vol = pt._size_buy(10.0, cfg_atr, 100000.0, [], limit_up=11.0, limit_down=9.0, code="sh.600001", atr14=0.5)
    lo_vol = pt._size_buy(10.0, cfg_atr, 100000.0, [], limit_up=11.0, limit_down=9.0, code="sh.600001", atr14=0.15)
    assert hi_vol["allowed"] and lo_vol["allowed"] and hi_vol["shares"] < lo_vol["shares"]

    # 5. 分策略盈亏比统计
    m = pt._trade_metrics([
        {"action": "SELL", "strategy": "策略A", "pnl": 400.0, "pnl_pct": 4.0, "fee": 5.0},
        {"action": "SELL", "strategy": "策略A", "pnl": -200.0, "pnl_pct": -2.0, "fee": 5.0},
    ])
    assert m["by_strategy"][0]["profit_factor"] == 2.0 and m["by_strategy"][0]["avg_pnl_pct"] == 1.0

    # 6. 分批止盈原子事务 + 实盘成本校准
    db.paper_account_reset(50000.0)
    pos = {
        "code": "sh.600001", "name": "测试股", "shares": 1000, "cost_price": 10.0, "buy_fee": 5.10,
        "buy_date": "2026-12-10", "buy_strategy": "趋势拐点", "buy_reason": "测试",
        "stop_loss": 9.5, "take_profit": 11.5, "high_water": 10.0, "score": 80.0, "draw_note": "",
    }
    buy_tr = {"trade_date": "2026-12-10", "trade_time": "10:00:00", "code": "sh.600001", "name": "测试股",
              "price": 10.0, "shares": 1000, "amount": 10000.0, "fee": 5.10, "strategy": "趋势拐点", "reason": "测试"}
    db.paper_execute_buy(pos, buy_tr, 39994.90)

    # 实盘校准成本 10.0 -> 10.20（差额 200 元从现金扣除，止损同步按比例调整）
    mgr = pt.PaperTradingManager()
    ok, msg = mgr.adjust_position_price("sh.600001", 10.20, 1000)
    assert ok and "10.20" in msg
    assert db.paper_account_get()["cash"] == 39794.90
    adj_p = db.paper_positions_load()[0]
    assert adj_p["cost_price"] == 10.20 and adj_p["stop_loss"] == 9.69

    # 分批卖出 500 股并上移保本止损
    sell_tr = {"trade_date": "2026-12-11", "trade_time": "10:30:00", "code": "sh.600001", "name": "测试股",
               "price": 11.0, "shares": 500, "amount": 5500.0, "fee": 7.81, "pnl": 389.64, "pnl_pct": 7.64,
               "strategy": "趋势拐点", "reason": "分批止盈"}
    with pytest.raises(ValueError, match="剩余买入费用"):
        db.paper_execute_partial_sell("sh.600001", 500, 2.54, 10.23, sell_tr, 45287.09)
    assert db.paper_account_get()["cash"] == 39794.90 and db.paper_positions_load()[0]["shares"] == 1000
    db.paper_execute_partial_sell("sh.600001", 500, 2.55, 10.23, sell_tr, 45287.09)
    rem_p = db.paper_positions_load()[0]
    assert rem_p["shares"] == 500 and rem_p["partial_sold"] is True and rem_p["stop_loss"] == 10.23

    # 7. 进阶风控参数持久化（含非空 buy_start_time="09:45" 校验与重新读取）
    saved = pt.save_config({
        "market_guard_enabled": True, "market_min_up_ratio": 30.0, "market_max_idx_drop": 1.2,
        "buy_start_time": "09:45", "max_chase_pct": 6.0, "max_5d_gain_pct": 18.0,
        "vwap_guard_enabled": True, "max_intraday_pullback_pct": 2.0,
        "max_per_industry": 1, "min_vol_ratio": 1.2, "partial_tp_enabled": True,
        "loss_streak_limit": 3, "week_drawdown_limit": 5.0, "cooldown_days": 1,
    })
    reloaded = pt.get_config()
    assert saved["buy_start_time"] == "09:45" and reloaded["buy_start_time"] == "09:45"
    assert reloaded["market_guard_enabled"] is True and reloaded["vwap_guard_enabled"] is True
    assert reloaded["max_per_industry"] == 1 and reloaded["partial_tp_enabled"] is True

    # 8. 单数字小时自动补零 & 非法时段明确报错
    assert pt.save_config({"buy_start_time": "9:45"})["buy_start_time"] == "09:45"
    with pytest.raises(ValueError, match="最早建仓时段"):
        pt.save_config({"buy_start_time": "15:30"})

    # 9. 盘中已开盘分钟数折算（上午不再拿半天量除以全天均量）
    assert pt._intraday_elapsed_minutes(datetime(2026, 12, 15, 9, 50, tzinfo=pt._CHINA_TZ)) == 20
    assert pt._intraday_elapsed_minutes(datetime(2026, 12, 15, 12, 0, tzinfo=pt._CHINA_TZ)) == 120
    assert pt._intraday_elapsed_minutes(datetime(2026, 12, 15, 14, 0, tzinfo=pt._CHINA_TZ)) == 180
    assert pt._intraday_elapsed_minutes(datetime(2026, 12, 15, 15, 10, tzinfo=pt._CHINA_TZ)) == 240

    # 10. 成本校准并发乐观锁校验
    with pytest.raises(ValueError, match="账户资金已改变"):
        db.paper_adjust_position("sh.600001", 10.25, 500, 10.23, 11.5, 10000.0, expected_cash=1.0)

    # 11. 端到端 run_cycle 分批止盈 + 微信通知含股数与保本损
    db.paper_account_reset(50000.0)
    pt.save_config({
        "enabled": True, "partial_tp_enabled": True, "partial_tp_pct": 6.0, "partial_tp_ratio": 50.0,
        "trailing_activate_pct": 15.0, "notify_enabled": True, "notify_token": "tok_test",
        "market_guard_enabled": False, "loss_streak_limit": 0, "week_drawdown_limit": 0.0,
        "buy_start_time": "", "confirm_rounds": 1, "slippage_bps": 0.0,
    })
    pos2 = {
        "code": "sh.600002", "name": "分批测试股", "shares": 1000, "cost_price": 10.0, "buy_fee": 5.10,
        "buy_date": "2026-12-10", "buy_strategy": "多方炮策略", "buy_reason": "测试",
        "stop_loss": 9.5, "take_profit": 12.0, "high_water": 10.0, "score": 80.0, "draw_note": "",
    }
    buy2 = {"trade_date": "2026-12-10", "trade_time": "10:00:00", "code": "sh.600002", "name": "分批测试股",
            "price": 10.0, "shares": 1000, "amount": 10000.0, "fee": 5.10, "strategy": "多方炮策略", "reason": "测试"}
    db.paper_execute_buy(pos2, buy2, 39994.90)
    notices = []
    mgr2 = pt.PaperTradingManager()
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime(2026, 12, 11, 10, 30, 0, tzinfo=pt._CHINA_TZ))
    monkeypatch.setattr(mgr2, "_latest_prices_for", lambda codes, live=True: {
        "sh.600002": {
            "price": 10.70, "pctChg": 7.0, "date": "2026-12-11", "limit_up": 11.0, "limit_down": 9.0,
            "source": "腾讯行情", "quote_ts": "20261211103000", "tradable": True,
        }
    })
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **k: {})
    monkeypatch.setattr(mgr2, "_dispatch_notify_async", lambda title, content, cfg: notices.append((title, content)))
    res_cyc = mgr2.run_cycle(manual=True, allow_buy=False)
    assert any("分批止盈" in a for a in res_cyc["actions"])
    rem2 = db.paper_positions_load()[0]
    assert rem2["shares"] == 500 and rem2["partial_sold"] is True and rem2["stop_loss"] == 10.03
    assert notices and "500 股" in notices[0][1] and "余 500 股" in notices[0][1] and "10.03" in notices[0][1]

    # 12. radar_log 旧数据自动清理（保留近 180 天）
    with db.connect() as conn:
        conn.execute(
            "INSERT OR REPLACE INTO radar_log (uid, day, time, code, name, tag) VALUES (?,?,?,?,?,?)",
            ("old-1", "2025-01-01", "10:00:00", "sh.600001", "旧票", "点火"),
        )
        conn.execute(
            "INSERT OR REPLACE INTO radar_log (uid, day, time, code, name, tag) VALUES (?,?,?,?,?,?)",
            ("new-1", "2026-12-15", "10:00:00", "sh.600001", "新票", "点火"),
        )
    deleted = db.radar_log_prune(180)
    assert deleted >= 1
    with db.connect() as conn:
        uids = {r[0] for r in conn.execute("SELECT uid FROM radar_log").fetchall()}
    assert "old-1" not in uids and "new-1" in uids


@pytest.mark.parametrize("coverage", [0, 5, 10])
def test_replay_index_coverage_and_benchmark_identity(replay_market, coverage):
    dates, cfg = replay_market
    cfg.update(market_guard_enabled=True, market_min_up_ratio=0., market_max_idx_drop=1.)
    with db.connect() as conn:
        conn.execute("UPDATE daily SET pctChg=-5,low=9.5,close=9.5 WHERE code='sh.600002' AND date=?", (dates[0],))
        conn.executemany("INSERT INTO daily(code,date,open,high,low,close,pctChg,volume,turn,turn_source) "
                         "VALUES('sh.000001',?,3000,3100,2990,?,?,10000,5,'test')",
                         [(d, 3000 + i * 10, 0. if i == 0 else 1000 / (2990 + i * 10))
                          for i, d in enumerate(dates[:coverage])])
    result = pt.run_backtest(10, cfg)
    metrics = result["metrics"]
    assert metrics["benchmark_name"] == ("上证指数" if coverage == 10 else "本地股票等权")
    assert metrics["missing_index_days"] == max(0, 9 - coverage)
    assert metrics["benchmark_return_pct"] == (3. if coverage == 10 else 2.5)
    assert result["turnover_coverage"]["traded_rows"] == 20
    assert any(t["trade_date"] == dates[1] and t["action"] == "BUY" for t in result["trades"])
    assert all(t["code"] != "sh.000001" for t in result["trades"])


def test_replay_recovers_missing_index_without_bypassing_its_guard(replay_market, monkeypatch):
    dates, cfg = replay_market
    cfg.update(market_guard_enabled=True, market_min_up_ratio=0, market_max_idx_drop=1)
    incomplete = pt.run_backtest(10, cfg)
    assert incomplete["metrics"]["missing_index_days"] == 9
    previous = (pd.Timestamp(dates[0]) - pd.offsets.BDay()).strftime("%Y-%m-%d")
    prices = [3000] + [2910 + i for i in range(10)]
    future = (pd.Timestamp(dates[-1]) + pd.offsets.BDay()).strftime("%Y-%m-%d")
    frame = pd.DataFrame({"date": pd.to_datetime([previous] + dates + [future]), "close": prices + [1]})
    requests = []
    def fetch(code, *, end_str):
        requests.append((code, end_str))
        return frame
    monkeypatch.setattr(pt.sync, "fetch_kline_history", fetch)
    result = pt.run_backtest(10, cfg)
    assert requests == [("sh.000001", dates[-1])]
    assert result["metrics"]["benchmark_name"] == "上证指数"
    assert result["metrics"]["missing_index_days"] == 0
    assert result["metrics"]["benchmark_return_pct"] == round((prices[-1] / prices[1] - 1) * 100, 2)
    assert not any(t["trade_date"] == dates[1] for t in result["trades"])
    assert any(t["trade_date"] == dates[2] and t["action"] == "BUY" for t in result["trades"])
    assert not any("未模拟对应日期的指数熔断" in w for w in result["data_warnings"])
    hits_before = pt._run_backtest_cached.cache_info().hits
    cached = pt.run_backtest(10, cfg)
    assert cached == result and cached is not result and pt._run_backtest_cached.cache_info().hits == hits_before + 1 and len(requests) == 1
    with db.connect() as conn:
        assert not conn.execute("SELECT 1 FROM daily WHERE code='sh.000001'").fetchone()


def test_replay_negative_day_evaluates_only_pullback_strategies(replay_market, monkeypatch):
    dates, cfg = replay_market
    cfg["strategies"] = ["2560战法", "上升趋势跌停反包", "RPS强势突破"]
    with db.connect() as conn:
        conn.execute("UPDATE daily SET close=9.8, low=9.8, pctChg=-2 WHERE date=?", (dates[0],))
    seen = []
    def record(feat, strategies, **kw):
        if feat[3][-1] == 9.8:
            seen.extend(strategies)
        return []
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", record)
    pt.run_backtest(10, cfg)
    assert seen == ["上升趋势跌停反包"]


def test_confirm_rounds_require_new_valid_signals_and_reset_on_rejection(paper_db, monkeypatch):
    dates = _seed_policy_market(80, count=1)
    now = (pd.Timestamp(dates[-1]) + pd.offsets.BDay()).to_pydatetime().replace(hour=10, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    pt.save_config({"enabled": True, "confirm_rounds": 2, "min_score": 50., "max_positions": 1})
    manager = pt.get_manager()
    price = db._cache_read("sh.600001", dates[-1], dates[-1]).close.iloc[0]
    item = dict(code="sh.600001", name="确认测试", price=price, signal_date=now.date().isoformat(),
                signal_ts=now.strftime("%Y%m%d%H%M%S"), analysis_mode="intraday", history_date=dates[-1],
                strategy_main="2560战法", strategies=["2560战法"], reason="信号", score=60., amount_yi=3., draw_note="")
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"items": [item]})
    monkeypatch.setattr(manager, "_dispatch_notify_async", lambda *a, **k: None)
    def prices(codes, **kw):
        return {code: dict(price=float(price), prev_close=price, pctChg=0., date=now.date().isoformat(),
                           quote_ts=now.strftime("%Y%m%d%H%M%S"), source="腾讯行情", is_st=False, tradable=True,
                           limit_up=round(price*1.1, 2), limit_down=round(price*.9, 2)) for code in codes}
    monkeypatch.setattr(manager, "_latest_prices_for", prices)
    for score, fresh in [(60, True), (60, False), (10, True), (60, True)]:
        now += pt.timedelta(seconds=1)
        if fresh:
            item["signal_ts"] = now.strftime("%Y%m%d%H%M%S")
        item["score"] = score
        manager.run_cycle()
        assert not db.paper_trades_load()
    now += pt.timedelta(seconds=1)
    item["signal_ts"] = now.strftime("%Y%m%d%H%M%S")
    manager.run_cycle()
    assert len(db.paper_trades_load()) == 1


def test_stop_exit_cannot_reenter_same_day_even_after_restart(paper_db, monkeypatch):
    dates = _seed_policy_market(80, count=2)
    now = (pd.Timestamp(dates[-1]) + pd.offsets.BDay()).to_pydatetime().replace(hour=10, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    pt.save_config({"enabled": True, "max_positions": 2, "min_score": 50, "slippage_bps": 0.})
    quotes, items = {}, []
    for rank, code in enumerate(("sh.600001", "sh.600002")):
        price = float(db._cache_read(code, dates[-1], dates[-1]).close.iloc[0])
        quotes[code] = dict(price=price, prev_close=price, pctChg=0., date=now.date().isoformat(),
                            quote_ts=now.strftime("%Y%m%d%H%M%S"), source="腾讯行情", is_st=False,
                            tradable=True, limit_up=round(price*1.1, 2), limit_down=round(price*.9, 2))
        items.append(dict(code=code, name="测试", price=price, score=90-rank, strategies=["2560战法"],
                          strategy_main="2560战法", amount_yi=3., reason="仍满足候选条件", draw_note="",
                          stop_loss=round(price*.97, 2), take_profit=None, signal_date=now.date().isoformat(),
                          signal_ts=now.strftime("%Y%m%d%H%M%S"), history_date=dates[-1], analysis_mode="intraday"))
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"items": items})
    monkeypatch.setattr(pt.PaperTradingManager, "_latest_prices_for",
                        lambda self, codes, live=True: {code: dict(quotes[code]) for code in codes})
    pos = dict(code=items[0]["code"], name="测试", shares=100, cost_price=12., buy_fee=5.01,
               buy_date=dates[-1], high_water=12., stop_loss=11.5, take_profit=13.)
    trade = dict(code=pos["code"], name=pos["name"], shares=100, price=12., amount=1200., fee=5.01,
                 trade_date=dates[-1], trade_time="10:00:00")
    db.paper_account_get()
    db.paper_execute_buy(pos, trade, 98794.99)

    result = pt.get_manager().run_cycle()
    assert any("今日已卖出" in action for action in result["actions"])
    assert [p["code"] for p in db.paper_positions_load()] == [items[1]["code"]]
    assert [(t["action"], t["code"]) for t in reversed(db.paper_trades_load())] == [
        ("BUY", items[0]["code"]), ("SELL", items[0]["code"]), ("BUY", items[1]["code"])]

    restarted = pt.PaperTradingManager()
    result = restarted.run_cycle()
    assert any("今日已卖出" in action for action in result["actions"])
    ok, message = restarted.manual_buy(items[0]["code"])
    assert not ok and "今日已卖出" in message
    assert len(db.paper_trades_load()) == 3


@pytest.mark.parametrize("hm, expected", [("09:29", []), ("09:30", [False]), ("09:34", [False]), ("09:40", [True])])
def test_ordinary_scheduler_checks_positions_from_market_open(paper_db, monkeypatch, hm, expected):
    pt.save_config({"enabled": True, "tail_nextday_enabled": False})
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime.fromisoformat(f"2026-12-10T{hm}:00+08:00"))
    manager, calls = pt.get_manager(), []
    def cycle(*, manual, allow_buy, mode):
        assert not manual and mode == "ordinary"
        calls.append(allow_buy)
    monkeypatch.setattr(manager, "run_cycle", cycle)
    monkeypatch.setattr(manager._wake, "wait", lambda timeout: manager._stop.set())
    manager._loop()
    assert calls == expected


def test_audit_regressions_chan_box_atr_notify_and_adjust(paper_db, monkeypatch):
    def _new_out():
        return {"score_delta": 0.0, "tags": [], "reject": False, "reject_reason": "", "support": None, "stop_loss": None, "take_profit": None, "draw_note": ""}
    # 1. Chanlun sell signal newer than buy signal must reject, not reward.
    ana_chan = {"chan": {"signals": [{"idx": 95, "label": "2买"}, {"idx": 99, "label": "1卖"}]}}
    res_chan = pt._score_drawing_analysis(ana_chan, 100, 10.0, 5.0, _new_out())
    assert res_chan["reject"] is True and "1卖" in res_chan["reject_reason"]

    # 2. Box target reached should not receive full breakout bonus; breakdown penalizes.
    res_hit = pt._score_drawing_analysis({"box": {"status": "突破达标", "bot": 8.0, "target": 10.0}}, 100, 10.0, 5.0, _new_out())
    res_brk = pt._score_drawing_analysis({"box": {"status": "向上突破", "bot": 8.0, "target": 12.0}}, 100, 10.0, 5.0, _new_out())
    res_dn = pt._score_drawing_analysis({"box": {"status": "向下破位", "bot": 10.5}}, 100, 10.0, 5.0, _new_out())
    assert res_hit["score_delta"] < res_brk["score_delta"] and res_dn["score_delta"] < 0

    # 3. ATR stop must never widen past stop_loss_pct.
    cfg_atr = {**pt.DEFAULT_CONFIG, "stop_loss_pct": 5.0, "max_pos_pct": 50.0, "atr_sizing_enabled": True,
               "atr_stop_mult": 5.0, "risk_per_trade_pct": 2.0, "slippage_bps": 0.0}
    sized = pt._size_buy(10.0, cfg_atr, 100000.0, [], limit_up=11.0, limit_down=9.0, code="sh.600001", atr14=1.0)
    assert sized["allowed"] and sized["stop_loss"] >= 9.5

    # 4. serverchan rejects path injection and redacts token on transport error.
    ok_bad, msg_bad = pt.send_wechat_notify("t", "c", {"notify_channel": "serverchan", "notify_token": "abc/../../evil?x=1"})
    assert not ok_bad and "格式无效" in msg_bad
    def boom(*a, **kw):
        raise RuntimeError("failed url https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET123")
    monkeypatch.setattr(pt.requests, "post", boom)
    ok_err, msg_err = pt.send_wechat_notify("t", "c", {"notify_channel": "wecom", "notify_token": "https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=SECRET123"})
    assert not ok_err and "SECRET123" not in msg_err

    # 5. WeCom URL validation rejects userinfo, non-443 ports and fragments.
    assert not pt._validate_wecom_url("https://user@qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abcdef")
    assert not pt._validate_wecom_url("https://qyapi.weixin.qq.com:8443/cgi-bin/webhook/send?key=abcdef")
    assert not pt._validate_wecom_url("https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=abcdef#frag")

    # 6. adjust_position_price rejects bool/float shares and lowers partial_sold stop when cost drops.
    db.paper_account_reset(100000.0)
    db.paper_execute_buy(
        {"code": "sh.600001", "name": "测试股", "shares": 200, "cost_price": 10.0, "buy_fee": 5.02,
         "buy_date": "2026-12-01", "buy_strategy": "测试", "buy_reason": "测试", "stop_loss": 10.03,
         "take_profit": 12.0, "high_water": 11.0, "score": 80.0, "draw_note": "", "exit_plan": ""},
        {"trade_date": "2026-12-01", "trade_time": "10:00:00", "code": "sh.600001", "name": "测试股",
         "price": 10.0, "shares": 200, "amount": 2000.0, "fee": 5.02, "strategy": "测试", "reason": "测试"},
        97994.98,
    )
    with db.connect(timeout=10) as conn:
        conn.execute("UPDATE paper_positions SET partial_sold=1 WHERE code='sh.600001'")
    mgr = pt.get_manager()
    assert not mgr.adjust_position_price("sh.600001", True, 200)[0]
    assert not mgr.adjust_position_price("sh.600001", 8.0, 100.9)[0]
    assert not mgr.adjust_position_price("sh.600001", 8.12345, 200)[0]
    assert mgr.adjust_position_price("sh.600001", 8.1234, 200)[0]
    assert db.paper_positions_load()[0]["cost_price"] == 8.1234
    assert db.paper_account_get()["cash"] == 98370.30
    ok_adj, _ = mgr.adjust_position_price("sh.600001", 8.0, 200)
    assert ok_adj
    updated = db.paper_positions_load()[0]
    assert updated["stop_loss"] == round(8.0 * 1.003, 2)

    # 7. reset_account uses clamped initial_cash.
    mgr.reset_account(100.0)
    assert db.paper_account_get()["initial_cash"] == 10000.0

    # 8. Engine BSE .ebk export + _trim_indicators preserves interior NaN gaps.
    assert pt.engine._format_tdx_ebk(["sh.600519", "sz.000001", "bj.830799"]) == b"1600519\r\n0000001\r\n2830799\r\n"
    import numpy as np
    arr = np.arange(40, dtype=np.float64)
    ma25 = arr.copy(); ma25[:24] = np.nan; ma25[30] = np.nan
    trimmed = pt.engine._trim_indicators((arr,) * 10 + (ma25,) + (arr,) * 8)
    assert trimmed is not None and len(trimmed[0]) == 16 and np.isnan(trimmed[10][6])


def test_paper_hardening_guards_exrights_suspended_concepts_confirm_and_benchmark(paper_db, monkeypatch):
    dates = _seed_synthetic_market(days=90)
    next_day = (pd.Timestamp(dates[-1]) + pd.offsets.BDay(1)).strftime("%Y-%m-%d")
    now = datetime.fromisoformat(next_day + "T10:15:00").replace(tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)
    monkeypatch.setattr(pt.sync, "fetch_index_quote", lambda *a, **kw: {})

    with db.connect() as conn:
        c1 = float(conn.execute("SELECT close FROM daily WHERE code='sh.600519' AND date=?", (dates[-1],)).fetchone()[0])
        c2 = float(conn.execute("SELECT close FROM daily WHERE code='sz.002361' AND date=?", (dates[-1],)).fetchone()[0])
        c3 = float(conn.execute("SELECT close FROM daily WHERE code='sh.600036' AND date=?", (dates[-1],)).fetchone()[0])

    # 1. block_limit_up_buy rejects limit-up and zero-ask quotes while allowing normal books.
    cfg_lim = pt.save_config({
        "use_drawing_filter": False, "max_positions": 5, "max_pos_pct": 25.0, "min_score": 0,
        "block_limit_up_buy": True,
    })
    item1 = dict(code="sh.600519", name="测试龙头", signal_date=dates[-1], strategy_main="2560战法",
                 score=80.0, reason="信号", strategies=["2560战法"], amount_yi=2.0, draw_note="")
    q1 = dict(price=c1, prev_close=c1, pctChg=0.0, date=next_day, source="腾讯行情",
              quote_ts=now.strftime("%Y%m%d%H%M%S"), tradable=True, is_st=False, name="测试龙头",
              limit_up=round(c1 * 1.1, 2), limit_down=round(c1 * 0.9, 2), ask_vol=1000.0)
    assert pt._buy_approval(item1, q1, cfg_lim, 100000.0, [])["allowed"]
    assert not pt._buy_approval(item1, {**q1, "price": q1["limit_up"], "pctChg": 10.0}, cfg_lim, 100000.0, [])["allowed"]
    assert not pt._buy_approval(item1, {**q1, "ask_vol": 0.0}, cfg_lim, 100000.0, [])["allowed"]

    # 2. Ex-rights gap (>1.5% prev_close vs prior daily close) pauses mechanical stop-loss.
    entry_fee = pt.calc_buy_fee(round(c1 * 100, 2), pt.get_config())
    db.paper_account_reset(100000.0)
    db.paper_execute_buy(
        {"code": "sh.600519", "name": "除权股", "shares": 100, "cost_price": c1, "buy_fee": entry_fee,
         "buy_date": dates[-2], "buy_strategy": "2560战法", "buy_reason": "测试", "stop_loss": round(c1 * 0.95, 2),
         "take_profit": None, "high_water": c1, "score": 80.0, "draw_note": "", "exit_plan": ""},
        {"trade_date": dates[-2], "trade_time": "10:00:00", "code": "sh.600519", "name": "除权股",
         "price": c1, "shares": 100, "amount": round(c1 * 100, 2), "fee": entry_fee, "strategy": "2560战法", "reason": "买"},
        round(100000.0 - c1 * 100 - entry_fee, 2),
    )
    mgr = pt.get_manager()
    ex_prev = round(c1 * 0.7, 2)
    ex_q = dict(q1, price=ex_prev, prev_close=ex_prev, limit_up=round(ex_prev * 1.1, 2), limit_down=round(ex_prev * 0.9, 2))
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sh.600519": dict(ex_q)})
    res_ex = mgr.run_cycle(manual=True, allow_buy=False)
    assert any("疑似除权除息" in a for a in res_ex["actions"]), res_ex
    assert len(db.paper_positions_load()) == 1

    # 3. Suspended holding does not block new entries; max_per_concept & strict_sector_guard enforce limits.
    db.paper_account_reset(100000.0)
    db.paper_execute_buy(
        {"code": "sh.600519", "name": "停牌股", "shares": 100, "cost_price": c1, "buy_fee": entry_fee,
         "buy_date": dates[-2], "buy_strategy": "2560战法", "buy_reason": "测试", "stop_loss": round(c1 * 0.9, 2),
         "take_profit": None, "high_water": c1, "score": 80.0, "draw_note": "", "exit_plan": ""},
        {"trade_date": dates[-2], "trade_time": "10:00:00", "code": "sh.600519", "name": "停牌股",
         "price": c1, "shares": 100, "amount": round(c1 * 100, 2), "fee": entry_fee, "strategy": "2560战法", "reason": "买"},
        round(100000.0 - c1 * 100 - entry_fee, 2),
    )
    db.stock_profile_save("sh.600519", {"industries": ["电子"], "region": "广东", "concepts": ["低空经济"], "themes": []})
    db.stock_profile_save("sz.002361", {"industries": ["机械"], "region": "安徽", "concepts": ["低空经济"], "themes": []})
    pt.save_config({
        "enabled": True, "use_drawing_filter": False, "max_positions": 5, "max_pos_pct": 25.0, "min_score": 0,
        "max_per_concept": 1, "strict_sector_guard": True, "block_limit_up_buy": False,
    })
    item2 = dict(code="sz.002361", name="同概念股", signal_date=dates[-1], strategy_main="2560战法",
                 score=90.0, reason="信号", strategies=["2560战法"], amount_yi=2.0, draw_note="", concepts=["低空经济"])
    item3 = dict(code="sh.600036", name="无档案股", signal_date=dates[-1], strategy_main="2560战法",
                 score=85.0, reason="信号", strategies=["2560战法"], amount_yi=2.0, draw_note="")
    monkeypatch.setattr(pt, "select_good_stocks", lambda **kw: {"items": [item2, item3], "date": dates[-1]})
    monkeypatch.setattr(pt.sync, "fetch_stock_profile", lambda code, force=False: {"available": False, "code": code, "industries": [], "concepts": [], "themes": []})
    q_susp = dict(price=c1, prev_close=c1, pctChg=0.0, date=next_day, source="腾讯行情",
                  quote_ts=now.strftime("%Y%m%d%H%M%S"), tradable=False, suspended=True, is_st=False, name="停牌股",
                  limit_up=round(c1 * 1.1, 2), limit_down=round(c1 * 0.9, 2))
    q2 = dict(q1, price=c2, prev_close=c2, name="同概念股", limit_up=round(c2 * 1.1, 2), limit_down=round(c2 * 0.9, 2))
    q3 = dict(q1, price=c3, prev_close=c3, name="无档案股", limit_up=round(c3 * 1.1, 2), limit_down=round(c3 * 0.9, 2))
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sh.600519": q_susp, "sz.002361": q2, "sh.600036": q3})
    monkeypatch.setattr(mgr, "_dispatch_notify_async", lambda *a, **kw: None)
    res_con = mgr.run_cycle(manual=True, allow_buy=True)
    assert any("停牌持仓" in a for a in res_con["actions"]), res_con
    assert any("同概念「低空经济」" in a for a in res_con["actions"]), res_con
    assert any("概念档案缺失" in a for a in res_con["actions"]), res_con

    # 4. apply_guards_to_tail enforces account cooldown on tail mode too.
    pt.save_config({"apply_guards_to_tail": True, "loss_streak_limit": 1, "cooldown_days": 2, "tail_nextday_enabled": True})
    monkeypatch.setattr(pt, "_now_cn", lambda: datetime.fromisoformat(next_day + "T14:46:00").replace(tzinfo=pt._CHINA_TZ))
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO paper_trades(trade_date,trade_time,code,name,action,price,shares,amount,fee,pnl,pnl_pct,strategy,reason) "
            "VALUES (?,?,?,?,'SELL',10,100,1000,5,-50,-5,'2560战法','止损')",
            (dates[-1], "14:00:00", "sh.600999", "亏损股"),
        )
    res_tail = mgr.run_cycle(manual=False, allow_buy=True, mode="tail")
    assert any("账户冷静期" in a for a in res_tail["actions"]), res_tail

    # 5. confirm_streaks persists across restart and clears on reset; live equity benchmark & by_mode attribution work.
    mgr._save_confirm_streaks(next_day, {(next_day, "sh.600002"): ("20261210100000", 1)})
    assert mgr._load_confirm_streaks(next_day) == {(next_day, "sh.600002"): ("20261210100000", 1)}
    db.paper_equity_upsert(dates[-2], 100000.0, 0.0, 100000.0, 0.0, 0, 3000.0)
    db.paper_equity_upsert(dates[-1], 101500.0, 0.0, 101500.0, 1.5, 0, 3030.0)
    tm = pt._trade_metrics([
        {"action": "SELL", "pnl": 200.0, "pnl_pct": 2.0, "fee": 5.0, "strategy": "2560战法"},
        {"action": "SELL", "pnl": -80.0, "pnl_pct": -1.0, "fee": 5.0, "strategy": "2560战法 · 爱坤战法"},
    ])
    assert {r["mode"] for r in tm["by_mode"]} == {"普通策略", "爱坤战法"}
    st = mgr.get_state(with_live_quotes=False)
    assert st["metrics"].get("benchmark_name") == "上证指数"
    assert st["metrics"].get("benchmark_return_pct") is not None
    assert any("bench_pct" in r for r in st["equity"])
    mgr.reset_account(100000.0)
    assert mgr._load_confirm_streaks(next_day) == {}


def test_take_profit_triggers_directly_without_5pct_floor_and_fast_watch_preserves_streaks(paper_db, monkeypatch):
    mgr = pt.get_manager()
    mgr.reset_account(30000.0)
    pt.save_config({"enabled": True, "stop_loss_pct": 4.0, "trailing_activate_pct": 6.0, "trailing_drop_pct": 2.0, "confirm_rounds": 2})

    # Seed position matching real 金财互联 case: cost=7.40, take_profit=7.65 (+3.38% < 5%).
    db.paper_execute_buy(
        {
            "code": "sz.002530", "name": "金财互联", "shares": 4000, "cost_price": 7.40,
            "buy_fee": 7.70, "buy_date": "2026-12-22", "buy_strategy": "趋势加速拐点",
            "buy_reason": "测试", "stop_loss": 7.12, "take_profit": 7.65, "high_water": 7.40,
            "score": 91.0, "draw_note": "阻7.71", "exit_plan": "", "partial_sold": False,
        },
        {
            "trade_date": "2026-12-22", "trade_time": "13:18:21", "code": "sz.002530", "name": "金财互联",
            "price": 7.40, "shares": 4000, "amount": 29600.0, "fee": 7.70, "strategy": "趋势加速拐点", "reason": "买入",
        },
        392.30,
    )

    now_dt = datetime(2026, 12, 23, 10, 15, 0, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(pt, "_now_cn", lambda: now_dt)
    monkeypatch.setattr(mgr, "_dispatch_notify_async", lambda *a, **kw: None)

    # 1. Fast 2s exit-only watch (allow_buy=False) when price=7.50 must preserve _confirm_streaks & throttle equity writes.
    mgr._confirm_streaks = {("2026-12-23", "sh.600519"): ("20261223101400", 1)}
    mgr._last_equity_persist_at = pt.time.monotonic()
    mgr._last_equity_persist_day = "2026-12-23"
    eq_calls = []
    orig_rec = mgr._record_equity_snapshot
    monkeypatch.setattr(mgr, "_record_equity_snapshot", lambda *a, **kw: eq_calls.append(1) or orig_rec(*a, **kw))
    q_mid = {
        "price": 7.50, "prev_close": 7.40, "pctChg": 1.35, "date": "2026-12-23",
        "source": "腾讯行情", "quote_ts": "20261223101500", "tradable": True, "is_st": False,
        "name": "金财互联", "limit_up": 8.14, "limit_down": 6.66, "no_price_limit": False,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002530": dict(q_mid)})
    mgr.run_cycle(manual=False, allow_buy=False, mode="ordinary")
    assert ("2026-12-23", "sh.600519") in mgr._confirm_streaks, "fast exit-only watch must not wipe confirm streaks"
    assert eq_calls == [], "fast exit-only watch should throttle redundant equity writes within 60s"

    # 2. Touching displayed take_profit=7.65 (+3.38%, < 5%) must trigger take-profit immediately AND persist equity.
    q_hit = dict(q_mid, price=7.66, pctChg=3.51, quote_ts="20261223101500")
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002530": q_hit})
    res = mgr.run_cycle(manual=False, allow_buy=False, mode="ordinary")
    assert any("触及画线目标阻力位 7.65 止盈" in a for a in res["actions"]), res
    assert db.paper_positions_load() == []
    assert len(eq_calls) == 1, "completed sell must immediately persist updated equity"

    # 3. Backtest intraday exit helper must also honor take_profit=7.65 directly without hidden 5% floor.
    pos_bt = {"cost_price": 7.40, "stop_loss": 7.12, "take_profit": 7.65, "high_water": 7.40, "shares": 4000, "partial_sold": False}
    px, rsn, _, partial = pt._replay_exit_signal(pos_bt, pt.get_config(), 7.45, 7.68, 7.38, 7.50, 1, opening=False)
    assert px == 7.65 and "7.65" in rsn and partial is False
