"""Tests for independent Board (打板) and Tail (爱坤战法独立仓) desks: strict fund isolation, one-word skip, T+1, limit-up hold, EOD exit, and API."""

import asyncio
from datetime import datetime, timedelta, timezone
import json

import pytest

import board_trader as bt
import db
import paper_trader as pt
import web_server


def _asgi_call(app, method, path, query_string="", json_body=None):
    body = b"" if json_body is None else json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    headers = [(b"host", b"127.0.0.1:8506")]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))
    sent = {"done": False}
    out = {"status": 0, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "query_string": query_string.encode("utf-8"),
        "headers": headers, "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8506),
    }
    asyncio.run(app(scope, receive, send))
    return out["status"], bytes(out["body"])


@pytest.fixture
def isolated_desk_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "desk_cache.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    bt._DESK_MANAGERS.clear()
    return tmp_path / "desk_cache.sqlite3"


def test_three_desks_have_strictly_isolated_funds_and_ledgers(isolated_desk_db, monkeypatch):
    now = datetime(2026, 12, 10, 10, 15, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: now)
    monkeypatch.setattr(pt, "_now_cn", lambda: now)

    db.paper_account_reset(30000.0)
    board_mgr = bt.get_manager("board")
    tail_mgr = bt.get_manager("tail")
    board_mgr.reset_account(50000.0)
    tail_mgr.reset_account(80000.0)

    q = {
        "price": 10.80, "low": 10.10, "high": 10.90, "prev_close": 10.0, "pctChg": 8.0,
        "date": "2026-12-10", "source": "腾讯行情", "quote_ts": "20261210101500",
        "tradable": True, "is_st": False, "name": "打板股",
        "limit_up": 11.0, "limit_down": 9.0, "no_price_limit": False, "ask_vol": 500.0,
    }
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q) for c in codes})
    monkeypatch.setattr(tail_mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q, name="爱坤股") for c in codes})

    ok_b, msg_b = board_mgr.manual_buy("sz.002361", "打板股", score=85)
    assert ok_b, msg_b
    # Buying in board desk must NOT touch main paper account or tail desk.
    assert db.paper_account_get()["cash"] == 30000.0
    assert db.paper_positions_load() == []
    assert db.desk_account_get("tail")["cash"] == 80000.0
    assert db.desk_positions_load("tail") == []
    assert db.desk_account_get("board")["cash"] < 50000.0
    assert len(db.desk_positions_load("board")) == 1

    # Tail desk buys independently.
    ok_t, msg_t = tail_mgr.manual_buy("sh.600519", "爱坤股", score=78)
    assert ok_t, msg_t
    assert db.desk_account_get("tail")["cash"] < 80000.0
    assert db.paper_account_get()["cash"] == 30000.0

    # Resetting board desk leaves paper and tail desks untouched.
    board_mgr.reset_account(60000.0)
    assert db.desk_account_get("board")["cash"] == 60000.0
    assert db.desk_positions_load("board") == []
    assert len(db.desk_positions_load("tail")) == 1
    assert db.paper_account_get()["cash"] == 30000.0


def test_board_one_word_skip_t1_limit_up_hold_and_broken_eod_exit(isolated_desk_db, monkeypatch):
    day1 = datetime(2026, 12, 10, 10, 0, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: day1)
    monkeypatch.setattr(pt, "_now_cn", lambda: day1)
    mgr = bt.get_manager("board")
    mgr.reset_account(50000.0)

    # 1. One-word board (low==high==limit_up) and zero-ask sealed board are rejected when skip_one_word=True.
    q_one = {
        "price": 11.0, "low": 11.0, "high": 11.0, "prev_close": 10.0, "pctChg": 10.0,
        "date": "2026-12-10", "source": "腾讯行情", "quote_ts": "20261210100000",
        "tradable": True, "is_st": False, "name": "一字板",
        "limit_up": 11.0, "limit_down": 9.0, "no_price_limit": False, "ask_vol": 0.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q_one) for c in codes})
    ok_one, msg_one = mgr.manual_buy("sz.002361", "一字板")
    assert not ok_one and "一字板" in msg_one

    # 2. Normal open board succeeds; same-day sell is blocked by T+1.
    q_open = dict(q_one, price=10.85, low=10.2, high=10.95, pctChg=8.5, ask_vol=1200.0, name="冲板股")
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(q_open) for c in codes})
    ok_buy, _ = mgr.manual_buy("sz.002361", "冲板股", score=88)
    assert ok_buy
    ok_t1, msg_t1 = mgr.manual_sell("sz.002361")
    assert not ok_t1 and "T+1" in msg_t1

    # 3. Next day at 14:46: if still at limit-up -> HOLD (连板格局).
    day2 = datetime(2026, 12, 11, 14, 46, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, "_now_cn", lambda: day2)
    monkeypatch.setattr(pt, "_now_cn", lambda: day2)
    monkeypatch.setattr(mgr, "_board_candidates", lambda cfg, **kw: [])
    q_lu2 = dict(q_open, price=11.94, prev_close=10.85, pctChg=10.05, date="2026-12-11",
                 quote_ts="20261211144600", limit_up=11.94, limit_down=9.77)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002361": q_lu2})
    res_hold = mgr.run_cycle(manual=False)
    assert any("连板格局" in a for a in res_hold["actions"]), res_hold
    assert len(db.desk_positions_load("board")) == 1

    # 4. Next day at 14:46: if broken board (not at limit-up, small dip <2% from 11.94) -> EOD exit (断板尾盘兑现).
    q_brk = dict(q_lu2, price=11.80, pctChg=8.76)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002361": q_brk})
    res_exit = mgr.run_cycle(manual=False)
    assert any("尾盘兑现" in a for a in res_exit["actions"]), res_exit
    assert db.desk_positions_load("board") == []


def test_desk_http_api_routes(isolated_desk_db):
    st_bad, _ = _asgi_call(web_server.web_app, "GET", "/api/desk/unknown/state")
    assert st_bad == 400
    for did in ("board", "tail", "leader"):
        st, raw = _asgi_call(web_server.web_app, "GET", f"/api/desk/{did}/state", query_string="live=0")
        assert st == 200
        data = json.loads(raw)
        assert data["desk_id"] == did and data["metrics"]["initial_cash"] == 50000.0
        st_cfg, raw_cfg = _asgi_call(web_server.web_app, "POST", f"/api/desk/{did}/config", json_body={"initial_cash": 60000})
        assert st_cfg == 200 and json.loads(raw_cfg)["state"]["metrics"]["initial_cash"] == 60000.0
        st_rst, raw_rst = _asgi_call(web_server.web_app, "POST", f"/api/desk/{did}/reset", json_body={"initial_cash": 40000})
        assert st_rst == 200 and json.loads(raw_rst)["state"]["metrics"]["cash"] == 40000.0
    st_bad_bool, _ = _asgi_call(web_server.web_app, "POST", "/api/desk/leader/config", json_body={"pause_on_ice_phase": "yes"})
    assert st_bad_bool == 400


def test_desk_auto_switch_persists_and_coordinates_resident(isolated_desk_db, monkeypatch):
    import resident

    calls = []
    monkeypatch.setattr(resident, "set_enabled", lambda enabled: calls.append(enabled) or {"installed": True, "enabled": enabled})
    board_mgr = bt.get_manager("board")
    paper_mgr = pt.get_manager()

    # Enabling board turns on OS resident and persists enabled=True in DB.
    board_mgr.configure({"enabled": True})
    assert bt.get_config("board")["enabled"] is True
    assert calls[-1] is True

    # Disabling main paper trader must NOT turn off resident while board is still enabled.
    paper_mgr.configure({"enabled": False})
    assert calls[-1] is True

    # Disabling board when paper & tail are also off turns off resident.
    board_mgr.configure({"enabled": False})
    assert bt.get_config("board")["enabled"] is False
    assert calls[-1] is False


def test_t0_high_water_isolated_and_tail_blocks_limit_up(isolated_desk_db, monkeypatch):
    def mk_q(name, price, pct, day, *, limit_up, limit_down, prev_close=10.0, ts_hhmm="100000"):
        return {
            "price": price, "low": min(price, prev_close), "high": max(price, prev_close),
            "prev_close": prev_close, "pctChg": pct, "date": day,
            "source": "腾讯行情", "quote_ts": f"{day.replace('-', '')}{ts_hhmm}",
            "tradable": True, "is_st": False, "name": name,
            "limit_up": limit_up, "limit_down": limit_down, "no_price_limit": False, "ask_vol": 500.0,
        }

    # 1. T+0 买入当日即使大涨，也不能刷高 high_water，避免次日平开误触发回撤止盈
    now_holder = {"dt": datetime(2026, 12, 21, 10, 0, 0, tzinfo=timezone(timedelta(hours=8)))}
    monkeypatch.setattr(bt, "_now_cn", lambda: now_holder["dt"])
    board_mgr = bt.get_manager("board")
    q_buy = {"sz.002361": mk_q("神剑股份", 10.00, 3.0, "2026-12-21", limit_up=10.70, limit_down=8.75, ts_hhmm="100000")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_buy)
    ok, _ = board_mgr.manual_buy("sz.002361", "神剑股份", score=80, strategy="冲板扫货")
    assert ok is True
    buy_cost = db.desk_positions_load("board")[0]["cost_price"]

    # 同日盘中拉升到 10.60（+6%），T+0 巡检不应抬高 high_water
    now_holder["dt"] = datetime(2026, 12, 21, 14, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    q_surge = {"sz.002361": mk_q("神剑股份", 10.60, 9.0, "2026-12-21", limit_up=10.70, limit_down=8.75, ts_hhmm="140000")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_surge)
    board_mgr.run_cycle(manual=False)
    assert db.desk_positions_load("board")[0]["high_water"] == buy_cost

    # 次日小幅高开 10.25（低于昨日 10.60 超 3%），不应误触发冲高回落止盈
    now_holder["dt"] = datetime(2026, 12, 22, 9, 35, 0, tzinfo=timezone(timedelta(hours=8)))
    q_next = {"sz.002361": mk_q("神剑股份", 10.25, 0.5, "2026-12-22", limit_up=11.20, limit_down=9.20, ts_hhmm="093500")}
    monkeypatch.setattr(board_mgr, "_latest_prices_for", lambda codes, live=True: q_next)
    board_mgr.run_cycle(manual=False)
    assert len(db.desk_positions_load("board")) == 1

    # 2. 爱坤战法遇到封死涨停标的必须拒买
    tail_mgr = bt.get_manager("tail")
    q_lu = {"sh.600519": mk_q("贵州茅台", 11.00, 10.0, "2026-12-22", limit_up=11.00, limit_down=9.00, prev_close=10.00, ts_hhmm="093500")}
    monkeypatch.setattr(tail_mgr, "_latest_prices_for", lambda codes, live=True: q_lu)
    ok_t, msg_t = tail_mgr.manual_buy("sh.600519", "贵州茅台", score=88, strategy="2560战法")
    assert ok_t is False and "涨停" in msg_t


def test_desk_trade_analysis_full_history_streaks_and_buckets(isolated_desk_db):
    # 写入 210 笔历史卖出 + 净值回撤，验证统计基于全量交割单而非 200 条列表截断
    db.desk_account_reset("board", 50000.0)
    with db.connect(timeout=15) as conn:
        rows = []
        # 前 205 笔：小亏 10 元（触发止损），验证连亏与全量汇总
        for i in range(205):
            rows.append(("board", "2026-11-01", f"10:{i // 60:02d}:{i % 60:02d}", "SELL", "sz.002361", "神剑股份", 10.0, 100, 1000.0, 5.0, -10.0, -1.0, "急速拉升", "触发止损位 9.50"))
        # 后 5 笔：3 连胜 + 1 亏 + 1 胜
        samples = [
            ("2026-11-02", "10:01:00", "sh.600519", "茅台测试", 500.0, 5.0, "冲板扫货", "冲高回落止盈（高点 10.80 回撤 2%）"),
            ("2026-11-02", "10:02:00", "sh.600519", "茅台测试", 300.0, 3.0, "冲板扫货", "冲高回落止盈（高点 10.50 回撤 2%）"),
            ("2026-11-02", "14:45:00", "sh.600036", "招商测试", 200.0, 2.0, "冲板扫货", "次日未连板 · 14:45 尾盘兑现"),
            ("2026-11-03", "10:05:00", "sh.600036", "招商测试", -150.0, -1.5, "急速拉升", "手动一键卖出"),
            ("2026-11-03", "14:45:00", "sh.600519", "茅台测试", 400.0, 4.0, "冲板扫货", "次日未连板 · 14:45 尾盘兑现"),
        ]
        for d, tm, code, name, pnl, pct, strat, rsn in samples:
            rows.append(("board", d, tm, "SELL", code, name, 10.0, 1000, 10000.0, 10.0, pnl, pct, strat, rsn))
        conn.executemany(
            "INSERT INTO desk_trades(desk_id,trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct,strategy,reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )
    db.desk_equity_upsert("board", "2026-11-01", 60000.0, 0.0, 60000.0, 20.0, 0)
    db.desk_equity_upsert("board", "2026-11-02", 54000.0, 0.0, 54000.0, 8.0, 0)

    state = bt.get_manager("board").get_state(with_live_quotes=False)
    assert len(state["trades"]) == 200  # 列表截断 200 条
    a = state["analysis"]
    assert a["closed_trades"] == 210  # 统计覆盖全量 210 条
    assert a["wins"] == 4 and a["losses"] == 206
    assert a["max_win_streak"] == 3 and a["max_loss_streak"] == 205
    assert a["max_drawdown_pct"] == 16.67  # 含当前净值：(60000 - 50000) / 60000
    assert a["best_trade"]["pnl"] == 500.0 and a["worst_trade"]["pnl"] == -150.0
    exits = {r["exit_type"]: r for r in a["by_exit"]}
    assert exits["冲高回落止盈"]["trades"] == 2 and exits["冲高回落止盈"]["pnl"] == 800.0
    assert exits["兜底止损"]["trades"] == 205
    assert exits["尾盘/到点退出"]["trades"] == 2
    assert exits["手动卖出"]["trades"] == 1
    stocks = {r["code"]: r for r in a["by_stock"]}
    assert stocks["sh.600519"]["pnl"] == 1200.0 and stocks["sh.600519"]["trades"] == 3
    assert len(a["by_day"]) == 3


def test_board_radar_linkage_prewarn_sector_assist_and_filters(isolated_desk_db, monkeypatch):
    import sync

    # 使用真实 IntradayRadar 实例验证 configure() 和 snapshot() 签名零报错联动
    radar = sync.IntradayRadar()
    monkeypatch.setattr(sync, "get_radar_singleton", lambda: radar)
    board_mgr = bt.get_manager("board")
    board_mgr.reset_account(50000.0)
    board_mgr.configure({"enabled": True, "min_amount_yi": 1.5, "prewarn_enabled": True, "prewarn_dist_pct": 4.0})
    assert radar._enabled is True and radar._scope == "all"

    # 本地写入行业档案：sz.002361 与 sz.002025 同属「军工」，且 sz.002025 已封板
    with db.connect(timeout=15) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO stock_profile(code,industries_json,region,concepts_json,themes_json,updated_at) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("sz.002361", '["军工","航天"]', "安徽", "[]", "[]", "2026-12-22"),
                ("sz.002025", '["军工"]', "贵州", "[]", "[]", "2026-12-22"),
                ("sh.600519", '["白酒"]', "贵州", "[]", "[]", "2026-12-22"),
                ("sh.600100", '["软件"]', "北京", "[]", "[]", "2026-12-22"),
            ],
        )

    radar._limit_up_codes.add("sz.002025")
    radar._alerts.extend([
        {
            "id": 1, "code": "sz.002361", "name": "神剑股份", "tag": "急速拉升",
            "rush_score": 76, "dist_limit": 3.2, "price": 10.66, "pctChg": 6.6,
            "amount_yi": 3.2, "limit_up": 11.00, "re_seal": True, "abr": 84,
            "time": "10:12:00", "quote_asof": "2026-12-22 10:12:00",
        },
        {
            "id": 2, "code": "sh.600100", "name": "冷门小票", "tag": "冲板扫货",
            "rush_score": 88, "dist_limit": 1.0, "price": 10.90, "pctChg": 9.0,
            "amount_yi": 0.4, "limit_up": 11.00, "re_seal": False, "abr": 90,
            "time": "10:12:05", "quote_asof": "2026-12-22 10:12:05",
        },
        {
            "id": 3, "code": "sh.600519", "name": "孤狼扫板", "tag": "冲板扫货",
            "rush_score": 82, "dist_limit": 1.2, "price": 10.87, "pctChg": 8.7,
            "amount_yi": 5.5, "limit_up": 11.00, "re_seal": False, "abr": 88,
            "time": "10:12:10", "quote_asof": "2026-12-22 10:12:10",
        },
    ])

    cands = board_mgr.refresh_candidates()
    by_code = {c["code"]: c for c in cands}
    # 冷门小票（0.4亿 < 1.5亿）被过滤
    assert "sh.600100" not in by_code
    # 神剑股份进入提前预警区，含回封、板块助攻×1 与条件单参数
    pw = by_code["sz.002361"]
    assert pw["stage"] == "prewarn" and pw["re_seal"] is True
    assert pw["sector"] == "军工" and pw["sector_limit_ups"] == 1
    assert pw["limit_up"] == 11.00 and pw["trigger_price"] == 10.98 and pw["suggested_shares"] == 2000
    # 孤狼扫板在未开「仅打板块助攻」时保留，开启后过滤
    assert by_code["sh.600519"]["stage"] == "strike" and by_code["sh.600519"]["sector_limit_ups"] == 0
    board_mgr.configure({"require_sector_assist": True})
    cands_assist = board_mgr.refresh_candidates()
    assert [c["code"] for c in cands_assist] == ["sz.002361"]

    # 自动巡检推提前预警卡片（带 `002361` 触发飞书同花顺按钮），不虚拟建仓，同股同日不重复推送
    pushed = []
    monkeypatch.setattr(bt, "_now_cn", lambda: datetime(2026, 12, 22, 10, 12, 15, tzinfo=timezone(timedelta(hours=8))))
    assert not board_mgr.manual_buy("sz.002361", candidate_only=True)[0]
    monkeypatch.setattr(pt, "get_config", lambda: {
        **pt.DEFAULT_CONFIG, "notify_enabled": True, "notify_channel": "feishu",
        "notify_token": "https://open.feishu.cn/open-apis/bot/v2/hook/test",
    })
    monkeypatch.setattr(pt.get_manager(), "_dispatch_notify_async", lambda title, body, cfg: pushed.append((title, body)))
    res1 = board_mgr.run_cycle(manual=False)
    assert any("提前预警" in a for a in res1["actions"])
    assert db.desk_positions_load("board") == []  # 提前预警绝不虚拟成交
    assert len(pushed) == 1
    title, body = pushed[0]
    assert "打板提前预警" in title and "002361" in title
    assert "`002361`" in body and "10.98" in body and "11.00" in body and "2000 股" in body and "板块助攻 ×1" in body and "炸板回封" in body

    # 同一天再次巡检，同股不重复刷屏
    board_mgr.run_cycle(manual=False)
    assert len(pushed) == 1


def test_board_floating_price_buy_mid_surge_and_on_board_allowed(isolated_desk_db, monkeypatch):
    now_dt = datetime(2026, 12, 23, 9, 40, 0, tzinfo=timezone(timedelta(hours=8)))
    monkeypatch.setattr(bt, "_now_cn", lambda: now_dt)
    mgr = bt.get_manager("board")
    mgr.reset_account(100000.0)
    mgr.configure({"slippage_bps": 10.0, "max_positions": 3})

    # 1. 冲板途中未封板：按实时卖一价 45.15 + 10bps 浮动成交（约 45.20），而不是定死涨停价 45.90
    q_float = {
        "price": 45.10, "best_ask": 45.15, "low": 42.00, "high": 45.20, "prev_close": 41.73,
        "pctChg": 8.08, "date": "2026-12-23", "source": "腾讯行情", "quote_ts": "20261223094000",
        "tradable": True, "is_st": False, "name": "浮动冲板", "limit_up": 45.90, "limit_down": 37.56,
        "no_price_limit": False, "ask_vol": 800.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.003043": q_float})
    ok1, msg1 = mgr.manual_buy("sz.003043", "浮动冲板", score=80)
    assert ok1, msg1
    p1 = next(p for p in db.desk_positions_load("board") if p["code"] == "sz.003043")
    assert 45.15 <= p1["cost_price"] < 45.90, f"expected floating fill below limit_up, got {p1['cost_price']}"

    # 2. 涨停板上但卖盘未封死（ask_vol > 0 且非一字板）：照常允许板上实时买入
    q_on_board = {
        **q_float, "price": 49.18, "best_ask": 49.18, "low": 46.50, "high": 49.18,
        "prev_close": 44.71, "pctChg": 10.0, "name": "板上开口", "limit_up": 49.18, "limit_down": 40.24,
        "ask_vol": 260.0,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.002338": q_on_board})
    # 持仓报价缺失时不能按成本估算新仓额度；补齐后仍允许普通板上成交。
    assert not mgr.manual_buy("sz.002338", "板上开口", score=85)[0]
    assert mgr.get_state()['metrics']['total_equity'] is None
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {"sz.003043": q_float, "sz.002338": q_on_board})
    ok2, msg2 = mgr.manual_buy("sz.002338", "板上开口", score=85)
    assert ok2, msg2
    p2 = next(p for p in db.desk_positions_load("board") if p["code"] == "sz.002338")
    assert p2["cost_price"] == 49.18

    # 3. 实时价已回落超出扫板区间（旧告警说距板 1%，实际已跌回距板 5%）：自动跳过不买
    monkeypatch.setattr(mgr, "_board_candidates", lambda cfg, **kw: [{
        "code": "sh.600519", "name": "回落股", "tag": "冲板扫货", "stage": "strike",
        "score": 82, "dist_limit": 1.0, "sector_limit_ups": 0, "re_seal": False,
        "quote_asof": "2026-12-23 09:40:00",
    }])
    q_drop = {
        **q_float, "price": 10.45, "best_ask": 10.46, "low": 10.10, "high": 10.90,
        "prev_close": 10.00, "pctChg": 4.5, "name": "回落股", "limit_up": 11.00, "limit_down": 9.00,
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {
        "sz.003043": q_float, "sz.002338": q_on_board, "sh.600519": q_drop,
    })
    res = mgr.run_cycle(manual=False)
    assert any("已超出扫板区间" in a for a in res["actions"]), res
    assert not mgr.manual_buy("sh.600519", candidate_only=True)[0]
    assert all(p["code"] != "sh.600519" for p in db.desk_positions_load("board"))


def test_leader_desk_candidates_sentiment_gate_vwap_and_ma5_exit(isolated_desk_db, monkeypatch):
    import sync

    now_holder = {"dt": datetime(2026, 12, 23, 10, 15, 0, tzinfo=timezone(timedelta(hours=8)))}
    monkeypatch.setattr(bt, "_now_cn", lambda: now_holder["dt"])
    phase_holder = {"phase": "活跃发酵"}

    def fake_leaders(days=5, force=False):
        now = now_holder["dt"]
        data = {
            "available": True, "complete": True, "data_status": "ok", "trade_date": now.date().isoformat(),
            "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
            "themes": [{"theme": "人形机器人", "is_mainline": True, "count": 6, "active_days": 3}],
            "sentiment": {"phase": phase_holder["phase"], "dt_count": 12, "zb_count": 20, "phase_tone": "warn", "zt_count": 32, "zb_rate": 38.0, "max_lbc": 5},
            "items": [
                {"code": "sz.000573", "name": "粤宏远A", "live_price": 10.40, "live_pct": 4.0, "amt_yi": 4.13},
                {"code": "sz.002100", "name": "容量中军A", "live_price": 20.50, "live_pct": 2.5, "amt_yi": 22.0},
            ],
            "role_groups": [
                {"key": "height", "candidates": [{"code": "sz.000573", "name": "粤宏远A", "sector": "房地产开发", "current_lbc": 5, "turn": 9.7, "amt_yi": 4.13}]},
                {"key": "capacity", "candidates": [{"code": "sz.002100", "name": "容量中军A", "sector": "人形机器人", "theme": "人形机器人", "current_lbc": 2, "amt_yi": 22.0}]},
            ],
            "theme_leaders": [],
            "trend_midcaps": [
                {"code": "sz.002432", "name": "九安医疗", "price": 68.98, "pctChg": 3.4, "amt_yi": 37.9, "cap_yi": 322.0, "turn": 11.8, "sector": "人形机器人", "mainline_match": "人形机器人"},
                {"code": "sh.600895", "name": "张江高科", "price": 29.36, "pctChg": 3.2, "amt_yi": 21.2, "cap_yi": 460.0, "turn": 4.6, "sector": "房地产", "mainline_match": ""},
            ],
        }

        for row in data["items"] + data["trend_midcaps"]:
            row["quote_asof"] = (now - timedelta(seconds=3)).strftime("%Y-%m-%d %H:%M:%S")
        for group in data["role_groups"]:
            group["candidates"][0]["qualified"] = True
        for row in data["trend_midcaps"]:
            row.update(qualified=True, prior_high=row['price'] - .1)
            row["ma5"] = row["price"] * .97
        return data

    monkeypatch.setattr(sync, "fetch_market_leaders", fake_leaders)
    mgr = bt.get_manager("leader")
    mgr.reset_account(100000.0)

    # 1. 候选汇总与 items 实时价回填 + only_mainline_trend 过滤生效
    cands = mgr.refresh_candidates()
    by_c = {c["code"]: c for c in cands}
    assert set(by_c) == {"sz.000573", "sz.002100", "sz.002432", "sh.600895"}
    assert by_c["sz.000573"]["price"] == 10.40 and by_c["sz.000573"]["bucket"] == "core"
    assert by_c["sz.002432"]["tag"] == "主线趋势" and by_c["sh.600895"]["tag"] == "趋势大票"
    mgr.configure({"only_mainline_trend": True})
    cands_main = mgr.refresh_candidates()
    assert "sh.600895" not in {c["code"] for c in cands_main} and "sz.002432" in {c["code"] for c in cands_main}
    mgr.configure({"only_mainline_trend": False})

    def mk_q(name, price, pct, day, *, lu, ld, prev_close, vwap=None, ts_hhmm="101500"):
        vol = 100000000.0
        amt = (vwap if vwap is not None else price) * vol
        return {
            "price": price, "low": min(price, prev_close), "high": max(price, prev_close, vwap or price),
            "best_bid": round(price - .01, 2), "best_ask": round(price + .01, 2),
            "best_bid_shares": 10000, "best_ask_shares": 10000,
            "prev_close": prev_close, "pctChg": pct, "date": day, "amount": amt, "volume": vol,
            "source": "腾讯行情", "quote_ts": f"{day.replace('-', '')}{ts_hhmm}",
            "tradable": True, "is_st": False, "name": name,
            "limit_up": lu, "limit_down": ld, "no_price_limit": False, "ask_vol": 300.0,
        }

    quotes_map = {
        "sz.000573": mk_q("粤宏远A", 10.40, 4.0, "2026-12-23", lu=11.00, ld=9.00, prev_close=10.00, vwap=10.30),
        "sz.002100": mk_q("容量中军A", 20.50, 2.5, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=20.40),
        "sz.002432": mk_q("九安医疗", 68.98, 3.4, "2026-12-23", lu=73.38, ld=60.04, prev_close=66.71, vwap=68.50),
        "sh.600895": mk_q("张江高科", 29.36, 3.2, "2026-12-23", lu=31.30, ld=25.61, prev_close=28.45, vwap=30.00),  # 低于VWAP
    }
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: quotes_map[c] for c in codes if c in quotes_map})

    def next_tick():
        now_holder["dt"] += timedelta(seconds=10)
        for q in quotes_map.values():
            q["quote_ts"] = now_holder["dt"].strftime("%Y%m%d%H%M%S")
            q["amount"] += q["price"] * 10000
            q["volume"] += 10000

    # 2. 冰点防御暂停开仓
    phase_holder["phase"] = "冰点防御"
    mgr.refresh_candidates()
    res_ice = mgr.run_cycle(manual=False)
    assert any("冰点防御" in a for a in res_ice["actions"]) and db.desk_positions_load("leader") == []

    # 3. 分歧加剧 + trend_only_on_divergence：跳过高标龙头与低于 VWAP 的张江高科，仅买入站稳 VWAP 的主线趋势中军九安医疗
    phase_holder["phase"] = "分歧加剧"
    mgr.refresh_candidates()
    check = mgr.run_cycle(manual=False)
    assert "等待新报价确认" in check["message"] and not db.desk_positions_load("leader")
    next_tick()
    res_div = mgr.run_cycle(manual=False)
    held_codes = [p["code"] for p in db.desk_positions_load("leader")]
    assert held_codes == ["sz.002432"], f"expected only trend above VWAP, got {held_codes}, actions={res_div['actions']}"
    assert any("低于分时均价" in a for a in res_div["actions"]), res_div
    # 独立资金隔离：不得影响打板仓
    assert db.desk_positions_load("board") == []

    # 4. 买入拦截校验：封死涨停 / 超承接涨幅上限
    phase_holder["phase"] = "活跃发酵"
    quotes_map["sz.000573"] = mk_q("粤宏远A", 11.00, 10.0, "2026-12-23", lu=11.00, ld=9.00, prev_close=10.00, vwap=10.80)
    next_tick()
    ok_lu, msg_lu = mgr.manual_buy("sz.000573", "粤宏远A")
    assert ok_lu is False and "涨停" in msg_lu
    quotes_map["sz.002100"] = mk_q("容量中军A", 21.70, 8.5, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=21.20)
    next_tick()
    ok_hi, msg_hi = mgr.manual_buy("sz.002100", "容量中军A")
    assert ok_hi is False and "安全承接区间" in msg_hi

    # 5. T+1 持仓管理：涨停格局持有 -> 回落触发移动止盈
    now_holder["dt"] = datetime(2026, 12, 24, 10, 30, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002432"] = mk_q("九安医疗", 75.88, 10.0, "2026-12-24", lu=75.88, ld=62.08, prev_close=68.98, ts_hhmm="103000")
    phase_holder["phase"] = "冰点防御"  # 阻止新买入干扰退出测试
    mgr.refresh_candidates()
    res_lu_hold = mgr.run_cycle(manual=False)
    assert any("连板格局" in a for a in res_lu_hold["actions"]) and len(db.desk_positions_load("leader")) == 1

    now_holder["dt"] = datetime(2026, 12, 24, 11, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002432"] = mk_q("九安医疗", 72.50, 5.10, "2026-12-24", lu=75.88, ld=62.08, prev_close=68.98, ts_hhmm="110000")
    res_trail = mgr.run_cycle(manual=False)
    assert any("冲高回落止盈" in a for a in res_trail["actions"]), res_trail
    assert db.desk_positions_load("leader") == []

    # 6. 未激活移动止盈时，14:35 跌破 5 日线(MA5)确认离场
    now_holder["dt"] = datetime(2026, 12, 23, 10, 20, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002100"] = mk_q("容量中军A", 20.40, 2.0, "2026-12-23", lu=22.00, ld=18.00, prev_close=20.00, vwap=20.30, ts_hhmm="102000")
    phase_holder["phase"] = "活跃发酵"
    assert "等待新报价确认" in mgr.manual_buy("sz.002100")[1]
    next_tick()
    ok_b, msg = mgr.manual_buy("sz.002100", "容量中军A")
    assert ok_b, msg
    monkeypatch.setattr(bt, "_ma5_map", lambda codes, before_day: {"sz.002100": 20.30})
    now_holder["dt"] = datetime(2026, 12, 24, 14, 35, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sz.002100"] = mk_q("容量中军A", 19.90, -2.45, "2026-12-24", lu=22.44, ld=18.36, prev_close=20.40, ts_hhmm="143500")
    res_ma5 = mgr.run_cycle(manual=False)
    assert any("跌破5日线" in a for a in res_ma5["actions"]), res_ma5
    assert db.desk_positions_load("leader") == []

    # 7. 持股满 max_hold_days 自动轮动离场
    now_holder["dt"] = datetime(2026, 12, 23, 10, 25, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sh.600895"] = mk_q("张江高科", 29.40, 3.3, "2026-12-23", lu=31.30, ld=25.61, prev_close=28.45, vwap=29.30, ts_hhmm="102500")
    assert "等待新报价确认" in mgr.manual_buy("sh.600895")[1]
    next_tick()
    ok_c, msg = mgr.manual_buy("sh.600895", "张江高科")
    assert ok_c, msg
    monkeypatch.setattr(bt, "_ma5_map", lambda codes, before_day: {})
    monkeypatch.setattr(pt, "_count_trade_days_between", lambda b, c, current_session=True: 5)
    now_holder["dt"] = datetime(2026, 12, 30, 14, 0, 0, tzinfo=timezone(timedelta(hours=8)))
    quotes_map["sh.600895"] = mk_q("张江高科", 29.80, 1.36, "2026-12-30", lu=32.34, ld=26.46, prev_close=29.40, ts_hhmm="140000")
    res_exp = mgr.run_cycle(manual=False)
    assert any("轮动离场" in a for a in res_exp["actions"]), res_exp
    assert db.desk_positions_load("leader") == []


@pytest.fixture
def leader_market(isolated_desk_db, monkeypatch):
    mgr = bt.get_manager("leader")
    mgr.reset_account(50000)
    code = "sz.001234"
    ctx = dict(now=datetime(2026, 12, 23, 10, 0, tzinfo=pt._CHINA_TZ), phase="活跃发酵",
               code=code, quote={}, feed={}, calls=0)

    def tick(seconds=10, **changes):
        ctx["now"] += timedelta(seconds=seconds)
        q = ctx["quote"]
        q.update(date=ctx["now"].date().isoformat(), quote_ts=ctx["now"].strftime("%Y%m%d%H%M%S"),
                 volume=q.get("volume", 300000000) + 1000, amount=q.get("amount", 3090000000) + 10400)
        q.update(changes)

    tick(0, price=10.4, pctChg=4., prev_close=10., low=10., high=10.45, best_ask=10.41, best_bid=10.39,
         best_ask_shares=2000, best_bid_shares=2000, limit_up=11., limit_down=9., source="腾讯行情",
         tradable=True, is_st=False, name="测试样本")

    def fetch(**kw):
        ctx["calls"] += 1
        if ctx.get("fail"):
            raise TimeoutError()
        stamp = ctx["now"].strftime("%Y-%m-%d %H:%M:%S")
        return dict(dict(available=True, complete=True, data_status="ok", updated_at=stamp, trade_date=stamp[:10],
                         sentiment=dict(phase=ctx["phase"], zt_count=48, zb_count=12, zb_rate=20., dt_count=0, max_lbc=4),
                         trend_midcaps=[dict(code=ctx["code"], name="测试样本", quote_asof=stamp, price=10.4,
                                             pctChg=4., ma5=10., cap_yi=200., amt_yi=30.9, turn=15., qualified=True, prior_high=10.2)]), **ctx["feed"])

    monkeypatch.setattr(bt, "_now_cn", lambda: ctx["now"])
    monkeypatch.setattr(bt.sync, "fetch_market_leaders", fetch)
    monkeypatch.setattr(mgr, "_latest_prices_for", lambda codes, live=True: {c: dict(ctx["quote"]) for c in codes})
    monkeypatch.setattr(mgr, "_dispatch_notify", lambda *a, **kw: None)
    return mgr, ctx, tick


def test_leader_book_and_cash_reconcile_to_cent(leader_market):
    mgr, ctx, tick = leader_market
    code = ctx["code"]
    assert "1/2" in mgr.run_cycle()["message"]
    assert "1/2" in mgr.manual_buy(code)[1]  # 同一报价不能累计
    tick()
    assert mgr.manual_buy(code, score=999, strategy="伪造")[0]
    pos, = db.desk_positions_load("leader")
    assert pos["buy_strategy"] == "趋势大票" and pos["score"] < 100
    # 10.41 + 5bps = 10.42，单票上限 33% (¥16,500) 最多 1500 股，费用 5 + 0.16。
    assert (pos["shares"], pos["cost_price"], pos["buy_fee"]) == (1500, 10.42, 5.16)
    assert db.desk_account_get("leader")["cash"] == 34364.84
    assert "T+1" in mgr.manual_sell(code)[1]
    before = db.desk_equity_load("leader")
    assert before[-1]["total_equity"] == 49964.84
    tick(86400, price=10.9, pctChg=9., high=10.91, best_bid=10.89, best_ask=10.91, best_bid_shares=1499)
    assert "挂单不足" in mgr.manual_sell(code)[1]
    # 买一 10.89 扣滑点后 10.88，卖出 16320 元，费用 13.32 元。
    trade = dict(code=code, name=pos["name"], trade_date=ctx["quote"]["date"], trade_time="10:00:10",
                 shares=1500, price=10.88, amount=16320., fee=13.32, pnl=671.52, pnl_pct=4.29)
    for change, cash in [({}, 50671.51), ({"amount": 16320.01}, 50671.52), ({"pnl": 671.53}, 50671.52),
                         ({"shares": 1400}, 50671.52), ({"fee": float("nan")}, 50671.52),
                         ({"fee": 13.31, "pnl": 671.53}, 50671.52)]:
        with pytest.raises(ValueError):
            db.desk_execute_sell("leader", code, dict(trade, **change), cash)
        assert db.desk_positions_load("leader") == [pos]
        assert db.desk_account_get("leader")["cash"] == 34364.84
        assert len(db.desk_trades_load("leader")) == 1
    tick(best_bid_shares=1500)
    assert mgr.manual_sell(code)[0]
    sold, bought = db.desk_trades_load("leader")
    assert (sold["fee"], sold["amount"], sold["pnl"]) == (13.32, 16320., 671.52)
    assert db.desk_account_get("leader")["cash"] == db.desk_equity_load("leader")[-1]["total_equity"] == 50671.52
    assert not db.desk_positions_load("leader")
    assert not mgr.manual_sell(code)[0] and len(db.desk_trades_load("leader")) == 2


@pytest.mark.parametrize("problem", ["next_day", "old_feed", "missing", "timeout", "stale", "no_vwap", "no_ask", "ice", "late", "no_candidate", "chase"])
def test_leader_never_reuses_a_bad_signal_or_bypasses_protection(leader_market, problem):
    mgr, ctx, tick = leader_market
    code = ctx["code"]
    assert "1/2" in mgr.run_cycle()["message"]
    tick(86400 if problem == "next_day" else 10)
    if problem == "next_day":
        ctx["phase"] = "冰点防御"
    elif problem == "old_feed":
        ctx["feed"]["trade_date"] = "2026-12-22"
    elif problem == "missing":
        ctx["feed"]["sentiment"] = {"phase": "活跃发酵"}
    elif problem == "timeout":
        ctx["fail"] = True
    elif problem == "stale":
        ctx["feed"]["updated_at"] = "2026-12-23 09:59:00"
    elif problem == "no_vwap":
        ctx["quote"]["amount"] = 0
    elif problem == "no_ask":
        ctx["quote"]["best_ask"] = None
    elif problem == "ice":
        ctx["phase"] = "冰点防御"
    elif problem == "late":
        tick(17400)  # 14:50，仍是连续竞价但已过本仓截止时间。
    elif problem == "no_candidate":
        ctx["feed"]["trend_midcaps"] = []
    elif problem == "chase":
        ctx["quote"]["amount"] = ctx["quote"]["volume"] * 10.01
    mgr.run_cycle()
    mgr.run_cycle(manual=True)
    assert not mgr.manual_buy(code)[0]
    assert not mgr._leader_confirmations
    assert not db.desk_trades_load("leader") and db.desk_account_get("leader")["cash"] == 50000
    if problem in ("old_feed", "timeout", "stale", "missing"):
        assert not mgr._cached_leader_candidates and not mgr._last_leader_sentiment and mgr._leader_issue
    if problem == "next_day":
        assert ctx["calls"] > 1 and mgr._last_leader_sentiment["phase"] == "冰点防御"
    with db.connect() as conn:
        assert conn.execute("SELECT decision FROM leader_observations ORDER BY scan_at").fetchone()[0].endswith("1/2")


def test_leader_depth_stale_valuation_and_exit_during_outage(leader_market):
    mgr, ctx, tick = leader_market
    tick(best_ask_shares=350)
    mgr.run_cycle()
    tick()
    mgr.run_cycle()
    pos, = db.desk_positions_load("leader")
    assert pos["shares"] == 300
    before = db.desk_equity_load("leader")
    tick(30, quote_ts="20261223100000")
    mgr.run_cycle(manual=True)
    state = mgr.get_state()
    assert not state["metrics"]["valuation_ok"] and state["metrics"]["total_equity"] is None
    assert state["positions"][0]["current_price"] is None and db.desk_equity_load("leader") == before
    tick(86400, price=9.7, low=9.6, best_bid=9.69, best_ask=9.71, pctChg=-3.)
    ctx["fail"] = True
    assert "止损" in mgr.run_cycle(manual=True)["message"]
    sale, _ = db.desk_trades_load("leader")
    assert sale["action"] == "SELL" and not db.desk_positions_load("leader")
    assert db.desk_account_get("leader")["cash"] == round(50000 + sale["pnl"], 2)


def test_leader_live_drawdown_reduces_or_pauses_after_loss(leader_market):
    mgr, ctx, tick = leader_market
    mgr.configure({"week_drawdown_limit": .5})
    mgr.run_cycle()
    tick()
    mgr.run_cycle()
    old = dict(ctx["quote"])
    tick(86400, price=9.7, low=9.6, best_bid=9.69, best_ask=9.71, pctChg=-3.)
    assert mgr.manual_sell(ctx["code"])[0]
    ctx["code"] = "sz.001235"
    ctx["quote"] = dict(old)
    tick()
    assert "回撤" in mgr.manual_buy(ctx["code"])[1]
    assert "回撤" in mgr.run_cycle()["message"]
    mgr.configure({"week_drawdown_limit": 3.})
    mgr.run_cycle()
    tick()
    mgr.run_cycle()
    pos, = db.desk_positions_load("leader")
    assert pos["shares"] == 1500  # 不再按单笔计划风险缩仓，直接按单票上限 33% 买满。
    tick(86400, price=9.7, low=9.6, best_bid=9.69, best_ask=9.71, pctChg=-3.)
    assert mgr.manual_sell(ctx["code"])[0]
    ctx["code"] = "sz.001236"
    ctx["quote"] = dict(old)
    tick()
    assert "连续 2 笔亏损" in mgr.run_cycle()["message"]
    assert "冷静期" in mgr.manual_buy(ctx["code"])[1]
    assert not db.desk_positions_load("leader")


def test_leader_requires_verified_cap_and_five_previous_sessions(isolated_desk_db, monkeypatch):
    day = "2026-12-23"
    code = "sz.001234"
    days = ["2026-12-16", "2026-12-17", "2026-12-18", "2026-12-21", "2026-12-22"]
    with db.connect() as conn:
        conn.executemany("INSERT INTO daily(code,date,close,volume,amount) VALUES (?,?,?,?,?)",
                         [(code, d, 10., 300000000., 30e8) for d in days + [day]])
    sn = dict(date=day, quote_ts="20261223150000", name="样本", close=10.4, prev_close=10., pctChg=4.,
              open=10., low=9.95, high=10.5, volume=300000000, amount=30e8, limit_up=11., turn=15., float_market_cap=120e8)
    class Clock(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime(2026, 12, 23, 16, tzinfo=tz)
    monkeypatch.setattr(bt.sync, "datetime", Clock)
    def picks():
        market = bt.sync._leader_market(day, days[::-1], {code}, {code: sn})
        return bt.sync._fetch_trend_midcaps(market, set(), [], [])
    assert picks()[0]["cap_yi"] == 120.  # 不能把成交额 / 换手率的 200 亿当作流通市值
    sn["float_market_cap"] = None
    assert picks() == []
    sn["float_market_cap"] = 120e8
    with db.connect() as conn:
        conn.execute("UPDATE daily SET volume=0 WHERE date=?", (days[0],))
    db._setting_set('cache_rev', 'after-correction')
    assert picks() == [] and bt._ma5_map([code], day) == {}


def test_observations_cannot_enter_the_desk_through_another_tag(leader_market):
    mgr, ctx, tick = leader_market
    assert '1/2' in mgr.run_cycle()['message']
    tick()
    code = ctx['code']
    item = dict(code=code, name='样本', current_lbc=3, price=10.4, pctChg=4, amt_yi=30., cap_yi=120.,
                turn=10., ma5=10., theme='机器人', quote_asof='2026-12-23 10:00:10', prior_high=10.2)
    ctx['feed'].update(themes=[dict(theme='机器人', is_mainline=True)], theme_leaders=[item],
                       leader_memory=[dict(item, roles=['二波龙', '人气龙'], qualified=False)],
                       role_groups=[dict(key=k, candidates=[dict(item, qualified=False)])
                                    for k in ('height', 'exchange', 'capacity')], trend_midcaps=[item])
    mgr.run_cycle()
    assert not mgr.manual_buy(code)[0] and not mgr._leader_confirmations
    assert not mgr._cached_leader_candidates and not db.desk_trades_load('leader')
    assert db.desk_account_get('leader')['cash'] == 50000


def test_frozen_leader_prices_calendar_fees_and_unfilled_days(isolated_desk_db):
    from leader_signals import tracking
    codes = ['sz.000001', 'sz.000002', 'sz.000003', 'sz.000004']
    days = ['2026-12-10', '2026-12-11', '2026-12-14', '2026-12-15', '2026-12-16', '2026-12-17', '2026-12-18']
    data = dict(requested_days=5, role_groups=[], theme_leaders=[], data_status='ok',
                trend_midcaps=[dict(code=c, qualified=True) for c in codes])
    for i, day in enumerate(days):
        quotes = {c: dict(name='观察', date=day, quote_asof=day + ' 15:00:00', open=10., high=11., low=9.,
                          close=10. if i == 0 else 10.5, prev_close=10. if i <= 1 else 10.5,
                          limit_up=11., limit_down=9., amount=100000., volume=10000) for c in codes}
        if i == 1:
            quotes[codes[1]]['open'] = 11.
        if i == 2:
            quotes[codes[2]]['close'] = 9.
            quotes[codes[3]]['prev_close'] = 10.49
        cal = days[i::-1]
        if i == 0:
            assert tracking(dict(data, members_loading=True), cal, quotes, record=True) == []
        journal = tracking(data, cal, quotes, record=True)
        if i == 0:
            data['trend_midcaps'][0]['qualified'] = False
            quotes[codes[0]]['close'] = 10.2
            tracking(data, cal, quotes, record=True)
            data['trend_midcaps'] = []
        if i == 1:
            assert journal[0]['periods'][0]['change'] == 5 and journal[0]['periods'][0]['net'] is None
    # 10 元买 100 股，买费 5.01；10.50 卖，卖费 5.54。扣费净收益 39.45/1005.01。
    assert [p['net'] for p in journal[0]['periods']] == [3.93, 3.93, 3.93]
    assert journal[0]['roles'] == {'趋势大票': True}
    assert [r['periods'][0]['status'] for r in journal[1:]] == ['次日涨停未买', '跌停未卖', '缺报价或价格不连续']
    assert all(r['periods'][0]['net'] is None for r in journal[1:])
    bt.get_manager('leader').reset_account(50000)
    assert tracking(data, cal, {}, record=False) == journal
    assert not db.desk_trades_load('leader')


def test_trend_finds_new_breakout_beyond_prior_top_400(isolated_desk_db, monkeypatch):
    days = ['2026-12-' + d for d in ('22', '21', '18', '17', '16', '15', '14', '11', '10', '09')]
    day, code = '2026-12-23', 'sz.001234'
    peers = [f'sz.{i:06d}' for i in range(1, 401)]
    with db.connect() as conn:
        conn.executemany('INSERT INTO daily(code,date,close,volume,amount,high) VALUES (?,?,?,?,?,?)',
                         [(code, d, 10 - i / 10, 10000000, 99500000 - i * 1000000, 10.1) for i, d in enumerate(days)]
                         + [(c, days[0], 10., 20000000, 201000000, 10.2) for c in peers])
        conn.executemany('INSERT INTO stock_profile(code,industries_json) VALUES (?,?)',
                         [(c, '["软件"]') for c in [code, *peers]])
    universe = bt.sync._leader_universe(day)
    assert len(universe) == 401 and code in universe
    monkeypatch.setattr(bt.sync, '_quote_now', lambda: datetime(2026, 12, 23, 16, tzinfo=pt._CHINA_TZ))
    quotes = {c: dict(code=c, date=day, quote_ts='20261223150000', name=c, close=10., prev_close=10.,
                     open=10., low=9.9, high=10.1, volume=20000000, amount=2e8, pctChg=0.) for c in peers}
    quotes[code] = dict(quotes[peers[0]], code=code, name='新启动', close=10.4, high=10.45, pctChg=4.,
                        volume=250000000, amount=25e8, limit_up=11., turn=10., float_market_cap=150e8)
    market = bt.sync._leader_market(day, days, universe, quotes)
    pick, = bt.sync._fetch_trend_midcaps(market, set(), [], [])
    assert pick['code'] == code and pick['qualified'] and pick['peer_count'] == 400


def test_market_wide_leader_memory(isolated_desk_db, monkeypatch):
    sync = bt.sync
    now = datetime(2026, 12, 23, 16, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(sync, '_quote_now', lambda: now)
    calendar = tuple(d.date().isoformat() for d in (now - timedelta(days=i) for i in range(38)) if d.weekday() < 5)
    first, other, gap, rising, future = codes = ['sh.600123', 'sz.001234', 'sz.001235', 'sh.600456', 'sh.600789']
    assert sync._leader_memory(isolated_desk_db, 'empty', calendar) is None
    with db.connect() as conn:
        conn.executemany('INSERT INTO stock_profile(code,industries_json) VALUES (?,?)', [(c, '["软件"]') for c in codes])
        for code in codes:
            prices = [10., 11., 12.1, 13.31, 14.64, 16.10] + [14.5, 14.3] + [14.4] * 10 + [14.2]
            if code == other:
                prices[4:] = [13.31] * (len(prices) - 4)
            if code == rising:
                prices[6:] = [16.11] * (len(prices) - 6)
            if code == future:
                prices = [10.] * 14 + prices[:6]
            for j, close in enumerate(prices):
                i = len(prices) - j - (code == future)
                if code == gap and j == 2:
                    continue
                prev = prices[j - 1] if j else close
                amount = 20e8 if code == other and j == 3 else 10e8
                conn.execute('''INSERT INTO daily(code,date,open,close,high,volume,amount,pctChg,isST,turn_source)
                                VALUES (?,?,?,?,?,?,?,?, '0','test')''',
                             (code, calendar[i], prev, close, max(prev, close), 1e8, amount, (close / prev - 1) * 100))
    memory = sync._leader_memory(isolated_desk_db, 'sample', calendar)
    assert set(memory[0]) == {first, other, rising} and memory[0][other] == [(16, 3, 0)]
    assert set(memory[3]) == {first} and memory[3][first][0] == 14  # 高点早于近10日
    with db.connect() as conn:
        conn.execute('DELETE FROM stock_profile WHERE code=?', (rising,))
    partial = sync._leader_memory(isolated_desk_db, 'partial', calendar)
    assert other not in partial[0] and first in partial[0]
    with db.connect() as conn:
        conn.execute('INSERT INTO stock_profile(code,industries_json) VALUES (?,?)', (rising, '["软件"]'))
    quotes = {c: dict(code=c, name=c, date=calendar[0], quote_ts='20261223150000', close=15., prev_close=14.2,
                      high=15., low=14., open=14.3, amount=30e8, volume=205000000, turn=9. if c == first else 3., limit_up=15.62,
                      pctChg=5.63) for c in codes}
    quotes[rising]['date'] = calendar[1]
    market = sync._leader_market(calendar[0], calendar[1:11], set(codes), quotes)
    result = dict(coverage=dict(total=len(codes)), items=[])
    def scan():
        return sync.ls.watchlist(market, calendar, memory, result, set(), set())
    rows = scan()
    assert [r['code'] for r in rows] == [first, other]
    assert rows[0]['roles'] == ['人气龙', '历史龙头', '二波龙', '龙头反包'] and rows[0]['stage'] == '二波'
    assert rows[0]['trigger'] == 14.4
    assert not any(r['qualified'] for r in rows)
    market['quotes'][first].update(amount=10e8, volume=68000000)
    assert next(r for r in scan() if r['code'] == first)['roles'] == ['历史龙头']
    with db.connect() as conn:
        conn.execute('DELETE FROM daily WHERE code=? AND date=?', (first, calendar[11]))
        conn.execute('UPDATE daily SET amount=NULL WHERE code=? AND date=?', (rising, calendar[16]))
    incomplete = sync._leader_memory(isolated_desk_db, 'gap', calendar)
    assert not incomplete[3] and other not in incomplete[0] and first in incomplete[0]


def test_closed_leader_snapshot_is_for_display_only(leader_market):
    mgr, ctx, tick = leader_market
    tick(6 * 3600)
    ctx['feed']['updated_at'] = '2026-12-23 15:56:00'
    cfg = bt.get_config('leader')
    ctx['feed']['items'] = [dict(code=ctx['code'], latest_zt=False, open_times=4, turn=40)]
    candidate, = mgr._leader_candidates(cfg)
    assert '开板' not in candidate['score_detail'] and mgr.get_state(with_live_quotes=False)['candidates']
    assert mgr._leader_gate(cfg, ctx['now']) and not bt._fresh_leader_time(mgr._leader_asof, ctx['now'])
    tick(86400)
    assert mgr._leader_candidates(cfg) == []


def test_leader_seal_quality_intraday_trend_pace_and_degraded_feed(leader_market):
    import leader_signals as ls

    # 1. 强封板（封单占成交 74.8%）不应因封板后砸盘算内盘(外盘 33%)被误杀；弱封板(1.5%)仍拦截
    q_seal = dict(open=9.4, high=9.71, low=9.35, close=9.71, prev_close=8.83,
                  amount=3.5e8, volume=36500000, outer_vol=12150000, inner_vol=24350000)
    row_strong = dict(first_seal="09:31:03", last_seal="09:31:45", open_times=1,
                      seal_yi=2.62, amt_yi=3.50, price=9.71, turn=5.53, board_type="换手板")
    assert ls.seal_quality(row_strong, q_seal)[0] is True
    assert ls.seal_quality({**row_strong, "seal_yi": 0.05}, q_seal)[0] is False

    # 2. 早盘 10:11 成交按已开盘分钟折算量比，且当日放量突破使实时 MA5 上穿 MA10 时通过；收盘时同样成交额不通过
    bars = [(6.92, 1e8, 38e8, 7.19), (6.40, 1e8, 38e8, 6.50), (6.20, 1e8, 38e8, 6.30),
            (6.22, 1e8, 38e8, 6.35), (6.20, 1e8, 38e8, 6.30)] + [(6.55, 1e8, 38e8, 6.60)] * 5
    q_am = dict(open=7.0, high=7.50, low=6.95, close=7.46, prev_close=6.92, pctChg=7.8,
                amount=24.8e8, volume=3.4e8, quote_asof="2026-12-24 10:11:00")
    m_am = ls.trend_metrics(q_am, bars, [0.5, 1.0, -0.5])
    assert m_am and m_am["qualified"] is True and m_am["amount_ratio"] > 3.0
    assert not ls.trend_metrics(q_am, bars, [0.5, 1.0])["qualified"]
    assert not ls.trend_metrics(q_am, bars[:8] + [(6.55, 0, 0, 6.60)], [0.5, 1.0, -0.5])["qualified"]
    m_pm = ls.trend_metrics({**q_am, "quote_asof": "2026-12-24 15:00:00"}, bars, [0.5, 1.0, -0.5])
    assert m_pm and m_pm["qualified"] is False and m_pm["amount_ratio"] < 1.0

    # 3. 池内偶发单只股报价冲突导致 data_status='degraded' 时，已核验单只候选仍可正常展示
    mgr, ctx, _ = leader_market
    ctx["feed"]["data_status"] = "degraded"
    cands = mgr._leader_candidates(bt.get_config("leader"))
    assert len(cands) == 1 and cands[0]["code"] == ctx["code"]

    # 4. 龙头跟踪(二波龙/反包/强势人气龙)接入可独立开关，退潮股不入池；未达严审的观察股进入 watch_candidates 且绝不可交易
    stamp = ctx["now"].strftime("%Y-%m-%d %H:%M:%S")
    ctx["feed"].update(
        items=[dict(code="sz.000573", open_times=12, board_type="换手板", turn=27.8, live_price=7.3, live_pct=9.9)],
        role_groups=[dict(key="height", candidates=[dict(code="sz.000573", name="粤宏远A", current_lbc=6, amt_yi=8.2, turn=27.8, qualified=False, quote_asof=stamp)])],
        trend_midcaps=[dict(code="sz.002086", name="东方海洋", price=7.08, pctChg=7.08, amt_yi=26.4, cap_yi=118.0, qualified=False, rising=False, breakout=True, quote_asof=stamp)],
        leader_memory=[
            dict(code="sz.002242", name="九阳股份", sector="小家电", price=16.2, pctChg=5.5, amt_yi=32.0, rank=12, stage="二波", trigger=15.90, roles=["人气龙", "历史龙头", "二波龙"], quote_asof=stamp),
            dict(code="sz.002384", name="东山精密", sector="电子", price=67.0, pctChg=-5.0, amt_yi=80.0, rank=3, stage="退潮", roles=["人气龙"], quote_asof=stamp),
        ],
    )
    cands_mem = mgr._leader_candidates(bt.get_config("leader"))
    assert [c["code"] for c in cands_mem] == ["sz.002242"] and cands_mem[0]["tag"] == "二波龙"
    ctx["now"] += timedelta(seconds=1)
    dropped = dict(ctx["quote"], quote_ts=ctx["now"].strftime("%Y%m%d%H%M%S"))
    assert "回落" in mgr._leader_entry(bt.get_config("leader"), ctx["now"], cands_mem[0], dropped)
    watch = mgr.get_state(with_live_quotes=False)["watch_candidates"]
    watch_by_code = {w["code"]: w for w in watch}
    assert "sz.000573" in watch_by_code and "开板 12 次" in watch_by_code["sz.000573"]["buy_block"]
    assert "sz.002086" in watch_by_code and "MA5 未上穿 MA10" in watch_by_code["sz.002086"]["buy_block"]
    assert "sz.002384" not in watch_by_code  # 退潮股不刷屏
    assert not mgr.manual_buy("sz.000573")[0]  # 观察股绝不能下单
    mgr.configure({"use_memory_leaders": False})
    assert mgr._leader_candidates(bt.get_config("leader")) == []

    # 4b. 可配置最大开板次数：默认 2 次拦 3 次开板，放宽至 5 次后正常入池
    ctx["feed"].update(
        items=[dict(code="sz.002017", open_times=3, board_type="换手板", turn=15.0, seal_yi=0.8, amt_yi=20.0, live_price=21.0, live_pct=9.9)],
        role_groups=[dict(key="exchange", candidates=[dict(code="sz.002017", name="东信和平", current_lbc=2, amt_yi=20.0, turn=15.0, qualified=False, quote_asof=stamp)])],
        trend_midcaps=[], leader_memory=[],
    )
    assert mgr._leader_candidates(bt.get_config("leader")) == []
    assert "上限2次" in mgr.get_state(with_live_quotes=False)["watch_candidates"][0]["buy_block"]
    mgr.configure({"max_open_times": 5})
    assert not mgr._leader_candidates(bt.get_config("leader"))  # 不能凭换手和封单猜测其余条件已通过
    ctx["feed"]["role_groups"][0]["candidates"][0]["opens_only"] = True
    cands_relaxed = mgr._leader_candidates(bt.get_config("leader"))
    assert [c["code"] for c in cands_relaxed] == ["sz.002017"]
    mgr.configure({"max_open_times": 2})

    # 5. async_leader=True 状态接口即使后台正在拉取也不阻塞、毫秒级返回且带 leader_loading
    started = bt.threading.Event()
    release = bt.threading.Event()
    orig_fetch = bt.sync.fetch_market_leaders

    def slow_fetch(**kw):
        started.set()
        release.wait(timeout=3.0)
        return orig_fetch(**kw)

    mgr._clear_leaders()
    bt.sync.fetch_market_leaders = slow_fetch
    try:
        t0 = bt.time.monotonic()
        st = mgr.get_state(with_live_quotes=True, async_leader=True)
        elapsed = bt.time.monotonic() - t0
        assert elapsed < 0.5 and st["leader_loading"] is True and st["metrics"]["cash"] == 50000.0
        assert started.wait(timeout=1.0)
    finally:
        release.set()
        bt.sync.fetch_market_leaders = orig_fetch
        deadline = bt.time.monotonic() + 2.0
        while mgr._leader_refreshing and bt.time.monotonic() < deadline:
            bt.time.sleep(0.01)


def test_tail_desk_uses_tail_arbitrage_engine(isolated_desk_db, monkeypatch):
    """尾盘套利独立仓（desk_id='tail'）必须使用 arbitrage.fetch_tail_buy_radar 引擎并支持模式/评分/双创过滤。"""
    import arbitrage

    calls = []

    def fake_radar(*, mode="standard", exclude_kcb=False, force=False):
        calls.append((mode, exclude_kcb, force))
        return {
            "available": True,
            "trade_date": "2026-12-30",
            "items": [
                {
                    "code": "sz.300389", "name": "艾比森", "board": "创业20cm", "price": 12.78, "pctChg": 7.3,
                    "vwap_bias_pct": 2.52, "close_pos_pct": 93.0, "turn": 3.58, "vol_ratio": 2.6, "amt_yi": 1.24,
                    "outer_ratio": 55.0, "score": 96.0, "tags": ["站稳均价", "光头强势"], "quote_date": "2026-12-30", "quote_time": "143500",
                },
                {
                    "code": "sh.601678", "name": "滨化股份", "board": "主板", "price": 4.49, "pctChg": 3.46,
                    "vwap_bias_pct": 0.19, "close_pos_pct": 76.0, "turn": 3.50, "vol_ratio": 1.65, "amt_yi": 3.23,
                    "outer_ratio": 62.0, "score": 87.0, "tags": ["放量1.6x", "外盘抢筹"], "quote_date": "2026-12-30", "quote_time": "143500",
                },
                {
                    "code": "sz.002221", "name": "低分样本", "board": "主板", "price": 2.84, "pctChg": 2.1,
                    "vwap_bias_pct": 0.1, "close_pos_pct": 71.0, "turn": 3.1, "vol_ratio": 1.1, "amt_yi": 0.9,
                    "outer_ratio": 51.0, "score": 68.0, "tags": ["站稳均价"], "quote_date": "2026-12-30", "quote_time": "143500",
                },
            ],
        }

    monkeypatch.setattr(arbitrage, "fetch_tail_buy_radar", fake_radar)
    mgr = bt.get_manager("tail")
    assert mgr.label == "IKUN战法独立仓"

    # 1. 默认标准模式 + min_score=75 + min_amount_yi=1.2 -> 命中艾比森与滨化股份，过滤低分样本
    cands = mgr.refresh_candidates()
    assert calls[-1] == ("standard", False, True)
    assert [c["code"] for c in cands] == ["sz.300389", "sh.601678"]
    assert cands[0]["tag"] == "尾盘套利·标准" and "距均价 +2.52%" in cands[0]["summary"] and "收位 93%" in cands[0]["summary"]

    # 2. 开启排除双创 + 放宽模式 + 最低分 80 -> 仅剩主板滨化股份，且传递 exclude_kcb=True
    mgr.configure({"tail_mode": "relaxed", "exclude_gem_star": True, "min_score": 80})
    cands2 = mgr.refresh_candidates()
    assert calls[-1] == ("relaxed", True, True)
    assert [c["code"] for c in cands2] == ["sh.601678"] and cands2[0]["tag"] == "尾盘套利·放宽"


def test_tail_scan_cannot_trade_old_signals_or_overwrite_equity(isolated_desk_db, monkeypatch):
    now = datetime(2026, 12, 30, 14, 35, tzinfo=pt._CHINA_TZ)
    monkeypatch.setattr(bt, '_now_cn', lambda: now)
    mgr = bt.get_manager('tail')
    code = 'sz.001234'
    item = dict(code=code, name='样本', score=90, amt_yi=3, price=10.4, pctChg=4.,
                quote_date='2026-12-30', quote_time='143500')
    feed = dict(available=True, trade_date=item['quote_date'], items=[item])
    monkeypatch.setattr(bt.arbitrage, 'fetch_tail_buy_radar', lambda **kw: feed)
    quote = dict(price=10.4, pctChg=4., prev_close=10., low=10., high=10.45, amount=3e8, volume=29000000,
                 limit_up=11., limit_down=9., source='腾讯行情', tradable=True, is_st=False,
                 date=item['quote_date'], quote_ts='20261230143500')
    quotes = {code: quote}
    monkeypatch.setattr(mgr, '_latest_prices_for', lambda *a, **kw: quotes)
    monkeypatch.setattr(mgr, '_dispatch_notify', lambda *a, **kw: None)
    assert mgr.refresh_candidates()
    feed['available'] = False
    mgr.run_cycle(manual=True)
    assert not db.desk_trades_load('tail') and not mgr.get_state()['candidates']
    assert not mgr.manual_buy(code, candidate_only=True)[0]
    feed['available'] = True
    for day, stamp in [('2026-12-29', '143500'), ('2026-12-30', '143300'), ('2026-12-30', '143501')]:
        item.update(quote_date=day, quote_time=stamp)
        mgr.run_cycle(manual=True)
        assert not db.desk_trades_load('tail')
    item.update(quote_time='143500')
    mgr.run_cycle(manual=True)
    trade, = db.desk_trades_load('tail')
    cash = db.desk_account_get('tail')['cash']
    assert cash == round(50000 - trade['amount'] - trade['fee'], 2)
    verified = db.desk_equity_load('tail')
    quotes.clear()
    mgr.run_cycle(manual=True)
    assert mgr.get_state()['metrics']['total_equity'] is None
    assert verified and db.desk_equity_load('tail') == verified
    assert db.desk_account_get('tail')['cash'] == cash


@pytest.mark.parametrize('desk', ['tail', 'board'])
def test_independent_desk_rejects_balanced_but_wrong_fee(isolated_desk_db, desk):
    db.desk_account_reset(desk, 50000.)
    pos = dict(code='sz.001234', name='样本', shares=1000, cost_price=10., buy_fee=5.09, buy_date='2026-12-30')
    trade = dict(code=pos['code'], name=pos['name'], shares=1000, price=10., amount=10000., fee=5.09,
                 trade_date=pos['buy_date'], trade_time='14:45:00')
    with pytest.raises(ValueError, match='费率'):
        db.desk_execute_buy(desk, pos, trade, 39994.91)
    assert db.desk_account_get(desk)['cash'] == 50000.
    assert not db.desk_positions_load(desk) and not db.desk_trades_load(desk)
