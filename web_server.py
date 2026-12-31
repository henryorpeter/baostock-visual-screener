"""KLineRadar · 原生 Web 终端后端（Starlette + Uvicorn，零新增依赖）。

直接复用 db.py / sync.py / engine.py / charts.py 全部核心引擎，提供秒级 JSON API 与离线前端静态服务。
启动：python web_server.py --port 8506
"""
import argparse
import asyncio
import base64
from bisect import bisect_left, bisect_right
import binascii
from collections import OrderedDict
from datetime import date, datetime, timedelta
import errno
import gzip
import hashlib
import hmac
import json
import logging
import math
import ipaddress
from pathlib import Path
import re
import socket
import sqlite3
import sys
import threading
import time
import traceback
from urllib.parse import urlparse
import webbrowser

import numpy as np
import pandas as pd
from starlette.applications import Starlette
from starlette.middleware import Middleware
from starlette.middleware.gzip import GZipMiddleware
from starlette.requests import ClientDisconnect, Request
from starlette.responses import FileResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from starlette.routing import Mount, Route
from starlette.staticfiles import StaticFiles
import uvicorn

import arbitrage
import board_trader
import charts
import db
import engine
import hithink
import paper_trader
import patterns
import review
import sync
import system_ops
from launcher import source_revision, wait_for_instance
from app_paths import DATA_DIR

system_ops.install_log_handler()


STATIC_DIR = Path(__file__).with_name("static")
_BUILD_REVISION = source_revision()
_UNIVERSE_CACHE = {"version": None, "data": []}
_UNIVERSE_LOCK = threading.Lock()
_SCREEN_SEM = threading.BoundedSemaphore(2)
_PAPER_BACKTEST_JOB = None
_WATCHLIST_LOCK = threading.Lock()
_WATCHLIST_VER = 0
_KLINE_RESP_LOCK = threading.Lock()
_KLINE_RESP_CACHE = OrderedDict()  # key -> (expires_mono, raw_bytes, gz_bytes)
_KLINE_STATS_LOCK = threading.Lock()
_KLINE_STATS_CACHE = OrderedDict()  # (code, max_day) -> (expires_mono, stats_dict)
_KLINE_STATS_INFLIGHT = set()
_KLINE_SOURCE_TIMEOUT = 6.0
_CODE_RE = re.compile(r"^(?:sh|sz|bj)\.[0-9]{6}$")
_DATE_RE = re.compile(r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$")
_CTRL_RE = re.compile(r"[\x00-\x1f\x7f]")
_MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MB 请求体上限，防止大包内存耗尽
_MAX_EXPORT_ROWS = 10000
_MAX_WATCHLIST_SIZE = 500
_ALLOWED_HOSTS = set()
_ALLOWED_HOSTS_FILE = DATA_DIR / ".runtime" / "allowed-hosts.txt"
_REMOTE_AUTH_FILE = DATA_DIR / ".runtime" / "remote-auth.json"
_REMOTE_AUTH_DIGEST = None
_REMOTE_HTTPS_AUTHORITY = None
_REMOTE_SESSION_SECONDS = 12 * 60 * 60
_SESSION_EPOCH = None  # 首次使用时读取已保存值
_LOGIN_LOCK = threading.Lock()
_LOGIN_FAILS = {}  # ip -> list[monotonic timestamps]
_LOGIN_WINDOW_SECONDS = 60.0
_LOGIN_MAX_FAILS = 10
_CSP_HEADER = (
    "default-src 'self'; script-src 'self'; style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
)


def _today():
    return datetime.now(sync._CHINA_TZ).date()


def _reject_json_constant(value):
    raise ValueError(f"非法 JSON 数值: {value}")


def _valid_code(code):
    return isinstance(code, str) and bool(_CODE_RE.fullmatch(code))


def _valid_date_str(s):
    if not isinstance(s, str) or not _DATE_RE.fullmatch(s):
        return False
    try:
        parsed = datetime.strptime(s, "%Y-%m-%d").date()
        return date(1990, 1, 1) <= parsed <= date(2100, 12, 31)
    except ValueError:
        return False


def _parse_finite_float(val, default, lo, hi, field_name):
    if val is None or val == "":
        return default, None
    if isinstance(val, bool):
        return None, f"参数 {field_name} 必须是有效数字"
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None, f"参数 {field_name} 必须是有效数字"
    if not math.isfinite(f):
        return None, f"参数 {field_name} 不能为 NaN 或无穷大"
    if not lo <= f <= hi:
        return None, f"参数 {field_name} 应在 {lo:g} 至 {hi:g} 之间"
    return f, None


def _parse_bounded_int(val, default, lo, hi, field_name, *, clamp=True):
    if val is None or val == "":
        return default, None
    if isinstance(val, bool) or isinstance(val, float) and not val.is_integer():
        return None, f"参数 {field_name} 必须是整数"
    try:
        n = int(val)
    except (TypeError, ValueError, OverflowError):
        return None, f"参数 {field_name} 必须是整数"
    if not clamp and not lo <= n <= hi:
        return None, f"参数 {field_name} 应在 {lo} 至 {hi} 之间"
    return max(lo, min(hi, n)), None


def _csv_safe_cell(val):
    """中和 Excel/WPS CSV 公式注入（以 =/+/-/@/Tab/CR 开头的文本单元格加前置单引号）。"""
    if val is None:
        return ""
    s = str(val)
    if s.lstrip()[:1] in ("=", "+", "-", "@") or s[:1] in ("\t", "\r", "\n"):
        return "'" + s
    return s


async def _read_json_dict(request, max_bytes=_MAX_BODY_BYTES):
    content_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
    if content_type and content_type != "application/json":
        return None, ("请求体必须使用 application/json", 415)
    cl = request.headers.get("content-length")
    if cl is not None:
        try:
            length = int(cl)
            if length < 0:
                return None, ("无效的 Content-Length", 400)
            if length > max_bytes:
                return None, ("请求体过大", 413)
        except ValueError:
            return None, ("无效的 Content-Length", 400)
    raw = bytearray()
    try:
        async for chunk in request.stream():
            if len(raw) + len(chunk) > max_bytes:
                return None, ("请求体过大", 413)
            raw.extend(chunk)
    except ClientDisconnect:
        return None, ("请求已断开", 400)
    if not raw:
        return {}, None
    try:
        parsed = json.loads(raw, parse_constant=_reject_json_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return None, ("请求 JSON 格式错误", 400)
    if not isinstance(parsed, dict):
        return None, ("请求体必须为 JSON 对象", 400)
    return parsed, None


def _clean_num(val, ndigits=None):
    if val is None:
        return None
    try:
        f = float(val)
    except (TypeError, ValueError, OverflowError):
        return None
    if math.isnan(f) or math.isinf(f):
        return None
    return round(f, ndigits) if ndigits is not None else f


def _clean_text(value, limit):
    return _CTRL_RE.sub("", value).strip()[:limit] if isinstance(value, str) else ""


def _get_universe_cached(force=False):
    with _UNIVERSE_LOCK:
        version = (db.CACHE_DB.resolve(), db._setting_get("cache_rev"))
        if force or _UNIVERSE_CACHE["version"] != version:
            _UNIVERSE_CACHE.update(version=version, data=db.cache_universe_load())
        return _UNIVERSE_CACHE["data"]


def _watchlist_with_quotes():
    rows = db.watchlist_load()
    if not rows:
        return []
    codes = [r[0] for r in rows]
    db._init_cache()
    with db.connect(timeout=30) as conn:
        conn.execute("CREATE TEMP TABLE wl_q (code TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO wl_q VALUES (?)", ((c,) for c in codes))
        latest_map = {
            r[0]: r[1:]
            for r in conn.execute(
                f"""
                SELECT w.code, d.date, d.close, d.pctChg,
                    CASE WHEN TRIM(d.turn_source)<>'' THEN d.turn END, {db.DAILY_AMOUNT_SQL}
                FROM wl_q w LEFT JOIN daily d ON d.code = w.code AND d.date = (
                    SELECT date FROM daily WHERE code = w.code AND volume>0 ORDER BY date DESC LIMIT 1
                )
                """
            )
        }
    out = []
    for code, name, added_at in rows:
        dt_s, cl, pct, trn, amt = latest_map.get(code, (None, None, None, None, None))
        amt_num = _clean_num(amt)
        amt_yi = round(amt_num / 1e8, 2) if amt_num is not None else None
        if dt_s is None and code == "sh.000001":
            idx_q = sync.fetch_index_quote(code)
            if idx_q and idx_q.get("available"):
                dt_s = idx_q.get("date")
                cl = idx_q.get("price")
                pct = idx_q.get("pctChg")
                amt_yi = idx_q.get("amount_yi")
        out.append({
            "code": code,
            "name": name,
            "date": dt_s or "",
            "close": _clean_num(cl, 2),
            "pctChg": _clean_num(pct, 2),
            "turn": _clean_num(trn, 2),
            "amount_yi": amt_yi,
            "added_at": added_at,
        })
    return out


async def api_index(_request):
    return FileResponse(STATIC_DIR / "index.html", headers={"Cache-Control": "no-cache"})


def _remote_session_signature(expires, hostname, port):
    # Domain-separate session signing from the raw credential digest and bind to logout epoch.
    signing_key = hmac.new(_REMOTE_AUTH_DIGEST, b"kline-session-key-v1", hashlib.sha256).digest()
    message = f"kline-login-v2:{_session_epoch()}:{hostname}:{port}:{expires}".encode("utf-8")
    return hmac.new(signing_key, message, hashlib.sha256).hexdigest()


def _prune_login_fails_locked(now):
    expired = [ip for ip, stamps in _LOGIN_FAILS.items() if not any(now - t < _LOGIN_WINDOW_SECONDS for t in stamps)]
    for ip in expired:
        _LOGIN_FAILS.pop(ip, None)


def _login_rate_limited(client_ip):
    now = time.monotonic()
    with _LOGIN_LOCK:
        stamps = [t for t in _LOGIN_FAILS.get(client_ip, ()) if now - t < _LOGIN_WINDOW_SECONDS]
        if stamps:
            _LOGIN_FAILS.pop(client_ip, None)
            _LOGIN_FAILS[client_ip] = stamps
        else:
            _LOGIN_FAILS.pop(client_ip, None)
        return len(stamps) >= _LOGIN_MAX_FAILS


def _record_login_failure(client_ip):
    now = time.monotonic()
    with _LOGIN_LOCK:
        _prune_login_fails_locked(now)
        stamps = [t for t in _LOGIN_FAILS.get(client_ip, ()) if now - t < _LOGIN_WINDOW_SECONDS]
        stamps.append(now)
        _LOGIN_FAILS.pop(client_ip, None)
        _LOGIN_FAILS[client_ip] = stamps
        while len(_LOGIN_FAILS) > 256:
            _LOGIN_FAILS.pop(next(iter(_LOGIN_FAILS)))


def _clear_login_failures(client_ip):
    with _LOGIN_LOCK:
        _LOGIN_FAILS.pop(client_ip, None)


async def api_access_page(_request):
    if _REMOTE_AUTH_DIGEST is None:
        return RedirectResponse("/", status_code=303)
    return FileResponse(STATIC_DIR / "login.html", headers={"Cache-Control": "no-store"})


async def api_access_login(request):
    if _REMOTE_AUTH_DIGEST is None:
        return JSONResponse({"error": "当前未启用访问登录"}, status_code=404)
    client_ip = (request.client.host if request.client else "") or "unknown"
    if _login_rate_limited(client_ip):
        return JSONResponse({"error": "登录尝试过于频繁，请 1 分钟后再试"}, status_code=429)
    body, error = await _read_json_dict(request, max_bytes=4096)
    if error:
        return JSONResponse({"error": error[0]}, status_code=error[1])
    username, password = body.get("username"), body.get("password")
    valid_fields = all(isinstance(v, str) and 0 < len(v) <= 256 for v in (username, password))
    # These are generated access credentials; ignore whitespace introduced by copying.
    digest = hashlib.sha256(f"{username.strip()}:{password.strip()}".encode("utf-8")).digest() if valid_fields else b""
    if not hmac.compare_digest(digest, _REMOTE_AUTH_DIGEST):
        _record_login_failure(client_ip)
        return JSONResponse({"error": "账号或密码不正确，请检查是否完整复制"}, status_code=401)
    _clear_login_failures(client_ip)
    secure = request.url.scheme == "https"
    expires = str(int(time.time()) + _REMOTE_SESSION_SECONDS)
    hostname = (request.url.hostname or "").rstrip(".").lower()
    signature = _remote_session_signature(expires, hostname, request.url.port or (443 if secure else 80))
    response = JSONResponse({"ok": True})
    response.set_cookie("kline_access", expires + "." + signature, max_age=_REMOTE_SESSION_SECONDS,
                        secure=secure, httponly=True, samesite="strict")
    return response


async def api_access_session(_request):
    return JSONResponse({"ok": True})


def _session_epoch():
    """退出登录后旧凭证永久失效，重启服务也不会恢复。"""
    global _SESSION_EPOCH
    if _SESSION_EPOCH is None:
        try:
            _SESSION_EPOCH = int(db._setting_get("web_session_epoch", "0") or 0)
        except (ValueError, sqlite3.Error):
            _SESSION_EPOCH = 0
    return _SESSION_EPOCH


async def api_access_logout(request):
    global _SESSION_EPOCH
    _SESSION_EPOCH = _session_epoch() + 1
    await asyncio.to_thread(db._setting_set, "web_session_epoch", str(_SESSION_EPOCH))
    secure = request.url.scheme == "https"
    response = JSONResponse({"ok": True})
    response.delete_cookie("kline_access", path="/", secure=secure, httponly=True, samesite="strict")
    return response


async def api_health(_request):
    """只用于确认本地端口上的应用身份，不读取用户数据或启动后台任务。"""
    return JSONResponse({"app": "KLineRadar", "status": "ok"})


async def api_capabilities(_request):
    return JSONResponse({"build_revision": _BUILD_REVISION,
                         "review_toolbox": 3, "paper_execution": paper_trader.EXECUTION_VERSION,
                         "paper_algorithm": False, "paper_account_lock": False,
                         "paper_market_filter": False, "paper_fundamental_filter": False,
                         "paper_near_limit_filter": False,
                         "live_analysis": engine.LIVE_ANALYSIS_VERSION})


_DIST_CACHE = {"key": None, "val": None}
_DIST_CACHE_LOCK = threading.Lock()


def _closed_pct_distribution():
    """只读最近一个已收盘日的本地股票池样本，缺失值不计作平盘（按库版本缓存，免重复全表统计）。"""
    now = datetime.now(sync._CHINA_TZ)
    cutoff = now.date() if (now.hour, now.minute) >= (15, 15) else now.date() - timedelta(days=1)
    through = cutoff.isoformat()
    cache_key = (through, db._cache_version())
    with _DIST_CACHE_LOCK:
        if _DIST_CACHE["key"] == cache_key:
            return _DIST_CACHE["val"]
    with db.connect(timeout=1) as conn:
        conn.execute("BEGIN")
        dates = conn.execute("SELECT DISTINCT date FROM daily WHERE date <= ? ORDER BY date DESC", (through,))
        day = next((d for (d,) in dates if sync._valid_market_date(d, through)), None)
        if not day:
            with _DIST_CACHE_LOCK:
                _DIST_CACHE["key"], _DIST_CACHE["val"] = cache_key, None
            return None
        rows = conn.execute(
            "SELECT d.code, d.pctChg FROM daily d JOIN stock_names s ON s.code=d.code "
            "WHERE d.date=:day AND d.volume>0 AND d.volume<:inf AND d.close>0 AND d.close<:inf "
            "AND d.pctChg > -100 AND d.pctChg<:inf",
            {"day": day, "inf": math.inf},
        )
        bins = [0] * 11
        for code, pct in rows:
            if sync._norm_ashare_code(code) != code:
                continue
            # 分界点归入远离零的一档，保留原始精度。
            if pct < 0:
                bins[bisect_left((-7, -5, -3, -1), pct)] += 1
            elif pct > 0:
                bins[6 + bisect_right((1, 3, 5, 7), pct)] += 1
            else:
                bins[5] += 1
    res = {"trade_date": day, "bins": bins} if any(bins) else None
    with _DIST_CACHE_LOCK:
        _DIST_CACHE["key"], _DIST_CACHE["val"] = cache_key, res
    return res


def _local_sync_status():
    status = db.cache_status()
    status["db_name"] = db.CACHE_DB.name
    auto = sync.get_sync_manager_singleton().snapshot(local_status=status)
    try:
        status["distribution"] = None if auto.get("running") else _closed_pct_distribution()
    except sqlite3.Error:
        status["distribution"] = None
    return status, auto


async def api_bootstrap(_request):
    def _gather():
        local_status, auto_state = _local_sync_status()
        return local_status, auto_state, _watchlist_with_quotes()

    local_status, auto_state, wl = await asyncio.to_thread(_gather)
    return JSONResponse({
        "status": local_status,
        "auto_sync": auto_state,
        "auto_sync_times": db.AUTO_SYNC_TIMES,
        "strategies": engine.STRATEGIES,
        "strategy_groups": engine.STRATEGY_GROUPS,
        "strategy_to_group": engine.STRATEGY_TO_GROUP,
        "main_overlays": list(charts.MAIN_OVERLAYS),
        "sub_indicators": list(charts.SUB_INDICATORS),
        "draw_layers": patterns.DRAW_LAYERS,
        "watchlist": wl,
        "today": _today().strftime("%Y-%m-%d"),
        "default_start": (_today() - timedelta(days=180)).strftime("%Y-%m-%d"),
    })


async def api_search(request):
    q = (request.query_params.get("q") or "").strip().lower()
    universe = await asyncio.to_thread(_get_universe_cached)
    if not q:
        items = [{"code": c, "name": n} for c, n in universe[:20]]
        return JSONResponse({"items": items})
    exact, prefix, contains = [], [], []
    for code, name in universe:
        c_low = code.lower()
        sym = c_low.split(".", 1)[-1]
        n_low = name.lower()
        if q == sym or q == c_low or q == n_low:
            exact.append({"code": code, "name": name})
        elif sym.startswith(q) or n_low.startswith(q):
            prefix.append({"code": code, "name": name})
        elif q in c_low or q in n_low:
            contains.append({"code": code, "name": name})
    return JSONResponse({"items": (exact + prefix + contains)[:25]})


def _run_screen_core(body, emit=None):
    """同步执行全市场选股核心逻辑；可选通过 emit(pct, detail, scanned, total, hits) 汇报实时进度。"""
    def _report(pct, detail, scanned=0, total=0, hits=0):
        if emit is not None:
            emit({
                "type": "progress",
                "pct": max(0, min(100, int(round(pct)))),
                "detail": detail,
                "scanned": scanned,
                "total": total,
                "hits": hits,
            })

    today_dt = _today()
    start_str = str(body.get("start") or (today_dt - timedelta(days=180)).strftime("%Y-%m-%d"))
    end_str = str(body.get("end") or today_dt.strftime("%Y-%m-%d"))
    raw_strats = body.get("strategies")
    if not isinstance(raw_strats, list):
        return None, ("策略列表格式无效", 400)
    strategies = list(dict.fromkeys(s for s in raw_strats if isinstance(s, str) and s in engine.STRATEGIES))
    if not strategies:
        return None, ("请至少选择 1 套选股策略", 400)

    # 默认红盘过滤；回踩/整理类策略允许阴线，显式设置的非零最低涨幅仍生效。
    min_change, err_msg = _parse_finite_float(body.get("min_change"), 0.0, -35.0, 35.0, "min_change")
    if err_msg:
        return None, (err_msg, 400)
    max_turn, err_msg = _parse_finite_float(body.get("max_turn"), 100.0, 0.0, 100.0, "max_turn")
    if err_msg:
        return None, (err_msg, 400)
    min_amount, err_msg = _parse_finite_float(body.get("min_amount"), 0.0, 0.0, 10000.0, "min_amount")
    if err_msg:
        return None, (err_msg, 400)
    max_stocks, err_msg = _parse_bounded_int(body.get("max_stocks"), 6000, 10, 6000, "max_stocks", clamp=False)
    if err_msg:
        return None, (err_msg, 400)
    exclude_st = body.get("exclude_st", True)
    exclude_gem_star = body.get("exclude_gem_star", False)
    live = body.get("live", True)
    if not isinstance(exclude_st, bool) or not isinstance(exclude_gem_star, bool) or not isinstance(live, bool):
        return None, ("排除选项必须为布尔值", 400)

    if not (_valid_date_str(start_str) and _valid_date_str(end_str)):
        return None, ("日期格式无效，请使用 YYYY-MM-DD", 400)

    if end_str > today_dt.isoformat():
        return None, ("截止日期不能晚于今天", 400)
    started = time.perf_counter()
    version = db._cache_version()
    universe = _get_universe_cached()
    if not universe:
        return None, ("本地还没有股票列表，请先点击「同步行情」", 400)

    limit = min(max_stocks, len(universe))
    # 等距覆盖整个股票池：整数步长会漏掉代码靠后的股票。
    selected = [universe[i * len(universe) // limit] for i in range(limit)]

    start_dt = pd.Timestamp(start_str).date()
    end_dt = pd.Timestamp(end_str).date()
    if start_dt >= end_dt:
        return None, ("开始日期必须早于结束日期", 400)

    latest_daily = not live and end_dt == today_dt
    if latest_daily:
        completed = paper_trader._completed_market_day()
        if not completed:
            return None, ("本地暂无已收盘日线，请先同步行情", 400)
        end_str = min(end_str, completed)
        end_dt = date.fromisoformat(end_str)
        if start_dt > end_dt:
            return None, ("所选区间暂无已收盘日线", 400)

    _report(10, f"正在加载本地行情缓存（{len(selected):,} 只股票）…", 0, len(selected), 0)
    lookback_start = min(start_dt, end_dt - timedelta(days=210))
    db_rows, db_newest, db_rev = version
    need_live_snaps = live and end_str >= today_dt.isoformat()
    if need_live_snaps:
        snapshot_deadline = time.monotonic() + 8.
        f_snaps = paper_trader._PICK_IO_POOL.submit(sync._fetch_tencent_snapshots, selected, timeout=3, attempts=1)
    else:
        f_snaps = None
    frames = engine.load_market_arrays(
        lookback_start.strftime("%Y-%m-%d"), end_str, db_rows, db_newest, db_rev
    )
    if not frames:
        if f_snaps is not None:
            f_snaps.cancel()
        return None, ("本地没有所选日期区间的行情缓存，请先同步行情", 400)

    snapshots = {}
    st_by_code = {}
    analysis = {"mode": "historical", "date": max(str(f[0][-1]) for f in frames.values() if len(f[0])),
                "source": "本地日线", "available": True, "used": len(frames), "skipped": {},
                "generated_at": paper_trader._now_cn().strftime("%Y-%m-%d %H:%M:%S"), "notice": "已收盘日线分析"}
    if need_live_snaps:
        _report(18, f"正在获取 {len(selected):,} 只股票的最新快照并核验时间、量额和复权口径…", 0, len(selected), 0)
        try:
            raw_snapshots = f_snaps.result(timeout=max(0., snapshot_deadline - time.monotonic()))
        except Exception:
            f_snaps.cancel()
            raw_snapshots = {}
        history_day = sync._live_history_day(raw_snapshots, paper_trader._now_cn())
        frames, snapshots, analysis = engine.merge_live_market(
            {code: frames[code] for code, _ in selected if code in frames}, raw_snapshots, paper_trader._now_cn(),
            history_date=history_day)
        selected = [(code, snapshots.get(code, {}).get("name") or name) for code, name in selected]
        st_by_code = {code: snap["isST"] == "1" for code, snap in snapshots.items() if snap.get("isST") in ("0", "1")}
    else:
        # A cross-sectional rank must never compare prices from different sessions.
        if analysis["date"] < start_str:
            return None, ("所选区间暂无已收盘日线", 400)
        st_by_code = db.daily_st_flags(analysis["date"])
        used = sum(code in frames and str(frames[code][0][-1]) == analysis["date"] for code, _ in selected)
        analysis["used"] = used
        if used < len(selected):
            analysis["skipped"] = {"当日缺少日线": len(selected) - used}

    _report(22, f"缓存加载完成，开始扫描 {len(selected):,} 只股票（{len(strategies)} 套策略）…", 0, len(selected), 0)

    def _on_progress(pct_frac, stage=2, detail="", hits=0, scanned=0, total=0, **_extra):
        _report(pct_frac * 100.0, detail or "正在扫描策略…", scanned=scanned, total=total, hits=hits)

    result_df, scan_stats = engine.screen(
        selected, frames, strategies,
        min_change=min_change, min_turn=0.0, max_turn=max_turn,
        on_progress=_on_progress,
        window_start=analysis.get("date") or start_str, st_by_code=st_by_code,
        exclude_st=exclude_st, exclude_gem_star=exclude_gem_star, min_amount=min_amount,
        last_bar_complete=analysis.get("mode") != "intraday",
        volume_fraction=analysis.get("volume_fraction", 1.0), cache_features=not need_live_snaps,
    )
    sparks = scan_stats.pop("sparks", {})
    elapsed = round(time.perf_counter() - started, 3)

    signals = []
    aggregated = []
    forward_returns = []
    hit_strategies = []

    if not result_df.empty:
        hit_strategies = list(result_df["策略"].unique())
        agg_map = {}
        for r in result_df.to_dict("records"):
            code = r["代码"]
            strat = r["策略"]
            close_v = _clean_num(r.get("收盘"), 2)
            pct_v = _clean_num(r.get("涨跌幅%"), 2)
            turn_v = _clean_num(r.get("换手率%"), 2)
            amt_v = _clean_num(r.get("成交额(亿)"), 2)
            sp = sparks.get(code, [])
            provenance = {"signal_date": str(frames[code][0][-1]), "quote_ts": snapshots.get(code, {}).get("quote_ts"),
                          "quote_source": analysis["source"], "analysis_mode": analysis["mode"]}
            signals.append({
                **provenance,
                "strategy": strat,
                "group": engine.STRATEGY_TO_GROUP.get(strat, ""),
                "code": code,
                "name": r["名称"],
                "close": close_v,
                "pctChg": pct_v,
                "turn": turn_v,
                "amount_yi": amt_v,
                "reason": r.get("信号说明", ""),
                "spark": sp,
            })
            entry = agg_map.get(code)
            if entry is None:
                agg_map[code] = {
                    **provenance,
                    "code": code,
                    "name": r["名称"],
                    "count": 1,
                    "strategies": [strat],
                    "reasons": {strat: r.get("信号说明", "")},
                    "close": close_v,
                    "pctChg": pct_v,
                    "turn": turn_v,
                    "amount_yi": amt_v,
                    "spark": sp,
                }
            elif strat not in entry["strategies"]:
                entry["strategies"].append(strat)
                entry["reasons"][strat] = r.get("信号说明", "")
                entry["count"] = len(entry["strategies"])
        aggregated = list(agg_map.values())
        aggregated.sort(key=lambda x: (x["count"], x["pctChg"] if x["pctChg"] is not None else -999.0), reverse=True)

        if db_newest and end_str < db_newest:
            _report(99, "正在计算历史 5 / 10 日胜率速验…", len(selected), len(selected), len(signals))
            fwd_df = engine.compute_forward_returns(result_df, end_str)
            if not fwd_df.empty:
                for _, r in fwd_df.iterrows():
                    forward_returns.append({
                        "strategy": r["策略"],
                        "samples": int(r["样本数"]),
                        "samples5": int(r["5日样本数"]),
                        "samples10": int(r["10日样本数"]),
                        "win5": _clean_num(r["5日胜率%"], 1),
                        "avg5": _clean_num(r["5日均涨幅%"], 2),
                        "win10": _clean_num(r["10日胜率%"], 1),
                        "avg10": _clean_num(r["10日均涨幅%"], 2),
                    })

    # 按股票统计，不按命中策略数加权。策略的近涨停阈值不能当作涨停价。
    changes = [row["pctChg"] for row in aggregated if row["pctChg"] is not None]
    avg_chg = _clean_num(math.fsum(changes) / len(changes), 2) if changes else None
    limit_up = 0
    for row in aggregated:
        code = row["code"]
        closes = frames[code][4]
        quote = snapshots.get(code) or {"date": row["signal_date"],
                                        "prev_close": _clean_num(closes[-2]) if len(closes) > 1 else None}
        limit_name = ("ST" if st_by_code[code] else "") if code in st_by_code else row["name"]
        limit = sync._calc_limit_up(code, limit_name, quote)
        if limit > 0 and float(closes[-1]) == limit:
            limit_up += 1

    if db._cache_version() != version:
        return None, ("选股期间行情已更新，请重新扫描", 409)
    analysis["generated_at"] = paper_trader._now_cn().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "signals": signals,
        "aggregated": aggregated,
        "hit_strategies": hit_strategies,
        "forward_returns": forward_returns,
        "range": {"start": start_str, "end": end_str},
        "analysis": analysis,
        "stats": {
            **scan_stats,
            "elapsed": elapsed,
            "hit_count": len(signals),
            "unique_count": len(aggregated),
            "avg_chg": avg_chg,
            "limit_up": limit_up,
            "newest": analysis["date"] if analysis["available"] else None,
            "history_newest": db_newest,
            "analysis": analysis,
        },
    }, None


async def api_screen(request):
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    if not _SCREEN_SEM.acquire(blocking=False):
        return JSONResponse({"error": "当前选股任务繁忙，请稍后再试"}, status_code=429)
    def _run():
        try:
            return _run_screen_core(body)
        finally:
            # 客户端取消请求不会停止工作线程，任务真正退出后才归还并发名额。
            _SCREEN_SEM.release()
    try:
        task = asyncio.create_task(asyncio.to_thread(_run))
    except BaseException:
        _SCREEN_SEM.release()
        raise
    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
    data, err = await asyncio.shield(task)
    if err is not None:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    return JSONResponse(data)


async def api_screen_stream(request):
    """流式 NDJSON 选股接口，实时推送扫描进度与最终信号榜单。"""
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    if not _SCREEN_SEM.acquire(blocking=False):
        return JSONResponse({"error": "当前选股任务繁忙，请稍后再试"}, status_code=429)

    loop = asyncio.get_running_loop()
    queue = asyncio.Queue(maxsize=64)
    disconnected = threading.Event()

    def _enqueue(payload):
        if disconnected.is_set():
            return
        if queue.full():
            queue.get_nowait()
        queue.put_nowait(payload)

    def _emit(payload):
        if not disconnected.is_set():
            try:
                loop.call_soon_threadsafe(_enqueue, payload)
            except RuntimeError:
                disconnected.set()

    def _worker():
        try:
            data, err = _run_screen_core(body, emit=_emit)
            if err is not None:
                _emit({"type": "error", "error": err[0], "status": err[1]})
            else:
                _emit({"type": "result", "data": data})
        except Exception as exc:
            print(f"[web_server] screen worker error: {exc}\n{traceback.format_exc()}", file=sys.stderr)
            _emit({"type": "error", "error": f"选股计算发生内部异常（{type(exc).__name__}），请查看启动黑窗日志", "status": 500})
        finally:
            _SCREEN_SEM.release()
            _emit(None)

    try:
        threading.Thread(target=_worker, daemon=True).start()
    except BaseException:
        _SCREEN_SEM.release()
        raise

    async def _gen():
        try:
            while True:
                item = await queue.get()
                if item is None:
                    break
                yield (json.dumps(item, ensure_ascii=False, allow_nan=False) + "\n").encode("utf-8")
        finally:
            disconnected.set()

    return StreamingResponse(
        _gen(),
        media_type="application/x-ndjson",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


def _merge_live_bar_into_kline(frame, quote, interval, already_resampled):
    """将当日最新实时盘口合成到 K 线 DataFrame 最后一根，避免顶部现价与 K 线收盘价脱节。"""
    if frame is None or frame.empty or not quote:
        return frame
    # A daily total cannot reveal its contribution to an already aggregated period.
    if already_resampled and interval in ("周线", "月线"):
        return frame
    try:
        op = float(quote["open"])
        hi = float(quote["high"])
        lo = float(quote["low"])
        cl = float(quote["close"])
        vol = _clean_num(quote.get("volume"))
        q_ts = pd.Timestamp(quote["date"])
    except (KeyError, TypeError, ValueError):
        return frame
    if pd.isna(q_ts) or not (math.isfinite(op) and math.isfinite(hi) and math.isfinite(lo) and math.isfinite(cl)):
        return frame
    if not (0 < lo <= min(op, cl) <= max(op, cl) <= hi):
        return frame
    if vol is None or vol < 0:
        vol = math.nan
    d = frame[["date", "open", "high", "low", "close", "volume"]].copy()
    d["date"] = pd.to_datetime(d["date"])
    d = d.sort_values("date").reset_index(drop=True)
    last_idx = len(d) - 1
    last_ts = pd.Timestamp(d.at[last_idx, "date"])
    if q_ts < last_ts:
        return d

    if q_ts == last_ts:
        d.at[last_idx, "open"] = op
        d.at[last_idx, "high"] = hi
        d.at[last_idx, "low"] = lo
        d.at[last_idx, "close"] = cl
        if vol > 0:
            d.at[last_idx, "volume"] = vol
        return d

    new_row = pd.DataFrame(
        [{"date": q_ts, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol}]
    )
    return pd.concat([d, new_row], ignore_index=True)


def _live_kline_error(local_frame, extended_frame, interval, live_info):
    """A raw quote may join adjusted history only when its previous close agrees."""
    quote = live_info.get("quote") or {}
    day = quote.get("date", "")
    prices = [_clean_num(quote.get(key)) for key in ("open", "high", "low", "close")]
    if day != live_info.get("date", day) or not _valid_date_str(day) or any(value is None for value in prices):
        return "实时行情日期或价格无效，当前展示历史行情"
    op, hi, lo, close = prices
    if not 0 < lo <= min(op, close) <= max(op, close) <= hi:
        return "实时行情高低价不一致，当前展示历史行情"
    previous = _clean_num(live_info.get("prev_close"))
    daily = local_frame if not local_frame.empty else (extended_frame if interval == "日线" else None)
    if daily is None or daily.empty or previous is None or previous <= 0:
        return "无法核验实时行情与历史复权口径，当前展示历史行情"
    prior = daily.loc[daily.date < pd.Timestamp(day)]
    if prior.empty or not np.isclose(prior.iloc[-1].close, previous, rtol=0, atol=.00501):
        return "实时昨收与历史复权口径不一致，当前展示历史行情，请同步行情"
    return ""


_KLINE_EXPORT_COLS = [
    "time", "open", "high", "low", "close", "volume",
    "ma5", "ma10", "ma20", "ma30",
    "ema12", "ema26", "ema60",
    "boll_up", "boll_mid", "boll_dn",
    "bbi", "sar", "kc_up", "kc_mid", "kc_dn",
    "vol_ma5", "vol_ma10",
    "dif", "dea", "macd_hist",
    "kdj_k", "kdj_d", "kdj_j",
    "rsi6", "rsi12", "rsi24",
    "wr10", "wr6", "cci", "obv", "obv_ma30", "atr14",
]
_KLINE_VOL_COLS = frozenset(("volume", "vol_ma5", "vol_ma10", "obv", "obv_ma30"))
_KLINE_4D_COLS = frozenset(("dif", "dea", "macd_hist", "atr14"))
_KLINE_2D_COLS = frozenset(("kdj_k", "kdj_d", "kdj_j", "rsi6", "rsi12", "rsi24", "wr10", "wr6", "cci"))
_ANALYSIS_CACHE = {}
_ANALYSIS_CACHE_LOCK = threading.Lock()
_ANALYSIS_CACHE_TTL = 120.0


def _cache_analysis_put(code, interval, end_str, name, ticker, analysis, version):
    key = (str(db.CACHE_DB.resolve()), code, interval, end_str, version)
    with _ANALYSIS_CACHE_LOCK:
        if len(_ANALYSIS_CACHE) >= 48:
            oldest_k = min(_ANALYSIS_CACHE.items(), key=lambda kv: kv[1][0])[0]
            _ANALYSIS_CACHE.pop(oldest_k, None)
        _ANALYSIS_CACHE[key] = (time.monotonic(), name, ticker, analysis)


def _cache_analysis_get(code, interval, end_str):
    key = (str(db.CACHE_DB.resolve()), code, interval, end_str, db._cache_version())
    now = time.monotonic()
    with _ANALYSIS_CACHE_LOCK:
        item = _ANALYSIS_CACHE.get(key)
        if item and (now - item[0]) < _ANALYSIS_CACHE_TTL:
            return item[1], item[2], item[3]
    return None


def _pillar_limits(code, name, kdf, base_kline, interval):
    """逐日涨停判定阈值（比板块涨跌幅限制低 0.5 个百分点），ST 状态优先取当日记录。"""
    if interval != "日线" or not code or code == "sh.000001":
        return None
    flags = {}
    if "isST" in base_kline.columns:
        flags = {str(d)[:10]: str(f) for d, f in zip(base_kline["date"], base_kline["isST"])}
    fallback = "1" if "ST" in str(name).upper() else "0"
    return np.array([engine._limit_pct_threshold(code, "ST" if flags.get(str(d)[:10], fallback) == "1" else "", str(d)[:10])
                     for d in kdf["time"]])


_KLINE_BUILD_CACHE = OrderedDict()
_KLINE_BUILD_LOCK = threading.Lock()
_KLINE_BUILD_MAX = 64


def _build_kline_bars(base_kline, interval, use_ext, use_live_ticker, live_info, bar_limit=None, *, code="", name=""):
    if use_live_ticker and live_info is not None:
        base_kline = _merge_live_bar_into_kline(base_kline, live_info["quote"], interval, already_resampled=use_ext)
    incomplete = bool(use_live_ticker and live_info is not None and paper_trader._now_cn().strftime("%H:%M") < "15:00")
    # 按输入 DataFrame 指纹做确定性 LRU 缓存，切周期/切股复用 14 项指标与缠论形态计算（绝不返回脏数据）
    cache_key = None
    if base_kline is not None and not base_kline.empty:
        # 指纹覆盖每一根 K 线：复权只改动中间历史时，首尾相同也不能复用旧图。
        digest = hashlib.blake2b(digest_size=16)
        for col in ("open", "high", "low", "close", "volume", "amount", "turn"):
            if col in base_kline.columns:
                digest.update(base_kline[col].to_numpy(dtype=np.float64).tobytes())
        digest.update("|".join(map(str, base_kline["date"])).encode() if "date" in base_kline.columns else b"")
        cache_key = (
            interval,
            bool(use_ext),
            bar_limit,
            code, name, incomplete,
            digest.digest(),
        )
        with _KLINE_BUILD_LOCK:
            hit = _KLINE_BUILD_CACHE.get(cache_key)
            if hit is not None:
                _KLINE_BUILD_CACHE.move_to_end(cache_key)
                return [dict(b) for b in hit[0]], hit[1], hit[2]

    kdf = charts._resample_kline(base_kline, interval, already_resampled=use_ext)
    total_count = len(kdf)
    # 先在全量历史完成 14 项指标预热，再按 bar_limit 裁剪后执行形态与缠论分析，保证画线索引与 bars 严格 1:1 对齐
    if bar_limit is not None and total_count > bar_limit:
        kdf = kdf.iloc[-bar_limit:].reset_index(drop=True)
    analysis = {} if interval in charts.MINUTE_INTERVALS else patterns.analyze_kline(
        kdf, interval=interval, limit_pcts=_pillar_limits(code, name, kdf, base_kline, interval), last_bar_complete=not incomplete)
    times = kdf["time"].tolist()
    time_labels = kdf["time_label"].tolist() if "time_label" in kdf.columns else None
    n = len(times)
    col_data = {}
    for col in _KLINE_EXPORT_COLS[1:]:
        nd = 0 if col in _KLINE_VOL_COLS else (4 if col in _KLINE_4D_COLS else (2 if col in _KLINE_2D_COLS else 3))
        if col in kdf.columns:
            arr = kdf[col].to_numpy(dtype=np.float64, copy=False)
            rounded = np.round(arr, nd)
            finite = np.isfinite(rounded).tolist()
            vals = rounded.tolist()
            col_data[col] = [v if ok else None for v, ok in zip(vals, finite)]
        else:
            col_data[col] = [None] * n
    cols = _KLINE_EXPORT_COLS[1:]
    if time_labels is not None:
        bars = [{"time": times[i], "time_label": time_labels[i], **{col: col_data[col][i] for col in cols}} for i in range(n)]
    else:
        bars = [{"time": times[i], **{col: col_data[col][i] for col in cols}} for i in range(n)]
    if cache_key is not None and bars:
        with _KLINE_BUILD_LOCK:
            _KLINE_BUILD_CACHE[cache_key] = (tuple(dict(b) for b in bars), analysis, total_count)
            while len(_KLINE_BUILD_CACHE) > _KLINE_BUILD_MAX:
                _KLINE_BUILD_CACHE.popitem(last=False)
    return bars, analysis, total_count


def _verified_daily_close(code, day, bar, prior):
    """Use a recorded quote only on the same date, volume and price scale as the chart."""
    with db.connect() as conn:
        quote = sync._board_close_proofs(conn, day, [code]).get(code)
    volume = _clean_num(bar.volume)
    if (not quote or prior is None or abs(prior - quote["prev_close"]) > .00501
            or not all(_clean_num(bar[key]) == quote[key] for key in ("open", "high", "low", "close"))
            or not sync._same_daily_volume(volume, quote["volume"])):
        return None
    return quote


async def api_kline(request):
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519 / sz.000001）"}, status_code=400)
    interval = request.query_params.get("interval", "日线")
    if interval not in ("日线", "周线", "月线", "年K", *charts.MINUTE_INTERVALS):
        interval = "日线"

    # 分钟级 K 线（1/5/15/30/60/120分）独立极速通道
    if interval in charts.MINUTE_INTERVALS:
        (min_df, src_label), live_info, wl_rows = await asyncio.gather(
            asyncio.to_thread(sync.fetch_minute_kline, code, interval, 320),
            asyncio.to_thread(sync.fetch_intraday_minute, code, False),
            asyncio.to_thread(db.watchlist_load),
        )
        if min_df is None or min_df.empty:
            return JSONResponse({"error": f"暂无法获取 {code} 的 {interval} K 线数据，请稍后重试"}, status_code=503)
        bars, analysis, _ = await asyncio.to_thread(_build_kline_bars, min_df, interval, True, False, None)
        name_map = dict(await asyncio.to_thread(_get_universe_cached))
        name = (live_info.get("name") if live_info else None) or name_map.get(code, code)
        if name == code and code == "sh.000001":
            name = "上证指数"
        q = live_info.get("quote") if isinstance(live_info, dict) else None
        last_b = bars[-1]
        # 没有实时报价时，按最后一个交易日的全部分钟线汇总，昨收取前一交易日最后一根，不能用上一根分钟线。
        session = str(last_b.get("time_label") or "")[:10]
        day_bars = [b for b in bars if str(b.get("time_label") or "")[:10] == session]
        prev_b = bars[-len(day_bars) - 1] if len(day_bars) < len(bars) else None
        t_open = _clean_num(q["open"], 2) if q else day_bars[0]["open"] if prev_b else None
        t_high = _clean_num(q["high"], 2) if q else max(b["high"] for b in day_bars)
        t_low = _clean_num(q["low"], 2) if q else min(b["low"] for b in day_bars)
        t_close = _clean_num(q["close"], 2) if q else last_b["close"]
        t_chg = _clean_num(q["pctChg"], 2) if q else (round((last_b["close"] / prev_b["close"] - 1) * 100, 2) if prev_b and prev_b["close"] else None)
        t_amp = _clean_num(q["amp"], 2) if q else None
        t_turn = _clean_num(q["turn"], 2) if q else None
        t_amt = _clean_num(q["amount"], 0) if q else None
        t_vol = _clean_num(q["volume"], 0) if q else sum(b["volume"] or 0 for b in day_bars) if prev_b else None
        wl_codes = {r[0] for r in wl_rows}
        return JSONResponse({
            "code": code,
            "name": name,
            "interval": interval,
            "is_minute": True,
            "history_source": "minute",
            "history_source_label": src_label or "分钟K线",
            "data_warnings": [],
            "bar_count": len(bars),
            "float_shares": None,
            "in_watchlist": code in wl_codes,
            "ticker": {
                "date": q["date"] if q else str(last_b.get("time_label") or "")[:10],
                "open": t_open,
                "high": t_high,
                "low": t_low,
                "close": t_close,
                "pctChg": t_chg,
                "amp": t_amp,
                "turn": t_turn,
                "turn_source": "腾讯行情" if t_turn is not None else None,
                "amount": t_amt,
                "amount_str": charts._fmt_amount(t_amt) if t_amt else "--",
                "volume_str": charts._fmt_volume(t_vol) if t_vol else "--",
                "rsi6": last_b.get("rsi6"),
                "macd_trend": f"{interval} K线",
                "is_live": bool(q and q.get("is_live")),
                "quote_time": (q.get("quote_time") or "") if q else "",
            },
            "bars": bars,
            "analysis": analysis,
        })

    today_dt = _today()
    today_str = today_dt.strftime("%Y-%m-%d")
    end_str = (request.query_params.get("end") or today_str).strip()
    if not _valid_date_str(end_str):
        return JSONResponse({"error": "截止日期格式无效，请使用 YYYY-MM-DD"}, status_code=400)
    bar_limit, limit_err = _parse_bounded_int(
        request.query_params.get("limit"), None, 60, 20000, "limit", clamp=False,
    )
    if limit_err:
        return JSONResponse({"error": limit_err}, status_code=400)

    data_warnings = []

    async def _optional_source(fn, *args, default=None, timeout=None):
        try:
            limit = _KLINE_SOURCE_TIMEOUT if timeout is None else timeout
            result = await asyncio.wait_for(asyncio.to_thread(fn, *args), limit)
            if result is None or isinstance(result, pd.DataFrame) and result.empty:
                data_warnings.append(f"{fn.__name__} 数据缺失，使用已取得的数据")
            return result
        except Exception as exc:
            data_warnings.append(f"{fn.__name__} 获取失败（{type(exc).__name__}），仅展示已取得且标明来源的数据")
            return default

    # Optional network enrichment has a deadline; the local database remains available during outages.
    version = await asyncio.to_thread(db._cache_version)
    now_q = sync._quote_now()
    market_phase = sync._market_phase(now_q)
    resp_cache_key = None
    if bar_limit is not None:
        resp_cache_key = (str(db.CACHE_DB), version, _WATCHLIST_VER, market_phase, code, interval, end_str, bar_limit)
        now_m = time.monotonic()
        with _KLINE_RESP_LOCK:
            hit = _KLINE_RESP_CACHE.get(resp_cache_key)
            if hit is not None and now_m < hit[0]:
                _KLINE_RESP_CACHE.move_to_end(resp_cache_key)
                if "gzip" in request.headers.get("accept-encoding", "").lower():
                    return Response(hit[2], media_type="application/json",
                                    headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
                return Response(hit[1], media_type="application/json", headers={"Vary": "Accept-Encoding"})
    local_task = asyncio.to_thread(db._cache_read, code, "1990-01-01", end_str)
    ext_interval = "月线" if interval == "年K" else interval
    ext_args = (code, ext_interval, end_str, bar_limit) if bar_limit is not None else (code, ext_interval, end_str)
    ext_task = _optional_source(sync.fetch_kline_history, *ext_args)
    if end_str >= today_str:
        use_fast_quote = (bar_limit is not None and
                          sync.fetch_intraday_minute is getattr(sync, "_DEFAULT_FETCH_INTRADAY_MINUTE", None))
        live_task = (_optional_source(sync.fetch_kline_live_quote, code, timeout=2.0)
                     if use_fast_quote else _optional_source(sync.fetch_intraday_minute, code, False))
        local_frame, ext_frame, live_info = await asyncio.gather(
            local_task,
            ext_task,
            live_task,
        )
    else:
        local_frame, ext_frame = await asyncio.gather(local_task, ext_task)
        live_info = None

    use_ext = False
    appended_local = False
    if ext_frame is not None and not ext_frame.empty:
        if interval in ("周线", "月线", "年K"):
            use_ext = True
        elif local_frame.empty or len(ext_frame) > len(local_frame) or ext_frame["date"].iloc[-1] > local_frame["date"].iloc[-1]:
            use_ext = True

    if use_ext and not local_frame.empty:
        # Append local daily bars only after confirming the two adjusted-price scales agree.
        overlap = ext_frame.merge(local_frame, on="date", suffixes=("_ext", "_local")).tail(1)
        price_cols = ("open", "high", "low", "close") if interval == "日线" else ("close",)
        aligned = not overlap.empty and all(
            np.isclose(overlap[f"{col}_ext"].iloc[0], overlap[f"{col}_local"].iloc[0], rtol=0, atol=.00501)
            for col in price_cols
        )
        if (aligned and interval == "日线" and not sync._same_daily_volume(
                overlap.volume_ext.iloc[0], overlap.volume_local.iloc[0])):
            use_ext = False
            data_warnings.append("多年行情与本地日线的重叠成交量不一致，当前使用本地日线")
        elif aligned and interval == "日线":
            tail = local_frame.loc[local_frame.date > ext_frame.date.iloc[-1], ext_frame.columns]
            if not tail.empty:
                ext_source = ext_frame.attrs.get("source")
                ext_frame = pd.concat([ext_frame, tail], ignore_index=True)
                ext_frame.attrs["source"] = ext_source
                appended_local = True
        elif not aligned:
            use_ext = False
            data_warnings.append("多年行情与本地行情的重叠价格口径不一致，当前使用本地日线")

    if not use_ext and local_frame.empty:
        return JSONResponse({"error": f"本地暂无 {code} 在该区间的行情数据"}, status_code=404)

    # 名称查询
    name_map = dict(await asyncio.to_thread(_get_universe_cached))
    name = name_map.get(code, code)
    if name == code and code == "sh.000001":
        name = "上证指数"

    local_last_date = pd.Timestamp(local_frame.iloc[-1].date).strftime("%Y-%m-%d") if not local_frame.empty else ""
    ext_last_date = pd.Timestamp(ext_frame.iloc[-1].date).strftime("%Y-%m-%d") if (use_ext and ext_frame is not None and not ext_frame.empty) else ""
    max_hist_date = max(local_last_date, ext_last_date)
    use_live_ticker = (
        live_info is not None
        and live_info.get("quote") is not None
        and live_info.get("date", "") >= max_hist_date
        and (live_info.get("is_live") or live_info.get("date", "") > local_last_date)
    )
    if use_ext and interval in ("周线", "月线", "年K"):
        use_live_ticker = False
        data_warnings.append(f"{interval}采用已取得的周期快照，未混入单日行情；实时价格及日成交量请查看日线或分时。")
    if use_live_ticker:
        scale_error = _live_kline_error(local_frame, ext_frame, interval, live_info)
        if scale_error:
            data_warnings.append(scale_error)
            use_live_ticker = False

    close_quote = None
    no_price_limit = False
    if use_live_ticker:
        q = live_info["quote"]
        ticker_date = q["date"]
        t_open, t_high, t_low, t_close = q["open"], q["high"], q["low"], q["close"]
        change, amp = q["pctChg"], q["amp"]
        latest_amt, latest_vol = q["amount"], q["volume"]
        no_price_limit = q.get("no_price_limit") is True
        t_limit_up, t_limit_down = (None, None) if no_price_limit else (q.get("limit_up"), q.get("limit_down"))
        is_live = bool(q.get("is_live"))
        quote_time = q.get("quote_time") or ""
        if live_info.get("name") and name == code:
            name = live_info["name"]
    else:
        # 若分时接口超时但多年历史接口拿到了比本地库更新的交易日，顶部行情条同步采用 ext_frame 避免上下价格打架
        use_ext_ticker = use_ext and (local_frame.empty or interval == "日线" and ext_last_date > local_last_date)
        ticker_src = ext_frame if use_ext_ticker else local_frame
        latest = ticker_src.iloc[-1]
        prior = _clean_num(ticker_src.iloc[-2].close) if len(ticker_src) > 1 else None
        ticker_date = pd.Timestamp(latest.date).strftime("%Y-%m-%d")
        t_open, t_high, t_low, t_close = latest.open, latest.high, latest.low, latest.close
        is_daily_src = (not use_ext_ticker) or interval == "日线"
        if is_daily_src and prior and code != "sh.000001":
            close_quote = await asyncio.to_thread(_verified_daily_close, code, ticker_date, latest, prior)
        if close_quote:
            prior, change = close_quote["prev_close"], close_quote["pctChg"]
        else:
            change = (float(latest.close) / prior - 1.0) * 100.0 if prior and prior > 0 else None
        amp = (float(latest.high) - float(latest.low)) / prior * 100.0 if prior and prior > 0 else None
        latest_amt = getattr(latest, "amount", None)
        latest_vol = latest.volume
        if not is_daily_src:
            # Only the period's final close is also a known daily value.
            t_open = t_high = t_low = change = amp = latest_amt = latest_vol = None
        quote = (live_info or {}).get("quote")
        if (is_daily_src and quote and quote.get("date") == live_info.get("date") == ticker_date
                and all(_clean_num(quote.get(k)) == _clean_num(latest[k]) for k in ("open", "high", "low", "close"))):
            no_price_limit = quote.get("no_price_limit") is True
            quote_vol = _clean_num(quote.get("volume"))
            quote_amt = _clean_num(quote.get("amount"))
            latest_vol_num = _clean_num(latest_vol)
            if (quote_vol and quote_amt is not None and latest_vol_num is not None
                    and sync._same_daily_volume(quote_vol, latest_vol_num) and _clean_num(latest_amt) is None):
                latest_amt = quote_amt
        t_limit_up, t_limit_down = None, None
        if close_quote and not no_price_limit:
            t_limit_up, t_limit_down = close_quote["limit_up"], close_quote["limit_down"]
        # Without a verified limit, a short history cannot rule out an IPO's first five sessions.
        elif (is_daily_src and not no_price_limit and len(ticker_src) > 5 and code != "sh.000001"
              and prior and prior > 0 and prior == round(prior, 2)):
            flag = getattr(latest, "isST", None)
            limit_name = ("ST" if flag == "1" else "") if flag in ("0", "1") else name
            ratio = sync._board_limit_ratio(code, limit_name, ticker_date)
            t_limit_up = sync._price_limit(float(prior), ratio)
            t_limit_down = sync._price_limit(float(prior), -ratio)
        if code == "sh.000001" and _clean_num(latest_amt) is None:
            idx_q = await asyncio.to_thread(sync.fetch_index_quote, code)
            if idx_q and idx_q.get("date") == ticker_date and idx_q.get("amount_yi") is not None:
                latest_amt = float(idx_q["amount_yi"]) * 1e8
        is_live = False
        quote_time = ""

    # 全套 14 项指标（不按 180 天截断，保留完整多年历史供左拖/缩放与长周期均线/布林带计算）
    base_kline = ext_frame if use_ext else local_frame
    history_source = "extended+local" if appended_local else ("extended" if use_ext else "local")
    ext_label = f"{ext_frame.attrs.get('source') or '腾讯'}前复权" if use_ext else ""
    history_source_label = f"{ext_label}历史 + 本地日线" if appended_local else (f"{ext_label}历史" if use_ext else "本地日线")
    volumes = dict(zip(base_kline.date.dt.strftime("%Y-%m-%d"), base_kline.volume)) if interval == "日线" else {}
    volumes[ticker_date] = _clean_num(latest_vol)
    def _same_cyq_vol(a, b):
        return (a is not None and b is not None and a > 0 and b > 0
                and abs(a - b) / max(a, b) <= 0.015)

    local_turns = {}
    local_cyq_turns = {}
    for row in local_frame.itertuples(index=False):
        day = row.date.strftime("%Y-%m-%d")
        t_v = _clean_num(getattr(row, "turn", None), 4)
        v_v = _clean_num(getattr(row, "volume", None))
        amt_v = _clean_num(getattr(row, "amount", None), 2)
        exp_v = volumes.get(day)
        if isinstance(row.turn_source, str) and t_v is not None:
            if sync._same_daily_volume(v_v, exp_v):
                local_turns[day] = (float(t_v), row.turn_source)
            if t_v >= 0 and (interval != "日线" or _same_cyq_vol(v_v, exp_v)):
                local_cyq_turns[day] = float(t_v)
        elif t_v is not None and t_v > 0 and amt_v is not None and amt_v > 0:
            if interval != "日线" or _same_cyq_vol(v_v, exp_v):
                local_cyq_turns[day] = float(t_v)
    recent_days = set(base_kline["date"].tail(160).dt.strftime("%Y-%m-%d")) if interval == "日线" else set()
    turn_days = {day for day in recent_days if (volumes.get(day) or 0) > 0 and day not in local_turns}
    if is_live:
        turn_days.discard(ticker_date)
    elif volumes[ticker_date] and (ticker_date not in local_turns or _clean_num(latest_amt) is None):
        turn_days.add(ticker_date)
    has_latest_turn = (ticker_date in local_turns) or (use_live_ticker and _clean_num(q.get("turn"), 3) is not None)
    has_latest_amt = is_live or (_clean_num(latest_amt) is not None)
    stats_key = (code, ticker_date)
    if bar_limit is not None and turn_days and has_latest_turn and has_latest_amt:
        now_s = time.monotonic()
        with _KLINE_STATS_LOCK:
            s_hit = _KLINE_STATS_CACHE.get(stats_key)
            cached_stats = s_hit[1] if (s_hit is not None and now_s < s_hit[0]) else None
            need_warm = cached_stats is None and stats_key not in _KLINE_STATS_INFLIGHT
            if need_warm:
                _KLINE_STATS_INFLIGHT.add(stats_key)
        if need_warm:
            def _bg_warm_stats(c=code, td=set(turn_days), v=dict(volumes), sk=stats_key):
                try:
                    res = sync.fetch_kline_daily_stats(c, td, v)
                    with _KLINE_STATS_LOCK:
                        _KLINE_STATS_CACHE[sk] = (time.monotonic() + 300.0, res or {})
                        _KLINE_STATS_CACHE.move_to_end(sk)
                        while len(_KLINE_STATS_CACHE) > 128:
                            _KLINE_STATS_CACHE.popitem(last=False)
                    if res:
                        with _KLINE_RESP_LOCK:
                            for rk in [k for k in _KLINE_RESP_CACHE if k[4] == c]:
                                _KLINE_RESP_CACHE.pop(rk, None)
                except Exception:
                    pass
                finally:
                    with _KLINE_STATS_LOCK:
                        _KLINE_STATS_INFLIGHT.discard(sk)
            threading.Thread(target=_bg_warm_stats, daemon=True, name="kline-stats-bg").start()
        stats_task = asyncio.sleep(0, result=cached_stats or {})
    else:
        stats_task = (
            _optional_source(sync.fetch_kline_daily_stats, code, turn_days, volumes, default={}, timeout=1.2)
            if turn_days else asyncio.sleep(0, result={})
        )
    (bars, analysis, total_bar_count), wl_rows, daily_stats = await asyncio.gather(
        asyncio.to_thread(_build_kline_bars, base_kline, interval, use_ext and interval != "年K", use_live_ticker, live_info, bar_limit, code=code, name=name),
        asyncio.to_thread(db.watchlist_load),
        stats_task,
    )
    provider_turns = {day: (turn, source) for day, (turn, source, _) in daily_stats.items()}
    amount_src = daily_stats.get(ticker_date)
    # Supplement missing turnover data without replacing exact local amounts with rounded quotes.
    if not is_live and _clean_num(latest_amt) is None and amount_src and amount_src[2] is not None and amount_src[2] > 0:
        latest_amt = amount_src[2]
    turns = provider_turns | local_turns
    if use_live_ticker:
        quote_turn = _clean_num(q.get("turn"), 3)
        if is_live:
            turns.pop(ticker_date, None)
        if quote_turn is not None and quote_turn >= 0:
            turns.setdefault(ticker_date, (quote_turn, "腾讯行情"))
    latest_turn, turn_source = turns.get(ticker_date, (None, None))
    # 供筹码峰 CYQ 计算：整理本地真实成交额、周/月线近 1 年真实聚合换手率及最近可核验流通股本（绝不伪造；指数不下发股本）
    is_index_code = code.startswith("sh.000") or code.startswith("sz.399")
    local_amounts = {}
    float_shares = None
    weekly_turns = {}
    monthly_turns = {}
    for row in local_frame.itertuples(index=False):
        day = row.date.strftime("%Y-%m-%d")
        amt_v = _clean_num(getattr(row, "amount", None), 2)
        if amt_v is not None and amt_v > 0:
            local_amounts[day] = amt_v
        if is_index_code:
            continue
        t_v = _clean_num(getattr(row, "turn", None), 4)
        v_v = _clean_num(getattr(row, "volume", None))
        has_real_turn = (
            (isinstance(getattr(row, "turn_source", None), str) and t_v is not None and t_v >= 0)
            or (t_v is not None and t_v > 0 and amt_v is not None and amt_v > 0)
        )
        if has_real_turn:
            if v_v and v_v > 0 and t_v > 0:
                float_shares = round(v_v / (t_v / 100.0))
            iso = row.date.isocalendar()
            wk_key = (int(iso.year), int(iso.week))
            weekly_turns[wk_key] = weekly_turns.get(wk_key, 0.0) + t_v
            ym_key = day[:7]
            monthly_turns[ym_key] = monthly_turns.get(ym_key, 0.0) + t_v
    if not is_index_code and float_shares is None and latest_turn and latest_turn > 0 and latest_vol and _clean_num(latest_vol):
        float_shares = round(float(latest_vol) / (float(latest_turn) / 100.0))

    if interval == "日线":
        for bar in bars:
            bar["turn"], bar["turn_source"] = turns.get(bar["time"], (None, None))
            if not is_index_code and bar["turn"] is None and bar["time"] in local_cyq_turns:
                bar["local_turn"] = local_cyq_turns[bar["time"]]
            if bar.get("amount") is None and bar["time"] in local_amounts:
                bar["amount"] = local_amounts[bar["time"]]
    elif interval == "周线":
        for bar in bars:
            try:
                iso = pd.Timestamp(bar["time"]).isocalendar()
                wt = weekly_turns.get((int(iso.year), int(iso.week)))
            except Exception:
                wt = None
            bar["turn"] = round(wt, 3) if wt is not None else None
            bar["turn_source"] = "本地日线聚合" if wt is not None else None
    elif interval == "月线":
        for bar in bars:
            mt = monthly_turns.get(bar["time"][:7])
            bar["turn"] = round(mt, 3) if mt is not None else None
            bar["turn_source"] = "本地日线聚合" if mt is not None else None

    last_bar = bars[-1] if bars else {}
    dif_v = last_bar.get("dif")
    dea_v = last_bar.get("dea")
    macd_trend = "—"
    if dif_v is not None and dea_v is not None:
        macd_trend = "金叉区" if dif_v >= dea_v else "空头区"

    wl_codes = {r[0] for r in wl_rows}
    ticker_payload = {
        "date": ticker_date,
        "quote_source": "腾讯行情" if use_live_ticker or close_quote else (
            f"{ext_label or '腾讯前复权'}{interval}快照" if use_ext_ticker and interval != "日线"
            else (f"{ext_label or '腾讯前复权'}历史" if use_ext_ticker else "本地日线")),
        "change_basis": "quote" if use_live_ticker or close_quote or code == "sh.000001" else "adjusted",
        "no_price_limit": no_price_limit,
        "limits_estimated": bool(t_limit_up and not (use_live_ticker or close_quote)),
        "open": _clean_num(t_open, 2),
        "high": _clean_num(t_high, 2),
        "low": _clean_num(t_low, 2),
        "close": _clean_num(t_close, 2),
        "pctChg": _clean_num(change, 2),
        "amp": _clean_num(amp, 2),
        "turn": _clean_num(latest_turn, 3),
        "turn_source": turn_source,
        "amount": _clean_num(latest_amt, 2),
        "amount_str": charts._fmt_amount(latest_amt),
        "volume_str": charts._fmt_volume(latest_vol),
        "rsi6": last_bar.get("rsi6"),
        "macd_trend": macd_trend,
        "limit_up": _clean_num(t_limit_up, 2),
        "limit_down": _clean_num(t_limit_down, 2),
        "is_live": is_live,
        "quote_time": quote_time,
    }
    _cache_analysis_put(code, interval, end_str, name, ticker_payload, analysis, version)
    payload_obj = {
        "code": code,
        "name": name,
        "interval": interval,
        "history_source": history_source,
        "history_source_label": history_source_label,
        "data_warnings": data_warnings,
        "bar_count": len(bars),
        "total_bar_count": total_bar_count,
        "truncated": len(bars) < total_bar_count,
        "float_shares": float_shares,
        "in_watchlist": code in wl_codes,
        "ticker": ticker_payload,
        "bars": bars,
        "analysis": analysis,
    }
    if resp_cache_key is not None:
        raw_bytes = json.dumps(payload_obj, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf-8")
        gz_bytes = gzip.compress(raw_bytes, compresslevel=6)
        ttl_s = 5.0 if (is_live or (now_q.weekday() < 5 and market_phase[1] in (1, 2, 3, 4, 5))) else 60.0
        with _KLINE_RESP_LOCK:
            _KLINE_RESP_CACHE[resp_cache_key] = (time.monotonic() + ttl_s, raw_bytes, gz_bytes)
            _KLINE_RESP_CACHE.move_to_end(resp_cache_key)
            while len(_KLINE_RESP_CACHE) > 96:
                _KLINE_RESP_CACHE.popitem(last=False)
        if "gzip" in request.headers.get("accept-encoding", "").lower():
            return Response(gz_bytes, media_type="application/json",
                            headers={"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return Response(raw_bytes, media_type="application/json", headers={"Vary": "Accept-Encoding"})
    return JSONResponse(payload_obj)


async def api_diagnosis(request):
    """技术结构 + 量能配合 + 基本面体检 三维综合诊断接口（复用近期 K 线分析缓存，零重复计算）。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519 / sz.000001）"}, status_code=400)
    interval = request.query_params.get("interval", "日线")
    if interval not in ("日线", "周线", "月线"):
        interval = "日线"
    today_str = _today().strftime("%Y-%m-%d")
    end_str = (request.query_params.get("end") or today_str).strip()
    if not _valid_date_str(end_str):
        return JSONResponse({"error": "截止日期格式无效，请使用 YYYY-MM-DD"}, status_code=400)
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")

    cached = _cache_analysis_get(code, interval, end_str)
    historical = end_str < today_str
    # 当前估值/最新财报不能作为历史当日已知信息参与复盘评分。
    fund_task = (asyncio.sleep(0, result={"available": False}) if historical else
                 asyncio.to_thread(sync.fetch_stock_fundamentals, code, force))
    prof_task = asyncio.to_thread(sync.fetch_stock_profile, code)

    if cached is not None:
        name, ticker_payload, analysis = cached
        fundamentals, profile = await asyncio.gather(fund_task, prof_task)
    else:
        def _fallback_analyze():
            uni_map = dict(_get_universe_cached())
            nm = "上证指数" if code == "sh.000001" else uni_map.get(code, code)
            local_df = db._cache_read(code, "1990-01-01", end_str)
            if local_df is None or local_df.empty:
                return nm, {}, None
            kdf = charts._resample_kline(local_df, interval, already_resampled=False)
            if kdf is None or kdf.empty:
                return nm, {}, None
            ana = patterns.analyze_kline(kdf, interval=interval, limit_pcts=_pillar_limits(code, nm, kdf, local_df, interval))
            last = kdf.iloc[-1]
            prev_c = _clean_num(kdf.iloc[-2]["close"]) if len(kdf) > 1 else None
            pct = (float(last["close"]) / prev_c - 1.0) * 100.0 if prev_c and prev_c > 0 else None
            tkr = {
                "date": pd.Timestamp(last["date"]).date().isoformat(),
                "close": _clean_num(last["close"], 2),
                "pctChg": _clean_num(pct, 2),
                "turn": _clean_num(getattr(local_df.iloc[-1], "turn", None), 2),
                "rsi6": _clean_num(last["rsi6"], 2) if "rsi6" in kdf.columns else None,
            }
            return nm, tkr, ana

        (name, ticker_payload, analysis), fundamentals, profile = await asyncio.gather(
            asyncio.to_thread(_fallback_analyze), fund_task, prof_task
        )
        if analysis is None:
            return JSONResponse({"error": f"本地暂无 {code} 的 K 线缓存"}, status_code=404)

    diag = await asyncio.to_thread(patterns.diagnose_stock,
        analysis,
        fundamentals=fundamentals,
        profile=profile,
        ticker=ticker_payload,
        name=name,
        interval=interval,
    )
    diag["code"] = code
    diag["name"] = name
    diag["as_of"] = ticker_payload.get("date") or end_str
    diag["fundamental_status"] = "historical_unavailable" if historical else "latest"
    diag["fundamental_as_of"] = None
    if historical:
        diag["points"]["fundamental"] = ["未提供当时已披露的财报与历史估值，本次仅按技术结构和量能评估"]
    return JSONResponse(diag)


async def api_fiveday(request):
    """返回单只股票近 5 个交易日分时走势数据（含每日分界、分时均价与顶部实时摘要）。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519 / sz.000001）"}, status_code=400)

    fd, live, wl_rows = await asyncio.gather(
        asyncio.to_thread(sync.fetch_fiveday_minute, code),
        asyncio.to_thread(sync.fetch_intraday_minute, code, False),
        asyncio.to_thread(db.watchlist_load),
    )
    if fd is None:
        return JSONResponse({"error": f"暂无法获取 {code} 的五日分时行情，请稍后重试"}, status_code=503)

    name = fd.get("name") or (live.get("name") if live else None)
    if not name:
        name_map = dict(await asyncio.to_thread(_get_universe_cached))
        name = name_map.get(code, code)
    if name == code and code == "sh.000001":
        name = "上证指数"
    q = live.get("quote") if isinstance(live, dict) else None
    last_pt = fd["points"][-1]
    prev_close = fd["prev_close"]
    day_prev = fd["days"][-1].get("prev_close") if fd.get("days") else None  # 当日涨跌幅只能用最后一日的昨收。
    wl_codes = {r[0] for r in wl_rows}
    return JSONResponse({
        "code": code,
        "name": name,
        "date": fd["date"],
        "prev_close": prev_close,
        "days": fd["days"],
        "points": fd["points"],
        "source": fd["source"],
        "in_watchlist": code in wl_codes,
        "ticker": {
            "date": q["date"] if q else fd["date"],
            "open": _clean_num(q["open"], 2) if q else None,
            "high": _clean_num(q["high"], 2) if q else None,
            "low": _clean_num(q["low"], 2) if q else None,
            "close": _clean_num(q["close"], 2) if q else last_pt["price"],
            "pctChg": _clean_num(q["pctChg"], 2) if q else (round((last_pt["price"] / day_prev - 1) * 100, 2) if day_prev else None),
            "amp": _clean_num(q["amp"], 2) if q else None,
            "turn": _clean_num(q["turn"], 2) if q else None,
            "turn_source": "腾讯行情" if (q and _clean_num(q["turn"]) is not None) else None,
            "amount": _clean_num(q["amount"], 0) if q else None,
            "amount_str": charts._fmt_amount(q["amount"]) if q else "--",
            "volume_str": charts._fmt_volume(q["volume"]) if q else "--",
            "rsi6": None,
            "macd_trend": f"五日基准 {prev_close:.2f}",
            "is_live": bool(q and q.get("is_live")),
            "quote_time": (q.get("quote_time") or "") if q else "",
        },
    })


async def api_intraday(request):
    """返回单只股票当日实时分时图数据（每分钟现价、分时均价VWAP、分时量及盘口摘要）。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519 / sz.000001）"}, status_code=400)

    live, wl_rows = await asyncio.gather(
        asyncio.to_thread(sync.fetch_intraday_minute, code),
        asyncio.to_thread(db.watchlist_load),
    )
    if live is None:
        return JSONResponse({"error": f"暂无法获取 {code} 的有效分时行情，请稍后重试"}, status_code=503)

    name = live.get("name")
    if not name:
        name_map = dict(await asyncio.to_thread(_get_universe_cached))
        name = name_map.get(code, code)
    q = live["quote"]
    wl_codes = {r[0] for r in wl_rows}
    return JSONResponse({
        "code": code,
        "name": name,
        "date": live["date"],
        "quote_time": live["quote_time"],
        "quote_ts": live.get("quote_ts"),
        "is_live": bool(live["is_live"]),
        "phase": live.get("phase"),
        "data_status": live.get("data_status", "available"),
        "prev_close": _clean_num(live["prev_close"], 2),
        "no_price_limit": live.get("no_price_limit") is True,
        "limit_up": _clean_num(live.get("limit_up"), 2),
        "limit_down": _clean_num(live.get("limit_down"), 2),
        "in_watchlist": code in wl_codes,
        "ticker": {
            "date": q["date"],
            "open": _clean_num(q["open"], 2),
            "high": _clean_num(q["high"], 2),
            "low": _clean_num(q["low"], 2),
            "close": _clean_num(q["close"], 2),
            "pctChg": _clean_num(q["pctChg"], 2),
            "amp": _clean_num(q["amp"], 2),
            "turn": _clean_num(q["turn"], 2),
            "turn_source": "腾讯行情" if _clean_num(q["turn"]) is not None else None,
            "amount": _clean_num(q["amount"], 0),
            "amount_str": charts._fmt_amount(q["amount"]),
            "volume_str": charts._fmt_volume(q["volume"]),
            "no_price_limit": q.get("no_price_limit") is True,
            "limit_up": _clean_num(live.get("limit_up"), 2),
            "limit_down": _clean_num(live.get("limit_down"), 2),
            "rsi6": None,
            "macd_trend": f"昨收 {_clean_num(live['prev_close'], 2)}",
            "is_live": bool(live["is_live"]),
            "quote_time": live["quote_time"],
            "quote_ts": live.get("quote_ts"),
        },
        "points": live["points"],
        "auction_points": live.get("auction_points") or [],
        "orderbook": live.get("orderbook"),
        "ticks": live.get("ticks") or [],
    })


async def api_intraday_mini(request):
    """批量返回多只股票的轻量缩略分时，供人气热榜每行懒加载迷你分时图。"""
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    codes = body.get("codes")
    if not isinstance(codes, list):
        return JSONResponse({"error": "codes 必须是数组"}, status_code=400)
    codes = list(dict.fromkeys(code for code in codes[:30] if _valid_code(code)))
    data = await asyncio.to_thread(sync.fetch_intraday_mini_batch, codes)
    return JSONResponse({"items": data})


async def api_orderbook(request):
    """极速五档盘口与逐笔成交明细接口（供分时图右侧 1 秒高频刷新）。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    data = await asyncio.to_thread(sync.fetch_live_orderbook, code)
    if data is None:
        return JSONResponse({"available": False, "code": code})
    return JSONResponse({"available": True, **data})


async def api_profile(request):
    """获取个股所属行业板块、地域与核心概念题材（本地缓存 7 天）；detail=1 附带各概念入选理由。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519 / sz.000001）"}, status_code=400)
    if request.query_params.get("detail") in ("1", "true"):
        data, reasons = await asyncio.gather(
            asyncio.to_thread(sync.fetch_stock_profile, code),
            asyncio.to_thread(sync.fetch_stock_concept_reasons, code),
        )
        if isinstance(data, dict) and data.get("available"):
            data = {**data, "concept_reasons": reasons}
        return JSONResponse(data)
    data = await asyncio.to_thread(sync.fetch_stock_profile, code)
    return JSONResponse(data)


async def api_market_flow(request):
    """盘面实时监控：行业/概念/个股主力资金流向、两市分时主力曲线与全市场涨跌家数。"""
    board = (request.query_params.get("board") or "industry").strip().lower()
    if board not in ("industry", "concept", "stock"):
        board = "industry"
    sort_by = (request.query_params.get("sort") or "net").strip().lower()
    if sort_by not in ("net", "pct"):
        sort_by = "net"
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await system_ops.COALESCER.run(
        ("market_flow", board, sort_by),
        lambda: asyncio.to_thread(sync.fetch_market_flow, board=board, sort_by=sort_by, force=force),
        ttl_seconds=0.0,
        bypass=force,
    )
    return JSONResponse(data)


async def api_market_hotmap(request):
    """全屏「大盘星图」嵌套行业×个股热力图数据。"""
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await system_ops.COALESCER.run(
        ("market_hotmap",),
        lambda: asyncio.to_thread(sync.fetch_market_hotmap, force=force),
        ttl_seconds=0.0,
        bypass=force,
    )
    return JSONResponse(data)


async def api_stock_flow(request):
    """单只个股当日 240 分钟主力/超大单/大单/小单分时资金流向。"""
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    detail = str(request.query_params.get("detail", "0")).strip().lower() in ("1", "true", "yes")
    data = await asyncio.to_thread(sync.fetch_stock_intraday_flow, code, force, detail)
    return JSONResponse(data)


async def api_arbitrage_tail_buy(request):
    """14:30 尾盘精选雷达（隔夜套利候选池）。"""
    mode = str(request.query_params.get("mode", "standard")).strip().lower()
    if mode not in ("standard", "relaxed"):
        mode = "standard"
    exclude_kcb = str(request.query_params.get("exclude_kcb", "0")).strip().lower() in ("1", "true", "yes")
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await system_ops.COALESCER.run(
        ("arb_tail_buy", mode, exclude_kcb),
        lambda: asyncio.to_thread(arbitrage.fetch_tail_buy_radar, mode=mode, exclude_kcb=exclude_kcb, force=force),
        ttl_seconds=0.0,
        bypass=force,
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def api_arbitrage_cbond(request):
    """可转债债股联动 T+0 + 双低轮动榜。"""
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await system_ops.COALESCER.run(
        ("arb_cbond",),
        lambda: asyncio.to_thread(arbitrage.fetch_cbond_arbitrage, force=force),
        ttl_seconds=0.0,
        bypass=force,
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def api_review(request):
    kind = request.path_params["kind"]
    if kind == "ipo-calendar":
        force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
        res = await asyncio.to_thread(hithink.fetch_ipo_calendar_list, force=force)
        return JSONResponse(res, headers={"Cache-Control": "no-store"})
    if kind == "abnormal-monitor":
        st = str(request.query_params.get("state", "current")).strip().lower()
        if st not in ("current", "history"):
            return JSONResponse({"error": "state 仅支持 current 或 history"}, status_code=400)
        page, error = _parse_bounded_int(request.query_params.get("page"), 1, 1, 50, "page", clamp=False)
        if error:
            return JSONResponse({"error": error}, status_code=400)
        size, error = _parse_bounded_int(request.query_params.get("size"), 30, 1, 30, "size", clamp=False)
        if error:
            return JSONResponse({"error": error}, status_code=400)
        force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
        res = await asyncio.to_thread(hithink.fetch_abnormal_monitor_list, st, page, size, force=force)
        return JSONResponse(res, headers={"Cache-Control": "no-store"})
    if kind == "anomaly-stock":
        raw_code = str(request.query_params.get("code", "")).strip()
        if not re.fullmatch(r"(?:(?:sh|sz|bj)[.]?[0-9]{6}|[0-9]{6}(?:\.(?:SH|SZ|BJ))?)", raw_code, re.IGNORECASE):
            return JSONResponse({"error": "无效的股票代码"}, status_code=400)
        ths = raw_code.upper()
        if re.fullmatch(r"(?:SH|SZ|BJ)\.[0-9]{6}", ths):
            mkt, sym = ths.split(".", 1)
            ths = f"{sym}.{mkt}"
        elif re.fullmatch(r"(?:SH|SZ|BJ)[0-9]{6}", ths):
            ths = f"{ths[2:]}.{ths[:2]}"
        elif re.fullmatch(r"[0-9]{6}", ths):
            pfx = "SH" if ths.startswith(("6", "9")) and not ths.startswith("92") else ("BJ" if ths.startswith(("43", "83", "87", "88", "92")) else "SZ")
            ths = f"{ths}.{pfx}"
        if not hithink.is_available():
            return JSONResponse({"available": False, "item": None}, headers={"Cache-Control": "no-store"})
        res_map = await asyncio.to_thread(hithink.fetch_anomaly_analysis_by_codes, [ths])
        return JSONResponse({"available": True, "item": res_map.get(ths)}, headers={"Cache-Control": "no-store"})
    if kind not in (*review._LISTS, "theme", "dragon-detail", "dragon-seat", "dragon-seat-stock", "abnormal", "abnormal-detail"):
        return JSONResponse({"error": "未找到复盘功能"}, status_code=404)
    params = {}
    if kind == "theme":
        value = request.query_params.get("id", "")
        if not re.fullmatch(r"[0-9]{1,10}", value):
            return JSONResponse({"error": "无效的数据编号"}, status_code=400)
        params["id"] = value
    if kind == "abnormal-detail":
        code = request.query_params.get("code", "")
        if not re.fullmatch(r"(?:(?:sh|sz|bj)[.]?)?[0-9]{6}", code):
            return JSONResponse({"error": "请输入有效的沪深北 A 股代码"}, status_code=400)
        params = {key: request.query_params[key] for key in ("code", "date", "normal_reset", "severe_reset", "index_change", "events") if key in request.query_params}
        if len(params.get("events", "")) > 1024:
            return JSONResponse({"error": "公告事件过长"}, status_code=400)
    if kind in ("live", "dragon", "dragon-detail", "dragon-seat", "dragon-seat-stock"):
        day = request.query_params.get("date", "")
        if (kind in ("dragon-detail", "dragon-seat", "dragon-seat-stock") or day) and (not _valid_date_str(day) or day > _today().isoformat()):
            return JSONResponse({"error": "请选择有效的历史或当日日期"}, status_code=400)
        if day:
            params["date"] = day
    if kind in ("dragon-detail", "dragon-seat", "dragon-seat-stock"):
        code = request.query_params.get("code", "")
        if not re.fullmatch(r"[0-9]{6}", code):
            return JSONResponse({"error": "无效的股票代码"}, status_code=400)
        params["code"] = code
    if kind in ("dragon-seat", "dragon-seat-stock"):
        seat_id = request.query_params.get("id", "")
        if not re.fullmatch(r"[0-9]{1,16}", seat_id):
            return JSONResponse({"error": "无效的席位编号"}, status_code=400)
        params["id"] = seat_id
        if kind == "dragon-seat-stock":
            stock = request.query_params.get("stock", "")
            if not re.fullmatch(r"[0-9]{6}", stock):
                return JSONResponse({"error": "无效的目标股票代码"}, status_code=400)
            params["stock"] = stock
        else:
            page, error = _parse_bounded_int(request.query_params.get("page"), 1, 1, 10000, "page", clamp=False)
            if error:
                return JSONResponse({"error": error}, status_code=400)
            params["page"] = page
    try:
        result = await asyncio.to_thread(review.fetch, kind, **params)
        return JSONResponse(result, headers={"Cache-Control": "no-store"})
    except review.SourceError as exc:
        return JSONResponse({"error": str(exc)}, status_code=502)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)


async def api_hot(request):
    """获取同花顺 + 东方财富实时人气热榜与双榜共振龙头（30 秒缓存）。"""
    force = str(request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    data = await asyncio.to_thread(sync.fetch_hot_ranks, force=force)
    return JSONResponse(data)


async def api_hot_plate(request):
    """获取指定概念/行业板块的实时成分股（同花顺精确口径主源 + 东财自动兜底）。"""
    code = str(request.query_params.get("code") or "").strip()
    if not re.fullmatch(r"\d{6}", code):
        return JSONResponse({"error": "无效的板块代码"}, status_code=400)
    name = str(request.query_params.get("name") or "").strip()[:40]
    plate_type = str(request.query_params.get("type") or "concept").strip().lower()
    if plate_type not in ("concept", "industry"):
        plate_type = "concept"
    sort_by = str(request.query_params.get("sort") or "pct").strip().lower()
    if sort_by not in ("pct", "amount", "turn", "net"):
        sort_by = "pct"
    force = str(request.query_params.get("force") or "").strip().lower() in ("1", "true", "yes")
    data = await asyncio.to_thread(
        sync.fetch_hot_plate_stocks, code,
        name=name, plate_type=plate_type, sort_by=sort_by, force=force,
    )
    return JSONResponse(data, headers={"Cache-Control": "no-store"})


async def api_auction(request):
    """09:25 集合竞价选股，盘后可补取带日期的竞价原始成交额。"""
    auto_filter = not any(key in request.query_params for key in ("min_amt", "min_ratio"))
    min_amt, err1 = _parse_bounded_int(request.query_params.get("min_amt"), 1500, 100, 50000, "min_amt")
    if err1:
        return JSONResponse({"error": err1}, status_code=400)
    try:
        min_ratio = float(request.query_params.get("min_ratio") or 5.0)
        if not (1.0 <= min_ratio <= 50.0):
            return JSONResponse({"error": "参数 min_ratio 超出有效范围 (1~50)"}, status_code=400)
    except ValueError:
        return JSONResponse({"error": "参数 min_ratio 必须是数字"}, status_code=400)
    exclude_st = str(request.query_params.get("exclude_st", "1")).strip().lower() not in ("0", "false", "no")
    exclude_gem = str(request.query_params.get("exclude_gem", "0")).strip().lower() in ("1", "true", "yes")
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await asyncio.to_thread(
        sync.scan_call_auction,
        min_amt_wan=min_amt,
        min_ratio_pct=min_ratio,
        auto_filter=auto_filter,
        exclude_st=exclude_st,
        exclude_gem=exclude_gem,
        force=force,
    )
    return JSONResponse(data)


async def api_auction_stats(request):
    days, err_msg = _parse_bounded_int(request.query_params.get("days"), 30, 1, 120, "days")
    if err_msg:
        return JSONResponse({"error": err_msg}, status_code=400)
    stats = await asyncio.to_thread(db.auction_log_stats, days)
    unverified = await asyncio.to_thread(db.auction_log_unverified_count, days)
    notice = (f"{unverified} 条旧记录的竞价来源未核验，已保留但不计入统计。" if unverified else "")
    return JSONResponse({"days": days, "stats": stats, "unverified_count": unverified,
                         "notice": notice + "仅统计来源已核验的竞价记录。收益仅用已核验收盘价，封板率另需明确涨停价。盘后评分不代表09:25当时评分。"})


async def api_leaders(request):
    """按独立交易日核验的涨停池、行业聚类与龙头候选证据（days=5/10/1）。"""
    days, err_msg = _parse_bounded_int(request.query_params.get("days"), 5, 1, 10, "days")
    if err_msg:
        return JSONResponse({"error": err_msg}, status_code=400)
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    data = await system_ops.COALESCER.run(
        ("leaders", days),
        lambda: asyncio.to_thread(sync.fetch_market_leaders, force=force, days=days),
        ttl_seconds=0.0,
        bypass=force,
    )
    if not force and data.get('snapshot_id') and request.query_params.get('since') == data['snapshot_id']:
        return JSONResponse({'snapshot_id': data['snapshot_id']})
    return JSONResponse(data)


async def api_leader_evidence(request):
    code, day = request.query_params.get("code"), request.query_params.get("date")
    if not _valid_code(code) or not code.startswith(("sh.", "sz.")) or not _valid_date_str(day):
        return JSONResponse({"error": "请提供有效沪深股票代码和交易日"}, status_code=400)
    try:
        return JSONResponse(await asyncio.to_thread(sync.fetch_leader_candidate_evidence, code, day))
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except Exception:
        return JSONResponse({"error": "个股证据暂不可用，未沿用旧核验结果，请稍后重试"}, status_code=503)


async def api_market_index(_request):
    """返回上证指数 (sh.000001) 实时行情摘要，供顶栏常驻实时跳动展示。"""
    data = await asyncio.to_thread(sync.fetch_index_quote, "sh.000001")
    if data is None:
        return JSONResponse({"available": False, "code": "sh.000001", "name": "上证指数"})
    return JSONResponse(data)


async def api_watchlist_list(_request):
    return JSONResponse({"items": await asyncio.to_thread(_watchlist_with_quotes)})


async def api_watchlist_add(request):
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效（需如 sh.600519）"}, status_code=400)
    raw_name = _clean_text(body.get("name"), 40)

    def _add():
        global _WATCHLIST_VER
        name = raw_name or dict(_get_universe_cached()).get(code, code)
        with _WATCHLIST_LOCK:
            existing = db.watchlist_load()
            if len(existing) >= _MAX_WATCHLIST_SIZE and code not in {r[0] for r in existing}:
                return None
            db.watchlist_add(code, name)
            _WATCHLIST_VER += 1
        return _watchlist_with_quotes()

    items = await asyncio.to_thread(_add)
    if items is None:
        return JSONResponse({"error": f"自选池已达上限（{_MAX_WATCHLIST_SIZE} 只）"}, status_code=400)
    return JSONResponse({"ok": True, "items": items})


async def api_watchlist_delete(request):
    code = request.path_params["code"].strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)

    def _del():
        global _WATCHLIST_VER
        with _WATCHLIST_LOCK:
            db.watchlist_remove(code)
            _WATCHLIST_VER += 1
        return _watchlist_with_quotes()

    return JSONResponse({"ok": True, "items": await asyncio.to_thread(_del)})


async def api_sync_start(_request):
    def _run():
        mgr = sync.get_sync_manager_singleton()
        started = mgr.trigger_now()
        return {"started": started, "state": mgr.snapshot()}

    return JSONResponse(await asyncio.to_thread(_run))


async def api_sync_status(_request):
    local_status, st = await asyncio.to_thread(_local_sync_status)
    return JSONResponse({"status": local_status, "auto_sync": st})


async def api_sync_config(request):
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    enabled = body.get("enabled", True)
    if not isinstance(enabled, bool):
        return JSONResponse({"error": "enabled 必须是布尔值"}, status_code=400)
    sync_time = str(body.get("sync_time") or "15:35").strip()
    if sync_time not in db.AUTO_SYNC_TIMES:
        return JSONResponse({"error": "不支持的自动同步时间"}, status_code=400)
    def _save():
        db.save_auto_sync_config(enabled, sync_time)
        mgr = sync.get_sync_manager_singleton()
        return mgr.snapshot()

    return JSONResponse({"ok": True, "auto_sync": await asyncio.to_thread(_save)})


async def api_radar_status(request):
    since = None
    raw_since = request.query_params.get("since")
    if raw_since not in (None, ""):
        try:
            since = int(raw_since)
        except ValueError:
            return JSONResponse({"error": "参数 since 必须是整数"}, status_code=400)
        if since < 0:
            since = None
    def _snapshot():
        return sync.get_radar_singleton().snapshot(since=since, revision=request.query_params.get("revision"))
    return JSONResponse(await asyncio.to_thread(_snapshot))


async def api_radar_stats(request):
    days, err_msg = _parse_bounded_int(request.query_params.get("days"), 30, 1, 120, "days")
    if err_msg:
        return JSONResponse({"error": err_msg}, status_code=400)
    stats = await asyncio.to_thread(db.radar_log_stats, days)
    return JSONResponse({"days": days, "stats": stats,
                         "unverified_samples": sum(row.get("unverified_samples", 0) for row in stats)})


async def api_radar_config(request):
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    for field in ("enabled", "exclude_st", "auto_all"):
        if body.get(field) is not None and not isinstance(body[field], bool):
            return JSONResponse({"error": f"{field} 必须是布尔值"}, status_code=400)
    enabled = body.get("enabled")
    scope = body.get("scope")
    if scope is not None:
        scope = str(scope).strip().lower()
        if scope not in ("focus", "all"):
            return JSONResponse({"error": "无效的雷达监控模式（仅支持 focus / all）"}, status_code=400)
    min_delta_wan = None
    if "min_delta_wan" in body and body.get("min_delta_wan") is not None:
        min_delta_wan, err_msg = _parse_bounded_int(body.get("min_delta_wan"), 1000, 100, 50000, "min_delta_wan")
        if err_msg:
            return JSONResponse({"error": err_msg}, status_code=400)
    exclude_st = body.get("exclude_st")
    auto_all = body.get("auto_all")
    if "feishu" in body and body.get("feishu") is not None:
        fs = body.get("feishu")
        if not isinstance(fs, dict):
            return JSONResponse({"error": "feishu 参数必须为对象"}, status_code=400)
        if fs.get("enabled") is not None and not isinstance(fs["enabled"], bool):
            return JSONResponse({"error": "feishu.enabled 必须是布尔值"}, status_code=400)
        fs_min = None
        if fs.get("min_score") not in (None, ""):
            fs_min, fs_err = _parse_bounded_int(fs.get("min_score"), 60, 1, 99, "feishu.min_score", clamp=False)
            if fs_err:
                return JSONResponse({"error": fs_err}, status_code=400)
        fs_webhook = None
        if isinstance(fs.get("webhook"), str):
            raw_wh = fs["webhook"].strip()
            if raw_wh and not raw_wh.startswith("••••"):
                if not sync._validate_feishu_webhook(raw_wh):
                    return JSONResponse({"error": "飞书 Webhook 地址无效（仅允许 https://open.feishu.cn/open-apis/bot/v2/hook/...）"}, status_code=400)
                fs_webhook = raw_wh
        fs_secret = None
        if fs.get("clear_secret") is True:
            fs_secret = ""
        elif isinstance(fs.get("secret"), str):
            raw_sec = fs["secret"].strip()
            if raw_sec and not raw_sec.startswith("••••"):
                fs_secret = raw_sec[:128]
        await asyncio.to_thread(
            db.save_radar_feishu_config,
            enabled=fs.get("enabled"),
            webhook=fs_webhook,
            secret=fs_secret,
            min_score=fs_min,
        )
    focus_codes = None
    if "focus_codes" in body and body.get("focus_codes") is not None:
        raw_fc = body.get("focus_codes")
        if not isinstance(raw_fc, list):
            return JSONResponse({"error": "focus_codes 必须为数组"}, status_code=400)
        focus_codes = [c for c in raw_fc[:300] if _valid_code(c)]

    radar = await asyncio.to_thread(sync.get_radar_singleton)
    snap = await asyncio.to_thread(
        radar.configure,
        enabled=enabled,
        scope=scope,
        min_delta_wan=min_delta_wan,
        exclude_st=exclude_st,
        focus_codes=focus_codes,
        auto_all=auto_all,
    )
    return JSONResponse({"ok": True, "radar": snap})


async def api_radar_clear(_request):
    def _clear():
        return sync.get_radar_singleton().clear_alerts()
    return JSONResponse({"ok": True, "radar": await asyncio.to_thread(_clear)})


async def api_radar_feishu_test(request):
    body, body_err = await _read_json_dict(request, max_bytes=8_192)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    cfg = await asyncio.to_thread(db.get_radar_feishu_config)
    if isinstance(body.get("webhook"), str):
        raw_wh = body["webhook"].strip()
        if raw_wh and not raw_wh.startswith("••••"):
            if not sync._validate_feishu_webhook(raw_wh):
                return JSONResponse({"error": "飞书 Webhook 地址无效（仅允许 https://open.feishu.cn/open-apis/bot/v2/hook/...）"}, status_code=400)
            cfg["webhook"] = raw_wh
    if body.get("clear_secret") is True:
        cfg["secret"] = ""
    elif isinstance(body.get("secret"), str):
        raw_sec = body["secret"].strip()
        if raw_sec and not raw_sec.startswith("••••"):
            cfg["secret"] = raw_sec[:128]
    now_s = datetime.now(sync._CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    ok, msg = await asyncio.to_thread(
        sync.send_feishu_webhook,
        "【KLineRadar】飞书推送连通测试",
        f"**神剑股份**  `002361`\n**连接正常** · `{now_s}`\n触发规则：出现「急速拉升」或「冲板扫货」且冲板指数 ≥ `{cfg['min_score']}` 分（单股 10 分钟冷却）。",
        cfg,
        action_url=sync._stock_10jqka_url("sz.002361"),
        action_text="示例：网页个股页 →",
    )
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    return JSONResponse({"ok": True, "message": msg})


async def api_export(request):
    body, body_err = await _read_json_dict(request)
    if body_err is not None:
        return JSONResponse({"error": body_err[0]}, status_code=body_err[1])
    fmt = str(body.get("format") or "csv").lower()
    if fmt not in ("csv", "ebk", "txt"):
        return JSONResponse({"error": "不支持的导出格式"}, status_code=400)
    raw_codes = body.get("codes") or []
    raw_rows = body.get("signals") or []
    if not isinstance(raw_codes, list) or not isinstance(raw_rows, list):
        return JSONResponse({"error": "导出数据格式无效"}, status_code=400)
    codes = [c for c in raw_codes[:_MAX_EXPORT_ROWS] if _valid_code(c)]
    rows = [r for r in raw_rows[:_MAX_EXPORT_ROWS] if isinstance(r, dict)]
    today_tag = _today().strftime("%Y%m%d")

    if fmt == "ebk":
        content = engine._format_tdx_ebk(codes)
        return Response(
            content=content,
            media_type="application/octet-stream",
            headers={"Content-Disposition": f'attachment; filename="klineradar_{today_tag}.ebk"'},
        )
    if fmt == "txt":
        content = engine._format_plain_codes(codes).encode("utf-8")
        return Response(
            content=content,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="klineradar_codes_{today_tag}.txt"'},
        )
    # Default: CSV（文本列中和公式注入风险，空列表保留表头并放工作线程避免阻塞事件循环）
    csv_cols = ["策略", "代码", "名称", "收盘", "涨跌幅%", "换手率%", "成交额(亿)", "信号说明", "信号日期"]
    def _build_csv():
        df = pd.DataFrame([
            {
                "策略": _csv_safe_cell(r.get("strategy", "")),
                "代码": _csv_safe_cell(r.get("code", "")),
                "名称": _csv_safe_cell(r.get("name", "")),
                "收盘": _clean_num(r.get("close")),
                "涨跌幅%": _clean_num(r.get("pctChg")),
                "换手率%": _clean_num(r.get("turn")),
                "成交额(亿)": _clean_num(r.get("amount_yi")),
                "信号说明": _csv_safe_cell(r.get("reason", "")),
                "信号日期": _csv_safe_cell(r.get("signal_date", "")),
            }
            for r in rows
        ], columns=csv_cols)
        return df.to_csv(index=False).encode("utf-8-sig")
    csv_bytes = await asyncio.to_thread(_build_csv)
    return Response(
        content=csv_bytes,
        media_type="text/csv; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="klineradar_screen_{today_tag}.csv"'},
    )


async def api_paper_state(request):
    live = request.query_params.get("live", "1") != "0"
    data = await asyncio.to_thread(paper_trader.get_manager().get_state, live)
    return JSONResponse(data)


async def api_paper_config(request):
    body, err = await _read_json_dict(request, max_bytes=32_768)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    for bkey in (
        "enabled", "tail_nextday_enabled", "use_drawing_filter", "exclude_st", "exclude_gem_star",
        "notify_enabled", "clear_token", "market_guard_enabled", "vwap_guard_enabled",
        "hot_sector_only", "atr_sizing_enabled", "partial_tp_enabled",
        "block_limit_up_buy", "strict_sector_guard", "apply_guards_to_tail",
    ):
        if bkey in body and not isinstance(body[bkey], bool):
            return JSONResponse({"error": f"{bkey} 参数必须为布尔值"}, status_code=400)
    try:
        cfg = await asyncio.to_thread(paper_trader.get_manager().configure, body)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    await asyncio.to_thread(paper_trader.get_manager().wake)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, False)
    return JSONResponse({"ok": True, "config": paper_trader.public_config(cfg), "state": state})


async def api_paper_picks(request):
    body, err = await _read_json_dict(request, max_bytes=8_192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    live = body.get("live", True)
    if not isinstance(live, bool):
        return JSONResponse({"error": "live 参数必须为布尔值"}, status_code=400)
    force = body.get("force", True)
    if not isinstance(force, bool):
        return JSONResponse({"error": "force 参数必须为布尔值"}, status_code=400)
    if not _SCREEN_SEM.acquire(blocking=False):
        return JSONResponse({"error": "当前已有扫描或回放任务运行中，请稍候再试"}, status_code=429)
    def _run():
        try:
            return paper_trader.get_manager().refresh_picks(live, force=force)
        finally:
            _SCREEN_SEM.release()
    try:
        task = asyncio.create_task(asyncio.to_thread(_run))
    except BaseException:
        _SCREEN_SEM.release()
        raise
    task.add_done_callback(lambda t: None if t.cancelled() else t.exception())
    res = await asyncio.shield(task)
    return JSONResponse(res)


async def api_paper_run(_request):
    res = await asyncio.to_thread(paper_trader.get_manager().run_cycle, True, True)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, True)
    return JSONResponse({"ok": True, "result": res, "state": state})


async def api_system_health(_request):
    """系统自诊：数据库体积、关键表计数、外部数据源连通状态与最近告警日志。"""
    data = await asyncio.to_thread(system_ops.collect_system_health)
    return JSONResponse(data)


async def api_system_hithink_get(_request):
    """查询同花顺 Financial-API 配置与熔断状态（不返回明文密钥）。"""
    return JSONResponse(await asyncio.to_thread(hithink.status_summary))


async def api_system_hithink_post(request):
    """保存同花顺 Financial-API 密钥与开关，并立即重置熔断器。"""
    body, err = await _read_json_dict(request, max_bytes=8192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    api_key = body.get("api_key")
    enabled = body.get("enabled")
    clear_key = bool(body.get("clear_key"))
    if api_key is not None and not isinstance(api_key, str):
        return JSONResponse({"error": "api_key 格式无效"}, status_code=400)
    if enabled is not None and not isinstance(enabled, bool):
        return JSONResponse({"error": "enabled 必须为布尔值"}, status_code=400)
    res = await asyncio.to_thread(hithink.save_config, api_key=api_key, enabled=enabled, clear_key=clear_key)
    return JSONResponse({"ok": True, **res})


async def api_system_hithink_test(request):
    """测试同花顺 Financial-API 连通性。"""
    body, err = await _read_json_dict(request, max_bytes=8192)
    if err:
        body = {}
    api_key = body.get("api_key") if isinstance(body.get("api_key"), str) else None
    res = await asyncio.to_thread(hithink.test_connection, api_key=api_key)
    return JSONResponse(res)


async def api_news_topics(request):
    """同花顺热门深度专题（含逻辑传导链与游标翻页）。"""
    cursor = str(request.query_params.get("cursor", "")).strip()
    limit, err = _parse_bounded_int(request.query_params.get("limit"), 10, 1, 10, "limit", clamp=True)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    imp = str(request.query_params.get("important_only", "0")).strip().lower() in ("1", "true", "yes")
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    res = await asyncio.to_thread(hithink.fetch_news_topics, cursor=cursor, limit=limit, important_only=imp, force=force)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


async def api_news_flash(request):
    """同花顺 7×24 实时快讯（支持 6 个公开栏目；HiThink 不可用时自动降级免 Key 公开源）。"""
    tag_id, err = _parse_bounded_int(request.query_params.get("tag_id"), 21103, 1, 999999, "tag_id", clamp=False)
    if err:
        return JSONResponse({"error": err}, status_code=400)
    seq = str(request.query_params.get("seq", "0")).strip() or "0"
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    res = await asyncio.to_thread(hithink.fetch_news_flash, tag_id=tag_id, seq=seq, force=force)
    if not res.get("available") and seq == "0":
        fb = await asyncio.to_thread(sync.fetch_news_flash_fallback, tag_id=tag_id, seq=seq, force=force)
        if fb.get("available"):
            res = fb
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


async def api_news_article(request):
    """同花顺快讯/资讯安全净化正文详情。"""
    seq = str(request.query_params.get("seq", "")).strip()
    res = await asyncio.to_thread(hithink.fetch_news_article, seq)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


async def api_news_stock(request):
    """单只个股的分时新闻与公告列表（HiThink 不可用时自动降级东财公开公告）。"""
    code = str(request.query_params.get("code", "")).strip()
    news_offset = str(request.query_params.get("news_offset", "first")).strip() or "first"
    notice_ctime = str(request.query_params.get("notice_ctime", "0")).strip() or "0"
    classify = str(request.query_params.get("classify", "all")).strip() or "all"
    force = str(request.query_params.get("force", "0")).strip().lower() in ("1", "true", "yes")
    res = await asyncio.to_thread(
        hithink.fetch_stock_news_bundle, code,
        news_offset=news_offset, notice_ctime=notice_ctime, classify=classify, force=force,
    )
    if not res.get("available") and news_offset == "first" and notice_ctime == "0":
        fb = await asyncio.to_thread(sync.fetch_stock_news_fallback, code, force=force)
        if fb.get("available"):
            res = fb
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


async def api_news_notice_detail(request):
    """单条公告的 AI 结构化解读。"""
    seq = str(request.query_params.get("seq", "")).strip()
    res = await asyncio.to_thread(hithink.fetch_notice_detail, seq)
    return JSONResponse(res, headers={"Cache-Control": "no-store"})


async def api_system_backup(request):
    """一键导出个人数据备份（自选股、模拟交易账本与配置，默认脱敏推送密钥）。"""
    include_secrets = str(request.query_params.get("include_secrets", "0")).strip().lower() in ("1", "true", "yes")
    payload = await asyncio.to_thread(system_ops.export_user_backup, include_secrets=include_secrets)
    tag = date.today().strftime("%Y%m%d")
    raw = json.dumps(payload, ensure_ascii=False, indent=2).encode("utf-8")
    return Response(
        content=raw,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="klineradar_backup_{tag}.json"'},
    )


async def api_system_restore(request):
    """校验并在锁保护下原子恢复个人数据备份。"""
    body, err = await _read_json_dict(request, max_bytes=10 * 1024 * 1024)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])

    def _restore():
        global _WATCHLIST_VER
        mgr = paper_trader.get_manager()
        with mgr._lock, _WATCHLIST_LOCK:
            res = system_ops.restore_user_backup(body)
            _WATCHLIST_VER += 1
            with _KLINE_RESP_LOCK:
                _KLINE_RESP_CACHE.clear()
            mgr._last_picks = mgr._picks_key = None
            mgr._last_tail_picks = None
            mgr._confirm_streaks.clear()
            mgr._configuration_revision += 1
            mgr._trade_metrics_cache = (None, {})
            return res

    try:
        res = await asyncio.to_thread(_restore)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse(res)


async def api_system_prune_cache(request):
    """清理过期可重建缓存表并压缩 SQLite 空间（不动日线、自选股与模拟账本）。"""
    body, err = await _read_json_dict(request, max_bytes=4096)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    keep_days = body.get("keep_days", 30)
    if isinstance(keep_days, bool) or not isinstance(keep_days, int) or not (1 <= keep_days <= 365):
        return JSONResponse({"error": "keep_days 需为 1–365 的整数"}, status_code=400)
    res = await asyncio.to_thread(system_ops.prune_expired_cache, keep_days=keep_days, vacuum=True)
    return JSONResponse(res)


def _desk_mgr(request):
    desk_id = str(request.path_params.get("desk_id") or "").strip().lower()
    if desk_id not in board_trader.VALID_DESKS:
        return None, JSONResponse({"error": "不支持的子交易台（仅支持 board / tail / leader）"}, status_code=400)
    return board_trader.get_manager(desk_id), None


async def api_desk_state(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    live = request.query_params.get("live", "1") != "0"
    data = await asyncio.to_thread(mgr.get_state, live, async_leader=True)
    return JSONResponse(data)


async def api_desk_config(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    body, berr = await _read_json_dict(request, max_bytes=16_384)
    if berr:
        return JSONResponse({"error": berr[0]}, status_code=berr[1])
    for bk in (
        "enabled", "skip_one_word", "exclude_st", "exclude_gem_star", "use_drawing_filter",
        "prewarn_enabled", "require_sector_assist",
        "ma5_exit_enabled", "use_core_leaders", "use_capacity_leaders",
        "use_trend_midcaps", "use_memory_leaders", "only_mainline_trend", "pause_on_ice_phase",
        "trend_only_on_divergence", "require_vwap_above",
    ):
        if bk in body and not isinstance(body[bk], bool):
            return JSONResponse({"error": f"{bk} 参数必须为布尔值"}, status_code=400)
    try:
        cfg = await asyncio.to_thread(mgr.configure, body)
    except RuntimeError as exc:
        return JSONResponse({"error": str(exc)}, status_code=503)
    await asyncio.to_thread(mgr.wake)
    state = await asyncio.to_thread(mgr.get_state, False)
    return JSONResponse({"ok": True, "config": cfg, "state": state})


async def api_desk_picks(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    cands = await asyncio.to_thread(mgr.refresh_candidates)
    payload = {"ok": True, "candidates": cands}
    if mgr.desk_id == "leader":
        payload["sentiment"] = dict(mgr._last_leader_sentiment)
        payload["leader_issue"] = mgr._leader_issue
        payload["watch_candidates"] = list(mgr._cached_leader_watch)
    return JSONResponse(payload)


async def api_desk_run(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    res = await asyncio.to_thread(mgr.run_cycle, True)
    state = await asyncio.to_thread(mgr.get_state, True)
    return JSONResponse({"ok": True, "result": res, "state": state})


async def api_desk_buy(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    body, berr = await _read_json_dict(request, max_bytes=8_192)
    if berr:
        return JSONResponse({"error": berr[0]}, status_code=berr[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    name = _clean_text(body.get("name"), 40)
    strategy = _clean_text(body.get("strategy"), 60)
    reason = _clean_text(body.get("reason"), 200)
    score = body.get("score")
    if score is not None and (isinstance(score, bool) or not isinstance(score, (int, float)) or not math.isfinite(score)):
        score = None
    ok, msg = await asyncio.to_thread(mgr.manual_buy, code, name, score, strategy, reason, candidate_only=True)
    state = await asyncio.to_thread(mgr.get_state, True)
    return JSONResponse({"ok": ok, "message": msg, "state": state}, status_code=200 if ok else 400)


async def api_desk_sell(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    body, berr = await _read_json_dict(request, max_bytes=4_096)
    if berr:
        return JSONResponse({"error": berr[0]}, status_code=berr[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    reason = _clean_text(body.get("reason"), 120) or "手动一键卖出"
    ok, msg = await asyncio.to_thread(mgr.manual_sell, code, reason)
    state = await asyncio.to_thread(mgr.get_state, True)
    return JSONResponse({"ok": ok, "message": msg, "state": state}, status_code=200 if ok else 400)


async def api_desk_reset(request):
    mgr, err = _desk_mgr(request)
    if err:
        return err
    body, berr = await _read_json_dict(request, max_bytes=4_096)
    if berr:
        return JSONResponse({"error": berr[0]}, status_code=berr[1])
    init_c = body.get("initial_cash")
    if init_c is not None and (isinstance(init_c, bool) or not isinstance(init_c, (int, float)) or not math.isfinite(init_c)):
        return JSONResponse({"error": "initial_cash 必须为有效数字"}, status_code=400)
    await asyncio.to_thread(mgr.reset_account, init_c)
    state = await asyncio.to_thread(mgr.get_state, False)
    return JSONResponse({"ok": True, "state": state})


async def api_paper_buy(request):
    body, err = await _read_json_dict(request, max_bytes=16_384)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    ok, msg = await asyncio.to_thread(
        paper_trader.get_manager().manual_buy,
        code,
        _clean_text(body.get("name"), 40),
        _clean_text(body.get("strategy"), 40) or "精选好票",
        _clean_text(body.get("reason"), 200),
        body.get("stop_loss"),
        body.get("take_profit"),
        body.get("score"),
        _clean_text(body.get("draw_note"), 120),
    )
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, True)
    return JSONResponse({"ok": True, "message": msg, "state": state})


async def api_paper_sell(request):
    body, err = await _read_json_dict(request, max_bytes=8_192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码格式无效"}, status_code=400)
    reason = _clean_text(body.get("reason"), 120) or "手动一键模拟卖出"
    ok, msg = await asyncio.to_thread(paper_trader.get_manager().manual_sell, code, reason)
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, True)
    return JSONResponse({"ok": True, "message": msg, "state": state})


async def api_paper_adjust_position(request):
    body, err = await _read_json_dict(request, max_bytes=8_192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    code = str(body.get("code") or "").strip()
    if not _valid_code(code):
        return JSONResponse({"error": "股票代码无效"}, status_code=400)
    real_price, p_err = _parse_finite_float(body.get("price"), None, 0.0001, 100000.0, "price")
    if p_err or real_price is None:
        return JSONResponse({"error": p_err or "请输入有效的实际成交价"}, status_code=400)
    raw_shares = body.get("shares")
    real_shares = None
    if raw_shares is not None and raw_shares != "":
        real_shares, s_err = _parse_bounded_int(raw_shares, None, 1, 100_000_000, "shares", clamp=False)
        if s_err:
            return JSONResponse({"error": s_err}, status_code=400)
    ok, msg = await asyncio.to_thread(paper_trader.get_manager().adjust_position_price, code, real_price, real_shares)
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, True)
    return JSONResponse({"ok": True, "message": msg, "state": state})


async def api_paper_reset(request):
    body, err = await _read_json_dict(request, max_bytes=8_192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    init_cash = None
    if "initial_cash" in body and body["initial_cash"] is not None:
        v = _clean_num(body["initial_cash"])
        if v is None or v < 10000 or v > 1e8:
            return JSONResponse({"error": "初始资金需在 1 万至 1 亿之间"}, status_code=400)
        init_cash = v
    await asyncio.to_thread(paper_trader.get_manager().reset_account, init_cash)
    state = await asyncio.to_thread(paper_trader.get_manager().get_state, False)
    return JSONResponse({"ok": True, "state": state})


async def api_paper_backtest(request):
    global _PAPER_BACKTEST_JOB
    body, err = await _read_json_dict(request, max_bytes=16_384)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    days, d_err = _parse_bounded_int(body.get("days"), 60, 10, 250, "days")
    if d_err:
        return JSONResponse({"error": d_err}, status_code=400)
    cfg = await asyncio.to_thread(paper_trader.get_config)
    key = (days, json.dumps(cfg, sort_keys=True))
    job = _PAPER_BACKTEST_JOB
    if job is not None and not job[1].done():
        if job[0] != key:
            return JSONResponse({"error": "另一组参数的历史回放正在运行，请等待完成后再试"},
                                status_code=429, headers={"Retry-After": "2"})
        task = job[1]
    else:
        def _run():
            try:
                return paper_trader.run_backtest(days, cfg)
            finally:
                _SCREEN_SEM.release()

        async def _queued():
            # Keep the shared capacity limit; waiting/reconnecting must not occupy extra slots.
            while not _SCREEN_SEM.acquire(blocking=False):
                await asyncio.sleep(.25)
            try:
                worker = asyncio.create_task(asyncio.to_thread(_run))
            except BaseException:
                _SCREEN_SEM.release()
                raise
            worker.add_done_callback(lambda t: None if t.cancelled() else t.exception())
            return await asyncio.shield(worker)

        def _finished(done):
            global _PAPER_BACKTEST_JOB
            if _PAPER_BACKTEST_JOB is not None and _PAPER_BACKTEST_JOB[1] is done:
                _PAPER_BACKTEST_JOB = None
            if not done.cancelled():
                done.exception()

        task = asyncio.create_task(_queued())
        _PAPER_BACKTEST_JOB = (key, task)
        task.add_done_callback(_finished)
    try:
        res = await asyncio.shield(task)
    except ValueError as exc:
        return JSONResponse({"error": str(exc)}, status_code=400)
    return JSONResponse({"ok": True, **res})


async def api_paper_notify_test(request):
    body, err = await _read_json_dict(request, max_bytes=8_192)
    if err:
        return JSONResponse({"error": err[0]}, status_code=err[1])
    cfg = await asyncio.to_thread(paper_trader.get_config)
    if body.get("notify_channel") not in (None, ""):
        channel = str(body["notify_channel"]).strip().lower()
        if channel not in paper_trader.VALID_NOTIFY_CHANNELS:
            return JSONResponse({"error": "不支持的推送通道"}, status_code=400)
        cfg["notify_channel"] = channel
    if isinstance(body.get("notify_token"), str) and body["notify_token"].strip() and not body["notify_token"].strip().startswith("••••"):
        cfg["notify_token"] = body["notify_token"].strip()
    if isinstance(body.get("notify_secret"), str) and body["notify_secret"].strip() and not body["notify_secret"].strip().startswith("••••"):
        cfg["notify_secret"] = body["notify_secret"].strip()[:128]
    if cfg.get("notify_channel") == "serverchan":
        tok = str(cfg.get("notify_token") or "").strip()
        if tok and not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", tok):
            return JSONResponse({"error": "Server酱 SendKey 格式无效"}, status_code=400)
    now_s = datetime.now(sync._CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    ok, msg = await asyncio.to_thread(
        paper_trader.send_wechat_notify,
        "【KLineRadar】模拟买卖推送连通测试",
        paper_trader.format_notify_test(cfg, now_s),
        cfg,
    )
    if not ok:
        return JSONResponse({"error": msg}, status_code=400)
    return JSONResponse({"ok": True, "message": msg})


async def _handle_unexpected_error(_request, exc):
    print(f"[web_server] unhandled error: {exc}", file=sys.stderr)
    return JSONResponse({"error": "服务器内部错误，请稍后重试"}, status_code=500)


_GZIP_FAST = [Middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)]
_GZIP_STATIC = [Middleware(GZipMiddleware, minimum_size=1024, compresslevel=6)]

routes = [
    Route("/", api_index, middleware=_GZIP_STATIC),
    Route("/login", api_access_page),
    Route("/api/access/login", api_access_login, methods=["POST"]),
    Route("/api/access/logout", api_access_logout, methods=["POST"]),
    Route("/api/access/session", api_access_session),
    Route("/api/health", api_health),
    Route("/api/capabilities", api_capabilities),
    Route("/api/bootstrap", api_bootstrap, middleware=_GZIP_FAST),
    Route("/api/search", api_search),
    Route("/api/screen", api_screen, methods=["POST"], middleware=_GZIP_FAST),
    Route("/api/screen/stream", api_screen_stream, methods=["POST"]),
    Route("/api/kline/{code:path}", api_kline, middleware=_GZIP_FAST),
    Route("/api/fiveday/{code:path}", api_fiveday, middleware=_GZIP_FAST),
    Route("/api/intraday/mini", api_intraday_mini, methods=["POST"], middleware=_GZIP_FAST),
    Route("/api/intraday/{code:path}", api_intraday, middleware=_GZIP_FAST),
    Route("/api/orderbook/{code:path}", api_orderbook, middleware=_GZIP_FAST),
    Route("/api/profile/{code:path}", api_profile),
    Route("/api/diagnosis/{code:path}", api_diagnosis),
    Route("/api/hot", api_hot, middleware=_GZIP_FAST),
    Route("/api/hot/plate", api_hot_plate, middleware=_GZIP_FAST),
    Route("/api/review/{kind}", api_review, middleware=_GZIP_FAST),
    Route("/api/auction", api_auction, middleware=_GZIP_FAST),
    Route("/api/auction/stats", api_auction_stats),
    Route("/api/leaders", api_leaders, middleware=_GZIP_FAST),
    Route("/api/leaders/evidence", api_leader_evidence),
    Route("/api/market/flow", api_market_flow, middleware=_GZIP_FAST),
    Route("/api/market/hotmap", api_market_hotmap, middleware=_GZIP_FAST),
    Route("/api/market/stock-flow/{code:path}", api_stock_flow, middleware=_GZIP_FAST),
    Route("/api/index", api_market_index),
    Route("/api/watchlist", api_watchlist_list, methods=["GET"]),
    Route("/api/watchlist", api_watchlist_add, methods=["POST"]),
    Route("/api/watchlist/{code:path}", api_watchlist_delete, methods=["DELETE"]),
    Route("/api/sync/start", api_sync_start, methods=["POST"]),
    Route("/api/sync/status", api_sync_status, methods=["GET"]),
    Route("/api/sync/config", api_sync_config, methods=["POST"]),
    Route("/api/radar/status", api_radar_status, methods=["GET"]),
    Route("/api/radar/stats", api_radar_stats, methods=["GET"]),
    Route("/api/radar/config", api_radar_config, methods=["POST"]),
    Route("/api/radar/feishu/test", api_radar_feishu_test, methods=["POST"]),
    Route("/api/radar/clear", api_radar_clear, methods=["POST"]),
    Route("/api/paper/state", api_paper_state, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/paper/config", api_paper_config, methods=["POST"]),
    Route("/api/paper/picks", api_paper_picks, methods=["POST"]),
    Route("/api/paper/run", api_paper_run, methods=["POST"]),
    Route("/api/paper/buy", api_paper_buy, methods=["POST"]),
    Route("/api/paper/sell", api_paper_sell, methods=["POST"]),
    Route("/api/paper/position/adjust", api_paper_adjust_position, methods=["POST"]),
    Route("/api/paper/reset", api_paper_reset, methods=["POST"]),
    Route("/api/paper/backtest", api_paper_backtest, methods=["POST"]),
    Route("/api/paper/notify/test", api_paper_notify_test, methods=["POST"]),
    Route("/api/system/health", api_system_health, methods=["GET"]),
    Route("/api/system/hithink", api_system_hithink_get, methods=["GET"]),
    Route("/api/system/hithink", api_system_hithink_post, methods=["POST"]),
    Route("/api/system/hithink/test", api_system_hithink_test, methods=["POST"]),
    Route("/api/arbitrage/tail-buy", api_arbitrage_tail_buy, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/arbitrage/cbond", api_arbitrage_cbond, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/news/topics", api_news_topics, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/news/flash", api_news_flash, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/news/article", api_news_article, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/news/stock", api_news_stock, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/news/notice-detail", api_news_notice_detail, methods=["GET"]),
    Route("/api/system/backup", api_system_backup, methods=["GET"]),
    Route("/api/system/restore", api_system_restore, methods=["POST"]),
    Route("/api/system/prune-cache", api_system_prune_cache, methods=["POST"]),
    Route("/api/desk/{desk_id}/state", api_desk_state, methods=["GET"], middleware=_GZIP_FAST),
    Route("/api/desk/{desk_id}/config", api_desk_config, methods=["POST"]),
    Route("/api/desk/{desk_id}/picks", api_desk_picks, methods=["POST"]),
    Route("/api/desk/{desk_id}/run", api_desk_run, methods=["POST"]),
    Route("/api/desk/{desk_id}/buy", api_desk_buy, methods=["POST"]),
    Route("/api/desk/{desk_id}/sell", api_desk_sell, methods=["POST"]),
    Route("/api/desk/{desk_id}/reset", api_desk_reset, methods=["POST"]),
    Route("/api/export", api_export, methods=["POST"]),
    Mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static",
          middleware=_GZIP_STATIC),
]

class _SecurityMiddleware:
    """纯 ASGI 安全中间件：跨站 CSRF 拦截 + 安全响应头（兼容流式 NDJSON 零缓冲）。"""

    _SEC_HEADERS = [
        (b"x-content-type-options", b"nosniff"),
        (b"x-frame-options", b"DENY"),
        (b"referrer-policy", b"no-referrer"),
        (b"content-security-policy", _CSP_HEADER.encode("latin1")),
    ]

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def _send_with_headers(message):
            if message["type"] == "http.response.start":
                raw_hdrs = list(message.get("headers", []))
                present = {k.lower() for k, _ in raw_hdrs}
                for hk, hv in self._SEC_HEADERS:
                    if hk not in present:
                        raw_hdrs.append((hk, hv))
                req_path = scope.get("path", "")
                if req_path.startswith("/api/") and b"cache-control" not in present:
                    raw_hdrs.append((b"cache-control", b"no-store"))
                elif req_path.startswith("/static/") and b"cache-control" not in present:
                    qs = scope.get("query_string", b"")
                    if b"v=" in qs or "lightweight-charts" in req_path or "/vendor/" in req_path:
                        raw_hdrs.append((b"cache-control", b"public, max-age=31536000, immutable"))
                message = {**message, "headers": raw_hdrs}
            await send(message)

        async def _reject(message, status):
            await JSONResponse({"error": message}, status_code=status)(scope, receive, _send_with_headers)

        headers = scope.get("headers", [])
        hdrs = {k.lower(): v.decode("latin1").strip() for k, v in headers}
        if sum(k.lower() == b"host" for k, _ in headers) != 1:
            await _reject("无效的 Host 请求头", 400)
            return
        if any(sum(k.lower() == key for k, _ in headers) > 1
               for key in (b"origin", b"sec-fetch-site", b"authorization", b"content-type")):
            await _reject("检测到重复的安全请求头", 400)
            return
        try:
            host_url = urlparse("//" + hdrs.get(b"host", ""))
            hostname = (host_url.hostname or "").rstrip(".").lower()
            # Some local tunnels terminate TLS without forwarding its scheme.
            # Trust only the configured HTTPS authority arriving over loopback.
            server_host = str((scope.get("server") or ("", 0))[0]).lower()
            if (_REMOTE_HTTPS_AUTHORITY is not None and server_host in ("127.0.0.1", "::1") and
                    (hostname, host_url.port or 443) == _REMOTE_HTTPS_AUTHORITY):
                scope = dict(scope, scheme="https")
            default_port = 443 if scope.get("scheme") == "https" else 80
            host_port = host_url.port if host_url.port is not None else default_port
            if not hostname or host_port == 0 or host_url.username is not None or host_url.password is not None or host_url.path or host_url.query or host_url.fragment:
                raise ValueError("invalid host")
        except ValueError:
            await _reject("无效的 Host 请求头", 400)
            return
        local_host = str((scope.get("server") or ("", 0))[0]).rstrip(".").lower()
        allowed = _ALLOWED_HOSTS | {"localhost", "127.0.0.1", "::1", local_host}
        if hostname not in allowed:
            await _reject("未授权的访问主机，请通过本机或已配置的地址访问", 400)
            return

        method = scope.get("method", "GET").upper()
        # Bundled assets must keep their MIME types after a session expires.
        # Pages and data APIs still require login; launcher probes remain public.
        path = scope.get("path", "")
        client_ip = ((scope.get("client") or ("", 0))[0] or "unknown")
        is_loopback_probe = client_ip in ("127.0.0.1", "::1") and not hdrs.get(b"x-forwarded-for")
        public_read = method in ("GET", "HEAD") and (
            path.startswith("/static/") and path.endswith((".css", ".js"))
            or path in ("/api/health", "/login")
            or (path == "/api/capabilities" and is_loopback_probe))
        login_request = method == "POST" and path == "/api/access/login"
        if _REMOTE_AUTH_DIGEST is not None and not (public_read or login_request):
            token = Request(scope).cookies.get("kline_access", "")
            session_ok = False
            if re.fullmatch(r"[0-9]{10,12}\.[0-9a-f]{64}", token):
                expires, signature = token.split(".")
                remaining = int(expires) - int(time.time())
                session_ok = (0 < remaining <= _REMOTE_SESSION_SECONDS and hmac.compare_digest(
                    signature, _remote_session_signature(expires, hostname, host_port)))
            scheme, _, token = hdrs.get(b"authorization", "").partition(" ")
            credential_digest = b""
            if not session_ok and scheme.lower() == "basic" and token and len(token) <= 512:
                if _login_rate_limited(client_ip):
                    response = JSONResponse({"error": "登录尝试过于频繁，请 1 分钟后再试"}, status_code=429,
                                            headers={"Cache-Control": "no-store"})
                    await response(scope, receive, _send_with_headers)
                    return
                try:
                    decoded = base64.b64decode(token, validate=True).decode("utf-8")
                    if ":" in decoded:
                        u, pw = decoded.split(":", 1)
                        credential_digest = hashlib.sha256(f"{u.strip()}:{pw.strip()}".encode("utf-8")).digest()
                except (ValueError, UnicodeDecodeError, binascii.Error):
                    pass
            if not session_ok and not hmac.compare_digest(credential_digest, _REMOTE_AUTH_DIGEST):
                if scheme.lower() == "basic":
                    _record_login_failure(client_ip)
                response = (RedirectResponse("/login", status_code=303, headers={"Cache-Control": "no-store"})
                            if method in ("GET", "HEAD") and not path.startswith(("/api/", "/static/"))
                            else JSONResponse({"error": "请先登录交易终端"}, status_code=401,
                                              headers={"Cache-Control": "no-store"}))
                await response(scope, receive, _send_with_headers)
                return
        is_mutating = method in ("POST", "PUT", "PATCH", "DELETE")
        if scope.get("path", "").startswith("/api/") or is_mutating:
            sfs = hdrs.get(b"sec-fetch-site", "").lower()
            if sfs and sfs not in ("same-origin", "none"):
                await _reject("拒绝跨站或同站异端口请求", 403)
                return
            if is_mutating and sfs == "none":
                await _reject("拒绝非页面同源变更请求", 403)
                return
            if is_mutating:
                ct = hdrs.get(b"content-type", "")
                if ct and ct.split(";", 1)[0].strip().lower() != "application/json":
                    await _reject("变更请求仅接受 application/json", 415)
                    return
            origin = hdrs.get(b"origin", "")
            if origin:
                try:
                    parsed = urlparse(origin)
                    origin_default = 443 if parsed.scheme == "https" else 80
                    origin_port = parsed.port if parsed.port is not None else origin_default
                    same_origin = (parsed.scheme == scope.get("scheme") and
                                   (parsed.hostname or "").rstrip(".").lower() == hostname and
                                   origin_port != 0 and origin_port == host_port and
                                   parsed.username is None and parsed.password is None and
                                   not parsed.path and not parsed.query and not parsed.fragment)
                except ValueError:
                    same_origin = False
                if not same_origin:
                    await _reject("拒绝异源请求", 403)
                    return

        await self.app(scope, receive, _send_with_headers)


web_app = Starlette(
    routes=routes,
    middleware=[Middleware(_SecurityMiddleware)],
    exception_handlers={500: _handle_unexpected_error},
)


def _ensure_utf8_stdio():
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            try:
                stream.reconfigure(encoding="utf-8", errors="replace")
            except Exception:
                pass


def _parse_allowed_hosts(value):
    hosts = set()
    for raw in value.split(","):
        host = raw.strip().lower().rstrip(".").strip("[]")
        if not host:
            continue
        try:
            ipaddress.ip_address(host)
        except ValueError:
            if len(host) > 253 or not all(re.fullmatch(r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", part) for part in host.split(".")):
                raise argparse.ArgumentTypeError("allowed-hosts 仅接受逗号分隔的域名/IP，不支持端口或通配符")
        hosts.add(host)
    return hosts


def _saved_allowed_hosts():
    try:
        return _parse_allowed_hosts(_ALLOWED_HOSTS_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return set()


def _saved_remote_access():
    try:
        config = json.loads(_REMOTE_AUTH_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    digest = config.get("credential_sha256") if isinstance(config, dict) else None
    if not isinstance(digest, str) or not re.fullmatch(r"[0-9a-f]{64}", digest):
        raise ValueError("远程登录配置无效，请重新生成至少 24 字节的随机访问口令")
    authority = None
    origin = config.get("public_origin")
    if origin is not None:
        try:
            parsed = urlparse(origin)
            hostname = (parsed.hostname or "").rstrip(".").lower()
            if (parsed.scheme != "https" or not hostname or parsed.username is not None or
                    parsed.password is not None or parsed.path or parsed.params or parsed.query or parsed.fragment or
                    parsed.port == 0):
                raise ValueError("invalid origin")
            _parse_allowed_hosts(hostname)
            authority = (hostname, parsed.port or 443)
        except (TypeError, AttributeError, ValueError, argparse.ArgumentTypeError) as exc:
            raise ValueError("远程访问地址必须是完整的 HTTPS 来源地址，不含路径或账号") from exc
    # The credential is a generated high-entropy token, never a user-chosen password.
    return bytes.fromhex(digest), authority


def run_server(host="127.0.0.1", port=8506, open_browser=False, allowed_hosts=None, log_config=uvicorn.config.LOGGING_CONFIG):
    global _ALLOWED_HOSTS, _REMOTE_AUTH_DIGEST, _REMOTE_HTTPS_AUTHORITY
    _ALLOWED_HOSTS = _saved_allowed_hosts() if allowed_hosts is None else set(allowed_hosts)
    _REMOTE_AUTH_DIGEST, _REMOTE_HTTPS_AUTHORITY = _saved_remote_access()
    _ensure_utf8_stdio()
    # Acquire the real listening port before any scheduler or trader can run.
    with socket.socket(socket.AF_INET6 if ":" in host else socket.AF_INET, socket.SOCK_STREAM) as listener:
        if sys.platform == "win32":
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        else:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            listener.bind((host, port))
        except OSError as exc:
            if exc.errno != errno.EADDRINUSE and getattr(exc, "winerror", None) != 10048:
                raise
            if host in ("127.0.0.1", "localhost", "0.0.0.0") and wait_for_instance(port) == "ours":
                if open_browser:
                    webbrowser.open(f"http://127.0.0.1:{port}")
                return
            raise RuntimeError(f"端口 {port} 已被占用，未能确认后台服务，请稍后重试。") from exc
        listener.listen(socket.SOMAXCONN)
        listener.setblocking(False)
        db._init_cache()
        sync.get_sync_manager_singleton()
        sync.get_radar_singleton().apply_saved_autostart()
        paper_trader.get_manager().ensure_background()
        for _did in board_trader.VALID_DESKS:
            board_trader.get_manager(_did).ensure_background()
        def _startup_warm():
            engine.warm_market_cache()
            try:
                arbitrage.warm_caches()
            except Exception:
                logging.warning("启动预热套利缓存失败", exc_info=True)
            try:
                system_ops.auto_backup_personal_data(overwrite_today=False)
            except Exception:
                logging.warning("启动自动备份个人数据失败", exc_info=True)

        warm_timer = threading.Timer(1.5, _startup_warm)
        warm_timer.daemon = True
        warm_timer.start()
        if open_browser:
            open_timer = threading.Timer(1.0, lambda: webbrowser.open(f"http://127.0.0.1:{port}"))
            open_timer.daemon = True
            open_timer.start()
        config = uvicorn.Config(web_app, host=host, port=port, log_level="warning", limit_concurrency=64,
            forwarded_allow_ips="127.0.0.1,::1", h11_max_incomplete_event_size=16384, log_config=log_config)
        uvicorn.Server(config).run(sockets=[listener])


if __name__ == "__main__":
    _ensure_utf8_stdio()
    parser = argparse.ArgumentParser(description="KLineRadar Native Web Server")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（如需局域网手机访问可传 0.0.0.0）")
    parser.add_argument("--port", type=int, default=8506)
    parser.add_argument("--open", action="store_true", help="自动打开浏览器")
    parser.add_argument("--allowed-hosts", type=_parse_allowed_hosts, default=None, help="显式允许的反向代理域名或别名，逗号分隔，不含协议/端口；默认读取 .runtime/allowed-hosts.txt")
    args = parser.parse_args()
    print(f"KLineRadar running at http://localhost:{args.port}")
    run_server(host=args.host, port=args.port, open_browser=args.open, allowed_hosts=args.allowed_hosts)
