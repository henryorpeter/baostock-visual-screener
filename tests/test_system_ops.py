"""Tests for system_ops: personal data backup/restore, cache prune, health telemetry, log redaction, and request coalescing."""

import asyncio
import json
import logging
from pathlib import Path

import pytest

import db
import paper_trader as pt
import system_ops
import web_server


def _asgi_call(app, method, path, query_string="", json_body=None):
    body = b"" if json_body is None else json.dumps(json_body, ensure_ascii=False).encode("utf-8")
    headers = [(b"host", b"127.0.0.1:8506")]
    if json_body is not None:
        headers.append((b"content-type", b"application/json"))
    sent = {"done": False}
    out = {"status": 0, "headers": {}, "body": bytearray()}

    async def receive():
        if sent["done"]:
            return {"type": "http.disconnect"}
        sent["done"] = True
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            out["status"] = msg["status"]
            out["headers"] = {k.decode().lower(): v.decode() for k, v in msg.get("headers", [])}
        elif msg["type"] == "http.response.body":
            out["body"].extend(msg.get("body", b""))

    scope = {
        "type": "http", "asgi": {"version": "3.0"}, "http_version": "1.1",
        "method": method, "scheme": "http", "path": path,
        "query_string": query_string.encode("utf-8"),
        "headers": headers, "client": ("127.0.0.1", 12345), "server": ("127.0.0.1", 8506),
    }
    asyncio.run(app(scope, receive, send))
    return out["status"], out["headers"], bytes(out["body"])


@pytest.fixture
def isolated_ops_db(tmp_path, monkeypatch):
    monkeypatch.setattr(db, "CACHE_DB", tmp_path / "ops_cache.sqlite3")
    monkeypatch.setattr(db, "_CACHE_INIT_PATH", None)
    db._invalidate_status_cache()
    db._init_cache()
    return tmp_path / "ops_cache.sqlite3"


def test_backup_export_restore_atomic_and_secret_preservation(isolated_ops_db):
    db.watchlist_add("sh.600519", "贵州茅台")
    db.paper_account_reset(120000.0)
    db.paper_execute_buy(
        {"code": "sh.600519", "name": "贵州茅台", "shares": 100, "cost_price": 100.0, "buy_fee": 5.10,
         "buy_date": "2026-12-10", "buy_strategy": "2560战法", "buy_reason": "测试", "stop_loss": 95.0,
         "take_profit": 115.0, "high_water": 105.0, "score": 88.0, "draw_note": "", "exit_plan": ""},
        {"trade_date": "2026-12-10", "trade_time": "10:00:00", "code": "sh.600519", "name": "贵州茅台",
         "price": 100.0, "shares": 100, "amount": 10000.0, "fee": 5.10, "strategy": "2560战法", "reason": "买"},
        109994.90,
    )
    db.paper_equity_upsert("2026-12-10", 109994.90, 10000.0, 119994.90, 0.0, 1, 3200.0)
    pt.save_config({"notify_enabled": True, "notify_token": "SECRET_TOKEN_999", "notify_secret": "SIGN_SECRET_888"})

    # 1. Default export strips secrets; include_secrets=True preserves them.
    redacted = system_ops.export_user_backup(include_secrets=False)
    assert redacted["schema"] == system_ops.BACKUP_SCHEMA
    assert redacted["secrets_included"] is False
    assert len(redacted["watchlist"]) == 1
    assert len(redacted["paper_positions"]) == 1
    assert len(redacted["paper_trades"]) == 1
    assert len(redacted["paper_equity"]) == 1
    parsed_cfg = json.loads(redacted["settings"]["paper_config"])
    assert parsed_cfg["notify_token"] == "" and parsed_cfg["notify_secret"] == ""

    full = system_ops.export_user_backup(include_secrets=True)
    assert json.loads(full["settings"]["paper_config"])["notify_token"] == "SECRET_TOKEN_999"

    # 2. Invalid restore payload raises ValueError and does NOT wipe existing data.
    with pytest.raises(ValueError):
        system_ops.restore_user_backup({"schema": "wrong"})
    bad = dict(redacted, paper_positions=[{"code": "bad_code", "shares": 100, "cost_price": 10.0}])
    with pytest.raises(ValueError):
        system_ops.restore_user_backup(bad)
    assert len(db.watchlist_load()) == 1 and len(db.paper_positions_load()) == 1

    # 3. Wipe watchlist & positions, restore redacted backup -> restores all ledger data AND keeps existing secrets.
    db.watchlist_remove("sh.600519")
    db.paper_account_reset(50000.0)
    res = system_ops.restore_user_backup(redacted)
    assert res["ok"] is True and res["watchlist"] == 1 and res["positions"] == 1 and res["trades"] == 1
    assert db.watchlist_load()[0][0] == "sh.600519"
    assert db.paper_account_get()["cash"] == 109994.90
    assert pt.get_config()["notify_token"] == "SECRET_TOKEN_999"


def test_backup_and_restore_includes_independent_desks_and_stays_compatible(isolated_ops_db):
    import board_trader as bt

    bt.save_config("board", {"initial_cash": 80000.0, "min_rush_score": 78})
    db.desk_account_reset("board", 80000.0)
    db.desk_execute_buy(
        "board",
        {
            "code": "sz.002361", "name": "神剑股份", "shares": 1000, "cost_price": 10.0,
            "buy_fee": 5.1, "buy_date": "2026-12-21", "buy_strategy": "冲板扫货",
            "buy_reason": "冲板扫货", "stop_loss": 9.5, "high_water": 10.0, "score": 82.0,
        },
        {
            "trade_date": "2026-12-21", "trade_time": "10:05:00", "code": "sz.002361", "name": "神剑股份",
            "price": 10.0, "shares": 1000, "amount": 10000.0, "fee": 5.1, "strategy": "冲板扫货", "reason": "打板",
        },
        69994.9,
    )
    db.desk_equity_upsert("board", "2026-12-21", 69994.9, 10000.0, 79994.9, -0.01, 1)

    snap = system_ops.export_user_backup()
    assert len(snap["desk_positions"]) == 1 and len(snap["desk_trades"]) == 1
    assert "desk_config_board" in snap["settings"]

    # 清空打板仓后恢复备份，独立资金/持仓/交割单/配置全部还原
    db.desk_account_reset("board", 50000.0)
    bt.save_config("board", {"min_rush_score": 60})
    res = system_ops.restore_user_backup(snap)
    assert res["ok"] is True and res["desk_positions"] == 1 and res["desk_trades"] == 1
    assert db.desk_account_get("board")["cash"] == 69994.9
    assert db.desk_positions_load("board")[0]["code"] == "sz.002361"
    assert bt.get_config("board")["min_rush_score"] == 78

    # 旧版备份（不含 desk_* 键）恢复时不应清空已有独立交易台数据
    legacy = {k: v for k, v in snap.items() if not k.startswith("desk_")}
    res_old = system_ops.restore_user_backup(legacy)
    assert res_old["ok"] is True
    assert db.desk_positions_load("board")[0]["code"] == "sz.002361"


def test_prune_cache_preserves_ledger_and_daily(isolated_ops_db):
    db.watchlist_add("sz.002361", "神剑股份")
    with db.connect(timeout=15) as conn:
        conn.execute(
            "INSERT INTO daily(code,date,open,high,low,close,volume,amount,turn,pctChg,isST) "
            "VALUES ('sz.002361','2020-01-02',5,6,4,5.5,1000,5500,1,2,'0')"
        )
        conn.execute(
            "INSERT INTO stock_profile(code,industries_json,region,concepts_json,themes_json,updated_at) "
            "VALUES ('sz.002361','[]','','[]','[]','2020-01-02')"
        )
        conn.execute(
            "INSERT INTO radar_log(uid,day,time,code,name,tag) VALUES ('u1','2020-01-02','10:00','sz.002361','神剑股份','急拉')"
        )

    res = system_ops.prune_expired_cache(keep_days=30, vacuum=True)
    assert res["ok"] is True
    assert res["deleted"]["stock_profile"] == 1
    assert res["deleted"]["radar_log"] == 1
    with db.connect(timeout=15) as conn:
        assert conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0] == 1
        assert conn.execute("SELECT COUNT(*) FROM watchlist").fetchone()[0] == 1


def test_source_health_log_redaction_coalescer_and_api(isolated_ops_db):
    system_ops.install_log_handler()
    logging.getLogger("test.ops").warning(
        "push failed https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=TOPSECRET123 and token=MYTOK"
    )
    logs = system_ops.recent_logs(20)
    assert logs and "TOPSECRET123" not in logs[0]["message"] and "MYTOK" not in logs[0]["message"]

    system_ops.record_source_result("https://qt.gtimg.cn/q=sh600519", True, latency_ms=42.3)
    system_ops.record_source_result("https://bad.example.com/api", False, error="timeout key=ABC999")
    snap = {r["host"]: r for r in system_ops.source_health_snapshot()}
    assert snap["qt.gtimg.cn"]["status"] == "ok" and snap["qt.gtimg.cn"]["last_latency_ms"] == 42
    assert snap["bad.example.com"]["status"] == "degraded" and "ABC999" not in snap["bad.example.com"]["last_error"]

    # Coalescer merges concurrent calls into one execution.
    calls = {"n": 0}
    async def run_concurrent():
        async def work():
            calls["n"] += 1
            await asyncio.sleep(0.05)
            return {"v": calls["n"]}
        return await asyncio.gather(
            system_ops.COALESCER.run("k_test", work, ttl_seconds=0.0),
            system_ops.COALESCER.run("k_test", work, ttl_seconds=0.0),
            system_ops.COALESCER.run("k_test", work, ttl_seconds=0.0),
        )
    results = asyncio.run(run_concurrent())
    assert calls["n"] == 1 and all(r == {"v": 1} for r in results)

    # HTTP endpoints check
    st_h, _, raw_h = _asgi_call(web_server.web_app, "GET", "/api/system/health")
    assert st_h == 200 and "sources" in json.loads(raw_h)
    st_b, hdr_b, raw_b = _asgi_call(web_server.web_app, "GET", "/api/system/backup")
    assert st_b == 200 and "attachment" in hdr_b.get("content-disposition", "")
    backup_obj = json.loads(raw_b)
    assert backup_obj["schema"] == system_ops.BACKUP_SCHEMA
    st_r, _, raw_r = _asgi_call(web_server.web_app, "POST", "/api/system/restore", json_body=backup_obj)
    assert st_r == 200 and json.loads(raw_r)["ok"] is True
    st_p, _, raw_p = _asgi_call(web_server.web_app, "POST", "/api/system/prune-cache", json_body={"keep_days": 30})
    assert st_p == 200 and json.loads(raw_p)["ok"] is True
    st_bad, _, _ = _asgi_call(web_server.web_app, "POST", "/api/system/prune-cache", json_body={"keep_days": 0})
    assert st_bad == 400


def test_eastmoney_push2_auto_failover_and_cooldown(monkeypatch):
    import sync

    with sync._EM_PUSH_COOLDOWN_LOCK:
        sync._EM_PUSH_COOLDOWN.clear()
    with system_ops._SRC_LOCK:
        system_ops._SOURCE_STATS.pop("push2.eastmoney.com", None)
        system_ops._SOURCE_STATS.pop("push2test.eastmoney.com", None)

    seen_urls = []

    def fake_direct(url, params, referer, timeout=12, retries=3):
        seen_urls.append(url)
        if "push2.eastmoney.com" in url:
            raise RuntimeError("server closed abruptly")
        system_ops.record_source_result(url, True, latency_ms=55.0)
        return {"data": {"ok": True}}

    monkeypatch.setattr(sync, "_https_json_direct", fake_direct)
    # 1. First call tries push2, fails over to push2test immediately, and marks failover status.
    res1 = sync._https_json("https://push2.eastmoney.com/api/qt/clist/get", {"pn": 1}, "https://quote.eastmoney.com/", timeout=4, retries=1)
    assert res1 == {"data": {"ok": True}}
    assert seen_urls == [
        "https://push2.eastmoney.com/api/qt/clist/get",
        "https://push2test.eastmoney.com/api/qt/clist/get",
    ]
    snap = {r["host"]: r for r in system_ops.source_health_snapshot()}
    assert snap["push2.eastmoney.com"]["status"] == "failover"
    assert snap["push2.eastmoney.com"]["failover_to"] == "push2test.eastmoney.com"
    assert snap["push2test.eastmoney.com"]["status"] == "ok"

    # 2. Second call during cooldown goes straight to push2test without hammering push2.
    res2 = sync._https_json("https://push2.eastmoney.com/api/qt/clist/get", {"pn": 2}, "https://quote.eastmoney.com/", timeout=4, retries=1)
    assert res2 == {"data": {"ok": True}}
    assert seen_urls == [
        "https://push2.eastmoney.com/api/qt/clist/get",
        "https://push2test.eastmoney.com/api/qt/clist/get",
        "https://push2test.eastmoney.com/api/qt/clist/get",
    ]
    with sync._EM_PUSH_COOLDOWN_LOCK:
        sync._EM_PUSH_COOLDOWN.clear()


def test_auto_backup_personal_data_daily_rotation_and_isolation(isolated_ops_db, tmp_path):
    # Isolated test DB with default backup_dir=None must NOT touch user's Documents directory.
    assert system_ops.auto_backup_personal_data() is None

    db.watchlist_add("sh.600519", "贵州茅台")
    bdir = tmp_path / "backups"
    bdir.mkdir()
    # Pre-seed 8 older daily backups + 1 unrelated file that must never be deleted.
    for day in range(1, 9):
        (bdir / f"klineradar-backup-2026-01-{day:02d}.json").write_text("{}", encoding="utf-8")
    unrelated = bdir / "my-notes.json"
    unrelated.write_text("keep", encoding="utf-8")

    out = system_ops.auto_backup_personal_data(backup_dir=bdir, keep_days=7, overwrite_today=False)
    assert out is not None
    p = Path(out)
    assert p.exists()
    data = json.loads(p.read_text(encoding="utf-8"))
    assert data["schema"] == system_ops.BACKUP_SCHEMA
    assert data["secrets_included"] is False
    assert [w["code"] for w in data["watchlist"]] == ["sh.600519"]

    # Rotation keeps newest 7 daily files and never deletes unrelated files.
    daily_files = sorted(f.name for f in bdir.iterdir() if f.name.startswith("klineradar-backup-"))
    assert len(daily_files) == 7 and p.name in daily_files
    assert unrelated.exists()

    # overwrite_today=False skips rewriting existing file; overwrite_today=True refreshes it.
    db.watchlist_add("sz.000001", "平安银行")
    system_ops.auto_backup_personal_data(backup_dir=bdir, keep_days=7, overwrite_today=False)
    assert len(json.loads(p.read_text(encoding="utf-8"))["watchlist"]) == 1
    system_ops.auto_backup_personal_data(backup_dir=bdir, keep_days=7, overwrite_today=True)
    assert len(json.loads(p.read_text(encoding="utf-8"))["watchlist"]) == 2
