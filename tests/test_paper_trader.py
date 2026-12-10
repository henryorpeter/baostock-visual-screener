"""全自动模拟测试盘、4 层精选好票、零未来函数历史回放与微信推送回归测试。"""
import asyncio
import json
from pathlib import Path
import shutil
import sys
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


def test_ashare_fees_t1_and_limit_guards(paper_db, monkeypatch):
    cfg = pt.save_config({"initial_cash": 100000.0, "max_pos_pct": 20.0, "slippage_bps": 0.0})
    db.paper_account_reset(100000.0)
    mgr = pt.get_manager()

    # 1. 涨停股票不得买入
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 11.0, "pctChg": 10.0, "date": "2026-12-08", "limit_up": 11.0, "limit_down": 9.0}
    })
    ok, msg = mgr.manual_buy("sz.002361", "神剑股份")
    assert not ok and "涨停" in msg

    # 2. 正常买入：100 股整数手 + 精确扣款 + 佣金最低 5 元；传入无效 stop_loss >= 现价自动回退兜底止损 + 落盘净值快照
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 10.0, "pctChg": 2.5, "date": "2026-12-08", "limit_up": 10.73, "limit_down": 8.78}
    })
    ok, msg = mgr.manual_buy("sz.002361", "神剑股份", stop_loss=10.5)
    assert ok, msg
    positions = db.paper_positions_load()
    assert len(positions) == 1 and positions[0]["shares"] == 2000 and positions[0]["shares"] % 100 == 0
    assert positions[0]["stop_loss"] == 9.5  # 10.5 >= exec_px(10.0) 自动回退到 5% 兜底止损
    assert len(db.paper_equity_load()) == 1  # 手动买入同步写入净值快照
    expected_fee = pt.calc_buy_fee(20000.0, cfg)
    assert expected_fee == 5.20  # max(5.0, 20000*0.00025=5.0) + 20000*0.00001=0.20
    acct = db.paper_account_get()
    assert acct["cash"] == pytest.approx(100000.0 - 20000.0 - expected_fee, abs=1e-6)

    # 3. 当日卖出必须被 T+1 拦截
    ok_same, msg_same = mgr.manual_sell("sz.002361")
    assert not ok_same and "T+1" in msg_same

    # 4. 次日跌停不得卖出
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 9.0, "pctChg": -10.0, "date": "2026-12-09", "limit_up": 11.0, "limit_down": 9.0}
    })
    ok_ld, msg_ld = mgr.manual_sell("sz.002361")
    assert not ok_ld and "跌停" in msg_ld

    # 5. 次日正常卖出：含卖出印花税（万5）与佣金过户费，净盈亏准确
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.002361": {"price": 11.0, "pctChg": 5.0, "date": "2026-12-09", "limit_up": 11.5, "limit_down": 9.4}
    })
    ok_s, _ = mgr.manual_sell("sz.002361")
    assert ok_s
    assert db.paper_positions_load() == []
    trades = db.paper_trades_load()
    sell_t = trades[0]
    assert sell_t["action"] == "SELL"
    sell_fee = pt.calc_sell_fee(22000.0, cfg)
    assert sell_fee == pytest.approx(5.50 + 0.22 + 11.00, abs=1e-6)
    assert sell_t["pnl"] == pytest.approx(22000.0 - sell_fee - (20000.0 + expected_fee), abs=1e-2)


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
        "sr": [{"price": 11.50}, {"price": 9.70}],
        "divergences": [], "channel": {"kind": "up"}, "box": {"status": "向上突破", "low": 9.70, "target_up": 11.80},
        "chan": {"signals": []},
    })
    res2 = pt._evaluate_drawing_context(df, price=10.0, stop_loss_pct=5.0)
    assert res2["reject"] is False and res2["score_delta"] > 15
    assert res2["stop_loss"] == round(9.70 * 0.985, 2)


def test_backtest_zero_lookahead_and_paper_api(paper_db):
    _seed_synthetic_market(days=110)
    pt.save_config({
        "initial_cash": 100000.0,
        "min_amount_yi": 0.1,
        "use_drawing_filter": False,
        "strategies": ["海龟突破策略", "阻力位突破策略", "多金叉共振", "2560战法"],
    })
    bt = pt.run_backtest(days=30)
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
        return st_code, json.loads(b"".join(m.get("body", b"") for m in msgs))

    code_st, data_st = asyncio.run(_asgi("GET", "/api/paper/state"))
    assert code_st == 200 and data_st["metrics"]["initial_cash"] == 100000.0
    code_cfg_bad, _ = asyncio.run(_asgi("POST", "/api/paper/config", {"enabled": "invalid_bool"}))
    assert code_cfg_bad == 400
    # 空白账户修改 initial_cash 与 max_positions 应立即同步到账户与返回 state
    code_cfg_ok, data_cfg_ok = asyncio.run(_asgi("POST", "/api/paper/config", {"initial_cash": 10000, "max_positions": 2}))
    assert code_cfg_ok == 200
    assert data_cfg_ok["state"]["metrics"]["initial_cash"] == 10000.0
    assert data_cfg_ok["state"]["metrics"]["cash"] == 10000.0
    assert data_cfg_ok["state"]["config"]["max_positions"] == 2
    # 精选好票接口必须正常跑通 engine.screen + 画线评估，不报 AttributeError
    code_pk, data_pk = asyncio.run(_asgi("POST", "/api/paper/picks", {"live": False}))
    assert code_pk == 200 and "items" in data_pk and "summary" in data_pk
    code_rst, data_rst = asyncio.run(_asgi("POST", "/api/paper/reset", {"initial_cash": 200000}))
    assert code_rst == 200 and data_rst["state"]["metrics"]["initial_cash"] == 200000.0


def test_backtest_signal_price_is_previous_close_and_cache_invalidates(paper_db, monkeypatch):
    dates = _seed_synthetic_market(days=110)
    cfg = pt._normalize_config({"use_drawing_filter": False, "min_amount_yi": .1, "max_hold_days": 1,
                                "strategies": ["2560战法"]})
    def evaluate(feat, strategies, limit_pct=9.5):
        return [("2560战法", f"signal_close={feat[3][-1]}")]
    monkeypatch.setattr(pt.engine, "_eval_strategies_np", evaluate)
    result = pt.run_backtest(30, cfg)
    buys = [t for t in result["trades"] if t["action"] == "BUY"]
    assert buys
    with db.connect() as conn:
        for trade in buys:
            previous = conn.execute("SELECT close FROM daily WHERE code=? AND date<? ORDER BY date DESC LIMIT 1",
                                    (trade["code"], trade["trade_date"])).fetchone()[0]
            assert float(trade["reason"].split("signal_close=")[1]) == previous
    assert pt.run_backtest(30, cfg) is result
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


def test_picks_missing_financials_are_rejected_and_historical_mode_is_offline(paper_db, monkeypatch):
    dates = _seed_synthetic_market(days=110)
    cfg = pt._normalize_config({"use_drawing_filter": False, "use_fundamental_filter": True, "min_amount_yi": .1})
    row = {"代码": "sh.600519", "名称": "测试股", "收盘": 10., "涨跌幅%": 3., "换手率%": 4.,
           "成交额(亿)": 3., "策略": "2560战法", "信号说明": "测试信号"}
    monkeypatch.setattr(pt.engine, "screen", lambda *a, **kw: (pd.DataFrame([row]), {}))
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_hot_ranks", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_market_leaders", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_market_flow", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_stock_fundamentals", lambda *a, **kw: {})
    result = pt.select_good_stocks(cfg=cfg, live=True)
    assert result["items"] == []
    assert any("财报数据缺失" in r["reason"] for r in result["rejected"])
    assert result["data_warnings"]
    def must_not_fetch(*a, **kw):
        raise AssertionError("Historical selection must not request today's data")
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", must_not_fetch)
    historical = pt.select_good_stocks(cfg=cfg, as_of_date=dates[-1], live=True)
    assert historical["items"][0]["fundamental_status"] == "not_checked"
    assert historical["items"][0]["quote_source"] == "本地日线"
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {})
    monkeypatch.setattr(pt.sync, "fetch_stock_fundamentals", lambda *a, **kw: {"financial": {"report_name": "空字段财报"}})
    partial = pt.select_good_stocks(cfg=cfg, live=True)
    assert not partial["items"] and any("财报关键字段不完整" in r["reason"] for r in partial["rejected"])
    fin = {"report_date": "2026-09-30", "quarters": [{"profit_yi": 2.}, {"profit_yi": 1.}],
           "loss_streak": 0, "debt_ratio": 20., "roe": 12., "profit_yoy": 5.}
    monkeypatch.setattr(pt.sync, "fetch_stock_fundamentals", lambda *a, **kw: {"financial": fin})
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {"sh.600519": {"date": "2099-01-01", "close": 99.}})
    checked = pt.select_good_stocks(cfg=cfg, live=True)
    assert checked["items"][0]["fundamental_status"] == "checked"
    assert checked["items"][0]["quote_source"] == "本地日线" and checked["items"][0]["price"] == 10.
    assert any("日期不匹配" in warning for warning in checked["data_warnings"])
    monkeypatch.setattr(pt.sync, "_fetch_tencent_snapshots", lambda *a, **kw: {"sh.600519": {"date": dates[-1], "close": 10., "pctChg": 0.}})
    flat = pt.select_good_stocks(cfg=cfg, live=True)["items"][0]
    assert flat["pctChg"] == 0. and flat["quote_source"] == "腾讯行情"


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
    assert pt._normalize_config({"strategies": [[], {}, "2560战法", "2560战法"], "max_positions": float("inf")})["strategies"] == ["2560战法"]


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
