"""KLineRadar 系统运维与健康自诊模块：个人数据备份恢复、缓存清理、上游数据源健康、环形告警日志与请求合并。"""

import asyncio
from collections import deque
from datetime import datetime, timedelta, timezone
import json
import logging
import math
import os
from pathlib import Path
import re
import threading
import time
import urllib.parse

import db
import resident

_CHINA_TZ = timezone(timedelta(hours=8))
BACKUP_SCHEMA = "klineradar-backup-v1"
AUTO_BACKUP_DIR = Path.home() / "Documents" / "KLineRadar_Backups"
_AUTO_BACKUP_RE = re.compile(r"^klineradar-backup-\d{4}-\d{2}-\d{2}\.json$")
_CODE_RE = re.compile(r"^(?:sh|sz|bj)\.\d{6}$")
_SECRET_QUERY_RE = re.compile(r"((?:key|token|secret|sendkey|sign)=)[^&\s\"']+", re.IGNORECASE)
_FEISHU_HOOK_RE = re.compile(r"(https?://open\.feishu\.cn/open-apis/bot/v2/hook/)[A-Za-z0-9_-]+", re.IGNORECASE)
_WECOM_HOOK_RE = re.compile(r"(https?://qyapi\.weixin\.qq\.com/cgi-bin/webhook/send\?key=)[^&\s\"']+", re.IGNORECASE)

_SETTINGS_BACKUP_KEYS = ("paper_config", "auto_sync_config", "radar_config", "desk_config_board", "desk_config_tail", "desk_config_leader", "hithink_config")
_VALID_DESK_IDS = ("board", "tail", "leader")
_SECRET_FIELDS_BY_KEY = {
    "paper_config": ("notify_token", "notify_secret"),
    "radar_config": ("feishu_webhook", "feishu_secret"),
    "hithink_config": ("api_key",),
}


def redact_secrets(text):
    """屏蔽日志或错误信息中可能泄露的 Webhook / Token 密钥。"""
    s = str(text or "")
    s = _FEISHU_HOOK_RE.sub(r"\1***", s)
    s = _WECOM_HOOK_RE.sub(r"\1***", s)
    s = _SECRET_QUERY_RE.sub(r"\1***", s)
    return s


# ==================== 内存环形告警日志 ====================

_LOG_LOCK = threading.Lock()
_LOG_RING = deque(maxlen=100)
_LOG_HANDLER_INSTALLED = False


class _RingLogHandler(logging.Handler):
    def emit(self, record):
        if record.levelno < logging.WARNING:
            return
        try:
            msg = redact_secrets(self.format(record) if self.formatter else record.getMessage())
            ts = datetime.fromtimestamp(record.created, _CHINA_TZ).strftime("%m-%d %H:%M:%S")
            entry = {
                "ts": ts,
                "level": record.levelname,
                "logger": record.name or "root",
                "message": msg[:400],
            }
            with _LOG_LOCK:
                _LOG_RING.append(entry)
        except Exception:
            pass


def install_log_handler():
    global _LOG_HANDLER_INSTALLED
    with _LOG_LOCK:
        if _LOG_HANDLER_INSTALLED:
            return
        handler = _RingLogHandler(level=logging.WARNING)
        logging.getLogger().addHandler(handler)
        _LOG_HANDLER_INSTALLED = True


def recent_logs(limit=50):
    with _LOG_LOCK:
        items = list(_LOG_RING)
    return list(reversed(items[-max(1, min(int(limit), 100)):]))


# ==================== 上游数据源健康追踪 ====================

_SRC_LOCK = threading.Lock()
_SOURCE_STATS = {}


def _host_from_url(url_or_host):
    s = str(url_or_host or "").strip()
    if "://" in s:
        try:
            return (urllib.parse.urlparse(s).hostname or s).lower()
        except Exception:
            return s.lower()
    return s.lower()


def record_source_result(url_or_host, ok, *, error="", latency_ms=None):
    host = _host_from_url(url_or_host)
    if not host:
        return
    now_str = datetime.now(_CHINA_TZ).strftime("%H:%M:%S")
    now_ts = time.time()
    with _SRC_LOCK:
        entry = _SOURCE_STATS.setdefault(host, {
            "host": host,
            "ok_count": 0,
            "err_count": 0,
            "consecutive_err": 0,
            "last_ok_at": "",
            "last_ok_ts": 0.0,
            "last_err_at": "",
            "last_err_ts": 0.0,
            "last_error": "",
            "last_latency_ms": None,
        })
        if latency_ms is not None and math.isfinite(float(latency_ms)) and float(latency_ms) >= 0:
            entry["last_latency_ms"] = int(round(float(latency_ms)))
        if ok:
            entry["ok_count"] += 1
            entry["consecutive_err"] = 0
            entry["failover_to"] = ""
            entry["last_ok_at"] = now_str
            entry["last_ok_ts"] = now_ts
        else:
            entry["err_count"] += 1
            entry["consecutive_err"] += 1
            entry["failover_to"] = ""
            entry["last_err_at"] = now_str
            entry["last_err_ts"] = now_ts
            entry["last_error"] = redact_secrets(error)[:200]


def record_source_failover(primary_host, backup_host, *, error=""):
    """主节点被上游限流/断开但已自动无缝切至备用节点时，记录为已切备用而非红警故障。"""
    host = _host_from_url(primary_host)
    if not host:
        return
    now_str = datetime.now(_CHINA_TZ).strftime("%H:%M:%S")
    now_ts = time.time()
    with _SRC_LOCK:
        entry = _SOURCE_STATS.setdefault(host, {
            "host": host,
            "ok_count": 0,
            "err_count": 0,
            "consecutive_err": 0,
            "failover_to": "",
            "last_ok_at": "",
            "last_ok_ts": 0.0,
            "last_err_at": "",
            "last_err_ts": 0.0,
            "last_error": "",
            "last_latency_ms": None,
        })
        entry["consecutive_err"] = 0
        entry["failover_to"] = _host_from_url(backup_host)
        entry["last_err_at"] = now_str
        entry["last_err_ts"] = now_ts
        entry["last_error"] = redact_secrets(error)[:200]


def source_health_snapshot():
    with _SRC_LOCK:
        rows = []
        for item in _SOURCE_STATS.values():
            if item.get("failover_to"):
                status = "failover"
            elif item["consecutive_err"] >= 3:
                status = "error"
            elif item["consecutive_err"] >= 1:
                status = "degraded"
            else:
                status = "ok"
            rows.append({
                "host": item["host"],
                "status": status,
                "failover_to": item.get("failover_to") or "",
                "ok_count": item["ok_count"],
                "err_count": item["err_count"],
                "consecutive_err": item["consecutive_err"],
                "last_ok_at": item["last_ok_at"],
                "last_err_at": item["last_err_at"],
                "last_error": item["last_error"],
                "last_latency_ms": item["last_latency_ms"],
            })
    order = {"error": 0, "degraded": 1, "failover": 2, "ok": 3}
    rows.sort(key=lambda r: (order.get(r["status"], 9), -(r["err_count"]), r["host"]))
    return rows


# ==================== 并发请求合并（Single-Flight） ====================

class AsyncCoalescer:
    """合并同一热键的并发异步请求并带短 TTL 缓存，防止多标签页/多端同时刷新触发上游限流。"""

    def __init__(self):
        self._inflight = {}
        self._cache = {}

    async def run(self, key, factory, *, ttl_seconds=1.5, bypass=False):
        now = time.monotonic()
        if not bypass and ttl_seconds > 0:
            cached = self._cache.get(key)
            if cached is not None and (now - cached[0]) < ttl_seconds:
                return cached[1]
        if not bypass:
            task = self._inflight.get(key)
            if task is not None and not task.done():
                return await asyncio.shield(task)
        task = asyncio.create_task(factory())
        if not bypass:
            self._inflight[key] = task
        try:
            result = await asyncio.shield(task)
            if ttl_seconds > 0:
                self._cache[key] = (time.monotonic(), result)
                if len(self._cache) > 128:
                    oldest = min(self._cache.items(), key=lambda kv: kv[1][0])[0]
                    self._cache.pop(oldest, None)
            return result
        finally:
            if self._inflight.get(key) is task:
                self._inflight.pop(key, None)


COALESCER = AsyncCoalescer()


# ==================== 个人数据一键备份与原子恢复 ====================

def _strip_setting_secrets(key, raw_value):
    secret_fields = _SECRET_FIELDS_BY_KEY.get(key)
    if not secret_fields:
        return raw_value
    try:
        parsed = json.loads(raw_value)
    except Exception:
        return raw_value
    if not isinstance(parsed, dict):
        return raw_value
    cleaned = dict(parsed)
    for field in secret_fields:
        if field in cleaned:
            cleaned[field] = ""
    return json.dumps(cleaned, ensure_ascii=False)


def _merge_existing_secrets(key, incoming_raw, existing_raw):
    secret_fields = _SECRET_FIELDS_BY_KEY.get(key)
    if not secret_fields or not existing_raw:
        return incoming_raw
    try:
        inc = json.loads(incoming_raw)
        ext = json.loads(existing_raw)
    except Exception:
        return incoming_raw
    if not isinstance(inc, dict) or not isinstance(ext, dict):
        return incoming_raw
    merged = dict(inc)
    for field in secret_fields:
        if not str(merged.get(field) or "").strip() and str(ext.get(field) or "").strip():
            merged[field] = ext[field]
    return json.dumps(merged, ensure_ascii=False)


def export_user_backup(*, include_secrets=False):
    """导出自选股、模拟交易完整账本与个人配置（默认脱敏推送密钥）。"""
    db._init_cache()
    with db.connect(timeout=30) as conn:
        conn.execute("BEGIN")
        watchlist = [
            {"code": r[0], "name": r[1], "added_at": r[2]}
            for r in conn.execute("SELECT code, name, added_at FROM watchlist ORDER BY added_at DESC, code")
        ]
        acct_row = conn.execute(
            "SELECT initial_cash, cash, updated_at FROM paper_account WHERE id=1"
        ).fetchone()
        paper_account = (
            {"initial_cash": float(acct_row[0]), "cash": float(acct_row[1]), "updated_at": str(acct_row[2])}
            if acct_row else None
        )
        pos_cols = [
            "code", "name", "shares", "cost_price", "buy_fee", "buy_date", "buy_strategy",
            "buy_reason", "stop_loss", "take_profit", "high_water", "score", "draw_note",
            "exit_plan", "partial_sold",
        ]
        paper_positions = [
            dict(zip(pos_cols, row))
            for row in conn.execute(f"SELECT {','.join(pos_cols)} FROM paper_positions ORDER BY buy_date, code")
        ]
        trade_cols = [
            "trade_date", "trade_time", "action", "code", "name", "price", "shares",
            "amount", "fee", "pnl", "pnl_pct", "strategy", "reason",
        ]
        paper_trades = [
            dict(zip(trade_cols, row))
            for row in conn.execute(f"SELECT {','.join(trade_cols)} FROM paper_trades ORDER BY id ASC")
        ]
        eq_cols = ["day", "cash", "market_value", "total_equity", "return_pct", "positions_cnt", "benchmark_close"]
        paper_equity = [
            dict(zip(eq_cols, row))
            for row in conn.execute(f"SELECT {','.join(eq_cols)} FROM paper_equity ORDER BY day ASC")
        ]
        da_cols = ["desk_id", "initial_cash", "cash", "updated_at"]
        desk_accounts = [
            dict(zip(da_cols, row))
            for row in conn.execute(f"SELECT {','.join(da_cols)} FROM desk_account ORDER BY desk_id")
        ]
        dp_cols = [
            "desk_id", "code", "name", "shares", "cost_price", "buy_fee", "buy_date",
            "buy_strategy", "buy_reason", "stop_loss", "high_water", "score",
        ]
        desk_positions = [
            dict(zip(dp_cols, row))
            for row in conn.execute(f"SELECT {','.join(dp_cols)} FROM desk_positions ORDER BY desk_id, buy_date, code")
        ]
        dt_cols = [
            "desk_id", "trade_date", "trade_time", "action", "code", "name", "price",
            "shares", "amount", "fee", "pnl", "pnl_pct", "strategy", "reason",
        ]
        desk_trades = [
            dict(zip(dt_cols, row))
            for row in conn.execute(f"SELECT {','.join(dt_cols)} FROM desk_trades ORDER BY id ASC")
        ]
        de_cols = ["desk_id", "day", "cash", "market_value", "total_equity", "return_pct", "positions_cnt"]
        desk_equity = [
            dict(zip(de_cols, row))
            for row in conn.execute(f"SELECT {','.join(de_cols)} FROM desk_equity ORDER BY desk_id, day ASC")
        ]
        settings = {}
        for key in _SETTINGS_BACKUP_KEYS:
            row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
            if row and row[0] is not None:
                settings[key] = row[0] if include_secrets else _strip_setting_secrets(key, row[0])

    return {
        "schema": BACKUP_SCHEMA,
        "exported_at": datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "secrets_included": bool(include_secrets),
        "watchlist": watchlist,
        "paper_account": paper_account,
        "paper_positions": paper_positions,
        "paper_trades": paper_trades,
        "paper_equity": paper_equity,
        "desk_accounts": desk_accounts,
        "desk_positions": desk_positions,
        "desk_trades": desk_trades,
        "desk_equity": desk_equity,
        "settings": settings,
    }


def auto_backup_personal_data(*, backup_dir=None, keep_days=7, include_secrets=False, overwrite_today=False):
    """每日将自选股、模拟账本与配置自动备份到项目目录外的用户文档目录，保留最近 keep_days 天。"""
    if backup_dir is None and Path(db.CACHE_DB) != (db.DATA_DIR / "stock_cache.sqlite3"):
        return None
    target_dir = Path(backup_dir) if backup_dir is not None else AUTO_BACKUP_DIR
    day_str = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d")
    target = target_dir / f"klineradar-backup-{day_str}.json"
    if not overwrite_today and target.exists() and target.stat().st_size > 0:
        return str(target)
    target_dir.mkdir(parents=True, exist_ok=True)
    payload = export_user_backup(include_secrets=include_secrets)
    tmp = target_dir / f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp"
    try:
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, target)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    keep = max(1, int(keep_days))
    files = sorted(
        (p for p in target_dir.iterdir() if p.is_file() and _AUTO_BACKUP_RE.match(p.name)),
        key=lambda p: p.name,
        reverse=True,
    )
    for old in files[keep:]:
        try:
            old.unlink()
        except OSError:
            pass
    return str(target)


def _finite_num(v, allow_none=False):
    if v is None and allow_none:
        return None
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        raise ValueError("数值字段格式无效")
    f = float(v)
    if not math.isfinite(f):
        raise ValueError("数值字段不能为 NaN 或无穷大")
    return f


def restore_user_backup(payload):
    """校验并在单个事务内原子恢复自选股、模拟交易账本与配置。"""
    if not isinstance(payload, dict) or payload.get("schema") != BACKUP_SCHEMA:
        raise ValueError(f"备份文件格式无效：需要 schema={BACKUP_SCHEMA}")

    wl_raw = payload.get("watchlist", [])
    pos_raw = payload.get("paper_positions", [])
    tr_raw = payload.get("paper_trades", [])
    eq_raw = payload.get("paper_equity", [])
    acct_raw = payload.get("paper_account")
    settings_raw = payload.get("settings", {})

    if not all(isinstance(x, list) for x in (wl_raw, pos_raw, tr_raw, eq_raw)) or not isinstance(settings_raw, dict):
        raise ValueError("备份数据结构损坏，缺少有效列表或配置字典")
    if len(wl_raw) > 5000 or len(pos_raw) > 200 or len(tr_raw) > 50000 or len(eq_raw) > 5000:
        raise ValueError("备份记录条数超出安全上限")

    watchlist = []
    seen_wl = set()
    for item in wl_raw:
        if not isinstance(item, dict):
            raise ValueError("自选股条目格式无效")
        code = str(item.get("code") or "").strip()
        if not _CODE_RE.fullmatch(code) or code in seen_wl:
            continue
        seen_wl.add(code)
        watchlist.append((code, str(item.get("name") or code).strip()[:64], str(item.get("added_at") or "")[:32]))

    account_tuple = None
    if acct_raw is not None:
        if not isinstance(acct_raw, dict):
            raise ValueError("模拟账户信息格式无效")
        init_c = _finite_num(acct_raw.get("initial_cash"))
        cash_c = _finite_num(acct_raw.get("cash"))
        if init_c <= 0 or cash_c < 0:
            raise ValueError("模拟账户资金数值不合法")
        account_tuple = (init_c, cash_c, str(acct_raw.get("updated_at") or datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"))[:32])

    positions = []
    seen_pos = set()
    for item in pos_raw:
        if not isinstance(item, dict):
            raise ValueError("持仓记录格式无效")
        code = str(item.get("code") or "").strip()
        if not _CODE_RE.fullmatch(code) or code in seen_pos:
            raise ValueError(f"持仓代码无效或重复：{code}")
        seen_pos.add(code)
        shares = int(_finite_num(item.get("shares")))
        cost_px = _finite_num(item.get("cost_price"))
        if shares <= 0 or cost_px <= 0:
            raise ValueError(f"持仓数量或成本价不合法：{code}")
        positions.append((
            code,
            str(item.get("name") or code)[:64],
            shares,
            cost_px,
            max(0.0, _finite_num(item.get("buy_fee", 0.0))),
            str(item.get("buy_date") or "")[:16],
            str(item.get("buy_strategy") or "")[:120],
            str(item.get("buy_reason") or "")[:600],
            _finite_num(item.get("stop_loss"), allow_none=True),
            _finite_num(item.get("take_profit"), allow_none=True),
            _finite_num(item.get("high_water", cost_px)),
            _finite_num(item.get("score"), allow_none=True),
            str(item.get("draw_note") or "")[:300],
            str(item.get("exit_plan") or "")[:600],
            1 if item.get("partial_sold") else 0,
        ))

    trades = []
    for item in tr_raw:
        if not isinstance(item, dict):
            raise ValueError("交割单记录格式无效")
        code = str(item.get("code") or "").strip()
        action = str(item.get("action") or "").strip().upper()
        if not _CODE_RE.fullmatch(code) or action not in ("BUY", "SELL", "DIVIDEND", "ADJUST"):
            raise ValueError(f"交割单代码或方向无效：{code}/{action}")
        trades.append((
            str(item.get("trade_date") or "")[:16],
            str(item.get("trade_time") or "")[:16],
            action,
            code,
            str(item.get("name") or code)[:64],
            _finite_num(item.get("price")),
            int(_finite_num(item.get("shares"))),
            _finite_num(item.get("amount")),
            _finite_num(item.get("fee", 0.0)) if action == "ADJUST" else max(0.0, _finite_num(item.get("fee", 0.0))),
            _finite_num(item.get("pnl"), allow_none=True),
            _finite_num(item.get("pnl_pct"), allow_none=True),
            str(item.get("strategy") or "")[:120],
            str(item.get("reason") or "")[:600],
        ))

    equities = []
    for item in eq_raw:
        if not isinstance(item, dict) or not str(item.get("day") or "").strip():
            raise ValueError("净值曲线记录格式无效")
        equities.append((
            str(item["day"]).strip()[:16],
            _finite_num(item.get("cash")),
            _finite_num(item.get("market_value")),
            _finite_num(item.get("total_equity")),
            _finite_num(item.get("return_pct")),
            int(_finite_num(item.get("positions_cnt", 0))),
            _finite_num(item.get("benchmark_close"), allow_none=True),
        ))

    has_desks = any(k in payload for k in ("desk_accounts", "desk_positions", "desk_trades", "desk_equity"))
    desk_accounts, desk_positions, desk_trades, desk_equities = [], [], [], []
    if has_desks:
        da_raw = payload.get("desk_accounts", [])
        dp_raw = payload.get("desk_positions", [])
        dt_raw = payload.get("desk_trades", [])
        de_raw = payload.get("desk_equity", [])
        if not all(isinstance(x, list) for x in (da_raw, dp_raw, dt_raw, de_raw)):
            raise ValueError("独立交易台备份结构损坏")
        if len(da_raw) > 20 or len(dp_raw) > 200 or len(dt_raw) > 50000 or len(de_raw) > 5000:
            raise ValueError("独立交易台备份条数超出安全上限")
        for item in da_raw:
            if not isinstance(item, dict) or item.get("desk_id") not in _VALID_DESK_IDS:
                raise ValueError("独立交易台账户信息无效")
            ic = _finite_num(item.get("initial_cash"))
            ca = _finite_num(item.get("cash"))
            if ic <= 0 or ca < 0:
                raise ValueError("独立交易台资金必须为非负数且初始资金大于 0")
            desk_accounts.append((item["desk_id"], ic, ca, str(item.get("updated_at") or "")[:32]))
        seen_dp = set()
        for item in dp_raw:
            if not isinstance(item, dict) or item.get("desk_id") not in _VALID_DESK_IDS:
                raise ValueError("独立交易台持仓格式无效")
            code = str(item.get("code") or "").strip()
            if not _CODE_RE.fullmatch(code) or (item["desk_id"], code) in seen_dp:
                raise ValueError(f"独立交易台持仓代码无效或重复：{code}")
            seen_dp.add((item["desk_id"], code))
            shares = int(_finite_num(item.get("shares")))
            cost_price = _finite_num(item.get("cost_price"))
            if shares <= 0 or cost_price <= 0:
                raise ValueError(f"独立交易台持仓数量或成本价无效：{code}")
            desk_positions.append((
                item["desk_id"], code, str(item.get("name") or code)[:64], shares, cost_price,
                max(0.0, _finite_num(item.get("buy_fee", 0.0))),
                str(item.get("buy_date") or "")[:16],
                str(item.get("buy_strategy") or "")[:120],
                str(item.get("buy_reason") or "")[:400],
                _finite_num(item.get("stop_loss"), allow_none=True),
                _finite_num(item.get("high_water", cost_price)),
                _finite_num(item.get("score"), allow_none=True),
            ))
        for item in dt_raw:
            if not isinstance(item, dict) or item.get("desk_id") not in _VALID_DESK_IDS:
                raise ValueError("独立交易台交割单格式无效")
            code = str(item.get("code") or "").strip()
            act = str(item.get("action") or "").upper()
            if not _CODE_RE.fullmatch(code) or act not in ("BUY", "SELL", "DIVIDEND"):
                raise ValueError("独立交易台交割单代码或方向无效")
            desk_trades.append((
                item["desk_id"], str(item.get("trade_date") or "")[:16], str(item.get("trade_time") or "")[:16],
                act, code, str(item.get("name") or code)[:64],
                _finite_num(item.get("price")), int(_finite_num(item.get("shares"))),
                _finite_num(item.get("amount")), max(0.0, _finite_num(item.get("fee", 0.0))),
                _finite_num(item.get("pnl"), allow_none=True),
                _finite_num(item.get("pnl_pct"), allow_none=True),
                str(item.get("strategy") or "")[:120], str(item.get("reason") or "")[:600],
            ))
        for item in de_raw:
            if not isinstance(item, dict) or item.get("desk_id") not in _VALID_DESK_IDS or not str(item.get("day") or "").strip():
                raise ValueError("独立交易台净值记录无效")
            desk_equities.append((
                item["desk_id"], str(item["day"]).strip()[:16],
                _finite_num(item.get("cash")), _finite_num(item.get("market_value")),
                _finite_num(item.get("total_equity")), _finite_num(item.get("return_pct")),
                int(_finite_num(item.get("positions_cnt", 0))),
            ))

    db._init_cache()
    with db.connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM watchlist")
        if watchlist:
            conn.executemany("INSERT INTO watchlist(code, name, added_at) VALUES (?,?,?)", watchlist)
        if account_tuple is not None:
            conn.execute(
                "INSERT OR REPLACE INTO paper_account(id, initial_cash, cash, updated_at) VALUES (1,?,?,?)",
                account_tuple,
            )
        conn.execute("DELETE FROM paper_positions")
        if positions:
            conn.executemany(
                "INSERT INTO paper_positions(code,name,shares,cost_price,buy_fee,buy_date,buy_strategy,"
                "buy_reason,stop_loss,take_profit,high_water,score,draw_note,exit_plan,partial_sold) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                positions,
            )
        conn.execute("DELETE FROM paper_trades")
        if trades:
            conn.executemany(
                "INSERT INTO paper_trades(trade_date,trade_time,action,code,name,price,shares,amount,"
                "fee,pnl,pnl_pct,strategy,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
                trades,
            )
        conn.execute("DELETE FROM paper_equity")
        if equities:
            conn.executemany(
                "INSERT INTO paper_equity(day,cash,market_value,total_equity,return_pct,positions_cnt,benchmark_close) "
                "VALUES (?,?,?,?,?,?,?)",
                equities,
            )
        if has_desks:
            conn.execute("DELETE FROM desk_account")
            if desk_accounts:
                conn.executemany(
                    "INSERT INTO desk_account(desk_id,initial_cash,cash,updated_at) VALUES (?,?,?,?)",
                    desk_accounts,
                )
            conn.execute("DELETE FROM desk_positions")
            if desk_positions:
                conn.executemany(
                    "INSERT INTO desk_positions(desk_id,code,name,shares,cost_price,buy_fee,buy_date,"
                    "buy_strategy,buy_reason,stop_loss,high_water,score) VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
                    desk_positions,
                )
            conn.execute("DELETE FROM desk_trades")
            if desk_trades:
                conn.executemany(
                    "INSERT INTO desk_trades(desk_id,trade_date,trade_time,action,code,name,price,shares,"
                    "amount,fee,pnl,pnl_pct,strategy,reason) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    desk_trades,
                )
            conn.execute("DELETE FROM desk_equity")
            if desk_equities:
                conn.executemany(
                    "INSERT INTO desk_equity(desk_id,day,cash,market_value,total_equity,return_pct,positions_cnt) "
                    "VALUES (?,?,?,?,?,?,?)",
                    desk_equities,
                )
        restored_settings = 0
        for key in _SETTINGS_BACKUP_KEYS:
            if key in settings_raw and isinstance(settings_raw[key], str):
                cur_row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
                val = _merge_existing_secrets(key, settings_raw[key], cur_row[0] if cur_row else "")
                conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?,?)", (key, val))
                restored_settings += 1

    db._invalidate_status_cache()
    return {
        "ok": True,
        "watchlist": len(watchlist),
        "positions": len(positions),
        "trades": len(trades),
        "equity_days": len(equities),
        "desk_positions": len(desk_positions),
        "desk_trades": len(desk_trades),
        "settings": restored_settings,
    }


# ==================== 缓存表清理与空间压缩 ====================

def prune_expired_cache(*, keep_days=30, vacuum=True):
    """只清理可重建的过期缓存表，不动日线、自选股、模拟交易账本与配置。"""
    keep_days = max(1, min(int(keep_days), 365))
    db._init_cache()
    db_path = db.CACHE_DB
    before_bytes = db_path.stat().st_size if db_path.exists() else 0
    cutoff_day = (datetime.now(_CHINA_TZ).date() - timedelta(days=keep_days)).strftime("%Y-%m-%d")
    deleted = {}

    prune_specs = (
        ("radar_log", "day"),
        ("stock_profile", "updated_at"),
        ("stock_fundamentals", "updated_at"),
        ("stock_flow_snapshot", "trade_date"),
        ("auction_log", "day"),
        ("auction_observations", "day"),
        ("board_latest", "day"),
    )
    with db.connect(timeout=30) as conn:
        existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for table, col in prune_specs:
            if table not in existing:
                continue
            cur = conn.execute(f"DELETE FROM {table} WHERE {col} < ? AND {col} <> ''", (cutoff_day,))
            deleted[table] = int(cur.rowcount or 0)
        try:
            conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        except Exception:
            pass
    if vacuum:
        try:
            conn_v = db.connect(timeout=30)
            try:
                conn_v.isolation_level = None
                conn_v.execute("VACUUM")
            finally:
                conn_v.close()
        except Exception as exc:
            logging.warning("SQLite VACUUM 跳过：%s", exc)

    db._invalidate_status_cache()
    after_bytes = db_path.stat().st_size if db_path.exists() else 0
    return {
        "ok": True,
        "keep_days": keep_days,
        "cutoff_day": cutoff_day,
        "deleted": deleted,
        "total_deleted": sum(deleted.values()),
        "before_mb": round(before_bytes / (1024 * 1024), 2),
        "after_mb": round(after_bytes / (1024 * 1024), 2),
        "freed_mb": round(max(0, before_bytes - after_bytes) / (1024 * 1024), 2),
    }


def collect_system_health():
    """汇总本地库体积、关键表计数、上游数据源健康、后台服务状态与最近告警日志。"""
    db._init_cache()
    db_path = db.CACHE_DB
    size_mb = round(db_path.stat().st_size / (1024 * 1024), 2) if db_path.exists() else 0.0
    counts = {}
    with db.connect(timeout=15) as conn:
        existing = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        for tbl in ("daily", "watchlist", "paper_positions", "paper_trades", "paper_equity", "desk_positions", "desk_trades", "desk_equity", "radar_log", "stock_profile", "auction_log"):
            if tbl in existing:
                counts[tbl] = int(conn.execute(f"SELECT COUNT(*) FROM {tbl}").fetchone()[0])
    sources = source_health_snapshot()
    logs = recent_logs(50)
    try:
        import hithink as _ht
        ht_status = _ht.status_summary()
    except Exception:
        ht_status = None
    return {
        "updated_at": datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "db_mb": size_mb,
        "table_counts": counts,
        "sources": sources,
        "logs": logs,
        "resident": resident.status(background=True),
        "hithink": ht_status,
    }
