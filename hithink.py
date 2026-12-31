"""同花顺金融数据服务（扶摇 Financial-API）统一适配器与额度熔断模块。

契约来源：https://github.com/Hithink-Tech-Org/Financial-API
- Base URL: https://fuyao.aicubes.cn
- Header:   X-api-key: <API_KEY>
- 成功判定: HTTP 200 且 code == 0
- 日限额耗尽: HTTP 429 / code == 4001 且 message 含 daily（熔断至次日北京时间 00:00，自动走现有兜底源）
- 秒级限频:   HTTP 429 / code == 4001（rate_limited，冷却 15 秒，不影响当日剩余额度）
- 密钥无效:   HTTP 401/403 或 code in (2001, 2003)（冷却 5 分钟或更新密钥后立即解除）
"""

from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta, timezone
from html import unescape
import json
import math
import os
from pathlib import Path
import re
import threading
import time

import pandas as pd
import requests
from requests.adapters import HTTPAdapter

import db
import system_ops

_CHINA_TZ = timezone(timedelta(hours=8))
BASE_URL = "https://fuyao.aicubes.cn"
SOURCE_HOST = "fuyao.aicubes.cn"
SETTINGS_KEY = "hithink_config"

_STATE_LOCK = threading.Lock()
_SESSION = None
_CFG_CACHE = {"db_path": None, "ts": 0.0, "enabled": True, "api_key": "", "source": "none"}
_CFG_TTL = 5.0

# 熔断与运行统计
_DAILY_LIMITED_DAY = ""  # YYYY-MM-DD（北京时间），命中当日额度上限后整日走兜底
_COOLDOWN_UNTIL = 0.0
_COOLDOWN_REASON = ""    # "rate_limited" | "auth_error" | "degraded"
_NET_FAIL_STREAK = 0
_OK_COUNT = 0
_ERR_COUNT = 0
_LAST_ERROR = ""

_INDEX_CATALOG_LOCK = threading.Lock()
_INDEX_CATALOG_CACHE = {"ts": 0.0, "items": None}
_ABNORMAL_CACHE_LOCK = threading.Lock()
_AUCTION_RETRY_AT = {}  # (交易日, 同花顺代码) -> 下次重查时刻
_ABNORMAL_CACHE = {}  # (state, page, size) -> (monotonic, result)
_ANOMALY_STOCK_CACHE = {}  # tuple(thscodes) -> (monotonic, dict)
_NEWS_CACHE = {}  # cache_key -> (monotonic, ttl, result)

_RATE_COOLDOWN_SEC = 15.0
_AUTH_COOLDOWN_SEC = 300.0
_NET_COOLDOWN_SEC = 30.0
_NET_FAIL_THRESHOLD = 3


def _session():
    global _SESSION
    if _SESSION is not None:
        return _SESSION
    with _STATE_LOCK:
        if _SESSION is None:
            s = requests.Session()
            s.trust_env = False
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=24)
            s.mount("https://", adapter)
            s.mount("http://", adapter)
            _SESSION = s
    return _SESSION


def _bj_now():
    return datetime.now(_CHINA_TZ)


def _bj_today():
    return _bj_now().date().isoformat()


def to_thscode(code):
    """sh.600519 -> 600519.SH; sz.000001 -> 000001.SZ; bj.430047 -> 430047.BJ."""
    if not isinstance(code, str):
        return ""
    m = re.fullmatch(r"(sh|sz|bj)\.(\d{6})", code.strip().lower())
    if not m:
        return ""
    return f"{m.group(2)}.{m.group(1).upper()}"


def from_thscode(thscode):
    """600519.SH -> sh.600519; 000001.SZ -> sz.000001."""
    if not isinstance(thscode, str):
        return ""
    m = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", thscode.strip().upper())
    if not m:
        return ""
    mkt = m.group(2).lower()
    if mkt not in ("sh", "sz"):
        return ""
    return f"{mkt}.{m.group(1)}"


def day_to_shanghai_ms(day_str, *, end_of_day=False):
    """YYYY-MM-DD 或 YYYYMMDD 转 Asia/Shanghai 毫秒 Unix 时间戳。"""
    s = str(day_str or "").strip().replace("-", "")
    if not re.fullmatch(r"\d{8}", s):
        return None
    d = datetime.strptime(s, "%Y%m%d").replace(tzinfo=_CHINA_TZ)
    if end_of_day:
        d = d + timedelta(hours=23, minutes=59, seconds=59, milliseconds=999)
    return int(d.timestamp() * 1000)


def ms_to_shanghai_dt(ms):
    if ms is None or isinstance(ms, bool):
        return None
    try:
        val = float(ms)
        if not math.isfinite(val) or val <= 0:
            return None
        return datetime.fromtimestamp(val / 1000.0, _CHINA_TZ)
    except (TypeError, ValueError, OSError, OverflowError):
        return None


def _mask_key(key):
    s = str(key or "").strip()
    if not s:
        return ""
    if len(s) <= 8:
        return "*" * len(s)
    return f"{s[:4]}***{s[-4:]}"


def _load_cfg_locked(force=False):
    db_path = str(Path(db.CACHE_DB))
    now = time.monotonic()
    if not force and _CFG_CACHE["db_path"] == db_path and (now - _CFG_CACHE["ts"]) < _CFG_TTL:
        return _CFG_CACHE["enabled"], _CFG_CACHE["api_key"], _CFG_CACHE["source"]
    enabled = True
    saved_key = ""
    try:
        raw = db._setting_get(SETTINGS_KEY, "")
        if raw:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                if "enabled" in obj:
                    enabled = bool(obj["enabled"])
                saved_key = str(obj.get("api_key") or "").strip()
    except Exception:
        pass
    env_key = os.environ.get("HITHINK_FINANCE_API_KEY", "").strip()
    if saved_key:
        key, source = saved_key, "settings"
    elif env_key:
        key, source = env_key, "env"
    else:
        key, source = "", "none"
    _CFG_CACHE.update(db_path=db_path, ts=now, enabled=enabled, api_key=key, source=source)
    return enabled, key, source


def reset_breakers():
    """清空额度/限频/鉴权熔断状态与配置缓存（更新 Key 或测试隔离用）。"""
    global _DAILY_LIMITED_DAY, _COOLDOWN_UNTIL, _COOLDOWN_REASON, _NET_FAIL_STREAK, _LAST_ERROR
    with _STATE_LOCK:
        _DAILY_LIMITED_DAY = ""
        _COOLDOWN_UNTIL = 0.0
        _COOLDOWN_REASON = ""
        _NET_FAIL_STREAK = 0
        _LAST_ERROR = ""
        _CFG_CACHE["ts"] = 0.0
    with _ABNORMAL_CACHE_LOCK:
        _ABNORMAL_CACHE.clear()
        _ANOMALY_STOCK_CACHE.clear()
        _NEWS_CACHE.clear()


def get_api_key():
    """返回当前生效的 API Key；未启用或未配置时返回空字符串。"""
    with _STATE_LOCK:
        enabled, key, _ = _load_cfg_locked()
    return key if enabled else ""


def save_config(*, api_key=None, enabled=None, clear_key=False):
    """保存同花顺 API Key 与开关到 app_settings，并立即重置熔断器。"""
    db._init_cache()
    cur = {}
    try:
        raw = db._setting_get(SETTINGS_KEY, "")
        if raw:
            parsed = json.loads(raw)
            if isinstance(parsed, dict):
                cur = parsed
    except Exception:
        cur = {}
    if clear_key:
        cur["api_key"] = ""
    elif api_key is not None:
        k = str(api_key).strip()
        if k:
            cur["api_key"] = k
    if enabled is not None:
        cur["enabled"] = bool(enabled)
    elif "enabled" not in cur:
        cur["enabled"] = True
    db._setting_set(SETTINGS_KEY, json.dumps(cur, ensure_ascii=False))
    reset_breakers()
    return status_summary()


def is_available():
    """O(1) 判定当前是否允许发起 HiThink 请求；未配置/停用/当日额度耗尽/冷却中均返回 False。"""
    with _STATE_LOCK:
        enabled, key, _ = _load_cfg_locked()
        if not enabled or not key:
            return False
        if _DAILY_LIMITED_DAY == _bj_today():
            return False
        if time.monotonic() < _COOLDOWN_UNTIL:
            return False
        return True


def status_summary():
    """供设置页与 /api/system/health 展示的安全状态摘要（绝不返回明文密钥）。"""
    with _STATE_LOCK:
        enabled, key, source = _load_cfg_locked(force=True)
        today = _bj_today()
        now_m = time.monotonic()
        rem = max(0, int(round(_COOLDOWN_UNTIL - now_m)))
        quota_reset_at = ""
        if not key:
            state, label = "unconfigured", "未配置（当前自动使用免费兜底源）"
        elif not enabled:
            state, label = "disabled", "已手动停用（当前使用免费兜底源）"
        elif _DAILY_LIMITED_DAY == today:
            next_day = (_bj_now().date() + timedelta(days=1)).isoformat()
            quota_reset_at = f"{next_day} 00:00:00"
            state, label = "daily_limited", f"今日额度已达上限，已自动切换兜底源（{next_day} 00:00 自动恢复）"
        elif rem > 0 and _COOLDOWN_REASON == "auth_error":
            state, label = "auth_error", "API Key 无效或无权限，已自动切换兜底源"
        elif rem > 0 and _COOLDOWN_REASON == "rate_limited":
            state, label = "rate_limited", f"触发秒级限频，冷却 {rem}s 中（临时走兜底源）"
        elif rem > 0:
            state, label = "degraded", f"上游波动，冷却 {rem}s 中（临时走兜底源）"
        else:
            state, label = "ok", "已启用并优先使用（额度用尽自动切兜底）"
        return {
            "configured": bool(key),
            "enabled": bool(enabled),
            "source": source,
            "masked_key": _mask_key(key),
            "state": state,
            "state_label": label,
            "quota_reset_at": quota_reset_at,
            "cooldown_remaining_s": rem,
            "ok_count": _OK_COUNT,
            "err_count": _ERR_COUNT,
            "last_error": system_ops.redact_secrets(_LAST_ERROR),
        }


def _trip_daily_limit(msg):
    global _DAILY_LIMITED_DAY, _ERR_COUNT, _LAST_ERROR
    with _STATE_LOCK:
        _DAILY_LIMITED_DAY = _bj_today()
        _ERR_COUNT += 1
        _LAST_ERROR = msg
    system_ops.record_source_result(SOURCE_HOST, False, error=msg)


def _trip_cooldown(reason, sec, msg):
    global _COOLDOWN_UNTIL, _COOLDOWN_REASON, _ERR_COUNT, _LAST_ERROR
    with _STATE_LOCK:
        _COOLDOWN_UNTIL = time.monotonic() + float(sec)
        _COOLDOWN_REASON = reason
        _ERR_COUNT += 1
        _LAST_ERROR = msg
    system_ops.record_source_result(SOURCE_HOST, False, error=msg)


def request_json(path, params=None, *, timeout=6.0, api_key_override=None):
    """发起同花顺 REST GET 请求，校验 HTTP 200 与业务 code == 0；限额或异常自动熔断并返回 None。"""
    global _NET_FAIL_STREAK, _OK_COUNT, _ERR_COUNT, _LAST_ERROR, _COOLDOWN_UNTIL, _COOLDOWN_REASON
    if api_key_override is not None:
        key = str(api_key_override).strip()
        if not key:
            return None
    else:
        if not is_available():
            return None
        key = get_api_key()
        if not key:
            return None

    url = f"{BASE_URL}{path}"
    t0 = time.monotonic()
    try:
        resp = _session().get(
            url,
            params=params or None,
            headers={
                "X-api-key": key,
                "Accept": "application/json",
                "User-Agent": "KLineRadar/1.0",
            },
            timeout=timeout,
        )
    except requests.RequestException as exc:
        if api_key_override is None:
            with _STATE_LOCK:
                _NET_FAIL_STREAK += 1
                _ERR_COUNT += 1
                _LAST_ERROR = f"网络异常：{type(exc).__name__}"
                if _NET_FAIL_STREAK >= _NET_FAIL_THRESHOLD:
                    _COOLDOWN_UNTIL = time.monotonic() + _NET_COOLDOWN_SEC
                    _COOLDOWN_REASON = "degraded"
                    _NET_FAIL_STREAK = 0
            system_ops.record_source_result(SOURCE_HOST, False, error=str(exc))
        return None

    elapsed_ms = (time.monotonic() - t0) * 1000.0
    try:
        payload = resp.json()
    except ValueError:
        payload = {}
    if not isinstance(payload, dict):
        payload = {}

    code = payload.get("code")
    msg = str(payload.get("message") or "").strip()
    msg_l = msg.lower()

    if resp.status_code == 200 and code == 0:
        if api_key_override is None:
            with _STATE_LOCK:
                _NET_FAIL_STREAK = 0
                _OK_COUNT += 1
                _LAST_ERROR = ""
            system_ops.record_source_result(SOURCE_HOST, True, latency_ms=elapsed_ms)
        return payload.get("data")

    if resp.status_code == 429 or code == 4001:
        if api_key_override is None:
            if "daily" in msg_l:
                _trip_daily_limit("今日额度已达上限，已自动切换兜底源")
            else:
                _trip_cooldown("rate_limited", _RATE_COOLDOWN_SEC, f"触发秒级限频 ({msg or 'rate_limited'})")
        return None

    if resp.status_code in (401, 403) or code in (2001, 2003):
        if api_key_override is None:
            _trip_cooldown("auth_error", _AUTH_COOLDOWN_SEC, f"API Key 无效或无权限 (HTTP {resp.status_code}, code={code})")
        return None

    if code == 2004:
        # 当前端点未获授权，不拖累其他已授权端点
        return None

    if resp.status_code >= 500 or code in (5001, 5002, 5003):
        if api_key_override is None:
            with _STATE_LOCK:
                _NET_FAIL_STREAK += 1
                _ERR_COUNT += 1
                _LAST_ERROR = f"上游服务异常 (HTTP {resp.status_code}, code={code})"
                if _NET_FAIL_STREAK >= _NET_FAIL_THRESHOLD:
                    _COOLDOWN_UNTIL = time.monotonic() + _NET_COOLDOWN_SEC
                    _COOLDOWN_REASON = "degraded"
                    _NET_FAIL_STREAK = 0
            system_ops.record_source_result(SOURCE_HOST, False, error=f"HTTP {resp.status_code} code={code}")
        return None

    return None


def test_connection(api_key=None):
    """测试 API Key 连通性（查询上证指数快照 000001.SH），绝不回显明文密钥。"""
    key = str(api_key or "").strip() or get_api_key()
    if not key:
        return {"ok": False, "message": "未提供 API Key，请先输入或在环境变量设置 HITHINK_FINANCE_API_KEY"}
    url = f"{BASE_URL}/api/a-share-index/prices/snapshot"
    t0 = time.monotonic()
    try:
        resp = _session().get(
            url,
            params={"thscodes": "000001.SH"},
            headers={"X-api-key": key, "Accept": "application/json", "User-Agent": "KLineRadar/1.0"},
            timeout=6.0,
        )
        elapsed_ms = int(round((time.monotonic() - t0) * 1000.0))
        payload = resp.json() if resp.content else {}
        if not isinstance(payload, dict):
            payload = {}
        code = payload.get("code")
        msg = str(payload.get("message") or "").strip()
        if resp.status_code == 200 and code == 0:
            items = ((payload.get("data") or {}).get("item") or [])
            sample = items[0] if items and isinstance(items[0], dict) else {}
            px = sample.get("last_price")
            return {
                "ok": True,
                "latency_ms": elapsed_ms,
                "message": f"连接成功（{elapsed_ms} ms，上证指数 {px}）" if px is not None else f"连接成功（{elapsed_ms} ms）",
            }
        if resp.status_code == 429 or code == 4001:
            if "daily" in msg.lower():
                return {"ok": False, "latency_ms": elapsed_ms, "message": "API Key 有效，但今日额度已达上限（daily_limited），系统将自动使用兜底源"}
            return {"ok": False, "latency_ms": elapsed_ms, "message": f"触发限频（{msg or 'rate_limited'}），请稍后重试"}
        if resp.status_code in (401, 403) or code in (2001, 2003):
            return {"ok": False, "latency_ms": elapsed_ms, "message": f"鉴权失败：API Key 无效或未启用（HTTP {resp.status_code}, code={code}）"}
        return {"ok": False, "latency_ms": elapsed_ms, "message": f"接口返回异常（HTTP {resp.status_code}, code={code}, {msg}）"}
    except requests.RequestException as exc:
        return {"ok": False, "message": f"无法连接 {SOURCE_HOST}：{type(exc).__name__}"}


def _finite_pos(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) and f > 0 else None
    except (TypeError, ValueError):
        return None


def _finite_num(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
        return f if math.isfinite(f) else None
    except (TypeError, ValueError):
        return None


# ==================== 1. 大盘指数快照 ====================

_INDEX_NAMES = {
    "sh.000001": "上证指数",
    "sz.399001": "深证成指",
    "sz.399006": "创业板指",
    "sh.000300": "沪深300",
    "sh.000688": "科创50",
    "sh.000852": "中证1000",
}


def fetch_index_snapshot(code="sh.000001"):
    """获取单只大盘指数实时快照，严格校验价格/涨跌幅一致性与时间戳。"""
    thscode = to_thscode(code)
    if not thscode or not is_available():
        return None
    data = request_json("/api/a-share-index/prices/snapshot", {"thscodes": thscode}, timeout=4.0)
    if not isinstance(data, dict):
        return None
    stamp = ms_to_shanghai_dt(data.get("timestamp"))
    if stamp is None:
        return None
    now_dt = _bj_now()
    if stamp > now_dt + timedelta(minutes=5):
        return None
    items = data.get("item")
    if not isinstance(items, list) or not items:
        return None
    row = next((it for it in items if isinstance(it, dict) and str(it.get("thscode") or "").upper() == thscode), None)
    if not row:
        return None
    price = _finite_pos(row.get("last_price"))
    prev_close = _finite_pos(row.get("prev_price"))
    open_p = _finite_pos(row.get("open_price"))
    high_p = _finite_pos(row.get("high_price"))
    low_p = _finite_pos(row.get("low_price"))
    change = _finite_num(row.get("price_change"))
    pct = _finite_num(row.get("price_change_ratio_pct"))
    turnover = _finite_num(row.get("turnover"))
    if not all(v is not None for v in (price, prev_close, open_p, high_p, low_p, change, pct)):
        return None
    if abs((price - prev_close) - change) > max(0.05, prev_close * 0.0005):
        return None
    if abs(((price / prev_close) - 1.0) * 100.0 - pct) > 0.1:
        return None
    hm = stamp.strftime("%H:%M")
    auction = stamp.date() == now_dt.date() and "09:15" <= hm < "09:30"
    is_live = now_dt.weekday() < 5 and stamp.date() == now_dt.date() and ("09:15" <= hm <= "15:05")
    return {
        "available": True,
        "code": code,
        "name": _INDEX_NAMES.get(code, code),
        "price": round(price, 2),
        "prev_close": round(prev_close, 2),
        "open": round(open_p, 2),
        "high": round(high_p, 2),
        "low": round(low_p, 2),
        "change": round(change, 2),
        "pctChg": round(pct, 2),
        "amount_yi": round(turnover / 1e8, 2) if turnover is not None and turnover > 0 else None,
        "phase": "auction" if auction else None,
        "date": stamp.date().isoformat(),
        "quote_time": stamp.strftime("%H:%M:%S"),
        "quote_ts": stamp.strftime("%Y%m%d%H%M%S"),
        "is_live": is_live,
    }


# ==================== 2. 历史 K 线（日/周/月）与日线回补 ====================

_INTERVAL_MAP = {"日线": "1d", "周线": "1w", "月线": "1mo"}


def fetch_kline_history_df(code, interval="日线", end_str=None, max_bars=None):
    """拉取单只 A 股前复权日/周/月 K 线（按 9.5 年窗口向历史翻页至上市日），返回标准化 DataFrame 或 None。"""
    thscode = to_thscode(code)
    iv = _INTERVAL_MAP.get(interval)
    if not thscode or not iv or not is_available():
        return None
    today = _bj_now().date()
    end_d = date.fromisoformat(end_str) if end_str else today
    if end_d > today:
        end_d = today

    # 按需快速窗口：默认看图（如 max_bars=600）首窗拉约 3.6 年（≈860 根）；若因长期停牌不足目标条数才补翻 1 窗
    want_bars = int(max_bars) if isinstance(max_bars, int) and max_bars > 0 else None
    all_rows = {}
    cur_end = end_d
    deadline = time.monotonic() + 4.5
    if want_bars is not None and iv == "1d":
        chunk_days = min(3460, max(1300, int((want_bars + 240) * 1.65)))
        max_chunks = 2
    elif want_bars is not None and iv == "1w":
        chunk_days = 3460
        max_chunks = 2
    else:
        chunk_days = 3460
        max_chunks = 4
    for _ in range(max_chunks):
        if time.monotonic() >= deadline or not is_available():
            break
        cur_start = max(date(1990, 12, 1), cur_end - timedelta(days=chunk_days))
        start_ms = day_to_shanghai_ms(cur_start.isoformat())
        end_ms = day_to_shanghai_ms(cur_end.isoformat(), end_of_day=True)
        # historical-batch 支持 1d / 1w / 1mo，单代码也可调用
        data = request_json(
            "/api/a-share/prices/historical-batch",
            {"thscodes": thscode, "interval": iv, "start": start_ms, "end": end_ms, "adjust": "forward"},
            timeout=5.0,
        )
        if not isinstance(data, dict):
            return None if not all_rows else _rows_to_kline_df(all_rows)
        groups = data.get("item")
        if not isinstance(groups, list):
            return None if not all_rows else _rows_to_kline_df(all_rows)
        grp = next((g for g in groups if isinstance(g, dict) and str(g.get("thscode") or "").upper() == thscode), None)
        bars = (grp or {}).get("item") if isinstance(grp, dict) else None
        if not isinstance(bars, list) or not bars:
            break
        added_any = False
        earliest_d = None
        for b in bars:
            if not isinstance(b, dict):
                continue
            dt = ms_to_shanghai_dt(b.get("date_ms"))
            if dt is None:
                continue
            d_obj = dt.date()
            if d_obj > end_d or (iv == "1d" and d_obj.weekday() >= 5):
                continue
            o = _finite_pos(b.get("open_price"))
            h = _finite_pos(b.get("high_price"))
            l = _finite_pos(b.get("low_price"))
            c = _finite_pos(b.get("close_price"))
            v = _finite_num(b.get("volume"))
            if not all(x is not None for x in (o, h, l, c)) or v is None or v < 0:
                continue
            if l > min(o, c) + 0.01 or h < max(o, c) - 0.01:
                continue
            d_s = d_obj.isoformat()
            if d_s not in all_rows:
                all_rows[d_s] = (d_s, o, h, l, c, v)
                added_any = True
            if earliest_d is None or d_obj < earliest_d:
                earliest_d = d_obj
        if want_bars is not None and len(all_rows) >= want_bars + 120:
            break
        if not added_any or earliest_d is None or earliest_d > cur_start + timedelta(days=45):
            break
        if cur_start <= date(1990, 12, 1):
            break
        cur_end = cur_start - timedelta(days=1)

    return _rows_to_kline_df(all_rows)


def _rows_to_kline_df(all_rows):
    if not all_rows:
        return None
    ordered = [all_rows[k] for k in sorted(all_rows)]
    df = pd.DataFrame(ordered, columns=["date", "open", "high", "low", "close", "volume"])
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = df.dropna(subset=["date", "open", "high", "low", "close"]).reset_index(drop=True)
    return df if not df.empty else None


def fetch_daily_history_df(code, start_str, end_str, name=""):
    """拉取单只 A 股前复权日线（含真实成交额 turnover），用于 update_cache 历史回补。"""
    thscode = to_thscode(code)
    if not thscode or not is_available():
        return None
    try:
        start_d = date.fromisoformat(start_str)
        end_d = min(date.fromisoformat(end_str), _bj_now().date())
    except (TypeError, ValueError):
        return None
    if end_d < start_d:
        return None
    # 多取 15 个自然日以便精确计算首日涨跌幅 pctChg
    fetch_start_d = start_d - timedelta(days=15)
    if (end_d - fetch_start_d).days > 3600:
        fetch_start_d = end_d - timedelta(days=3600)
    start_ms = day_to_shanghai_ms(fetch_start_d.isoformat())
    end_ms = day_to_shanghai_ms(end_d.isoformat(), end_of_day=True)
    data = request_json(
        "/api/a-share/prices/historical",
        {"thscode": thscode, "interval": "1d", "start": start_ms, "end": end_ms, "adjust": "forward"},
        timeout=5.0,
    )
    if not isinstance(data, dict):
        return None
    bars = data.get("item")
    if not isinstance(bars, list) or not bars:
        return None
    is_st = "1" if "ST" in (name or "").upper() else "0"
    parsed = []
    for b in bars:
        if not isinstance(b, dict):
            continue
        dt = ms_to_shanghai_dt(b.get("date_ms"))
        if dt is None:
            continue
        d_obj = dt.date()
        if d_obj.weekday() >= 5 or d_obj > end_d or d_obj < fetch_start_d:
            continue
        o = _finite_pos(b.get("open_price"))
        h = _finite_pos(b.get("high_price"))
        l = _finite_pos(b.get("low_price"))
        c = _finite_pos(b.get("close_price"))
        v = _finite_num(b.get("volume"))
        amt = _finite_num(b.get("turnover"))
        if not all(x is not None for x in (o, h, l, c)) or v is None or v < 0:
            continue
        if amt is not None and amt < 0:
            amt = None
        parsed.append((d_obj.isoformat(), o, h, l, c, v, amt))
    if not parsed:
        return None
    parsed.sort(key=lambda r: r[0])
    # 按日期去重保留最后一条
    dedup = list({r[0]: r for r in parsed}.values())
    dedup.sort(key=lambda r: r[0])
    rows = []
    prev_c = None
    for d_s, o, h, l, c, v, amt in dedup:
        pct = round((c / prev_c - 1.0) * 100.0, 4) if (prev_c is not None and prev_c > 0) else float("nan")
        prev_c = c
        if d_s < start_str:
            continue
        rows.append({
            "date": d_s,
            "code": code,
            "open": o,
            "high": h,
            "low": l,
            "close": c,
            "volume": v,
            "amount": amt if (amt is not None and amt > 0) else float("nan"),
            "turn": float("nan"),
            "pctChg": pct,
            "isST": is_st,
        })
    if not rows:
        return None
    df = pd.DataFrame(rows)
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    return df.dropna(subset=["date"]).sort_values("date").reset_index(drop=True)


# ==================== 3. 人气热榜 ====================

def _fmt_heat(val):
    if val is None or val == "":
        return ""
    try:
        v = float(str(val).strip())
    except (TypeError, ValueError):
        return str(val).strip()
    if not math.isfinite(v) or v <= 0:
        return ""
    if v >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"{v / 1e4:.1f}万"
    return str(int(round(v)))


def fetch_hot_stock_list(limit=100, period="hour"):
    """同花顺官方 A 股热股榜单（返回格式兼容 sync._fetch_ths_hot）。"""
    if not is_available():
        return None
    lim = max(1, min(100, int(limit or 100)))
    data = request_json(
        "/api/a-share/special-data/hot-stock-list",
        {"period": period, "limit": lim},
        timeout=5.0,
    )
    if not isinstance(data, dict):
        return None
    items = data.get("item")
    if not isinstance(items, list) or not items:
        return None
    out = []
    seen = set()
    for idx, row in enumerate(items, 1):
        if not isinstance(row, dict):
            continue
        code = from_thscode(row.get("thscode"))
        if not code or code in seen:
            continue
        seen.add(code)
        try:
            rk = int(row.get("rank") or idx)
        except (TypeError, ValueError):
            rk = idx
        try:
            rc = int(row.get("rank_change") or 0)
        except (TypeError, ValueError):
            rc = 0
        out.append({
            "rank": rk,
            "code": code,
            "name": str(row.get("name") or "").strip() or code,
            "pctChg": None,
            "rank_chg": rc,
            "hot_val": _fmt_heat(row.get("heat")),
            "concepts": [],
            "pop_tag": "",
            "reason": "",
        })
        if len(out) >= lim:
            break
    return out or None


# ==================== 4. 炸板/跌停情绪计数 & 涨停池 ====================

def fetch_sentiment_counts(day_s):
    """按 YYYYMMDD 获取炸板数与跌停数（各 1 次 size=1 轻请求）。"""
    if not is_available():
        return None
    d_ms = day_to_shanghai_ms(day_s)
    if d_ms is None:
        return None

    def _pool_total(path):
        data = request_json(path, {"date_ms": d_ms, "page": 1, "size": 1}, timeout=4.0)
        if not isinstance(data, dict):
            return None
        pag = data.get("pagination")
        if not isinstance(pag, dict):
            return None
        total = pag.get("total")
        if isinstance(total, bool) or not isinstance(total, int) or not 0 <= total <= 10000:
            return None
        return total

    zb = _pool_total("/api/a-share/special-data/limit-break-pool")
    dt = _pool_total("/api/a-share/special-data/limit-down-pool")
    if zb is None and dt is None:
        return None
    return {"zb_count": zb, "dt_count": dt}


def fetch_limit_up_pool(day_s):
    """按 YYYYMMDD 拉取完整同花顺涨停股票池（含连板数、涨停时间、涨停原因、封单额）。"""
    if not is_available():
        return None
    d_ms = day_to_shanghai_ms(day_s)
    if d_ms is None:
        return None
    rows, seen, total = [], set(), None
    for page in range(1, 26):
        data = request_json(
            "/api/a-share/special-data/limit-up-pool",
            {"date_ms": d_ms, "page": page, "size": 200, "sort_field": "continue_day_cnt", "sort_dir": "desc"},
            timeout=5.0,
        )
        if not isinstance(data, dict):
            return None
        pag = data.get("pagination") or {}
        count = pag.get("total")
        if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 10000:
            return None
        if total is not None and total != count:
            return None
        total = count
        batch = data.get("item")
        if not isinstance(batch, list):
            return None
        if not batch and len(rows) != total:
            return None
        for row in batch:
            if not isinstance(row, dict):
                return None
            ths = str(row.get("thscode") or "").upper()
            if ths in seen:
                return None
            seen.add(ths)
            rows.append(row)
        if len(rows) >= total:
            return rows if len(rows) == total else None
    return None


# ==================== 5. 集合竞价批量精确金额 ====================

def fetch_auction_amounts_batch(items, trade_date):
    """批量拉取集合竞价精确成交额（单次最多 100 只），严格校验日期、开盘价与昨收价一致。

    items: iterable of (code, opening, previous_close)
    返回: {code: auction_amount_yuan}
    """
    if not is_available() or not items:
        return {}
    by_ths = {}
    for code, opening, prev_close in items:
        ths = to_thscode(code)
        if not ths or time.monotonic() < _AUCTION_RETRY_AT.get((trade_date, ths), 0.):
            continue
        try:
            op, pc = float(opening), float(prev_close)
            if math.isfinite(op) and op > 0 and math.isfinite(pc) and pc > 0:
                by_ths[ths] = (code, op, pc)
        except (TypeError, ValueError):
            continue
    if not by_ths:
        return {}

    now_dt = _bj_now()
    ths_list = list(by_ths.keys())
    out = {}
    for i in range(0, len(ths_list), 100):
        if not is_available():
            break
        batch = ths_list[i:i + 100]
        data = request_json(
            "/api/a-share/auction/snapshot",
            {"thscodes": ",".join(batch), "stage": "final"},
            timeout=5.0,
        )
        if not isinstance(data, dict):
            break
        if str(data.get("data_status") or "").lower() not in ("ready", ""):
            continue
        ts_dt = ms_to_shanghai_dt(data.get("timestamp"))
        if ts_dt is None or ts_dt.date().isoformat() != trade_date or ts_dt > now_dt + timedelta(minutes=5):
            continue
        for row in (data.get("item") or []):
            if not isinstance(row, dict):
                continue
            ths = str(row.get("thscode") or "").upper()
            spec = by_ths.get(ths)
            if not spec:
                continue
            code, op, pc = spec
            auc_amt = _finite_pos(row.get("auction_amount"))
            auc_px = _finite_pos(row.get("open_price") or row.get("auction_price"))
            pre_px = _finite_pos(row.get("pre_close_price"))
            if auc_amt is None or auc_px is None or pre_px is None:
                continue
            if round(auc_px, 2) != round(op, 2) or round(pre_px, 2) != round(pc, 2):
                continue
            out[code] = auc_amt
        # 已就绪的定格数据里没有或对不上的股票，短时间内重查也不会变，避免每次刷新都消耗额度。
        if len(_AUCTION_RETRY_AT) > 5000:
            _AUCTION_RETRY_AT.clear()
        _AUCTION_RETRY_AT.update({(trade_date, ths): time.monotonic() + 1800 for ths in batch if by_ths[ths][0] not in out})
    return out


# ==================== 6. 同花顺题材概念成分股 ====================

def _cached_index_catalog():
    """缓存同花顺概念与行业指数目录（6 小时有效，避免反复拉取目录消耗额度）。"""
    now = time.monotonic()
    with _INDEX_CATALOG_LOCK:
        if _INDEX_CATALOG_CACHE["items"] is not None and (now - _INDEX_CATALOG_CACHE["ts"]) < 21600:
            return _INDEX_CATALOG_CACHE["items"]
    if not is_available():
        return None
    items = []
    for tag in ("cn_concept", "industry"):
        data = request_json(
            "/api/a-share-index/catalog/ths-index-list",
            {"tag": tag},
            timeout=5.0,
        )
        if not isinstance(data, dict):
            return None
        batch = data.get("item")
        if isinstance(batch, list):
            items.extend(it for it in batch if isinstance(it, dict) and it.get("thscode") and it.get("name"))
    if not items:
        return None
    with _INDEX_CATALOG_LOCK:
        _INDEX_CATALOG_CACHE.update(ts=time.monotonic(), items=items)
    return items


def fetch_theme_members(themes, family_fn):
    """通过同花顺概念/行业目录及成分股接口查询主线题材成分股集合。"""
    if not themes or not is_available():
        return {}
    catalog = _cached_index_catalog()
    if not catalog:
        return {}
    by_theme = {}
    for t in themes:
        matched = [e for e in catalog if family_fn(str(e.get("name") or "")) == t]
        if matched:
            by_theme[t] = matched
    members = {}
    for name, entries in by_theme.items():
        if not is_available():
            break
        combined = set()
        ok = True
        for entry in entries:
            data = request_json(
                "/api/a-share-index/constituents/ths-stock-list",
                {"thscode": str(entry["thscode"]).strip().upper()},
                timeout=4.0,
            )
            if not isinstance(data, dict) or not isinstance(data.get("item"), list):
                ok = False
                break
            codes = {from_thscode(it.get("thscode")) for it in data["item"] if isinstance(it, dict)}
            codes.discard("")
            if not codes:
                ok = False
                break
            combined.update(codes)
        if ok and combined:
            members[name] = combined
    return members


# ==================== 7. 异动股票监控列表 ====================

def _from_thscode_any(thscode):
    """688130.SH -> sh.688130; 000926.SZ -> sz.000926; 920575.BJ -> bj.920575."""
    if not isinstance(thscode, str):
        return ""
    m = re.fullmatch(r"(\d{6})\.(SH|SZ|BJ)", thscode.strip().upper())
    if not m:
        return ""
    return f"{m.group(2).lower()}.{m.group(1)}"


def _clean_anomaly_content(text):
    s = str(text or "").strip()
    if not s:
        return ""
    s = re.sub(r"\n*（免责声明：[^）]*）\s*$", "", s).strip()
    return s


def fetch_anomaly_analysis_by_codes(thscodes, *, force=False):
    """按同花顺代码批量查询当日个股异动原因（每次最多 50 只，5 分钟缓存），返回 {THSCODE: {tag_name, keywords, content}}。"""
    clean = []
    seen = set()
    for raw in (thscodes or []):
        s = str(raw or "").strip().upper()
        if re.fullmatch(r"(?:SH|SZ|BJ)\.\d{6}", s):
            mkt, sym = s.split(".", 1)
            s = f"{sym}.{mkt}"
        if re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", s) and s not in seen:
            seen.add(s)
            clean.append(s)
    if not clean or not is_available():
        return {}
    clean = clean[:50]
    key = tuple(clean)
    now = time.monotonic()
    if not force:
        with _ABNORMAL_CACHE_LOCK:
            cached = _ANOMALY_STOCK_CACHE.get(key)
            if cached and (now - cached[0]) < 300.0:
                return dict(cached[1])
    data = request_json(
        "/api/a-share/special-data/anomaly-analysis-stock",
        {"thscodes": ",".join(clean)},
        timeout=5.0,
    )
    if not isinstance(data, dict):
        return {}
    out = {}
    for row in (data.get("item") or []):
        if not isinstance(row, dict):
            continue
        ths = str(row.get("thscode") or "").strip().upper()
        if not ths:
            continue
        kws = [str(k).strip() for k in (row.get("keyword_list") or []) if isinstance(k, str) and k.strip()]
        out[ths] = {
            "thscode": ths,
            "stock_name": str(row.get("stock_name") or "").strip(),
            "tag_name": str(row.get("tag_name") or "").strip(),
            "keywords": kws[:6],
            "content": _clean_anomaly_content(row.get("analysis_content")),
        }
    with _ABNORMAL_CACHE_LOCK:
        _ANOMALY_STOCK_CACHE[key] = (time.monotonic(), dict(out))
        while len(_ANOMALY_STOCK_CACHE) > 64:
            _ANOMALY_STOCK_CACHE.pop(next(iter(_ANOMALY_STOCK_CACHE)))
    return out


def fetch_abnormal_monitor_list(state="current", page=1, size=30, *, force=False):
    """查询同花顺官方异动监控股票列表（current 当前监控 / history 历史监控），带 5 分钟缓存。"""
    st = "history" if str(state or "").strip().lower() == "history" else "current"
    pg = max(1, min(50, int(page or 1)))
    sz = max(1, min(30, int(size or 30)))
    key = (st, pg, sz)
    now = time.monotonic()
    if not force:
        with _ABNORMAL_CACHE_LOCK:
            cached = _ABNORMAL_CACHE.get(key)
            if cached and (now - cached[0]) < 300.0:
                return cached[1]
    if not is_available():
        return {
            "available": False,
            "state": st,
            "reason": status_summary()["state_label"],
            "items": [],
            "pagination": {"page": pg, "size": sz, "total": 0, "has_next": False},
        }
    data = request_json(
        "/api/a-share/special-data/abnormal-monitor-list",
        {"state": st, "page": pg, "size": sz},
        timeout=5.0,
    )
    if not isinstance(data, dict):
        return {
            "available": False,
            "state": st,
            "reason": status_summary()["state_label"],
            "items": [],
            "pagination": {"page": pg, "size": sz, "total": 0, "has_next": False},
        }
    raw_items = data.get("item") if isinstance(data.get("item"), list) else []
    items = []
    for row in raw_items:
        if not isinstance(row, dict):
            continue
        ths = str(row.get("thscode") or "").strip().upper()
        code = _from_thscode_any(ths)
        name = str(row.get("name") or "").strip()
        start_dt = ms_to_shanghai_dt(row.get("start_date_ms"))
        end_dt = ms_to_shanghai_dt(row.get("end_date_ms"))
        mtype = row.get("monitor_type")
        severe = mtype in (1, 2)
        label = str(row.get("monitor_label") or "").strip() or ("严重异动" if severe else "重点监控")
        items.append({
            "code": code,
            "thscode": ths,
            "name": name or code or ths,
            "start_date": start_dt.date().isoformat() if start_dt else "",
            "end_date": end_dt.date().isoformat() if end_dt else "",
            "monitor_type": mtype,
            "monitor_label": label,
            "is_severe": severe,
            "anomaly_tag": "",
            "anomaly_keywords": [],
            "anomaly_content": "",
        })
    if st == "current" and items:
        try:
            reasons = fetch_anomaly_analysis_by_codes([it["thscode"] for it in items if it.get("thscode")], force=force)
            for it in items:
                r = reasons.get(it["thscode"])
                if r:
                    it["anomaly_tag"] = r.get("tag_name") or ""
                    it["anomaly_keywords"] = r.get("keywords") or []
                    it["anomaly_content"] = r.get("content") or ""
        except Exception:
            pass
    pag = data.get("pagination") if isinstance(data.get("pagination"), dict) else {}
    out = {
        "available": True,
        "state": st,
        "source": "同花顺官方",
        "updated_at": _bj_now().strftime("%H:%M:%S"),
        "items": items,
        "pagination": {
            "page": int(pag.get("page") or pg),
            "size": int(pag.get("size") or sz),
            "total": pag.get("total") if isinstance(pag.get("total"), int) else len(items),
            "has_next": bool(pag.get("has_next")),
        },
    }
    with _ABNORMAL_CACHE_LOCK:
        _ABNORMAL_CACHE[key] = (time.monotonic(), out)
        while len(_ABNORMAL_CACHE) > 24:
            _ABNORMAL_CACHE.pop(next(iter(_ABNORMAL_CACHE)))
    return out


# ==================== 8. 资讯情报（热门专题 / 7×24快讯 / 资讯正文 / 个股新闻与公告解读） ====================

NEWS_FLASH_TAGS = (
    {"id": 21103, "name": "A股"},
    {"id": 21111, "name": "异动"},
    {"id": 34843, "name": "公告"},
    {"id": 21105, "name": "港股"},
    {"id": 21107, "name": "美股"},
    {"id": 33775, "name": "期货"},
)
_VALID_FLASH_TAG_IDS = {t["id"] for t in NEWS_FLASH_TAGS}
_SAFE_SEQ_RE = re.compile(r"^[A-Za-z0-9._~+=-]{1,128}$")
_SAFE_URL_RE = re.compile(r"^https?://", re.IGNORECASE)


def _safe_http_url(url):
    s = str(url or "").strip()
    return s if _SAFE_URL_RE.match(s) else ""


def _news_cache_get(key):
    now = time.monotonic()
    with _ABNORMAL_CACHE_LOCK:
        hit = _NEWS_CACHE.get(key)
        if hit and (now - hit[0]) < hit[1]:
            return hit[2]
    return None


def _news_cache_set(key, ttl, val):
    with _ABNORMAL_CACHE_LOCK:
        _NEWS_CACHE[key] = (time.monotonic(), float(ttl), val)
        while len(_NEWS_CACHE) > 128:
            _NEWS_CACHE.pop(next(iter(_NEWS_CACHE)))


def _extract_encoded_seq(encoded_url):
    s = str(encoded_url or "").strip()
    if not s:
        return ""
    path = s.split("?", 1)[0].split("#", 1)[0].rstrip("/")
    seg = path.rsplit("/", 1)[-1]
    if seg.lower().endswith(".shtml"):
        seg = seg[:-6]
    if not seg or seg in (".", "..") or not _SAFE_SEQ_RE.fullmatch(seg):
        return ""
    return seg


def _html_to_paragraphs(raw_html):
    """安全剥离 HTML 标签为纯净段落文本（防 XSS），并提取正文内同花顺标注的个股/板块代码。"""
    s = str(raw_html or "")
    if not s:
        return [], []
    mentions = []
    seen_codes = set()
    for m in re.finditer(r'<a\b[^>]*data-code="(\d{6})"[^>]*>(.*?)</a>', s, re.IGNORECASE | re.DOTALL):
        sym = m.group(1)
        label = unescape(re.sub(r"<[^>]+>", "", m.group(2))).strip()
        if sym not in seen_codes and label:
            seen_codes.add(sym)
            mentions.append({"symbol": sym, "name": label})
    cleaned = re.sub(r"<(script|style)\b[^>]*>.*?</\1>", "", s, flags=re.IGNORECASE | re.DOTALL)
    cleaned = re.sub(r"<br\s*/?>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"</(?:p|div|li|h[1-6]|tr)>", "\n", cleaned, flags=re.IGNORECASE)
    cleaned = re.sub(r"<[^>]+>", "", cleaned)
    cleaned = unescape(cleaned)
    paras = [re.sub(r"[ \t\u3000]+", " ", line).strip() for line in cleaned.splitlines()]
    paras = [p for p in paras if p]
    return paras, mentions[:12]


def _split_chain(raw):
    s = str(raw or "").strip()
    if not s:
        return []
    parts = [p.strip() for p in re.split(r"\s*(?:->|→|=>|＞|>)\s*", s) if p.strip()]
    return parts[:8]


def fetch_news_topics(*, cursor="", limit=10, important_only=False, force=False):
    """拉取同花顺热门深度专题（含逻辑传导链 propagation_chain），60 秒缓存。"""
    lim = max(1, min(10, int(limit or 10)))
    cur = str(cursor or "").strip()
    imp = bool(important_only)
    ck = ("topics", cur, lim, imp)
    if not force:
        hit = _news_cache_get(ck)
        if hit is not None:
            return hit
    if not is_available():
        return {"available": False, "reason": status_summary()["state_label"], "items": [], "next_cursor": "", "has_more": False}
    params = {"limit": lim}
    if cur:
        params["cursor"] = cur
    if imp:
        params["important_only"] = "true"
    data = request_json("/api/news/topic/hot-list", params, timeout=6.0)
    if not isinstance(data, dict):
        return {"available": False, "reason": status_summary()["state_label"], "items": [], "next_cursor": "", "has_more": False}
    items = []
    for row in (data.get("items") or []):
        if not isinstance(row, dict):
            continue
        chain_raw = str(row.get("propagation_chain") or "").strip()
        items.append({
            "id": str(row.get("id") or ""),
            "title": str(row.get("title") or "").strip(),
            "cover": _safe_http_url(row.get("cover")),
            "url": _safe_http_url(row.get("url")),
            "type": str(row.get("type") or "").strip(),
            "propagation_chain": chain_raw,
            "chain_steps": _split_chain(chain_raw),
            "important": bool(row.get("important_flag")),
            "pinned": bool(row.get("pinned_flag")),
            "pin_label": str(row.get("pin_label") or "").strip(),
            "created_at": str(row.get("source_created_at") or "").strip(),
            "updated_at": str(row.get("source_updated_at") or "").strip(),
        })
    out = {
        "available": True,
        "source": "同花顺官方",
        "updated_at": _bj_now().strftime("%H:%M:%S"),
        "items": items,
        "next_cursor": str(data.get("next_cursor") or ""),
        "has_more": bool(data.get("has_more")),
    }
    _news_cache_set(ck, 60.0, out)
    return out


def fetch_news_flash(*, tag_id=21103, seq="0", force=False):
    """拉取同花顺 7×24 实时快讯列表，60 秒缓存。"""
    tid = int(tag_id or 21103)
    if tid not in _VALID_FLASH_TAG_IDS:
        tid = 21103
    seq_s = str(seq or "0").strip()
    if not re.fullmatch(r"\d{1,19}", seq_s):
        seq_s = "0"
    ck = ("flash", tid, seq_s)
    if not force:
        hit = _news_cache_get(ck)
        if hit is not None:
            return hit
    if not is_available():
        return {"available": False, "reason": status_summary()["state_label"], "tag_id": tid, "tags": list(NEWS_FLASH_TAGS), "items": [], "next_seq": ""}
    data = request_json("/api/news/flash/list", {"tag_id": tid, "seq": seq_s}, timeout=6.0)
    if not isinstance(data, dict):
        return {"available": False, "reason": status_summary()["state_label"], "tag_id": tid, "tags": list(NEWS_FLASH_TAGS), "items": [], "next_seq": ""}
    items = []
    last_seq = ""
    for row in (data.get("items") or []):
        if not isinstance(row, dict):
            continue
        r_seq = str(row.get("seq") or "").strip()
        if r_seq:
            last_seq = r_seq
        dt = ms_to_shanghai_dt(row.get("create_time_ms") or row.get("update_time_ms"))
        enc_url = _safe_http_url(row.get("encoded_url"))
        raw_tags = [str(t.get("name") or "").strip() for t in (row.get("tags") or []) if isinstance(t, dict) and t.get("name")]
        items.append({
            "id": str(row.get("id") or ""),
            "seq": r_seq,
            "encoded_seq": _extract_encoded_seq(enc_url),
            "title": str(row.get("title") or "").strip(),
            "summary": str(row.get("summary") or "").strip(),
            "url": enc_url,
            "tags": raw_tags[:5],
            "time_str": dt.strftime("%H:%M") if dt else "",
            "datetime_str": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
            "date_str": dt.strftime("%m-%d") if dt else "",
        })
    out = {
        "available": True,
        "source": "同花顺7×24快讯",
        "updated_at": _bj_now().strftime("%H:%M:%S"),
        "tag_id": tid,
        "tags": list(NEWS_FLASH_TAGS),
        "items": items,
        "next_seq": last_seq,
    }
    _news_cache_set(ck, 60.0, out)
    return out


def fetch_news_article(encoded_seq):
    """拉取单篇快讯/资讯详情（返回已安全净化的段落数组），10 分钟缓存。"""
    seq = str(encoded_seq or "").strip()
    if not seq or seq in (".", "..") or not _SAFE_SEQ_RE.fullmatch(seq):
        return {"available": False, "reason": "无效的资讯标识", "item": None}
    ck = ("article", seq)
    hit = _news_cache_get(ck)
    if hit is not None:
        return hit
    if not is_available():
        return {"available": False, "reason": status_summary()["state_label"], "item": None}
    data = request_json("/api/news/article/detail", {"client_type": "WEB", "encoded_seq": seq}, timeout=6.0)
    if not isinstance(data, dict):
        return {"available": False, "reason": "该资讯暂不提供全文或上游暂不可用", "item": None}
    dt = ms_to_shanghai_dt(data.get("publish_time_ms"))
    paras, mentions = _html_to_paragraphs(data.get("content"))
    out = {
        "available": True,
        "item": {
            "encoded_seq": str(data.get("encoded_seq") or seq),
            "title": str(data.get("title") or "").strip(),
            "author": str(data.get("author") or "").strip(),
            "summary": str(data.get("summary") or "").strip(),
            "paragraphs": paras,
            "mentions": mentions,
            "source": str(data.get("source") or "").strip(),
            "publish_time": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
            "is_kuaixun": bool(data.get("is_kuaixun")),
        },
    }
    _news_cache_set(ck, 600.0, out)
    return out


def fetch_stock_news_bundle(code_or_ths, *, news_offset="first", notice_ctime="0", classify="all", force=False):
    """并发拉取单只 A 股的分时新闻与公告列表，2 分钟缓存。"""
    raw = str(code_or_ths or "").strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ)\.\d{6}", raw):
        mkt, sym = raw.split(".", 1)
        ths = f"{sym}.{mkt}"
    elif re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", raw):
        ths = raw
    elif re.fullmatch(r"\d{6}", raw):
        pfx = "SH" if raw.startswith(("6", "9")) and not raw.startswith("92") else ("BJ" if raw.startswith(("43", "83", "87", "88", "92")) else "SZ")
        ths = f"{raw}.{pfx}"
    else:
        return {"available": False, "reason": "请输入有效的 6 位 A 股代码", "thscode": "", "news": [], "notices": []}

    off = str(news_offset or "first").strip() or "first"
    ct = str(notice_ctime or "0").strip() or "0"
    cls = str(classify or "all").strip() or "all"
    ck = ("stock_news", ths, off, ct, cls)
    if not force:
        hit = _news_cache_get(ck)
        if hit is not None:
            return hit
    if not is_available():
        return {"available": False, "reason": status_summary()["state_label"], "thscode": ths, "news": [], "notices": []}

    def _get_timeline():
        return request_json("/api/news/stock/timeline-list", {"thscode": ths, "offset": off, "size": 25}, timeout=6.0)

    def _get_notices():
        return request_json("/api/news/notice/list", {"thscode": ths, "ctime": ct, "limit": 20, "classify": cls}, timeout=6.0)

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_news = pool.submit(_get_timeline)
        f_not = pool.submit(_get_notices)
        raw_news = f_news.result()
        raw_not = f_not.result()

    news_items = []
    if isinstance(raw_news, dict):
        for row in (raw_news.get("items") or []):
            if not isinstance(row, dict):
                continue
            dt = ms_to_shanghai_dt(row.get("publish_time_ms"))
            news_items.append({
                "id": str(row.get("id") or ""),
                "title": str(row.get("title") or "").strip(),
                "source": str(row.get("source") or row.get("author") or "").strip(),
                "summary": re.sub(r"\s+", " ", str(row.get("summary") or "")).strip(),
                "url": _safe_http_url(row.get("jump_url")),
                "time_str": dt.strftime("%m-%d %H:%M") if dt else "",
                "datetime_str": dt.strftime("%Y-%m-%d %H:%M") if dt else "",
            })
    notice_items = []
    notice_types = []
    next_ctime = ""
    if isinstance(raw_not, dict):
        next_ctime = str(raw_not.get("next_ctime") or "")
        for t in (raw_not.get("types") or []):
            if isinstance(t, dict) and t.get("name") and t.get("value"):
                notice_types.append({"name": str(t["name"]), "value": str(t["value"])})
        for row in (raw_not.get("items") or []):
            if not isinstance(row, dict):
                continue
            notice_items.append({
                "seq": str(row.get("seq") or "").strip(),
                "title": str(row.get("title") or "").strip(),
                "date": str(row.get("date") or "").strip(),
                "url": _safe_http_url(row.get("pc_url")),
            })
    out = {
        "available": bool(raw_news is not None or raw_not is not None),
        "reason": "" if (raw_news is not None or raw_not is not None) else status_summary()["state_label"],
        "thscode": ths,
        "code": _from_thscode_any(ths),
        "updated_at": _bj_now().strftime("%H:%M:%S"),
        "news": news_items,
        "news_has_more": bool(isinstance(raw_news, dict) and raw_news.get("has_more")),
        "news_next_offset": str(raw_news.get("offset") or "") if isinstance(raw_news, dict) else "",
        "notices": notice_items,
        "notice_types": notice_types,
        "notice_next_ctime": next_ctime,
    }
    if out["available"]:
        _news_cache_set(ck, 120.0, out)
    return out


def fetch_notice_detail(seq):
    """拉取单条公告的 AI 结构化解读，10 分钟缓存。"""
    s = str(seq or "").strip()
    if not s or s in (".", "..") or not _SAFE_SEQ_RE.fullmatch(s):
        return {"available": False, "reason": "无效的公告序号", "item": None}
    ck = ("notice_detail", s)
    hit = _news_cache_get(ck)
    if hit is not None:
        return hit
    if not is_available():
        return {"available": False, "reason": status_summary()["state_label"], "item": None}
    data = request_json("/api/news/notice/detail", {"seq": s}, timeout=6.0)
    if not isinstance(data, dict):
        return {"available": False, "reason": "该公告暂无结构化解读，请点击查看原文", "item": None}
    summary_obj = data.get("summary") if isinstance(data.get("summary"), dict) else None
    summary_items = []
    if summary_obj and isinstance(summary_obj.get("items"), list):
        for it in summary_obj["items"]:
            if isinstance(it, dict) and (it.get("title") or it.get("content")):
                summary_items.append({
                    "title": str(it.get("title") or "").strip(),
                    "content": str(it.get("content") or "").strip(),
                })
    monthly = data.get("monthly_report_interpretation") if isinstance(data.get("monthly_report_interpretation"), dict) else None
    findings = []
    if monthly and monthly.get("has_findings") and isinstance(monthly.get("findings"), list):
        for f in monthly["findings"]:
            if isinstance(f, dict) and f.get("title"):
                blocks = [str(b).strip() for b in (f.get("blocks") or []) if isinstance(b, str) and b.strip()]
                findings.append({"title": str(f["title"]).strip(), "blocks": blocks})
    out = {
        "available": True,
        "item": {
            "seq": str(data.get("seq") or s),
            "title": str(data.get("title") or "").strip(),
            "report_period": str(data.get("report_period") or "").strip(),
            "notice_type": str((summary_obj or {}).get("notice_type") or (monthly or {}).get("notice_type") or "").strip(),
            "summary_items": summary_items,
            "findings": findings,
        },
    }
    _news_cache_set(ck, 600.0, out)
    return out


_IPO_MARKETS = ("sh_sz", "bj")
_IPO_STATUSES = ("subscribable", "upcoming", "awaiting_listing")
_ISO_DAY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def _ipo_board_label(ticker, market):
    s = str(ticker or "").strip()
    if market == "bj" or s.startswith(("4", "8", "92")):
        return "北交所"
    if s.startswith("688"):
        return "科创板"
    if s.startswith("30"):
        return "创业板"
    if s.startswith("60"):
        return "沪主板"
    if s.startswith("00"):
        return "深主板"
    return "A股"


def _clean_iso_day(val):
    s = str(val or "").strip()[:10]
    return s if _ISO_DAY_RE.fullmatch(s) else ""


def fetch_ipo_calendar_list(force=False):
    """并发拉取沪深 + 北交所打新日历（可申购 / 待申购 / 待上市），10 分钟内存缓存。"""
    today = _bj_today()
    ck = ("ipo_calendar", today)
    if not force:
        hit = _news_cache_get(ck)
        if hit is not None:
            return hit
    empty_counts = {"subscribable": 0, "upcoming": 0, "awaiting_listing": 0, "total": 0}
    if not is_available():
        return {
            "available": False,
            "reason": status_summary()["state_label"],
            "fetched_at": _bj_now().strftime("%Y-%m-%d %H:%M:%S"),
            "data": {"today": today, "items": [], "counts": empty_counts},
        }

    pairs = [(m, st) for m in _IPO_MARKETS for st in _IPO_STATUSES]

    def _pull(pair):
        m, st = pair
        return m, st, request_json("/api/a-share/ipo/calendar-list", {"market": m, "status": st}, timeout=6.0)

    any_ok = False
    items = []
    seen = set()
    with ThreadPoolExecutor(max_workers=len(pairs)) as pool:
        for m, st, payload in pool.map(_pull, pairs):
            if not isinstance(payload, dict):
                continue
            any_ok = True
            raw_list = payload.get("item")
            if not isinstance(raw_list, list):
                continue
            for row in raw_list:
                if not isinstance(row, dict):
                    continue
                thscode = str(row.get("thscode") or "").strip().upper()
                ticker = str(row.get("ticker") or "").strip()
                if not ticker and "." in thscode:
                    ticker = thscode.split(".", 1)[0]
                name = str(row.get("name") or "").strip()
                if not ticker or not name:
                    continue
                dedup_key = (st, thscode or ticker)
                if dedup_key in seen:
                    continue
                seen.add(dedup_key)
                sub_code = str(row.get("subscription_code") or "").strip() or ticker
                sub_date = _clean_iso_day(row.get("subscription_date"))
                list_date = _clean_iso_day(row.get("listing_date"))
                price = _finite_pos(row.get("issue_price"))
                items.append({
                    "thscode": thscode,
                    "ticker": ticker,
                    "name": name,
                    "subscription_code": sub_code,
                    "subscription_date": sub_date,
                    "listing_date": list_date,
                    "issue_price": round(price, 2) if price is not None else None,
                    "market": m,
                    "board": _ipo_board_label(ticker, m),
                    "status": st,
                })

    stage_order = {"subscribable": 0, "upcoming": 1, "awaiting_listing": 2}
    items.sort(key=lambda x: (
        stage_order.get(x["status"], 9),
        (x["listing_date"] or "9999-99-99") if x["status"] == "awaiting_listing" else (x["subscription_date"] or "9999-99-99"),
        0 if x["market"] == "sh_sz" else 1,
        x["ticker"],
    ))
    counts = {
        "subscribable": sum(1 for x in items if x["status"] == "subscribable"),
        "upcoming": sum(1 for x in items if x["status"] == "upcoming"),
        "awaiting_listing": sum(1 for x in items if x["status"] == "awaiting_listing"),
        "total": len(items),
    }
    out = {
        "available": any_ok,
        "reason": "" if any_ok else status_summary()["state_label"],
        "fetched_at": _bj_now().strftime("%Y-%m-%d %H:%M:%S"),
        "data": {"today": today, "items": items, "counts": counts},
    }
    if any_ok:
        _news_cache_set(ck, 600.0, out)
    return out
