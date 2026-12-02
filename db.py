"""SQLite 持久化存储层：日线缓存、股票池字典、自选观察池与应用配置。"""
from contextlib import contextmanager
from datetime import date, datetime, timedelta
import json
from pathlib import Path
import sqlite3
import threading
import time

import pandas as pd


DAILY_FIELDS = "date,code,open,high,low,close,volume,amount,turn,pctChg,isST"
CACHE_DB = Path(__file__).with_name("stock_cache.sqlite3")
AUTO_SYNC_TIMES = ["15:15", "15:30", "15:35", "16:00", "17:00", "18:00", "20:00"]

_INIT_LOCK = threading.Lock()
_CACHE_INIT_PATH = None
_STATUS_LOCK = threading.Lock()
_STATUS_CACHE = {"ts": 0.0, "data": None, "ver": None, "ver_ts": 0.0}


@contextmanager
def connect(timeout=30):
    db_path = Path(CACHE_DB)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(db_path), timeout=timeout)
    try:
        conn.execute(f"PRAGMA busy_timeout={int(max(1, timeout) * 1000)}")
        # 强制临时表与排序全走内存，避免 Windows %TEMP% 权限/杀软拦截导致 unable to open database file
        conn.execute("PRAGMA temp_store=MEMORY")
        with conn:
            yield conn
    finally:
        conn.close()


def _invalidate_status_cache():
    with _STATUS_LOCK:
        _STATUS_CACHE["ts"] = 0.0
        _STATUS_CACHE["data"] = None
        _STATUS_CACHE["ver"] = None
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
            conn.execute("CREATE TABLE IF NOT EXISTS sync_meta (code TEXT PRIMARY KEY, start_date TEXT NOT NULL, through_date TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS stock_names (code TEXT PRIMARY KEY, name TEXT NOT NULL)")
            conn.execute("CREATE TABLE IF NOT EXISTS app_settings (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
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
            conn.execute("CREATE INDEX IF NOT EXISTS idx_radar_day ON radar_log(day)")
            conn.execute("""CREATE TABLE IF NOT EXISTS stock_profile (
                code TEXT PRIMARY KEY, industries_json TEXT, region TEXT,
                concepts_json TEXT, themes_json TEXT, updated_at TEXT)""")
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
    _invalidate_status_cache()


def get_auto_sync_config():
    enabled = _setting_get("auto_sync_enabled", "1") == "1"
    sync_time = _setting_get("auto_sync_time", "15:35")
    if sync_time not in AUTO_SYNC_TIMES:
        sync_time = "15:35"
    last_date = _setting_get("auto_sync_last_date", "")
    raw_info = _setting_get("auto_sync_last_info", "")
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


def _cache_read(code, start, end):
    _init_cache()
    with connect(timeout=30) as conn:
        frame = pd.read_sql_query(
            "SELECT date,code,open,high,low,close,volume,amount,turn,pctChg,isST FROM daily "
            "WHERE code=? AND date BETWEEN ? AND ? ORDER BY date", conn,
            params=(code, start, end),
        )
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
    return frame


def _cache_write(frame):
    if frame.empty:
        return
    cols = ["date", "code", "open", "high", "low", "close", "volume", "amount", "turn", "pctChg", "isST"]
    data = frame[cols].copy()
    data["date"] = pd.to_datetime(data["date"]).dt.strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        conn.executemany(
            "INSERT OR REPLACE INTO daily (date,code,open,high,low,close,volume,amount,turn,pctChg,isST) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?)", data.itertuples(index=False, name=None),
        )
        # 每次写库递增版本号，确保除权回补等同行数覆写也能即时失效内存选股缓存
        conn.execute(
            "INSERT OR REPLACE INTO app_settings(key, value) VALUES ('cache_rev', ?)",
            (str(time.time_ns()),),
        )
    _invalidate_status_cache()



def cache_status(force=False):
    now = time.monotonic()
    with _STATUS_LOCK:
        if not force and _STATUS_CACHE["data"] is not None and (now - _STATUS_CACHE["ts"]) < 10.0:
            return dict(_STATUS_CACHE["data"])
    _init_cache()
    with connect(timeout=30) as conn:
        stocks, rows, earliest, newest = conn.execute(
            "SELECT COUNT(DISTINCT code), COUNT(*), MIN(date), MAX(date) FROM daily"
        ).fetchone()
        named = conn.execute("SELECT COUNT(*) FROM stock_names").fetchone()[0]
    size_mb = CACHE_DB.stat().st_size / (1024 * 1024) if CACHE_DB.exists() else 0.0
    data = {
        "stocks": stocks or 0,
        "rows": rows or 0,
        "earliest": earliest,
        "newest": newest,
        "named": named or 0,
        "size_mb": size_mb,
    }
    with _STATUS_LOCK:
        _STATUS_CACHE["ts"] = now
        _STATUS_CACHE["data"] = data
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
            (code, name, datetime.now().strftime("%Y-%m-%d %H:%M")),
        )


def watchlist_remove(code):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("DELETE FROM watchlist WHERE code=?", (code,))


def cache_universe_save(stocks):
    _init_cache()
    with connect(timeout=30) as conn:
        conn.execute("DELETE FROM stock_names")
        conn.executemany("INSERT OR REPLACE INTO stock_names(code,name) VALUES (?,?)",
                         stocks[["code", "code_name"]].itertuples(index=False, name=None))
    _setting_set("stock_list_updated_date", date.today().strftime("%Y-%m-%d"))
    _invalidate_status_cache()


def cache_universe_load():
    _init_cache()
    with connect(timeout=30) as conn:
        return conn.execute("SELECT code,name FROM stock_names ORDER BY code").fetchall()




def _cache_version():
    now = time.monotonic()
    with _STATUS_LOCK:
        if _STATUS_CACHE["ver"] is not None and (now - _STATUS_CACHE["ver_ts"]) < 10.0:
            return _STATUS_CACHE["ver"]
    _init_cache()
    with connect(timeout=30) as conn:
        rows, newest = conn.execute("SELECT COUNT(*), COALESCE(MAX(date), '') FROM daily").fetchone()
        rev_row = conn.execute("SELECT value FROM app_settings WHERE key='cache_rev'").fetchone()
    ver = (int(rows or 0), str(newest or ""), (rev_row[0] if rev_row else "0"))
    with _STATUS_LOCK:
        _STATUS_CACHE["ver"] = ver
        _STATUS_CACHE["ver_ts"] = now
    return ver



_RADAR_LOG_FIELDS = ("p5", "p15", "p30", "pclose")
_RADAR_LOG_UPDATABLE = (*_RADAR_LOG_FIELDS, "hit_limit")
_RADAR_TAG_ORDER = ("冲板扫货", "急速拉升", "放量点火", "蓄势吸筹")


def radar_log_insert(day, alerts):
    """写入盘中异动复盘表（触发时价格、量价特征与冲板指数），uid 主键保证重复写入幂等。"""
    if not alerts:
        return
    _init_cache()
    rows = [
        (
            a["uid"], day, a.get("time"), a["code"], a.get("name"), a["tag"],
            a.get("price"), a.get("pctChg"), a.get("d_pct"), a.get("d_amt_wan"),
            a.get("buy_net_wan"), a.get("abr"), a.get("dist_limit"), a.get("rush_score"), 0,
        )
        for a in alerts
    ]
    with connect(timeout=30) as conn:
        conn.executemany(
            "INSERT OR IGNORE INTO radar_log "
            "(uid,day,time,code,name,tag,price,pct,d_pct,d_amt_wan,buy_net_wan,abr,dist_limit,score,hit_limit) "
            "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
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
    cutoff = (date.today() - timedelta(days=int(days))).strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        rows = conn.execute(
            "SELECT tag, price, p5, p15, p30, pclose, hit_limit FROM radar_log WHERE day >= ? AND price > 0",
            (cutoff,),
        ).fetchall()
    agg = {}
    for tag, price, p5, p15, p30, pclose, hit_limit in rows:
        ent = agg.setdefault(tag, {"n": 0, "lim": 0, "h": {k: [] for k in _RADAR_LOG_FIELDS}})
        ent["n"] += 1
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
            "limit_hits": agg[tag]["lim"],
            "limit_rate": round(100.0 * agg[tag]["lim"] / n_total, 1) if n_total else None,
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
    _init_cache()
    cutoff = (date.today() - timedelta(days=int(max_age_days))).strftime("%Y-%m-%d")
    with connect(timeout=30) as conn:
        row = conn.execute(
            "SELECT industries_json, region, concepts_json, themes_json, updated_at "
            "FROM stock_profile WHERE code=? AND updated_at >= ?",
            (code, cutoff),
        ).fetchone()
    if not row:
        return None
    try:
        return {
            "available": True,
            "code": code,
            "industries": json.loads(row[0] or "[]"),
            "region": row[1] or "",
            "concepts": json.loads(row[2] or "[]"),
            "themes": json.loads(row[3] or "[]"),
        }
    except Exception:
        return None


def stock_profile_save(code, profile):
    """持久化个股行业与核心概念档案，供后续看盘秒开。"""
    _init_cache()
    today_str = date.today().strftime("%Y-%m-%d")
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
