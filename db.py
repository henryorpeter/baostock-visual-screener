"""SQLite 持久化存储层：日线缓存、股票池字典、自选观察池与应用配置。"""
from contextlib import contextmanager, nullcontext
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, InvalidOperation, ROUND_DOWN, ROUND_HALF_UP
import json
import math
from pathlib import Path
import sqlite3
import threading
import time

import pandas as pd
from app_paths import DATA_DIR


DAILY_FIELDS = "date,code,open,high,low,close,volume,amount,turn,pctChg,isST"
# Older caches estimated amount as adjusted close × volume. Never promote such a
# value to verified money when a later sync supplies only the turnover rate.
DAILY_AMOUNT_SQL = """CASE WHEN turn_source IS NULL AND (
    ABS(amount - close * volume) < 0.005 OR
    (turn IS NOT NULL AND volume > 0 AND ABS(amount - ROUND(amount / volume, 2) * volume) < 0.005)
    ) THEN NULL ELSE amount END"""
CACHE_DB = DATA_DIR / "stock_cache.sqlite3"
_CHINA_TZ = timezone(timedelta(hours=8))
AUTO_SYNC_TIMES = ["15:15", "15:30", "15:35", "16:00", "17:00", "18:00", "20:00"]

_INIT_LOCK = threading.Lock()
_CACHE_INIT_PATH = None
_STATUS_LOCK = threading.Lock()
_STATUS_CACHE = {"data": None, "ver": None, "ver_ts": 0.0, "gen": 0}


@contextmanager
def connect(timeout=30):
    db_path = Path(CACHE_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(max(1, timeout) * 1000)}")
        # 强制临时表与排序全走内存，避免 Windows %TEMP% 权限/杀软拦截导致 unable to open database file
        conn.execute("PRAGMA temp_store=MEMORY")
        # WAL 模式下启用 NORMAL 同步 + 64MB 页缓存 + 256MB 内存映射，显著加速 130 万行读写
        conn.execute("PRAGMA synchronous=NORMAL")
        conn.execute("PRAGMA cache_size=-65536")
        conn.execute("PRAGMA mmap_size=268435456")
        with conn:
            yield conn
    finally:
        conn.close()


def _invalidate_status_cache():
    with _STATUS_LOCK:
        _STATUS_CACHE["gen"] += 1
        _STATUS_CACHE["data"] = None
        _STATUS_CACHE["rev"] = None
        _STATUS_CACHE["ver"] = None
        _STATUS_CACHE["ver_key"] = None
        _STATUS_CACHE["ver_ts"] = 0.0


def _init_cache():
    global _CACHE_INIT_PATH
    if _CACHE_INIT_PATH == CACHE_DB and CACHE_DB.exists():
        return
    with _INIT_LOCK:
        if _CACHE_INIT_PATH == CACHE_DB and CACHE_DB.exists():
            return
        with connect(timeout=30) as conn:
            try:
                conn.execute("PRAGMA journal_mode=WAL")
            except sqlite3.OperationalError:
                pass  # OneDrive/网络盘/FAT32 等不支持 WAL 共享内存时自动回退默认日志模式
            conn.execute("""CREATE TABLE IF NOT EXISTS daily (
                code TEXT NOT NULL, date TEXT NOT NULL, open REAL, high REAL, low REAL,
                close REAL, volume REAL, amount REAL, turn REAL, pctChg REAL, isST TEXT,
                PRIMARY KEY (code, date))""")
            if "turn_source" not in {row[1] for row in conn.execute("PRAGMA table_info(daily)")}:
                conn.execute("ALTER TABLE daily ADD COLUMN turn_source TEXT")
            conn.execute("CREATE TABLE IF NOT EXISTS sync_meta (code TEXT PRIMARY KEY, start_date TEXT NOT NULL, through_date TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS stock_names (code TEXT PRIMARY KEY, name TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
            conn.execute("""CREATE TABLE IF NOT EXISTS stock_flow_snapshot (
                code TEXT PRIMARY KEY, trade_date TEXT NOT NULL, payload_json TEXT NOT NULL,
                saved_at TEXT NOT NULL)""")
            conn.execute("CREATE TABLE IF NOT EXISTS watchlist (code TEXT PRIMARY KEY, name TEXT NOT NULL, added_at TEXT NOT NULL)")
            conn.execute("""CREATE TABLE IF NOT EXISTS radar_log (
                uid TEXT PRIMARY KEY, day TEXT NOT NULL, time TEXT, code TEXT NOT NULL, name TEXT, tag TEXT NOT NULL,
                price REAL, pct REAL, d_pct REAL, d_amt_wan REAL, buy_net_wan REAL, abr REAL, dist_limit REAL,
                p5 REAL, p15 REAL, p30 REAL, pclose REAL, score REAL, hit_limit INTEGER DEFAULT 0)""")
            # 兼容老库平滑补列（已存在则跳过）
            radar_cols = {r[1] for r in conn.execute("PRAGMA table_info(radar_log)").fetchall()}
            if "score" not in radar_cols:
                conn.execute("ALTER TABLE radar_log ADD COLUMN score REAL")
            if "hit_limit" not in radar_cols:
                conn.execute("ALTER TABLE radar_log ADD COLUMN hit_limit INTEGER DEFAULT 0")
            if "evidence_version" not in radar_cols:
                conn.execute("ALTER TABLE radar_log ADD COLUMN evidence_version INTEGER NOT NULL DEFAULT 0")
            if "evidence_json" not in radar_cols:
                conn.execute("ALTER TABLE radar_log ADD COLUMN evidence_json TEXT")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_radar_day ON radar_log(day)")
            conn.execute("""CREATE TABLE IF NOT EXISTS stock_profile (
                code TEXT PRIMARY KEY, industries_json TEXT, region TEXT,
                concepts_json TEXT, themes_json TEXT, updated_at TEXT)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS stock_fundamentals (
                code TEXT PRIMARY KEY, payload_json TEXT, updated_at TEXT)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS auction_log (
                day TEXT NOT NULL, code TEXT NOT NULL, name TEXT,
                open_px REAL, prev_close REAL, open_pct REAL,
                auc_amt_wan REAL, prev_amt_yi REAL, auc_ratio REAL,
                pattern TEXT, sector TEXT, auc_score REAL,
                close_px REAL, day_pct REAL, hit_limit INTEGER DEFAULT 0,
                PRIMARY KEY (day, code))""")
            auction_cols = {row[1] for row in conn.execute("PRAGMA table_info(auction_log)")}
            if "close_ts" not in auction_cols:
                conn.execute("ALTER TABLE auction_log ADD COLUMN close_ts TEXT")
            if "limit_up" not in auction_cols:
                conn.execute("ALTER TABLE auction_log ADD COLUMN limit_up REAL")
            if "source" not in auction_cols:
                conn.execute("ALTER TABLE auction_log ADD COLUMN source TEXT NOT NULL DEFAULT ''")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_auction_day ON auction_log(day)")
            conn.execute("""CREATE TABLE IF NOT EXISTS auction_observations (
                day TEXT NOT NULL, code TEXT NOT NULL, open_px REAL NOT NULL,
                prev_close REAL NOT NULL, amount REAL NOT NULL, quote_ts TEXT NOT NULL,
                PRIMARY KEY (day, code))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS paper_account (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                initial_cash REAL NOT NULL,
                cash REAL NOT NULL,
                updated_at TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS paper_positions (
                code TEXT PRIMARY KEY,
                name TEXT NOT NULL,
                shares INTEGER NOT NULL,
                cost_price REAL NOT NULL,
                buy_fee REAL NOT NULL DEFAULT 0.0,
                buy_date TEXT NOT NULL,
                buy_strategy TEXT,
                buy_reason TEXT,
                stop_loss REAL,
                take_profit REAL,
                high_water REAL NOT NULL,
                score REAL,
                draw_note TEXT)""")
            pos_cols = {row[1] for row in conn.execute("PRAGMA table_info(paper_positions)")}
            if "exit_plan" not in pos_cols:
                conn.execute("ALTER TABLE paper_positions ADD COLUMN exit_plan TEXT NOT NULL DEFAULT ''")
            if "partial_sold" not in pos_cols:
                conn.execute("ALTER TABLE paper_positions ADD COLUMN partial_sold INTEGER NOT NULL DEFAULT 0")
            conn.execute("""CREATE TABLE IF NOT EXISTS paper_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                trade_date TEXT NOT NULL,
                trade_time TEXT NOT NULL,
                action TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                shares INTEGER NOT NULL,
                amount REAL NOT NULL,
                fee REAL NOT NULL,
                pnl REAL,
                pnl_pct REAL,
                strategy TEXT,
                reason TEXT)""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_paper_trades_date ON paper_trades(trade_date)")
            conn.execute("""CREATE TABLE IF NOT EXISTS paper_equity (
                day TEXT PRIMARY KEY,
                cash REAL NOT NULL,
                market_value REAL NOT NULL,
                total_equity REAL NOT NULL,
                return_pct REAL NOT NULL,
                positions_cnt INTEGER NOT NULL,
                benchmark_close REAL)""")
            # 独立资金子交易台（board=打板仓，tail=独立爱坤战法仓，与主模拟盘 paper_* 100% 物理隔离）
            conn.execute("""CREATE TABLE IF NOT EXISTS desk_account (
                desk_id TEXT PRIMARY KEY,
                initial_cash REAL NOT NULL,
                cash REAL NOT NULL,
                updated_at TEXT NOT NULL)""")
            conn.execute("""CREATE TABLE IF NOT EXISTS desk_positions (
                desk_id TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                shares INTEGER NOT NULL,
                cost_price REAL NOT NULL,
                buy_fee REAL NOT NULL DEFAULT 0.0,
                buy_date TEXT NOT NULL,
                buy_strategy TEXT,
                buy_reason TEXT,
                stop_loss REAL,
                high_water REAL NOT NULL,
                score REAL,
                PRIMARY KEY (desk_id, code))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS desk_trades (
                id INTEGER PRIMARY KEY AUTOINCREMENT,
                desk_id TEXT NOT NULL,
                trade_date TEXT NOT NULL,
                trade_time TEXT NOT NULL,
                action TEXT NOT NULL,
                code TEXT NOT NULL,
                name TEXT NOT NULL,
                price REAL NOT NULL,
                shares INTEGER NOT NULL,
                amount REAL NOT NULL,
                fee REAL NOT NULL,
                pnl REAL,
                pnl_pct REAL,
                strategy TEXT,
                reason TEXT)""")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_desk_trades_desk_date ON desk_trades(desk_id, trade_date)")
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_picks (
                day TEXT NOT NULL, code TEXT NOT NULL, name TEXT NOT NULL, roles TEXT NOT NULL,
                PRIMARY KEY (day, code))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_marks (
                day TEXT NOT NULL, code TEXT NOT NULL, open_c INTEGER NOT NULL, close_c INTEGER NOT NULL,
                prev_c INTEGER NOT NULL, upper_c INTEGER, lower_c INTEGER, volume INTEGER NOT NULL,
                PRIMARY KEY (day, code))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS leader_observations (
                scan_at TEXT NOT NULL, code TEXT NOT NULL, quote_asof TEXT NOT NULL,
                price REAL NOT NULL, tag TEXT NOT NULL, score REAL NOT NULL,
                phase TEXT NOT NULL, decision TEXT NOT NULL, detail TEXT NOT NULL,
                PRIMARY KEY (scan_at, code))""")
            conn.execute("""CREATE TABLE IF NOT EXISTS desk_equity (
                desk_id TEXT NOT NULL,
                day TEXT NOT NULL,
                cash REAL NOT NULL,
                market_value REAL NOT NULL,
                total_equity REAL NOT NULL,
                return_pct REAL NOT NULL,
                positions_cnt INTEGER NOT NULL,
                PRIMARY KEY (desk_id, day))""")
            # 主键 (code, date) 已覆盖该组合索引，移除冗余索引并补建 date 索引以加速区间查询与 MAX(date)
            conn.execute("DROP INDEX IF EXISTS idx_daily_code_date")
            conn.execute("CREATE INDEX IF NOT EXISTS idx_daily_date ON daily(date)")
        _CACHE_INIT_PATH = CACHE_DB


def _setting_get(key, default=None):
    _init_cache()
    with connect(timeout=30) as conn:
        row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    return row[0] if row else default


def _setting_set(key, value):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES (?, ?)", (key, str(value)))
    if key == "cache_rev":
        _invalidate_status_cache()


def get_auto_sync_config():
    _init_cache()
    keys = ("auto_sync_enabled", "auto_sync_time", "auto_sync_last_date", "auto_sync_last_info")
    with connect(timeout=30) as conn:
        vals = dict(conn.execute(
            "SELECT key, value FROM app_settings WHERE key IN (?, ?, ?, ?)", keys
        ).fetchall())
    enabled = vals.get("auto_sync_enabled", "1") == "1"
    sync_time = vals.get("auto_sync_time", "15:35")
    if sync_time not in AUTO_SYNC_TIMES:
        sync_time = "15:35"
    last_date = vals.get("auto_sync_last_date", "")
    raw_info = vals.get("auto_sync_last_info", "")
    try:
        last_info = json.loads(raw_info) if raw_info else {}
    except Exception:
        last_info = {}
    return {
        "enabled": enabled,
        "sync_time": sync_time,
        "last_date": last_date,
        "last_info": last_info,
    }


def save_auto_sync_config(enabled, sync_time):
    _setting_set("auto_sync_enabled", "1" if enabled else "0")
    if sync_time in AUTO_SYNC_TIMES:
        _setting_set("auto_sync_time", sync_time)


def get_radar_auto_config():
    """读取盘中雷达「开盘自动全市」与大资金门槛持久化配置。"""
    auto_all = _setting_get("radar_auto_all", "0") == "1"
    try:
        min_delta_wan = max(100, min(50000, int(_setting_get("radar_min_delta_wan", "1000"))))
    except (TypeError, ValueError):
        min_delta_wan = 1000
    return {"auto_all": auto_all, "min_delta_wan": min_delta_wan}


def save_radar_auto_config(auto_all=None, min_delta_wan=None):
    if auto_all is not None:
        _setting_set("radar_auto_all", "1" if auto_all else "0")
    if min_delta_wan is not None:
        _setting_set("radar_min_delta_wan", str(max(100, min(50000, int(min_delta_wan)))))


def get_radar_feishu_config():
    """读取雷达「急拉后冲板」飞书群自定义机器人配置。"""
    enabled = _setting_get("radar_feishu_enabled", "0") == "1"
    webhook = str(_setting_get("radar_feishu_webhook", "") or "").strip()
    secret = str(_setting_get("radar_feishu_secret", "") or "").strip()
    try:
        min_score = max(1, min(99, int(_setting_get("radar_feishu_min_score", "60"))))
    except (TypeError, ValueError):
        min_score = 60
    return {"enabled": enabled, "webhook": webhook, "secret": secret, "min_score": min_score}


def save_radar_feishu_config(enabled=None, webhook=None, secret=None, min_score=None):
    if enabled is not None:
        _setting_set("radar_feishu_enabled", "1" if enabled else "0")
    if webhook is not None:
        _setting_set("radar_feishu_webhook", str(webhook).strip())
    if secret is not None:
        _setting_set("radar_feishu_secret", str(secret).strip())
    if min_score is not None:
        _setting_set("radar_feishu_min_score", str(max(1, min(99, int(min_score)))))


def daily_st_flags(day):
    """只返回信号当日明确记录的 ST 状态；缺失时由调用方回退到名称。"""
    _init_cache()
    with connect() as conn:
        return {code: flag == "1" for code, flag in conn.execute(
            "SELECT code,isST FROM daily WHERE date=? AND isST IN ('0','1')", (day,))}


def _cache_read(code, start, end):
    _init_cache()
    with connect(timeout=30) as conn:
        frame = pd.read_sql_query(
            f"SELECT date,code,open,high,low,close,volume,{DAILY_AMOUNT_SQL} AS amount,"
            "CASE WHEN TRIM(turn_source)<>'' THEN turn END AS turn,pctChg,isST,turn_source FROM daily "
            "WHERE code=? AND date BETWEEN ? AND ? AND volume>0 ORDER BY date", conn,
            params=(code, start, end),
        )
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def _cache_write(frame):
    if frame.empty:
        return
    _init_cache()
    cols = ["date", "code", "open", "high", "low", "close", "volume", "amount", "turn", "pctChg", "isST"]
    data = frame.reindex(columns=[*cols, "turn_source"])
    data["date"] = pd.to_datetime(data["date"]).dt.strftime("%Y-%m-%d")
    if data["date"].isna().any() or not data["code"].astype(str).str.fullmatch(r"(?:sh|sz|bj)\.[0-9]{6}").all():
        raise ValueError("日线包含无效日期或股票代码，未写入缓存")
    for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg"):
        data[col] = pd.to_numeric(data[col], errors="coerce")
        data[col] = data[col].where(data[col].abs().lt(float("inf")))
    if data[["open", "high", "low", "close", "volume"]].isna().any().any() or data["volume"].lt(0).any():
        raise ValueError("日线包含无效价格或成交量，未写入缓存")
    if (data[["open", "high", "low", "close"]].le(0).any().any()
            or data["high"].lt(data[["open", "close", "low"]].max(axis=1)).any()
            or data["low"].gt(data[["open", "close", "high"]].min(axis=1)).any()):
        raise ValueError("日线价格非正或高低开收关系无效，未写入缓存")
    data["amount"] = data["amount"].where(data["amount"].ge(0))
    data["turn"] = data["turn"].where(data["turn"].ge(0))
    data["turn_source"] = data["turn_source"].where(data["turn_source"].map(lambda v: isinstance(v, str) and bool(v.strip())), None)
    data["turn_source"] = data["turn_source"].where(data["turn"].notna(), None)
    # Only lot-rounded data may differ from an exact share count, by up to half a lot.
    same_volume = """(excluded.volume = daily.volume OR (ABS(excluded.volume - daily.volume) <= 50
                     AND (excluded.volume % 100 = 0 OR daily.volume % 100 = 0)))"""
    with connect(timeout=30) as conn:
        conn.executemany(
            f"""INSERT INTO daily (date,code,open,high,low,close,volume,amount,turn,pctChg,isST,turn_source)
               VALUES (?,?,?,?,?,?,?,?,?,?,?,?)
               ON CONFLICT(code,date) DO UPDATE SET open=excluded.open, high=excluded.high,
                   low=excluded.low, close=excluded.close, volume=excluded.volume,
                   amount=CASE WHEN excluded.amount IS NOT NULL THEN excluded.amount
                       WHEN {same_volume} THEN {DAILY_AMOUNT_SQL} END,
                   pctChg=excluded.pctChg, isST=excluded.isST,
                   turn=CASE WHEN excluded.turn_source IS NOT NULL THEN excluded.turn
                       WHEN {same_volume} THEN daily.turn END,
                   turn_source=CASE WHEN excluded.turn_source IS NOT NULL THEN excluded.turn_source
                       WHEN {same_volume} THEN daily.turn_source END""",
            data.itertuples(index=False, name=None),
        )
        # 每次写库递增版本号，确保除权回补等同行数覆写也能即时失效内存选股缓存
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value) VALUES ('cache_rev', ?)",
            (str(time.time_ns()),),
        )
    _invalidate_status_cache()



def cache_status(force=False):
    with _STATUS_LOCK:
        cached_data = _STATUS_CACHE["data"]
        cached_rev = _STATUS_CACHE.get("rev")
        snap_gen = _STATUS_CACHE["gen"]
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("BEGIN")
        rev_row = conn.execute("SELECT value FROM app_settings WHERE key='cache_rev'").fetchone()
        named = conn.execute("SELECT COUNT(*) FROM stock_names").fetchone()[0]
        cur_rev = (CACHE_DB, rev_row[0] if rev_row else "0", int(named or 0))
        if not force and cached_data is not None and cached_rev == cur_rev:
            return dict(cached_data)
        rows = conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0]
        earliest = conn.execute("SELECT MIN(date) FROM daily").fetchone()[0]
        newest = conn.execute("SELECT MAX(date) FROM daily").fetchone()[0]
        newest_named = conn.execute(
            "SELECT COUNT(*) FROM daily d JOIN stock_names s ON s.code=d.code WHERE d.date=?", (newest,)
        ).fetchone()[0]
        # 递归松散索引扫描替代 COUNT(DISTINCT code) 全索引扫描（1.3M 行从 ~1.4s 降至 ~34ms）
        stocks = conn.execute(
            "WITH RECURSIVE codes(c) AS ("
            "  SELECT MIN(code) FROM daily "
            "  UNION ALL "
            "  SELECT (SELECT MIN(code) FROM daily WHERE code > codes.c) FROM codes WHERE codes.c IS NOT NULL"
            ") SELECT COUNT(c) FROM codes"
        ).fetchone()[0]
    size_mb = CACHE_DB.stat().st_size / (1024 * 1024) if CACHE_DB.exists() else 0.0
    data = {
        "stocks": stocks or 0,
        "rows": rows or 0,
        "earliest": earliest,
        "newest": newest,
        "named": named or 0,
        "newest_named": newest_named,
        "size_mb": size_mb,
    }
    with _STATUS_LOCK:
        if _STATUS_CACHE["gen"] == snap_gen:
            _STATUS_CACHE["data"] = data
            _STATUS_CACHE["rev"] = cur_rev
    return dict(data)


def watchlist_load():
    _init_cache()
    with connect(timeout=30) as conn:
        return conn.execute("SELECT code, name, added_at FROM watchlist ORDER BY added_at DESC, code").fetchall()


def watchlist_add(code, name):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO watchlist(code, name, added_at) VALUES (?, ?, ?)",
            (code, name, datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M")),
        )


def watchlist_remove(code):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("DELETE FROM watchlist WHERE code=?", (code,))


def cache_universe_save(stocks):
    if stocks is None or stocks.empty:
        raise ValueError("股票列表为空，已保留本地股票池")
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("DELETE FROM stock_names")
        conn.executemany("INSERT OR REPLACE INTO stock_names(code,name) VALUES (?,?)",
                         stocks[["code", "code_name"]].itertuples(index=False, name=None))
        conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key,value) VALUES ('stock_list_updated_date', ?)",
            (datetime.now(_CHINA_TZ).date().strftime("%Y-%m-%d"),),
        )
    _invalidate_status_cache()


def cache_universe_load():
    _init_cache()
    with connect(timeout=30) as conn:
        return conn.execute("SELECT code,name FROM stock_names ORDER BY code").fetchall()




def _cache_version():
    now = time.monotonic()
    with _STATUS_LOCK:
        cached_ver = _STATUS_CACHE["ver"]
        cached_key = _STATUS_CACHE.get("ver_key")
        snap_gen = _STATUS_CACHE["gen"]
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("BEGIN")
        rev_row = conn.execute("SELECT value FROM app_settings WHERE key='cache_rev'").fetchone()
        rev_val = rev_row[0] if rev_row else "0"
        cur_key = (str(CACHE_DB.resolve()), rev_val)  # 日线写入都会更新 cache_rev；设置、雷达等写入与行情版本无关
        if cached_ver is not None and cached_key == cur_key:
            with _STATUS_LOCK:
                if _STATUS_CACHE["gen"] == snap_gen:
                    _STATUS_CACHE["ver_ts"] = now
            return cached_ver
        rows = conn.execute("SELECT COUNT(*) FROM daily").fetchone()[0]
        newest = conn.execute("SELECT MAX(date) FROM daily").fetchone()[0]
    ver = (int(rows or 0), str(newest or ""), rev_val)
    with _STATUS_LOCK:
        if _STATUS_CACHE["gen"] == snap_gen:
            _STATUS_CACHE["ver"] = ver
            _STATUS_CACHE["ver_key"] = cur_key
            _STATUS_CACHE["ver_ts"] = now
    return ver



_RADAR_LOG_FIELDS = ("p5", "p15", "p30", "pclose")
_RADAR_LOG_UPDATABLE = (*_RADAR_LOG_FIELDS, "hit_limit")
_RADAR_TAG_ORDER = ("冲板扫货", "急速拉升", "放量点火")


_LAST_RADAR_PRUNE_DAY = ""


def radar_log_prune(keep_days=180):
    """清理超过 keep_days 天的旧盘中异动日志，防止 radar_log 无限膨胀。"""
    _init_cache()
    cutoff = (datetime.now(_CHINA_TZ).date() - timedelta(days=max(30, int(keep_days)))).isoformat()
    with connect(timeout=30) as conn:
        cur = conn.execute("DELETE FROM radar_log WHERE day < ?", (cutoff,))
        return cur.rowcount


def radar_log_insert(day, alerts):
    """写入盘中异动复盘表（触发时价格、量价特征与冲板指数），uid 主键保证重复写入幂等。"""
    global _LAST_RADAR_PRUNE_DAY
    if not alerts:
        return
    _init_cache()
    if day and _LAST_RADAR_PRUNE_DAY != day:
        try:
            radar_log_prune(180)
            _LAST_RADAR_PRUNE_DAY = day
        except Exception:
            pass
    rows = [
        (
            a["uid"], day, a.get("time"), a["code"], a.get("name"), a["tag"],
            a.get("price"), a.get("pctChg"), a.get("d_pct"), a.get("d_amt_wan"),
            a.get("buy_net_wan"), a.get("abr"), a.get("dist_limit"), a.get("rush_score"), a.get("hit_limit", 0),
            int(a.get("evidence_version") or 0),
            json.dumps(a.get("evidence") or {}, ensure_ascii=False),
        )
        for a in alerts
    ]
    with connect(timeout=30) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO radar_log "
            "(uid,day,time,code,name,tag,price,pct,d_pct,d_amt_wan,buy_net_wan,abr,dist_limit,score,hit_limit,evidence_version,evidence_json) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            rows,
        )


def radar_log_update(updates):
    """批量回填 5/15/30 分钟、尾盘价与真实封板标记，updates=[(uid, 字段名, 值)]；字段名走白名单防注入。"""
    grouped = {}
    for uid, field, value in updates:
        if field in _RADAR_LOG_UPDATABLE:
            grouped.setdefault(field, []).append((value, uid))
    if not grouped:
        return
    _init_cache()
    with connect(timeout=30) as conn:
        for field, rows in grouped.items():
            conn.executemany(f"UPDATE radar_log SET {field}=? WHERE uid=?", rows)


def radar_log_stats(days=30):
    """按信号类型统计复盘：各节点样本数、胜率、平均涨幅与触发后当日真实封板率。"""
    _init_cache()
    cutoff = (datetime.now(_CHINA_TZ).date() - timedelta(days=int(days))).strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT tag, price, p5, p15, p30, pclose, hit_limit, evidence_version FROM radar_log "
            "WHERE day >= ? AND price > 0 AND tag IN (?,?,?)",
            (cutoff, *_RADAR_TAG_ORDER),
        ).fetchall()
    agg = {}
    for tag, price, p5, p15, p30, pclose, hit_limit, evidence_version in rows:
        ent = agg.setdefault(tag, {"n": 0, "lim": 0, "lim_n": 0, "unverified": 0,
                                   "h": {k: [] for k in _RADAR_LOG_FIELDS}})
        if evidence_version != 1:
            ent["unverified"] += 1
            continue
        ent["n"] += 1
        ent["lim_n"] += int(hit_limit is not None)
        if hit_limit:
            ent["lim"] += 1
        for key, val in zip(_RADAR_LOG_FIELDS, (p5, p15, p30, pclose)):
            if val:
                ent["h"][key].append((float(val) / float(price) - 1.0) * 100.0)
    out = []
    for tag in sorted(agg, key=lambda t: _RADAR_TAG_ORDER.index(t) if t in _RADAR_TAG_ORDER else 99):
        n_total = agg[tag]["n"]
        item = {
            "tag": tag,
            "n": n_total,
            "unverified_samples": agg[tag]["unverified"],
            "limit_hits": agg[tag]["lim"],
            "limit_samples": agg[tag]["lim_n"],
            "limit_rate": round(100.0 * agg[tag]["lim"] / agg[tag]["lim_n"], 1) if agg[tag]["lim_n"] else None,
        }
        for key in _RADAR_LOG_FIELDS:
            arr = agg[tag]["h"][key]
            item[key] = {
                "n": len(arr),
                "win": round(100.0 * sum(1 for x in arr if x > 0) / len(arr), 1) if arr else None,
                "avg": round(sum(arr) / len(arr), 2) if arr else None,
            }
        out.append(item)
    return out


def stock_profile_get(code, max_age_days=7):
    """读取本地缓存的个股行业/概念档案；超过 max_age_days 返回 None 触发刷新。"""
    return stock_profiles_get([code], max_age_days).get(code)


def stock_profiles_get(codes, max_age_days=7):
    """在同一读取快照中批量获取未过期档案，缺失或损坏的档案留待刷新。"""
    codes = list(dict.fromkeys(codes))
    if not codes:
        return {}
    _init_cache()
    cutoff = (datetime.now(_CHINA_TZ).date() - timedelta(days=int(max_age_days))).strftime("%Y-%m-%d")
    profiles = {}
    with connect(timeout=30) as conn:
        conn.execute("BEGIN")
        for offset in range(0, len(codes), 500):
            chunk = codes[offset:offset + 500]
            ph = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT code, industries_json, region, concepts_json, themes_json "
                f"FROM stock_profile WHERE code IN ({ph}) AND updated_at >= ?",
                [*chunk, cutoff],
            )
            for code, industries, region, concepts, themes in rows:
                try:
                    profiles[code] = {
                        "available": True,
                        "code": code,
                        "industries": json.loads(industries or "[]"),
                        "region": region or "",
                        "concepts": json.loads(concepts or "[]"),
                        "themes": json.loads(themes or "[]"),
                    }
                except Exception:
                    continue
    return profiles


def stock_profile_save(code, profile):
    """持久化个股行业与核心概念档案，供后续看盘秒开。"""
    _init_cache()
    today_str = datetime.now(_CHINA_TZ).date().strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO stock_profile "
            "(code, industries_json, region, concepts_json, themes_json, updated_at) "
            "VALUES (?,?,?,?,?,?)",
            (
                code,
                json.dumps(profile.get("industries") or [], ensure_ascii=False),
                str(profile.get("region") or ""),
                json.dumps(profile.get("concepts") or [], ensure_ascii=False),
                json.dumps(profile.get("themes") or [], ensure_ascii=False),
                today_str,
            ),
        )


def stock_fundamentals_get(code, max_age_days=7):
    """读取本地缓存的个股最新财报指标；超过 max_age_days 返回 None 触发刷新。"""
    _init_cache()
    cutoff = (datetime.now(_CHINA_TZ).date() - timedelta(days=int(max_age_days))).strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        row = conn.execute(
            "SELECT payload_json, updated_at FROM stock_fundamentals WHERE code=? AND updated_at >= ?",
            (code, cutoff),
        ).fetchone()
    if not row:
        return None
    try:
        data = json.loads(row[0] or "{}")
        if isinstance(data, dict) and data.get("report_name"):
            data["updated_at"] = row[1]
            return data
    except Exception:
        return None
    return None


def stock_fundamentals_save(code, financial):
    """持久化个股财报核心指标，供三维综合诊断秒级读取。"""
    _init_cache()
    today_str = datetime.now(_CHINA_TZ).date().strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO stock_fundamentals (code, payload_json, updated_at) VALUES (?,?,?)",
            (code, json.dumps(financial or {}, ensure_ascii=False), today_str),
        )


def stock_profile_fill_industries(industries):
    """补齐缺少档案的个股一级行业。updated_at 留空：概念、地域仍按需拉取，不被视为完整档案。"""
    _init_cache()
    with connect(timeout=30) as conn:
        added = conn.executemany(
            "INSERT INTO stock_profile(code,industries_json,region,concepts_json,themes_json,updated_at) VALUES (?,?,'','[]','[]','') "
            "ON CONFLICT(code) DO UPDATE SET industries_json=excluded.industries_json "
            "WHERE stock_profile.updated_at='' AND stock_profile.industries_json<>excluded.industries_json",
            [(code, json.dumps([name], ensure_ascii=False)) for code, name in industries.items()]).rowcount
        if added > 0:
            conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
    return added


def stock_profile_industries_map(codes):
    """批量读取已缓存个股的一级/二级行业映射（纯本地 SQLite，不发网络请求）。"""
    if not codes:
        return {}
    _init_cache()
    out = {}
    code_list = list(dict.fromkeys(codes))
    with connect(timeout=30) as conn:
        for offset in range(0, len(code_list), 500):
            chunk = code_list[offset:offset + 500]
            ph = ",".join("?" * len(chunk))
            rows = conn.execute(
                f"SELECT code, industries_json FROM stock_profile WHERE code IN ({ph})",
                chunk,
            ).fetchall()
            for c, raw in rows:
                try:
                    inds = json.loads(raw or "[]")
                    if inds:
                        out[c] = inds
                except Exception:
                    pass
    return out


def prev_day_summary(before_date):
    """严格查询 before_date 之前最近一个交易日全市场行情及 5 日前收盘价（防当日库覆盖昨日）。"""
    _init_cache()
    with connect(timeout=30) as conn:
        dates = [
            r[0]
            for r in conn.execute(
                "SELECT DISTINCT date FROM daily WHERE date < ? ORDER BY date DESC LIMIT 6",
                (before_date,),
            ).fetchall()
        ]
        if not dates:
            return "", {}
        prev_date = dates[0]
        prev5_date = dates[5] if len(dates) == 6 else None
        rows = conn.execute(
            f"SELECT code, open, high, low, close, volume, {DAILY_AMOUNT_SQL}, "
            "CASE WHEN TRIM(turn_source)<>'' THEN turn END, pctChg FROM daily WHERE date = ? AND volume>0",
            (prev_date,),
        ).fetchall()
        prev5_map = {}
        if prev5_date and prev5_date != prev_date:
            prev5_map = {
                r[0]: float(r[1])
                for r in conn.execute(
                    "SELECT code, close FROM daily WHERE date = ? AND close > 0 AND volume>0",
                    (prev5_date,),
                ).fetchall()
                if r[1] is not None
            }
    data = {}
    for code, op, hi, lo, cl, vol, amt, turn, pct in rows:
        try:
            cl_f = float(cl or 0.0)
            amt_f = float(amt or 0.0)
            op_f = float(op or 0.0)
            hi_f = float(hi or 0.0)
            lo_f = float(lo or 0.0)
            pct_f = float(pct) if pct not in (None, "") else 0.0
        except (TypeError, ValueError):
            continue
        if cl_f <= 0:
            continue
        p5 = prev5_map.get(code)
        gain_5d = ((cl_f / p5 - 1.0) * 100.0) if (p5 and p5 > 0) else None
        data[code] = {
            "open": op_f,
            "high": hi_f,
            "low": lo_f,
            "close": cl_f,
            "volume": float(vol or 0.0),
            "amount": amt_f,
            "turn": float(turn) if turn not in (None, "") else None,
            "pctChg": pct_f,
            "pctChg_available": pct not in (None, "") and math.isfinite(pct_f),
            "gain_5d": round(gain_5d, 2) if gain_5d is not None else None,
        }
    return prev_date, data


def auction_observations_save(day, items):
    """Keep the first validated pre-open observation independently of scan filters."""
    date_value = datetime.strptime(day, "%Y-%m-%d").date()
    now = datetime.now(_CHINA_TZ)
    rows = []
    for item in items:
        code, stamp = item["code"], item["quote_ts"]
        if (not isinstance(code, str) or len(code) != 9 or code[:3] not in ("sh.", "sz.")
                or not code[3:].isascii() or not code[3:].isdigit()
                or not isinstance(stamp, str) or len(stamp) != 14 or not stamp.isascii() or not stamp.isdigit()):
            raise ValueError("竞价原始记录代码或时间无效")
        observed = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=_CHINA_TZ)
        values = [item["open"], item["prev_close"], item["amount"]]
        if (observed.date() != date_value or observed > now or not "0925" <= stamp[8:12] < "0930"
                or not all(isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0 for v in values)):
            raise ValueError("竞价原始记录日期、价格或金额无效")
        rows.append((day, code, *values, stamp))
    if rows:
        _init_cache()
        with connect() as conn:
            conn.executemany("INSERT OR IGNORE INTO auction_observations "
                             "(day,code,open_px,prev_close,amount,quote_ts) VALUES (?,?,?,?,?,?)", rows)


def auction_observations_load(day):
    _init_cache()
    with connect() as conn:
        rows = conn.execute("SELECT code,open_px,prev_close,amount,quote_ts "
                            "FROM auction_observations WHERE day=?", (day,)).fetchall()
    return {code: {"open": opening, "prev_close": previous, "amount": amount, "quote_ts": stamp}
            for code, opening, previous, amount, stamp in rows}


def auction_log_save(day, items, *, source=""):
    """持久化 09:25 真实竞价选股记录，供当日盘后追踪与 30 日复盘统计。"""
    if source not in ("", "snapshot_0925", "trends_0925", "trades_0925"):
        raise ValueError("竞价记录来源无效")
    if not items:
        return
    _init_cache()
    rows = [
        (
            day, r["code"], r.get("name"), r.get("open"), r.get("prev_close"), r.get("open_pct"),
            r.get("auc_amt_wan"), r.get("prev_amt_yi"), r.get("auc_ratio"),
            r.get("pattern"), r.get("sector"), r.get("auc_score"),
            # Intraday quotes are not closing evidence, even on a post-open scan.
            None, None, None, source, r.get("limit_up"),
        )
        for r in items
    ]
    with connect(timeout=30) as conn:
        conn.executemany(
            "INSERT INTO auction_log "
            "(day,code,name,open_px,prev_close,open_pct,auc_amt_wan,prev_amt_yi,auc_ratio,"
            "pattern,sector,auc_score,close_px,day_pct,hit_limit,source,limit_up) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?) "
            "ON CONFLICT(day,code) DO UPDATE SET "
            "name=excluded.name,open_px=excluded.open_px,prev_close=excluded.prev_close,open_pct=excluded.open_pct,"
            "auc_amt_wan=excluded.auc_amt_wan,prev_amt_yi=excluded.prev_amt_yi,auc_ratio=excluded.auc_ratio,"
            "pattern=excluded.pattern,sector=excluded.sector,auc_score=excluded.auc_score,"
            "close_px=NULL,day_pct=NULL,hit_limit=NULL,close_ts=NULL,source=excluded.source,limit_up=excluded.limit_up "
            "WHERE auction_log.source NOT IN ('snapshot_0925','trends_0925','trades_0925') "
            "AND excluded.source IN ('snapshot_0925','trends_0925','trades_0925')",
            rows,
        )


def auction_log_day_codes(day):
    _init_cache()
    with connect(timeout=30) as conn:
        return [r[0] for r in conn.execute("SELECT code FROM auction_log WHERE day=?", (day,)).fetchall()]


def auction_verified_patterns(day, snapshots):
    """Score only frozen candidates matching the current verified price basis."""
    return {code: pattern or "竞价强票" for code, _, pattern in _verified_auction_rows(day, snapshots)}


def auction_log_verified_amounts(day, *, snapshots=None):
    return {code: amount for code, amount, _ in _verified_auction_rows(day, snapshots)}


def _verified_auction_rows(day, snapshots):
    """Reuse dated pre-open observations; legacy provenance is unknown."""
    _init_cache()
    with connect() as conn:
        rows = conn.execute("SELECT code,auc_amt_wan,open_px,prev_close,pattern FROM auction_log WHERE day=? "
                            "AND source IN ('snapshot_0925','trends_0925','trades_0925')", (day,)).fetchall()
    for code, amount, opening, previous, pattern in rows:
        if not (isinstance(amount, (int, float)) and math.isfinite(amount) and amount > 0 and math.isfinite(amount * 10000)):
            continue
        if snapshots is not None:
            snap = snapshots.get(code) or {}
            try:
                if (snap.get("date") != day or not all(
                        math.isfinite(float(saved)) and float(saved) > 0
                        and round(float(saved), 2) == round(float(snap[key]), 2)
                        for saved, key in ((opening, "open"), (previous, "prev_close")))):
                    continue
            except (TypeError, ValueError, KeyError):
                continue
        # The ledger stores ten-thousand yuan; binary multiplication can move an
        # exact 8% or 15% boundary across the rule. Restore currency at fen precision.
        try:
            amount_yuan = (Decimal(str(amount)) * Decimal("10000")).quantize(
                Decimal("0.01"), rounding=ROUND_HALF_UP)
            if amount_yuan <= 0:
                continue
            yield code, float(amount_yuan), pattern
        except (InvalidOperation, ValueError, OverflowError):
            continue


def auction_log_unverified_count(days=30):
    _init_cache()
    cutoff = (datetime.now(_CHINA_TZ).date() - timedelta(days=int(days))).strftime("%Y-%m-%d")
    with connect() as conn:
        return conn.execute("SELECT COUNT(*) FROM auction_log WHERE day>=? "
                            "AND source NOT IN ('snapshot_0925','trends_0925','trades_0925')", (cutoff,)).fetchone()[0]


def _auction_close_time(day, stamp, now):
    if not isinstance(stamp, str) or len(stamp) != 14 or not stamp.isascii() or not stamp.isdigit():
        return False
    try:
        observed = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=_CHINA_TZ)
    except ValueError:
        return False
    return observed.date().isoformat() == day and observed.hour >= 15 and observed <= now


def auction_log_update_close(day, updates):
    """Only attach dated close quotes on the same opening and previous-close basis."""
    if not updates:
        return
    now = datetime.now(_CHINA_TZ)
    rows = []
    for cl, pct, stamp, upper, code, op, prev in updates:
        if (not _auction_close_time(day, stamp, now)
                or not all(type(v) in (float, int) and math.isfinite(v) for v in (cl, pct, op, prev))
                or min(cl, op, prev) <= 0 or abs((cl / prev - 1) * 100 - pct) > .06):
            continue
        if not (type(upper) in (float, int) and math.isfinite(upper) and upper > prev and cl <= upper + .001):
            upper = None
        hit = int(abs(cl - upper) <= .001) if upper else None
        rows.append((cl, pct, stamp, hit, upper, code, op, prev, day, stamp))
    _init_cache()
    with connect(timeout=30) as conn:
        conn.executemany(
            "UPDATE auction_log SET close_px=?, day_pct=?, close_ts=?, hit_limit=?, limit_up=COALESCE(?,limit_up) "
            "WHERE code=? AND ABS(open_px-?)<0.005 AND ABS(prev_close-?)<0.005 AND day=? "
            "AND (close_ts IS NULL OR close_ts<=?)",
            rows,
        )


def auction_log_stats(days=30):
    """Use a dated close or a matching completed daily bar, never an unmarked legacy price."""
    _init_cache()
    now = datetime.now(_CHINA_TZ)
    cutoff = (now.date() - timedelta(days=int(days))).isoformat()
    today = now.date().isoformat()
    with connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT a.pattern,a.day,a.open_px,a.prev_close,a.close_px,a.day_pct,a.close_ts,a.limit_up,"
            "d.open,d.close,d.pctChg FROM auction_log a LEFT JOIN daily d "
            "ON d.code=a.code AND d.date=a.day AND d.volume>0 "
            "WHERE a.day BETWEEN ? AND ? AND a.open_px>0 AND a.prev_close>0 AND a.auc_amt_wan>0 "
            "AND a.source IN ('snapshot_0925','trends_0925','trades_0925')",
            (cutoff, today),
        ).fetchall()
    agg = {}
    for pat, day, op, prev, cl, pct, stamp, upper, daily_open, daily_close, daily_pct in rows:
        key = pat or "高开强攻"
        ent = agg.setdefault(key, {"n": 0, "lim": 0, "lim_n": 0, "vs_open": [], "day_pcts": []})
        ent["n"] += 1
        if day == today and now.hour < 15:
            continue
        if not stamp:
            if daily_open is None or abs(daily_open - op) >= .005:
                continue  # A later adjustment can change the daily price basis.
            cl, pct = daily_close, daily_pct
        elif not _auction_close_time(day, stamp, now):
            continue
        if not (cl and cl > 0 and pct is not None and math.isfinite(pct)
                and abs((cl / prev - 1) * 100 - pct) <= .06):
            continue
        ent["vs_open"].append((cl / op - 1.0) * 100.0)
        ent["day_pcts"].append(pct)
        if upper and math.isfinite(upper) and upper > prev and cl <= upper + .001:
            ent["lim_n"] += 1
            ent["lim"] += int(abs(cl - upper) <= .001)
    order = ("弱转强", "爆量抢筹", "高开强攻")
    out = []
    for pat in sorted(agg, key=lambda k: order.index(k) if k in order else 99):
        e = agg[pat]
        vo = e["vs_open"]
        dp = e["day_pcts"]
        out.append({
            "pattern": pat,
            "n": e["n"],
            "limit_hits": e["lim"],
            "close_samples": len(vo),
            "limit_samples": e["lim_n"],
            "limit_rate": round(100.0 * e["lim"] / e["lim_n"], 1) if e["lim_n"] else None,
            "open_win": round(100.0 * sum(1 for x in vo if x > 0) / len(vo), 1) if vo else None,
            "open_avg": round(sum(vo) / len(vo), 2) if vo else None,
            "day_avg": round(sum(dp) / len(dp), 2) if dp else None,
        })
    return out


# ==================== 全自动模拟测试盘持久化存储 ====================

def paper_account_get(default_initial=100000.0, *, connection=None):
    """读取模拟盘资金账户；首次访问自动以 default_initial 初始化。"""
    _init_cache()
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        row = conn.execute("SELECT initial_cash, cash, updated_at FROM paper_account WHERE id=1").fetchone()
        if not row:
            init_c = float(default_initial)
            conn.execute(
                "INSERT OR IGNORE INTO paper_account(id, initial_cash, cash, updated_at) VALUES (1, ?, ?, ?)",
                (init_c, init_c, now_s),
            )
            row = conn.execute("SELECT initial_cash, cash, updated_at FROM paper_account WHERE id=1").fetchone()
        return {"initial_cash": float(row[0]), "cash": float(row[1]), "updated_at": row[2] or ""}


def paper_account_reset(initial_cash=100000.0):
    """重置模拟盘：清空持仓、交割单、净值曲线并重新注资。"""
    _init_cache()
    init_c = float(initial_cash)
    if not math.isfinite(init_c) or init_c <= 0:
        raise ValueError("初始资金必须是大于 0 的有限数值")
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("DELETE FROM paper_positions")
        conn.execute("DELETE FROM paper_trades")
        conn.execute("DELETE FROM paper_equity")
        conn.execute(
            "INSERT OR REPLACE INTO paper_account(id, initial_cash, cash, updated_at) VALUES (1, ?, ?, ?)",
            (init_c, init_c, now_s),
        )
    return {"initial_cash": init_c, "cash": init_c, "updated_at": now_s}


def paper_positions_load(*, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT code, name, shares, cost_price, buy_fee, buy_date, buy_strategy, buy_reason, "
            "stop_loss, take_profit, high_water, score, draw_note, exit_plan, partial_sold "
            "FROM paper_positions ORDER BY buy_date DESC, code"
        ).fetchall()
    return [
        {
            "code": r[0], "name": r[1], "shares": int(r[2]), "cost_price": float(r[3]),
            "buy_fee": float(r[4] or 0.0), "buy_date": r[5], "buy_strategy": r[6] or "",
            "buy_reason": r[7] or "", "stop_loss": float(r[8]) if r[8] is not None else None,
            "take_profit": float(r[9]) if r[9] is not None else None,
            "high_water": float(r[10]), "score": float(r[11]) if r[11] is not None else None,
            "draw_note": r[12] or "",
            "exit_plan": r[13] or "",
            "partial_sold": bool(r[14]),
        }
        for r in rows
    ]


def allocated_buy_fee(fee, shares, total):
    return float((Decimal(str(fee)) * shares / total).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def _paper_cash_update(conn, trade, new_cash, now_s, *, buy, remaining_fee=0.):
    """在写入交割单的事务中，按分核对现金、费用和卖出净盈亏。"""
    price, amount, fee, after = map(_cents, (trade["price"], trade["amount"], trade["fee"], new_cash))
    shares = trade["shares"]
    if type(shares) is not int or shares <= 0 or price <= 0 or amount != price * shares or fee < 0 or after < 0:
        raise ValueError("成交金额、费用、股数或账户现金无效，取消成交")
    account = conn.execute("SELECT cash FROM paper_account WHERE id=1").fetchone()
    if not account or _cents(account[0]) != after + fee + (amount if buy else -amount):
        raise ValueError("账户资金已改变或未初始化，请刷新后重试")
    _verify_trade_fee(conn, "paper_config", trade, buy)
    if not buy:
        cost, paid, total = conn.execute("SELECT cost_price,buy_fee,shares FROM paper_positions WHERE code=?",
                                         (trade["code"],)).fetchone()
        allocated = _cents(allocated_buy_fee(paid, shares, total))
        if (_cents(remaining_fee) != _cents(paid) - allocated
                or _cents(trade["pnl"]) != amount - fee - _cents(round(cost * shares, 2)) - allocated):
            raise ValueError("卖出净盈亏或剩余买入费用不符，取消成交")
    conn.execute("UPDATE paper_account SET cash=?, updated_at=? WHERE id=1", (after / 100, now_s))


def paper_execute_buy(pos, trade, new_cash):
    """单事务原子买入：扣减现金 + 写入持仓 + 记录交割单。"""
    _init_cache()
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if (pos["code"] != trade["code"] or pos["shares"] != trade["shares"]
                or pos["cost_price"] != trade["price"] or pos.get("buy_fee", 0.) != trade["fee"]):
            raise ValueError("持仓与买入交割信息不一致，取消新开仓")
        if conn.execute("SELECT 1 FROM paper_positions WHERE code=?", (pos["code"],)).fetchone():
            raise ValueError("该股已在持仓中，取消重复买入")
        if conn.execute("SELECT 1 FROM paper_trades WHERE code=? AND trade_date=? AND action='SELL' LIMIT 1",
                        (pos["code"], trade["trade_date"])).fetchone():
            raise ValueError("该股今日已卖出，下一交易日再评估买入")
        _paper_cash_update(conn, trade, new_cash, now_s, buy=True)
        conn.execute(
            "INSERT INTO paper_positions "
            "(code, name, shares, cost_price, buy_fee, buy_date, buy_strategy, buy_reason, "
            "stop_loss, take_profit, high_water, score, draw_note, exit_plan) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                pos["code"], pos["name"], int(pos["shares"]), float(pos["cost_price"]),
                float(pos.get("buy_fee", 0.0)), pos["buy_date"], pos.get("buy_strategy", ""),
                pos.get("buy_reason", ""), pos.get("stop_loss"), pos.get("take_profit"),
                float(pos["high_water"]), pos.get("score"), pos.get("draw_note", ""),
                pos.get("exit_plan", ""),
            ),
        )
        conn.execute(
            "INSERT INTO paper_trades "
            "(trade_date, trade_time, action, code, name, price, shares, amount, fee, pnl, pnl_pct, strategy, reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                trade["trade_date"], trade["trade_time"], "BUY", trade["code"], trade["name"],
                float(trade["price"]), int(trade["shares"]), float(trade["amount"]),
                float(trade["fee"]), None, None, trade.get("strategy", ""), trade.get("reason", ""),
            ),
        )


def paper_execute_sell(code, trade, new_cash):
    """单事务原子卖出：返还现金 + 删除持仓 + 记录交割单。"""
    _init_cache()
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        position = conn.execute("SELECT shares,buy_date FROM paper_positions WHERE code=?", (code,)).fetchone()
        if not position or position[0] != trade["shares"] or trade["code"] != code:
            raise ValueError("持仓已改变或不存在，取消重复卖出")
        if position[1] >= trade["trade_date"]:
            raise ValueError("A股T+1限制，当日买入不可卖出")
        _paper_cash_update(conn, trade, new_cash, now_s, buy=False)
        conn.execute("DELETE FROM paper_positions WHERE code=?", (code,))
        conn.execute(
            "INSERT INTO paper_trades "
            "(trade_date, trade_time, action, code, name, price, shares, amount, fee, pnl, pnl_pct, strategy, reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                trade["trade_date"], trade["trade_time"], "SELL", trade["code"], trade["name"],
                float(trade["price"]), int(trade["shares"]), float(trade["amount"]),
                float(trade["fee"]), float(trade["pnl"]), float(trade["pnl_pct"]),
                trade.get("strategy", ""), trade.get("reason", ""),
            ),
        )


def paper_execute_partial_sell(code, remain_shares, remain_buy_fee, new_stop_loss, trade, new_cash):
    """单事务原子分批止盈：返还现金 + 扣减持仓股数并上移保本止损 + 记录交割单。"""
    _init_cache()
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        position = conn.execute(
            "SELECT shares, buy_date, partial_sold FROM paper_positions WHERE code=?", (code,)
        ).fetchone()
        if (not position or trade["code"] != code or remain_shares <= 0
                or position[0] != remain_shares + trade["shares"] or position[2]):
            raise ValueError("持仓已改变或已完成分批止盈，取消重复卖出")
        if position[1] >= trade["trade_date"]:
            raise ValueError("A股T+1限制，当日买入不可卖出")
        _paper_cash_update(conn, trade, new_cash, now_s, buy=False, remaining_fee=remain_buy_fee)
        conn.execute(
            "UPDATE paper_positions SET shares=?, buy_fee=?, stop_loss=?, partial_sold=1 WHERE code=?",
            (int(remain_shares), float(remain_buy_fee), float(new_stop_loss) if new_stop_loss is not None else None, code),
        )
        conn.execute(
            "INSERT INTO paper_trades "
            "(trade_date, trade_time, action, code, name, price, shares, amount, fee, pnl, pnl_pct, strategy, reason) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                trade["trade_date"], trade["trade_time"], "SELL", trade["code"], trade["name"],
                float(trade["price"]), int(trade["shares"]), float(trade["amount"]),
                float(trade["fee"]), float(trade["pnl"]), float(trade["pnl_pct"]),
                trade.get("strategy", ""), trade.get("reason", ""),
            ),
        )


def apply_dividend(code, ex_date, cash_per_share, share_ratio, *, desk_id=None):
    """除权除息日一次性调整持仓：派息入账并冲减成本，送转增加股数，止损/目标/最高价同比例换算。

    总成本按分守恒（除不尽的零头并入买入费用），因此现金、成本与已实现盈亏仍可逐分核对。
    返回处理说明；同一除权日已处理或持仓不符合登记条件时返回空字符串。"""
    if not (math.isfinite(cash_per_share) and math.isfinite(share_ratio) and cash_per_share >= 0 and share_ratio >= 0
            and cash_per_share + share_ratio > 0):
        raise ValueError("分红送转数据无效")
    _init_cache()
    now = datetime.now(_CHINA_TZ)
    now_s = now.strftime("%Y-%m-%d %H:%M:%S")
    prefix, scope, args = ("desk", " AND desk_id=?", (desk_id,)) if desk_id else ("paper", "", ())
    extra = "NULL,''" if desk_id else "take_profit,exit_plan"
    places = 2 if desk_id else 4
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        pos = conn.execute(f"SELECT name,shares,cost_price,buy_fee,buy_date,buy_strategy,stop_loss,high_water,{extra} "
                           f"FROM {prefix}_positions WHERE code=?{scope}", (code, *args)).fetchone()
        if not pos or pos[4] >= ex_date or conn.execute(
                f"SELECT 1 FROM {prefix}_trades WHERE code=? AND trade_date=? AND action='DIVIDEND'{scope}",
                (code, ex_date, *args)).fetchone():
            return ""
        name, shares, cost, fee, _, strategy, stop, high, target, plan = pos
        dividend = int((Decimal(str(cash_per_share)) * shares * 100).quantize(Decimal(1), rounding=ROUND_HALF_UP))
        new_shares = shares + int(Decimal(str(share_ratio)) * shares)
        basis = _cents(round(cost * shares, 2)) - dividend
        if basis <= 0:
            raise ValueError("派息金额超过持仓成本，请人工核对")
        unit = Decimal(1).scaleb(-places)
        new_cost = (Decimal(basis) / 100 / new_shares).quantize(unit, rounding=ROUND_DOWN)
        remainder = basis - _cents(round(float(new_cost) * new_shares, 2))

        def scaled(price, digits=2):
            return round((price - cash_per_share) / (1 + share_ratio), digits) if price and price > cash_per_share else price

        if plan:
            data = json.loads(plan)
            data.update({key: scaled(data[key], 4) for key in ("peak", "last_price") if data.get(key)})
            plan = json.dumps(data, ensure_ascii=False, sort_keys=True)
        fields = [new_shares, float(new_cost), (_cents(fee) + remainder) / 100, scaled(stop), scaled(high, 4)]
        sets = "shares=?,cost_price=?,buy_fee=?,stop_loss=?,high_water=?"
        if not desk_id:
            sets += ",take_profit=?,exit_plan=?"
            fields += [scaled(target), plan]
        conn.execute(f"UPDATE {prefix}_positions SET {sets} WHERE code=?{scope}", (*fields, code, *args))
        where = "desk_id=?" if desk_id else "id=1"
        cash = conn.execute(f"SELECT cash FROM {prefix}_account WHERE {where}", args).fetchone()
        conn.execute(f"UPDATE {prefix}_account SET cash=?, updated_at=? WHERE {where}",
                     ((_cents(cash[0]) + dividend) / 100, now_s, *args))
        parts = ([f"每股派息 {cash_per_share:g} 元，入账 {dividend / 100:.2f} 元（未扣红利税）"] if dividend else []) + (
            [f"每股送转 {share_ratio:g} 股，{shares}→{new_shares} 股"] if new_shares != shares else [])
        note = f"{ex_date} 除权除息：" + "；".join(parts) + f"；成本 {cost:g}→{float(new_cost):g}"
        conn.execute(f"INSERT INTO {prefix}_trades ({'desk_id,' if desk_id else ''}trade_date,trade_time,action,code,name,price,"
                     f"shares,amount,fee,pnl,pnl_pct,strategy,reason) VALUES ({'?,' if desk_id else ''}?,?,'DIVIDEND',?,?,?,?,?,0,NULL,NULL,?,?)",
                     (*args, ex_date, now.strftime("%H:%M:%S"), code, name, cash_per_share, new_shares, dividend / 100, strategy, note))
    return f"{name} {note}"


def paper_adjust_position(code, new_cost_price, new_shares, new_stop_loss, new_take_profit, new_cash, note="", expected_cash=None,
                          new_buy_fee=None):
    """单事务校准持仓实盘成交价/股数，同步更新费用、可用现金（带并发乐观锁）与止盈止损位，并留下校准记录。"""
    _init_cache()
    now_s = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    cost_f, cash_f = float(new_cost_price), float(new_cash)
    if (not math.isfinite(cost_f) or cost_f <= 0 or not math.isfinite(cash_f) or cash_f < 0
            or isinstance(new_shares, bool) or not isinstance(new_shares, int) or new_shares < 100):
        raise ValueError("实盘校准的成交价、股数或现金无效")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        row = conn.execute("SELECT buy_reason, high_water, cost_price, shares, buy_fee, name, buy_strategy FROM paper_positions WHERE code=?", (code,)).fetchone()
        if not row:
            raise ValueError("未找到该持仓，无法校准实盘成本")
        current = conn.execute("SELECT cash FROM paper_account WHERE id=1").fetchone()
        if not current or (expected_cash is not None and _cents(current[0]) != _cents(expected_cash)):
            raise ValueError("账户资金已改变，请刷新后重试")
        fee_f = row[4] if new_buy_fee is None else float(new_buy_fee)
        old_total, new_total = _cents(round(row[2] * row[3], 2)), _cents(round(cost_f * new_shares, 2))
        if (round(cost_f, 4) != cost_f or fee_f < 0 or _cents(current[0]) + old_total + _cents(row[4])
                != _cents(cash_f) + new_total + _cents(fee_f)):
            raise ValueError("校准金额与持仓成本不符，已取消")
        conn.execute("UPDATE paper_account SET cash=?, updated_at=? WHERE id=1", (cash_f, now_s))
        reason = row[0] or ""
        if note:
            reason = f"{reason} · {note}" if reason else note
        sl_val = None
        if new_stop_loss is not None:
            sl_val = float(new_stop_loss)
            if not math.isfinite(sl_val) or sl_val < 0:
                raise ValueError("止损价必须是有效的非负数")
            sl_val = round(sl_val, 2)
        tp_val = None
        if new_take_profit is not None:
            tp_val = float(new_take_profit)
            if not math.isfinite(tp_val) or tp_val < 0:
                raise ValueError("止盈价必须是有效的非负数")
            tp_val = round(tp_val, 2)
        hw = max(float(row[1] or cost_f), cost_f)
        conn.execute(
            "UPDATE paper_positions SET cost_price=?, shares=?, buy_fee=?, stop_loss=?, take_profit=?, high_water=?, buy_reason=? WHERE code=?",
            (
                cost_f, int(new_shares), fee_f,
                sl_val, tp_val,
                round(hw, 4), reason[:1200], code,
            ),
        )
        # 金额、费用均为相对原记录的差额：现金变动 = amount - fee。
        conn.execute("INSERT INTO paper_trades (trade_date,trade_time,action,code,name,price,shares,amount,fee,strategy,reason) "
                     "VALUES (?,?,'ADJUST',?,?,?,?,?,?,?,?)",
                     (now_s[:10], now_s[11:], code, row[5], cost_f, int(new_shares), (old_total - new_total) / 100,
                      (_cents(fee_f) - _cents(row[4])) / 100, row[6], note or "实盘校准"))


def paper_update_high_waters(updates):
    """批量更新持仓最高价（用于移动止盈追踪）：updates = [(high_water, code), ...]。"""
    if not updates:
        return
    clean = []
    for hw, c in updates:
        v = float(hw)
        if math.isfinite(v) and v > 0:
            clean.append((v, c))
    if not clean:
        return
    _init_cache()
    with connect(timeout=30) as conn:
        conn.executemany(
            "UPDATE paper_positions SET high_water = MAX(high_water, ?) WHERE code = ?",
            clean,
        )


def paper_update_exit_plan(pos, updated):
    """Persist the observed peak only for the unchanged position/plan."""
    _init_cache()
    with connect(timeout=30) as conn:
        changed = conn.execute(
            "UPDATE paper_positions SET exit_plan=? WHERE code=? AND buy_date=? AND exit_plan=?",
            (updated, pos["code"], pos["buy_date"], pos["exit_plan"]),
        )
        if changed.rowcount != 1:
            raise ValueError("持仓退出计划已改变，本轮不执行卖出，请重新巡检")


def paper_trades_load(limit=200, *, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT id, trade_date, trade_time, action, code, name, price, shares, amount, fee, pnl, pnl_pct, strategy, reason "
            "FROM paper_trades ORDER BY id DESC LIMIT ?",
            (int(limit) if limit is not None else -1,),
        ).fetchall()
    return [
        {
            "id": int(r[0]), "trade_date": r[1], "trade_time": r[2], "action": r[3],
            "code": r[4], "name": r[5], "price": float(r[6]), "shares": int(r[7]),
            "amount": float(r[8]), "fee": float(r[9]),
            "pnl": float(r[10]) if r[10] is not None else None,
            "pnl_pct": float(r[11]) if r[11] is not None else None,
            "strategy": r[12] or "", "reason": r[13] or "",
        }
        for r in rows
    ]


def paper_equity_upsert(day, cash, market_value, total_equity, return_pct, positions_cnt, benchmark_close=None):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO paper_equity "
            "(day, cash, market_value, total_equity, return_pct, positions_cnt, benchmark_close) "
            "VALUES (?,?,?,?,?,?,?)",
            (
                str(day), round(float(cash), 2), round(float(market_value), 2),
                round(float(total_equity), 2), round(float(return_pct), 2),
                int(positions_cnt), float(benchmark_close) if benchmark_close is not None else None,
            ),
        )


def paper_equity_load(limit=365, *, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT day, cash, market_value, total_equity, return_pct, positions_cnt, benchmark_close "
            "FROM paper_equity ORDER BY day DESC LIMIT ?",
            (int(limit) if limit is not None else -1,),
        ).fetchall()
    return [
        {
            "day": r[0], "cash": float(r[1]), "market_value": float(r[2]),
            "total_equity": float(r[3]), "return_pct": float(r[4]),
            "positions_cnt": int(r[5]),
            "benchmark_close": float(r[6]) if r[6] is not None else None,
        }
        for r in reversed(rows)
    ]


# ==================== 独立资金子交易台账本（board / tail，与 paper_* 完全隔离） ====================

def desk_account_get(desk_id, default_initial=50000.0, *, connection=None):
    _init_cache()
    now_str = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        row = conn.execute(
            "SELECT initial_cash, cash, updated_at FROM desk_account WHERE desk_id=?", (desk_id,)
        ).fetchone()
        if row is None:
            init_c = round(float(default_initial), 2)
            conn.execute(
                "INSERT OR IGNORE INTO desk_account(desk_id, initial_cash, cash, updated_at) VALUES (?,?,?,?)",
                (desk_id, init_c, init_c, now_str),
            )
            row = conn.execute(
                "SELECT initial_cash, cash, updated_at FROM desk_account WHERE desk_id=?", (desk_id,)
            ).fetchone()
    return {"desk_id": desk_id, "initial_cash": float(row[0]), "cash": float(row[1]), "updated_at": str(row[2])}


def desk_account_reset(desk_id, initial_cash=50000.0):
    _init_cache()
    init_c = round(float(initial_cash), 2)
    now_str = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        conn.execute("DELETE FROM desk_positions WHERE desk_id=?", (desk_id,))
        conn.execute("DELETE FROM desk_trades WHERE desk_id=?", (desk_id,))
        conn.execute("DELETE FROM desk_equity WHERE desk_id=?", (desk_id,))
        if desk_id == "leader":
            conn.execute("DELETE FROM leader_observations")
        conn.execute(
            "INSERT OR REPLACE INTO desk_account(desk_id, initial_cash, cash, updated_at) VALUES (?,?,?,?)",
            (desk_id, init_c, init_c, now_str),
        )
    return {"desk_id": desk_id, "initial_cash": init_c, "cash": init_c, "updated_at": now_str}


def desk_positions_load(desk_id, *, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT code, name, shares, cost_price, buy_fee, buy_date, buy_strategy, buy_reason, stop_loss, high_water, score "
            "FROM desk_positions WHERE desk_id=? ORDER BY buy_date DESC, code",
            (desk_id,),
        ).fetchall()
    return [
        {
            "code": r[0], "name": r[1], "shares": int(r[2]), "cost_price": float(r[3]),
            "buy_fee": float(r[4] or 0.0), "buy_date": r[5], "buy_strategy": r[6] or "",
            "buy_reason": r[7] or "", "stop_loss": float(r[8]) if r[8] is not None else None,
            "high_water": float(r[9]), "score": float(r[10]) if r[10] is not None else None,
        }
        for r in rows
    ]


def trade_fee(amount, cfg, *, sell):
    # 合并计费后按分四舍五入，避免浮点数把 9.845 元算成 9.84 元。
    value = Decimal(str(amount))
    commission = max(Decimal(5), value * Decimal(str(cfg.get("commission_rate", 0.00025))))
    fee = commission + value * Decimal("0.00001")
    if sell:
        fee += value * Decimal(str(cfg.get("stamp_duty_rate", 0.0005)))
    return float(fee.quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))


def _cents(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError("金额无效，取消成交")
    cents = Decimal(str(value)) * 100
    if cents != int(cents):
        raise ValueError("金额精度超过分，取消成交")
    return int(cents)


def _verify_trade_fee(conn, key, trade, buy):
    row = conn.execute("SELECT value FROM app_settings WHERE key=?", (key,)).fetchone()
    settings = json.loads(row[0]) if row else {}
    if _cents(trade["fee"]) != _cents(trade_fee(trade["amount"], settings, sell=not buy)):
        raise ValueError("成交费用与账户费率不符，取消成交")


def _desk_cash_update(conn, desk_id, trade, new_cash, now_str, *, buy):
    # 在持仓和交割单写入的同一事务内，以分复核原余额及实际收支。
    price, amount, fee, after = map(_cents, (trade["price"], trade["amount"], trade["fee"], new_cash))
    shares = trade["shares"]
    if (type(shares) is not int or shares <= 0 or price <= 0 or amount != price * shares
            or fee < 0 or after < 0):
        raise ValueError("成交金额、股数或费用异常，取消成交")
    account = conn.execute("SELECT initial_cash, cash FROM desk_account WHERE desk_id=?", (desk_id,)).fetchone()
    if not account or _cents(account[1]) != after + fee + (amount if buy else -amount):
        raise ValueError("账户余额与交割单不符，取消成交")
    _verify_trade_fee(conn, f"desk_config_{desk_id}", trade, buy)
    # 无出入金、无部分卖出：现金 + 在仓含费成本 = 本金 + 累计已实现净盈亏。
    invested = sum(_cents(px) * qty + _cents(cost) for px, qty, cost in conn.execute(
        "SELECT cost_price, shares, buy_fee FROM desk_positions WHERE desk_id=?", (desk_id,)))
    realized, flow = conn.execute(
        "SELECT COALESCE(SUM(CAST(ROUND(pnl*100) AS INTEGER)),0), "
        "COALESCE(SUM(CAST(CASE action WHEN 'BUY' THEN -ROUND(amount*100) ELSE ROUND(amount*100) END - ROUND(fee*100) AS INTEGER)),0) "
        "FROM desk_trades WHERE desk_id=?", (desk_id,)).fetchone()
    if after != _cents(account[0]) + flow or after + invested != _cents(account[0]) + realized:
        raise ValueError("独立仓资金与历史交割不平，已撤销本次成交")
    conn.execute("UPDATE desk_account SET cash=?, updated_at=? WHERE desk_id=?", (after / 100, now_str, desk_id))


def desk_execute_buy(desk_id, pos, trade, new_cash):
    _init_cache()
    now_str = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        if conn.execute("SELECT 1 FROM desk_positions WHERE desk_id=? AND code=?", (desk_id, pos["code"])).fetchone():
            raise ValueError(f"当前账户已持有 {pos['name']}，不重复建仓")
        if (pos["code"] != trade["code"] or pos["shares"] != trade["shares"] or pos["buy_date"] != trade["trade_date"]
                or pos["cost_price"] != trade["price"] or pos["buy_fee"] != trade["fee"]
                or type(pos["shares"]) is not int or pos["shares"] % 100):
            raise ValueError("持仓与买入交割信息不一致，取消成交")
        if conn.execute("SELECT 1 FROM desk_trades WHERE desk_id=? AND code=? AND trade_date=? AND action='SELL' LIMIT 1",
                        (desk_id, pos["code"], pos["buy_date"])).fetchone():
            raise ValueError("该股今日已卖出，取消重复买入")
        conn.execute(
            "INSERT INTO desk_positions(desk_id,code,name,shares,cost_price,buy_fee,buy_date,buy_strategy,buy_reason,stop_loss,high_water,score) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?)",
            (
                desk_id, pos["code"], pos["name"], int(pos["shares"]), float(pos["cost_price"]),
                float(pos.get("buy_fee") or 0.0), pos["buy_date"], str(pos.get("buy_strategy") or "")[:120],
                str(pos.get("buy_reason") or "")[:500],
                float(pos["stop_loss"]) if pos.get("stop_loss") is not None else None,
                float(pos.get("high_water") or pos["cost_price"]),
                float(pos["score"]) if pos.get("score") is not None else None,
            ),
        )
        conn.execute(
            "INSERT INTO desk_trades(desk_id,trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct,strategy,reason) "
            "VALUES (?,?,?,'BUY',?,?,?,?,?,?,NULL,NULL,?,?)",
            (
                desk_id, trade["trade_date"], trade["trade_time"], trade["code"], trade["name"],
                float(trade["price"]), int(trade["shares"]), float(trade["amount"]),
                float(trade["fee"]), str(trade.get("strategy") or "")[:120], str(trade.get("reason") or "")[:500],
            ),
        )
        _desk_cash_update(conn, desk_id, trade, new_cash, now_str, buy=True)


def desk_execute_sell(desk_id, code, trade, new_cash):
    _init_cache()
    now_str = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    with connect(timeout=30) as conn:
        conn.execute("BEGIN IMMEDIATE")
        pos = conn.execute("SELECT shares, buy_date, cost_price, buy_fee FROM desk_positions WHERE desk_id=? AND code=?",
                           (desk_id, code)).fetchone()
        if not pos or code != trade["code"] or pos[0] != trade["shares"]:
            raise ValueError("持仓或股数已改变，取消卖出")
        if pos[1] >= trade["trade_date"]:
            raise ValueError("T+1 限制：买入当日不可卖出")
        cost = _cents(pos[2]) * pos[0] + _cents(pos[3])
        if _cents(trade["pnl"]) != _cents(trade["amount"]) - _cents(trade["fee"]) - cost:
            raise ValueError("卖出净盈亏与持仓成本不符，取消成交")
        conn.execute("DELETE FROM desk_positions WHERE desk_id=? AND code=?", (desk_id, code))
        conn.execute(
            "INSERT INTO desk_trades(desk_id,trade_date,trade_time,action,code,name,price,shares,amount,fee,pnl,pnl_pct,strategy,reason) "
            "VALUES (?,?,?,'SELL',?,?,?,?,?,?,?,?,?,?)",
            (
                desk_id, trade["trade_date"], trade["trade_time"], trade["code"], trade["name"],
                float(trade["price"]), int(trade["shares"]), float(trade["amount"]),
                float(trade["fee"]),
                float(trade["pnl"]) if trade.get("pnl") is not None else None,
                float(trade["pnl_pct"]) if trade.get("pnl_pct") is not None else None,
                str(trade.get("strategy") or "")[:120], str(trade.get("reason") or "")[:500],
            ),
        )
        _desk_cash_update(conn, desk_id, trade, new_cash, now_str, buy=False)


def desk_update_high_waters(desk_id, updates):
    if not updates:
        return
    _init_cache()
    with connect(timeout=30) as conn:
        conn.executemany(
            "UPDATE desk_positions SET high_water=? WHERE desk_id=? AND code=?",
            [(float(hw), desk_id, code) for hw, code in updates],
        )


def desk_trades_load(desk_id, limit=200, *, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT id, trade_date, trade_time, action, code, name, price, shares, amount, fee, pnl, pnl_pct, strategy, reason "
            "FROM desk_trades WHERE desk_id=? ORDER BY id DESC LIMIT ?",
            (desk_id, int(limit) if limit is not None else -1),
        ).fetchall()
    return [
        {
            "id": int(r[0]), "trade_date": r[1], "trade_time": r[2], "action": r[3],
            "code": r[4], "name": r[5], "price": float(r[6]), "shares": int(r[7]),
            "amount": float(r[8]), "fee": float(r[9]),
            "pnl": float(r[10]) if r[10] is not None else None,
            "pnl_pct": float(r[11]) if r[11] is not None else None,
            "strategy": r[12] or "", "reason": r[13] or "",
        }
        for r in rows
    ]


def desk_equity_upsert(desk_id, day, cash, market_value, total_equity, return_pct, positions_cnt):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute(
            "INSERT OR REPLACE INTO desk_equity(desk_id, day, cash, market_value, total_equity, return_pct, positions_cnt) "
            "VALUES (?,?,?,?,?,?,?)",
            (desk_id, str(day), round(float(cash), 2), round(float(market_value), 2),
             round(float(total_equity), 2), round(float(return_pct), 2), int(positions_cnt)),
        )


def desk_equity_load(desk_id, limit=365, *, connection=None):
    _init_cache()
    with nullcontext(connection) if connection is not None else connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT day, cash, market_value, total_equity, return_pct, positions_cnt "
            "FROM desk_equity WHERE desk_id=? ORDER BY day DESC LIMIT ?",
            (desk_id, int(limit) if limit is not None else -1),
        ).fetchall()
    return [
        {
            "day": r[0], "cash": float(r[1]), "market_value": float(r[2]),
            "total_equity": float(r[3]), "return_pct": float(r[4]), "positions_cnt": int(r[5]),
        }
        for r in reversed(rows)
    ]
