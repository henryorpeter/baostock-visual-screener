"""全市场行情同步引擎：交易日预检、批量截面日更、历史并发回补与收盘自动调度。"""
from collections import OrderedDict, deque
from bisect import bisect_left
from concurrent.futures import FIRST_COMPLETED, Future, ThreadPoolExecutor, as_completed, wait
from datetime import date, datetime, timedelta, timezone
import base64
import email.utils
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
import hashlib
import hmac
import json
import logging
import math
import re
import socket
import sqlite3
from statistics import median
import threading
import time
import urllib.parse
import urllib.request
import uuid
import requests
from requests.adapters import HTTPAdapter

try:
    import baostock as bs
except ImportError:
    bs = None
import numpy as np
import pandas as pd

import db
import hithink
import leader_signals as ls
import system_ops


BAOSTOCK_AVAILABLE = None
_BAOSTOCK_RETRY_AFTER = 0.0
_BAOSTOCK_COOLDOWN = 600.0
SYNC_LOCK = threading.Lock()
_BAOSTOCK_LOCK = threading.Lock()
_THREAD_LOCAL = threading.local()
_CHINA_TZ = timezone(timedelta(hours=8))


_BAOSTOCK_BACKFILL_TIMEOUT = 25.0


def _baostock_allowed():
    """允许探活兜底源；偶发故障 10 分钟后自动恢复重试，测试手动置 False 时保持禁用。"""
    if bs is None:
        return False
    if BAOSTOCK_AVAILABLE is not False:
        return True
    return _BAOSTOCK_RETRY_AFTER > 0.0 and time.monotonic() >= _BAOSTOCK_RETRY_AFTER


def _mark_baostock_down():
    global BAOSTOCK_AVAILABLE, _BAOSTOCK_RETRY_AFTER
    BAOSTOCK_AVAILABLE = False
    _BAOSTOCK_RETRY_AFTER = time.monotonic() + _BAOSTOCK_COOLDOWN


def _http_session():
    """Domestic A-share endpoints connect directly by default so toggling a VPN never breaks quotes."""
    session = getattr(_THREAD_LOCAL, "http_session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = False
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        _THREAD_LOCAL.http_session = session
    return session


_PROXY_DEAD_UNTIL = 0.0


def _proxy_http_session():
    session = getattr(_THREAD_LOCAL, "proxy_http_session", None)
    if session is None:
        session = requests.Session()
        session.trust_env = True
        adapter = HTTPAdapter(pool_connections=8, pool_maxsize=8)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        _THREAD_LOCAL.proxy_http_session = session
    return session


_IO_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="batch-io")


def _tx_vol_mult(symbol):
    """科创板(688/689)成交量单位已是股，其余沪深板块为手(×100转股)。"""
    return 1.0 if str(symbol).startswith(("688", "689")) else 100.0


def _market_phase(now):
    """Short-lived results must still expire when the auction or trading session changes."""
    hm = now.strftime("%H:%M")
    return now.date(), sum(hm >= edge for edge in ("09:15", "09:25", "09:30", "11:31", "13:00", "15:00"))


_REAL_DATETIME = datetime
_CLOCK_SKEW_LOCK = threading.Lock()
_CLOCK_SKEW_SEC = 0.0
_CLOCK_SKEW_UNTIL = 0.0


def _quote_now():
    now = datetime.now(_CHINA_TZ)
    if datetime is _REAL_DATETIME and _CLOCK_SKEW_SEC and time.monotonic() < _CLOCK_SKEW_UNTIL:
        return now + timedelta(seconds=_CLOCK_SKEW_SEC)
    return now


def _update_clock_skew(date_header, elapsed=0.0):
    """Calibrate sub-15s PC-vs-exchange clock drift from fast Tencent HTTP Date responses with EMA smoothing."""
    global _CLOCK_SKEW_SEC, _CLOCK_SKEW_UNTIL
    if not date_header or not 0 <= elapsed <= 1.0:
        return
    try:
        server = email.utils.parsedate_to_datetime(date_header)
        if server.tzinfo is None:
            return
        diff = (server - datetime.now(_CHINA_TZ)).total_seconds() + .5
    except (TypeError, ValueError, OverflowError):
        return
    if abs(diff) > 15:  # A cached HTTP Date must not skew the whole process.
        return
    target = diff if abs(diff) > 1 else 0.
    with _CLOCK_SKEW_LOCK:
        now = time.monotonic()
        if now < _CLOCK_SKEW_UNTIL:
            target = .7 * _CLOCK_SKEW_SEC + .3 * target
        _CLOCK_SKEW_SEC = round(target, 3)
        _CLOCK_SKEW_UNTIL = now + 120.


def _quote_stamp(raw, now=None):
    """Parse the provider timestamp without inventing a date or accepting future data."""
    if not isinstance(raw, str) or len(raw) != 14 or not raw.isascii() or not raw.isdigit():
        return None
    try:
        stamp = datetime(int(raw[:4]), int(raw[4:6]), int(raw[6:8]),
                         int(raw[8:10]), int(raw[10:12]), int(raw[12:]), tzinfo=_CHINA_TZ)
    except ValueError:
        return None
    current = now if now is not None else _quote_now()
    current = current.replace(tzinfo=_CHINA_TZ) if current.tzinfo is None else current.astimezone(_CHINA_TZ)
    return stamp if stamp <= current else None


def _quote_time_status(stamp, expected_date=None, now=None):
    """Classify an observed provider timestamp; the fetch time is never a quote time."""
    if stamp is None:
        return "invalid"
    now = now or _quote_now()
    now = now.replace(tzinfo=_CHINA_TZ) if now.tzinfo is None else now.astimezone(_CHINA_TZ)
    day, hm = stamp.date().isoformat(), stamp.strftime("%H:%M")
    if expected_date and day != expected_date:
        return "date_mismatch"
    today, now_hm = now.date().isoformat(), now.strftime("%H:%M")
    in_lunch = (day == today and "11:30" < now_hm < "13:00")
    if stamp > now or ("11:30" < hm < "13:00" and not in_lunch):
        return "invalid"
    if day == today and ("09:30" <= now_hm <= "11:30" or "13:00" <= now_hm < "15:00"):
        return "live" if hm >= "09:30" and 0 <= (now - stamp).total_seconds() <= 90 else "stale"
    if day < today or now_hm >= "15:00":
        return "snapshot" if hm >= "15:00" else "stale"
    if in_lunch:
        return "snapshot" if "11:29" <= hm < "13:00" else "stale"
    return "stale"


def _is_auction_quote(stamp, now):
    return bool(stamp and now.weekday() < 5 and stamp.date() == now.date() and stamp <= now
                and "09:15" <= now.strftime("%H:%M") < "09:30"
                and "09:15" <= stamp.strftime("%H:%M") < "09:30"
                and ((now - stamp).total_seconds() <= 90 or stamp.strftime("%H:%M") >= "09:25"))


def _snapshot_quote_metadata(snap, expected_date, now=None):
    if not snap:
        return {"quote_date": "", "quote_asof": "", "quote_ts": "", "quote_status": "unavailable"}
    raw_ts = snap.get("quote_ts", "")
    stamp = _quote_stamp(raw_ts, now=now)
    status = _quote_time_status(stamp, expected_date, now=now) if expected_date else "unavailable"
    if stamp and stamp.date().isoformat() != snap.get("date"):
        status = "date_mismatch"
    price, previous, pct = (_num_or_none(snap.get(key), 4) for key in ("close", "prev_close", "pctChg"))
    if (snap.get("is_delisted") or price is None or previous is None or pct is None
            or price <= 0 or previous <= 0 or abs((price / previous - 1) * 100 - pct) > .06):
        status = "invalid"
    return {"quote_date": stamp.date().isoformat() if stamp else "",
            "quote_asof": stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else "",
            "quote_ts": raw_ts if stamp else "", "quote_status": status}


def _em_quote_metadata(row):
    """EastMoney f124 is the provider's Unix quote timestamp, not our fetch time."""
    try:
        epoch = float(row.get("f124"))
        stamp = datetime.fromtimestamp(epoch, _CHINA_TZ)
        now = _quote_now()
        # EastMoney's quote feeder (f124) regularly leads local/HTTP clocks by 1-5s; keep frozen test clocks strict.
        if datetime is _REAL_DATETIME and 0 < (stamp - now).total_seconds() <= 5:
            now = stamp
        if not math.isfinite(epoch) or stamp > now:
            raise ValueError()
    except (TypeError, ValueError, OverflowError, OSError):
        return {"trade_date": "", "quote_asof": "", "quote_status": "unavailable"}
    return {"trade_date": stamp.date().isoformat(), "quote_asof": stamp.strftime("%Y-%m-%d %H:%M:%S"),
            "quote_status": _quote_time_status(stamp, now=now)}


def _qt_price_limits(fields):
    """腾讯的 -1/-1 也用于无涨跌幅限制的交易日，不是退市标志。"""
    if len(fields) > 40 and str(fields[40]).strip() == "D":
        return None, None, False
    upper = _num_or_none(fields[47], 2) if len(fields) > 47 else None
    lower = _num_or_none(fields[48], 2) if len(fields) > 48 else None
    no_price_limit = upper == lower == -1
    return (upper if upper and upper > 0 else None, lower if lower and lower > 0 else None, no_price_limit)


def _board_limit_ratio(code, name="", trade_date=None):
    """沪深主板风险警示股自2026-07-06从5%改为10%；历史按交易日适用。"""
    if str(code).startswith("bj."):
        return 0.30
    if str(code).startswith(("sh.688", "sh.689", "sz.300", "sz.301", "sz.302")):
        return 0.20
    day = str(trade_date)[:10] if trade_date is not None else datetime.now(_CHINA_TZ).date().isoformat()
    if "ST" in str(name or "").upper() and day < "2026-07-06":
        return 0.05
    return 0.10


def _price_limit(previous_close, ratio):
    """Quote fallbacks use the exchange's cent rounding, not binary float ties."""
    return float((Decimal(str(previous_close)) * (1 + Decimal(str(ratio))))
                 .quantize(Decimal("0.01"), rounding=ROUND_HALF_UP))



def _rows(result):
    if result.error_code != "0":
        raise RuntimeError(f"Baostock 错误 {result.error_code}: {result.error_msg}")
    rows = []
    while result.next():
        rows.append(result.get_row_data())
    return pd.DataFrame(rows, columns=result.fields)


def _baostock_reachable(timeout=3.0):
    try:
        with socket.create_connection(("public-api.baostock.com", 10030), timeout=timeout):
            return True
    except OSError:
        return False


def _query(fn):
    global BAOSTOCK_AVAILABLE, _BAOSTOCK_RETRY_AFTER
    if bs is None:
        _mark_baostock_down()
        raise RuntimeError("历史补全依赖未安装，已自动使用在线行情接口。")
    if not _baostock_reachable(timeout=3.0):
        _mark_baostock_down()
        raise RuntimeError(
            "历史备用通道连接超时，已自动跳过。"
        )
    last = None
    with _BAOSTOCK_LOCK:
        prev_timeout = socket.getdefaulttimeout()
        socket.setdefaulttimeout(10.0)
        try:
            for attempt in range(2):
                try:
                    login = bs.login()
                except Exception as exc:
                    last = type("Err", (), {"error_code": "timeout", "error_msg": str(exc)})()
                    login = None
                if login is not None and login.error_code == "0":
                    BAOSTOCK_AVAILABLE = True
                    _BAOSTOCK_RETRY_AFTER = 0.0
                    try:
                        return fn()
                    finally:
                        try:
                            bs.logout()
                        except Exception:
                            pass
                if login is not None:
                    last = login
                try:
                    bs.logout()
                except Exception:
                    pass
                if attempt < 1:
                    time.sleep(1.0)
        finally:
            socket.setdefaulttimeout(prev_timeout)
    raise RuntimeError(
        f"登录失败 {last.error_code}: {last.error_msg}。"
        "这是 Baostock 网络连接错误，请检查 public-api.baostock.com:10030 是否可访问后重试。"
    )


def _curl_json(url, params, referer, timeout=6):
    """使用系统内置 curl（HTTP/2 + 原生 TLS）兜底请求，绕过 Python OpenSSL 指纹被东财 push2 偶发断开的问题。"""
    import subprocess
    from urllib.parse import urlencode
    full_url = f"{url}?{urlencode(params, safe=',:+!')}" if params else url
    proc = subprocess.run(
        [
            "curl", "-sS", "--noproxy", "*",
            "--max-time", str(max(2, int(timeout))),
            "-H", f"Referer: {referer}",
            "-H", "User-Agent: Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36",
            full_url,
        ],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="ignore",
        timeout=max(3, int(timeout) + 2),
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if proc.returncode != 0 or not proc.stdout.strip():
        raise RuntimeError(proc.stderr.strip() or f"curl exit {proc.returncode}")
    return json.loads(proc.stdout)


_EM_PUSH_FAILOVER_HOSTS = ("push2.eastmoney.com", "push2his.eastmoney.com")
_EM_PUSH_BACKUP_HOST = "push2test.eastmoney.com"
_EM_PUSH_COOLDOWN = {}
_EM_PUSH_COOLDOWN_LOCK = threading.Lock()
_EM_PUSH_COOLDOWN_SEC = 300.0
_EM_DIRECT_COOLDOWN = {}
_EM_DIRECT_FAILS = {}
_EM_DIRECT_COOLDOWN_SEC = 60.0
_EM_DIRECT_FAIL_THRESHOLD = 3


def _https_json_direct(url, params, referer, timeout=12, retries=3):
    error = None
    session = _http_session()
    # 东财 WAF 会直接断开 %2C 编码逗号的请求，保留原始 , : + ! 字符
    req_url = f"{url}?{urllib.parse.urlencode(params, safe=',:+!')}" if params else url
    for attempt in range(max(1, retries)):
        try:
            headers = {"Referer": referer}
            if attempt > 0:
                headers["Connection"] = "close"
            t_req = time.monotonic()
            response = session.get(req_url, headers=headers, timeout=timeout)
            response.raise_for_status()
            if "gtimg.cn" in url or "qq.com" in url or "eastmoney.com" in url:
                _update_clock_skew((getattr(response, "headers", None) or {}).get("Date"), time.monotonic() - t_req)
            data_out = response.json()
            system_ops.record_source_result(url, True, latency_ms=(time.monotonic() - t_req) * 1000.0)
            return data_out
        except (requests.RequestException, ValueError) as exc:
            error = exc
            if attempt < retries - 1:
                time.sleep(0.3 * (attempt + 1))
    if "eastmoney.com" in url:
        try:
            t_curl = time.monotonic()
            data_out = _curl_json(url, params, referer, timeout=min(timeout, 6))
            system_ops.record_source_result(url, True, latency_ms=(time.monotonic() - t_curl) * 1000.0)
            return data_out
        except Exception as exc:
            error = exc
    # Only try system proxy if direct connection failed and a system proxy is configured (e.g. corporate intranet).
    global _PROXY_DEAD_UNTIL
    if urllib.request.getproxies() and time.monotonic() >= _PROXY_DEAD_UNTIL:
        try:
            t_proxy = time.monotonic()
            response = _proxy_http_session().get(
                req_url, headers={"Referer": referer, "Connection": "close"}, timeout=min(timeout, 3.0),
            )
            response.raise_for_status()
            data_out = response.json()
            system_ops.record_source_result(url, True, latency_ms=(time.monotonic() - t_proxy) * 1000.0)
            return data_out
        except requests.exceptions.ProxyError as exc:
            _PROXY_DEAD_UNTIL = time.monotonic() + 15.0
            error = exc
        except (requests.RequestException, ValueError) as exc:
            error = exc
    raise RuntimeError(f"HTTPS 行情备用源请求失败：{error}")


def _https_json(url, params, referer, timeout=12, retries=3, *, allow_failover=True):
    host = (urllib.parse.urlparse(url).hostname or "").lower()
    if allow_failover and host in _EM_PUSH_FAILOVER_HOSTS:
        backup_url = url.replace(f"://{host}/", f"://{_EM_PUSH_BACKUP_HOST}/", 1)
        now = time.monotonic()
        with _EM_PUSH_COOLDOWN_LOCK:
            in_cooldown = now < _EM_PUSH_COOLDOWN.get(host, 0.0)
        if in_cooldown:
            try:
                return _https_json_direct(backup_url, params, referer, timeout=timeout, retries=max(1, min(retries, 2)))
            except Exception as exc:
                system_ops.record_source_result(backup_url, False, error=str(exc))
                raise
        try:
            return _https_json_direct(url, params, referer, timeout=timeout, retries=retries)
        except Exception as primary_exc:
            with _EM_PUSH_COOLDOWN_LOCK:
                _EM_PUSH_COOLDOWN[host] = time.monotonic() + _EM_PUSH_COOLDOWN_SEC
            try:
                data_out = _https_json_direct(backup_url, params, referer, timeout=timeout, retries=1)
                system_ops.record_source_failover(host, _EM_PUSH_BACKUP_HOST, error=str(primary_exc))
                return data_out
            except Exception as backup_exc:
                system_ops.record_source_result(url, False, error=str(primary_exc))
                system_ops.record_source_result(backup_url, False, error=str(backup_exc))
                raise primary_exc
    elif host in _EM_PUSH_FAILOVER_HOSTS:
        # 禁止切 push2test 的历史行情调用在连续限流后短时冷却，避免并发重复撞墙
        now = time.monotonic()
        with _EM_PUSH_COOLDOWN_LOCK:
            in_direct_cooldown = now < _EM_DIRECT_COOLDOWN.get(host, 0.0)
        if in_direct_cooldown:
            raise RuntimeError(f"{host} 限流冷却中，已跳过直连")
        try:
            data_out = _https_json_direct(url, params, referer, timeout=timeout, retries=retries)
            with _EM_PUSH_COOLDOWN_LOCK:
                _EM_DIRECT_FAILS.pop(host, None)
                _EM_DIRECT_COOLDOWN.pop(host, None)
            return data_out
        except Exception as exc:
            with _EM_PUSH_COOLDOWN_LOCK:
                streak = _EM_DIRECT_FAILS.get(host, 0) + 1
                if streak >= _EM_DIRECT_FAIL_THRESHOLD:
                    _EM_DIRECT_COOLDOWN[host] = time.monotonic() + _EM_DIRECT_COOLDOWN_SEC
                    _EM_DIRECT_FAILS[host] = 0
                else:
                    _EM_DIRECT_FAILS[host] = streak
            system_ops.record_source_result(url, False, error=str(exc))
            raise
    try:
        return _https_json_direct(url, params, referer, timeout=timeout, retries=retries)
    except Exception as exc:
        system_ops.record_source_result(url, False, error=str(exc))
        raise


def _tonghuashun_stock_list():
    """同花顺公开 A 股分页页，作为 Baostock/腾讯不可用时的列表源。"""
    from html import unescape
    rows = {}
    session = _http_session()
    headers = {"Referer": "https://q.10jqka.com.cn/"}
    page_count = 280
    for page in range(1, page_count + 1):
        url = f"https://q.10jqka.com.cn/index/index/board/all/field/zdf/order/desc/page/{page}/"
        response = session.get(url, headers=headers, timeout=15)
        response.raise_for_status()
        response.encoding = "gbk"
        page_info = re.search(r'class="page_info">\s*\d+/(\d+)', response.text)
        if page_info:
            page_count = min(280, int(page_info.group(1)))
        for code, name in re.findall(
            r'<a href="https?://stockpage\.10jqka\.com\.cn/(\d{6})/"[^>]*>\d{6}</a>\s*'
            r'<a href="https?://stockpage\.10jqka\.com\.cn/\d{6}/"[^>]*>(.*?)</a>',
            response.text, re.S,
        ):
            name = unescape(re.sub(r"<.*?>", "", name)).strip()
            if code.startswith(("000", "001", "002", "003", "300", "301", "302")):
                market = "sz"
            elif code.startswith(("600", "601", "603", "605", "688", "689")):
                market = "sh"
            else:
                continue
            if name and "退" not in name and not any(x in name for x in ("债", "基金", "ETF", "LOF", "指数")):
                rows[f"{market}.{code}"] = name
        if not re.search(r"stockpage\.10jqka\.com\.cn/\d{6}/", response.text):
            raise RuntimeError(f"同花顺第 {page} 页未返回股票数据")
        if page >= page_count:
            break
    if not rows:
        raise RuntimeError("同花顺 HTTPS 未返回股票列表（可能触发反爬）")
    return pd.DataFrame([{"code": code, "tradeStatus": "1", "code_name": name} for code, name in rows.items()])


def _tencent_stock_list():
    """用腾讯批量实时报价并发核验候选代码并极速构建全市场股票列表。"""
    ranges = [(600000, 600999), (601000, 601999), (603000, 603999),
              (605000, 605999), (688000, 689999), (0, 3999),
              (300000, 302999)]
    codes = []
    for first, last in ranges:
        codes.extend(f"{n:06d}" for n in range(first, last + 1))
    batches = [codes[offset:offset + 300] for offset in range(0, len(codes), 300)]

    def _fetch_batch(batch):
        symbols = [f"{'sh' if code[0] in '68' else 'sz'}{code}" for code in batch]
        response = _http_session().get("https://qt.gtimg.cn/q=" + ",".join(symbols), timeout=15)
        response.raise_for_status()
        response.encoding = "gbk"
        parsed = []
        requested = set(symbols)
        for symbol, content in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', response.text):
            fields = content.split("~")
            if (symbol not in requested or len(fields) < 4 or fields[2].strip() != symbol[2:]
                    or fields[1].strip() in ("", "N/A")):
                continue
            # 腾讯快照第 40 位为交易所状态位：'D'=已退市，'S'=临时停牌，''=正常交易；仅剔除退市股，保留停牌股
            if len(fields) > 40 and fields[40].strip() == "D":
                continue
            price = _num_or_none(fields[3], 4)
            if price is None or price <= 0:
                continue
            code = symbol[:2] + "." + symbol[2:]
            name = fields[1].strip()
            if "退" not in name and not any(word in name for word in ("债", "基金", "ETF", "LOF", "指数")):
                parsed.append((code, name))
        return parsed

    rows = {}
    with ThreadPoolExecutor(max_workers=8) as pool:
        for batch_rows in pool.map(_fetch_batch, batches):
            for code, name in batch_rows:
                rows[code] = name
    if len(rows) < 4000:
        raise RuntimeError(f"腾讯 HTTPS 仅核验到 {len(rows)} 只股票，列表不完整")
    return pd.DataFrame([{"code": code, "tradeStatus": "1", "code_name": name} for code, name in rows.items()])


def _fetch_stock_list(day):
    frame, actual_day, source = pd.DataFrame(), day, ""
    errors = []

    try:
        frame = _tencent_stock_list()
        source = "在线行情列表"
    except Exception as qq_error:
        errors.append(f"列表接口失败：{qq_error}")

    if frame.empty and _baostock_allowed():
        def run():
            requested = pd.Timestamp(day)
            for offset in range(11):
                q_day = (requested - pd.Timedelta(days=offset)).strftime("%Y-%m-%d")
                res = _rows(bs.query_all_stock(day=q_day))
                if not res.empty:
                    return res, q_day
            return pd.DataFrame(), ""
        try:
            frame, actual_day = _query(run)
            source = "备用行情列表"
        except Exception as bs_error:
            _mark_baostock_down()
            errors.append(f"备用列表失败：{bs_error}")

    if frame.empty:
        try:
            frame = _tonghuashun_stock_list()
            source = "扩展行情列表"
            actual_day = day
        except Exception as ths_error:
            errors.append(f"扩展列表失败：{ths_error}")
            raise RuntimeError("；".join(errors)) from ths_error

    if frame.empty:
        return frame, actual_day, source
    frame = frame[frame.code.str.match(r"^(sh\.(600|601|603|605|688|689)|sz\.(000|001|002|003|300|301|302))\d{3}$")].copy()
    return frame, actual_day, source


def _sanitize_ohlcv(frame):
    """丢弃非有限、非正价格、负成交量及高低开收关系异常的行情。"""
    if frame is None or frame.empty:
        return frame
    req = [c for c in ("open", "high", "low", "close", "volume") if c in frame.columns]
    if not req:
        return frame
    arr = frame[req].to_numpy(dtype=float, copy=False)
    mask = np.isfinite(arr).all(axis=1)
    if "volume" in req:
        mask &= arr[:, req.index("volume")] >= 0
    prices = ("open", "high", "low", "close")
    if all(col in frame for col in prices):
        mask &= frame[list(prices)].gt(0).all(axis=1).to_numpy()
        mask &= frame.high.ge(frame[["open", "close", "low"]].max(axis=1)).to_numpy()
        mask &= frame.low.le(frame[["open", "close", "high"]].min(axis=1)).to_numpy()
    return frame.loc[mask] if not mask.all() else frame


def _valid_market_date(value, through, since="1990-01-01", *, weekdays=True):
    """先验证源日期，再用于排序和计算涨跌幅；周/月线的周期结束日可为周末。"""
    if not isinstance(value, str) or len(value) != 10 or not since <= value <= through:
        return False
    try:
        parsed = date.fromisoformat(value)
    except ValueError:
        return False
    return parsed.isoformat() == value and (not weekdays or parsed.weekday() < 5)


def _history(code, start, end):
    result = bs.query_history_k_data_plus(
        code, db.DAILY_FIELDS, start_date=start, end_date=end,
        frequency="d", adjustflag="2"
    )
    frame = _rows(result)
    if frame.empty:
        return frame
    if "code" not in frame or frame["code"].isna().any() or not frame["code"].eq(code).all():
        raise RuntimeError(f"Baostock 日线与请求的 {code} 代码不符")
    through = min(end, datetime.now(_CHINA_TZ).date().isoformat())
    frame = frame.loc[frame["date"].map(lambda day: _valid_market_date(day, through, start))].copy()
    for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame["date"] = pd.to_datetime(frame["date"])
    frame["turn_source"] = "Baostock"
    return _sanitize_ohlcv(frame.dropna(subset=["close"])).sort_values("date")


_IFZQ_MIRRORS = (
    "https://proxy.finance.qq.com/ifzqgtimg",
    "https://ifzq.gtimg.cn",
    "https://web.ifzq.gtimg.cn",
)


_IFZQ_PREFERRED_IDX = 0


def _ifzq_json(path, params, timeout=6, retries=1):
    """分时与多周期 K 线三节点容灾拉取：任一节点返回 501/超时时自动切换并优先复用可用节点。"""
    global _IFZQ_PREFERRED_IDX
    last_err = None
    n = len(_IFZQ_MIRRORS)
    start = _IFZQ_PREFERRED_IDX % n
    for offset in range(n):
        idx = (start + offset) % n
        base = _IFZQ_MIRRORS[idx]
        try:
            res = _https_json(f"{base}{path}", params, "https://gu.qq.com/", timeout=timeout, retries=retries)
            _IFZQ_PREFERRED_IDX = idx
            return res
        except Exception as exc:
            last_err = exc
    raise last_err or RuntimeError("行情接口所有节点均不可达")


def _history_http(code, start, end, name="", *, adjustment="qfq"):
    if adjustment not in ("qfq", ""):
        raise ValueError("不支持的日线复权方式")
    market, symbol = code.split(".")
    cursor = pd.Timestamp(start) - pd.Timedelta(days=14)
    finish = pd.Timestamp(min(end, datetime.now(_CHINA_TZ).date().isoformat()))
    rows = []
    while cursor <= finish:
        # 每段最多两年，低于上游 800 根上限，防长区间被截断后错误标记为完整。
        chunk_end = min(finish, cursor + pd.DateOffset(years=2) - pd.Timedelta(days=1))
        payload = _ifzq_json(
            "/appstock/app/fqkline/get",
            {"param": f"{market}{symbol},day,{cursor:%Y-%m-%d},{chunk_end:%Y-%m-%d},800,{adjustment}"},
            timeout=10, retries=1,
        )
        d_root = payload.get("data") if isinstance(payload, dict) else None
        node = d_root.get(f"{market}{symbol}") if isinstance(d_root, dict) else None
        if not isinstance(node, dict) or payload.get("code", 0) != 0:
            raise RuntimeError(f"腾讯日线 {code} 的分段响应无效，未返回不完整历史")
        raw_rows = node.get("qfqday") if adjustment else None
        if raw_rows is None:
            raw_rows = node.get("day")
        if not isinstance(raw_rows, list):
            raise RuntimeError(f"腾讯日线 {code} 的分段数据无效，未返回不完整历史")
        since, through = cursor.date().isoformat(), chunk_end.date().isoformat()
        rows.extend(row[:6] for row in raw_rows if isinstance(row, (list, tuple)) and len(row) >= 6
                    and _valid_market_date(row[0], through, since))
        cursor = chunk_end + pd.Timedelta(days=1)
    frame = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    if frame.empty:
        raise RuntimeError(f"腾讯 HTTPS 备用源未返回 {code} 的日线数据")
    frame["code"] = code
    frame["turn"] = float("nan")
    frame = frame.sort_values("date").drop_duplicates("date", keep="last")
    frame["pctChg"] = pd.to_numeric(frame["close"], errors="coerce").pct_change(fill_method=None).mul(100)
    frame["isST"] = "1" if "ST" in (name or "").upper() else "0"
    frame = frame[(frame.date >= start) & (frame.date <= end)].copy()
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    # 腾讯 fqkline：科创板(688/689)成交量单位已是股，其余板块单位为手(需×100转为股)
    vol_mult = _tx_vol_mult(symbol)
    if vol_mult != 1.0:
        frame["volume"] = frame["volume"] * vol_mult
    frame["amount"] = float("nan")
    frame["date"] = pd.to_datetime(frame["date"])
    return _sanitize_ohlcv(frame.dropna(subset=["open", "high", "low", "close"])).sort_values("date")


_KLINE_EXT_LOCK = threading.Lock()
_KLINE_EXT_CACHE = OrderedDict()
_KLINE_EXT_OFFLINE_UNTIL = 0.0
_KLINE_EXT_TTL = 900.0  # 15 分钟内存缓存
_KLINE_PERIOD_MAP = {
    "日线": ("day", 800, 15),   # 单页 800 根，向前自动衔接至上市日（最多 15 页 ≈ 50 年，逐页核验重叠日 OHLC 一致）
    "周线": ("week", 800, 4),   # 单页 800 根，向前衔接至上市日（最多 4 页 ≈ 60 年）
    "月线": ("month", 600, 2),  # 单页 600 根，直接覆盖上市以来全部前复权月线
}


_EM_KLT_MAP = {"日线": "101", "周线": "102", "月线": "103"}


def _fetch_eastmoney_kline_history(code, interval, end_str=None):
    """东方财富前复权日/周/月 K 线兜底（仅在腾讯 fqkline 失败时触发，禁走 push2test）。"""
    klt = _EM_KLT_MAP.get(interval)
    if not klt or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    secid = f"{'1' if market == 'sh' else '0'}.{symbol}"
    _, page_size, max_pages = _KLINE_PERIOD_MAP[interval]
    count = page_size * max_pages
    params = {
        "secid": secid,
        "fields1": "f1,f2,f3,f4,f5,f6",
        "fields2": "f51,f52,f53,f54,f55,f56",
        "klt": klt,
        "fqt": "1",
        "lmt": str(count),
        "end": end_str.replace("-", "") if end_str else "20500101",
    }
    try:
        payload = _https_json(
            "https://push2his.eastmoney.com/api/qt/stock/kline/get",
            params,
            "https://quote.eastmoney.com/",
            timeout=6,
            retries=1,
            allow_failover=False,
        )
    except Exception:
        return None
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        return None
    if (("code" in data and str(data["code"]) != symbol)
            or ("market" in data and str(data["market"]) != secid[0])):
        return None
    today = datetime.now(_CHINA_TZ).date().isoformat()
    through = min(end_str or today, today)
    rows = []
    for line in (data.get("klines") or []):
        if not isinstance(line, str):
            continue
        p = line.split(",")
        if len(p) < 6 or not _valid_market_date(p[0], through, weekdays=(interval == "日线")):
            continue
        rows.append([p[0], p[1], p[2], p[3], p[4], p[5]])
    if not rows:
        return None
    df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    for col in ("open", "high", "low", "close", "volume"):
        df[col] = pd.to_numeric(df[col], errors="coerce")
    df["volume"] = df["volume"] * 100.0  # 东财 K 线成交量为手，统一换算为股
    df["date"] = pd.to_datetime(df["date"], errors="coerce")
    df = _sanitize_ohlcv(df.dropna(subset=["date", "open", "high", "low", "close"]))
    df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
    return df if not df.empty else None


def fetch_kline_history(code, interval="日线", end_str=None, max_bars=None):
    """按需拉取单只股票多年期前复权日线/周线/月线（腾讯 fqkline），断网或失败返回 None 回退本地 SQLite。"""
    global _KLINE_EXT_OFFLINE_UNTIL
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    if interval not in _KLINE_PERIOD_MAP:
        return None
    if end_str and not _valid_market_date(end_str, "2100-12-31", weekdays=False):
        return None

    now = time.monotonic()
    period_key, count, max_pages = _KLINE_PERIOD_MAP[interval]
    want_bars = int(max_bars) if isinstance(max_bars, int) and max_bars > 0 else None
    # 历史截止日必须传给提供方，不能把最近 N 根简单裁剪后当成历史完整窗口。
    full_key = (code, interval, end_str or "")
    fast_key = (code, interval, end_str or "", want_bars) if want_bars is not None else full_key
    with _KLINE_EXT_LOCK:
        cached = _KLINE_EXT_CACHE.get(full_key)
        if cached is not None and (now - cached[0]) < _KLINE_EXT_TTL:
            _KLINE_EXT_CACHE.move_to_end(full_key)
            base_df = cached[1]
        elif fast_key != full_key and (cached := _KLINE_EXT_CACHE.get(fast_key)) is not None and (now - cached[0]) < _KLINE_EXT_TTL:
            _KLINE_EXT_CACHE.move_to_end(fast_key)
            base_df = cached[1]
        elif now < _KLINE_EXT_OFFLINE_UNTIL:
            return None
        else:
            base_df = None
    cache_key = full_key

    if base_df is None:
        # 同花顺官方前复权 K 线优先（支持日/周/月与上市以来多窗翻页），额度耗尽或未配置时自动切腾讯/东财兜底
        if hithink.is_available():
            try:
                ht_df = hithink.fetch_kline_history_df(code, interval=interval, end_str=end_str, max_bars=want_bars)
                if ht_df is not None and not ht_df.empty:
                    ht_df = _sanitize_ohlcv(ht_df)
                    ht_df = ht_df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
                    if not ht_df.empty:
                        base_df = ht_df
                        base_df.attrs["source"] = "同花顺"
                        if want_bars is not None and len(ht_df) >= want_bars:
                            cache_key = fast_key
            except Exception:
                base_df = None
    if base_df is None:
        sym = f"{market}{symbol}"
        try:
            today = datetime.now(_CHINA_TZ).date().isoformat()
            through = min(end_str or today, today)

            def _fetch_tx_page(page_end):
                payload = _ifzq_json(
                    "/appstock/app/fqkline/get",
                    {"param": f"{sym},{period_key},,{page_end or ''},{count},qfq"},
                    timeout=6,
                    retries=1,
                )
                node = (payload.get("data") or {}).get(sym) or {}
                raw_rows = node.get(f"qfq{period_key}") or node.get(period_key) or []
                return [
                    r[:6] for r in raw_rows
                    if isinstance(r, (list, tuple)) and len(r) >= 6
                    and _valid_market_date(r[0], through, weekdays=period_key == "day")
                ]

            rows = _fetch_tx_page(end_str)
            if not rows:
                raise RuntimeError("tencent empty")
            # 按需截断模式（默认 600 根）且首页已满足条数时跳过多年串行翻页，首开耗时从 ~1s 降至 ~120ms
            if want_bars is not None and len(rows) >= want_bars:
                cache_key = fast_key
            else:
                # 向前分页衔接更久远前复权历史：每页必须与上页首日精确重叠（OHLC 差 ≤0.005）才拼接，确保口径绝对一致
                deadline = time.monotonic() + 4.5
                for _ in range(max_pages - 1):
                    if len(rows) < count - 5 or time.monotonic() >= deadline:
                        break
                    anchor = rows[0]
                    try:
                        prev_rows = _fetch_tx_page(anchor[0])
                    except Exception:
                        break
                    if not prev_rows or prev_rows[0][0] >= anchor[0]:
                        break
                    overlap = next((r for r in reversed(prev_rows) if r[0] == anchor[0]), None)
                    if overlap is None:
                        break
                    try:
                        if not all(abs(float(overlap[i]) - float(anchor[i])) <= 0.0051 for i in (1, 2, 3, 4)):
                            break
                    except (TypeError, ValueError):
                        break
                    earlier = [r for r in prev_rows if r[0] < anchor[0]]
                    if not earlier:
                        break
                    rows = earlier + rows
                    if len(prev_rows) < count - 5:
                        break
            df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
            for col in ("open", "high", "low", "close", "volume"):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            vol_mult = _tx_vol_mult(symbol)
            if vol_mult != 1.0:
                df["volume"] = df["volume"] * vol_mult
            df["date"] = pd.to_datetime(df["date"], errors="coerce")
            df = _sanitize_ohlcv(df.dropna(subset=["date", "open", "high", "low", "close"]))
            df = df.sort_values("date").drop_duplicates("date", keep="last").reset_index(drop=True)
            if df.empty:
                return None
            base_df = df
            base_df.attrs["source"] = "腾讯"
        except Exception:
            base_df = None
        if base_df is None:
            base_df = _fetch_eastmoney_kline_history(code, interval, end_str)
            if base_df is not None:
                base_df.attrs["source"] = "东方财富"
        if base_df is None:
            with _KLINE_EXT_LOCK:
                _KLINE_EXT_OFFLINE_UNTIL = time.monotonic() + 15.0
            return None
        with _KLINE_EXT_LOCK:
            _KLINE_EXT_CACHE[cache_key] = (time.monotonic(), base_df)
            _KLINE_EXT_CACHE.move_to_end(cache_key)
            while len(_KLINE_EXT_CACHE) > 128:
                _KLINE_EXT_CACHE.popitem(last=False)

    out = base_df
    if end_str:
        out = out[out["date"] <= pd.Timestamp(end_str)].reset_index(drop=True)
    return out if not out.empty else None


_INTRADAY_LOCK = threading.Lock()
_INTRADAY_CACHE = OrderedDict()
_INTRADAY_OFFLINE_UNTIL = 0.0
_INTRADAY_FAIL_STREAK = 0
_INTRADAY_TTL = 1.5  # 1.5 秒实时缓存，配合前端 2 秒原地刷新，紧贴 A 股 3 秒逐笔快照且防并发重复拉取

_CCA_LOCK = threading.Lock()
_CCA_CACHE = OrderedDict()  # (code, trade_date) -> (mono, finalized, points)
_CCA_OFFLINE_UNTIL = 0.0
_CCA_FAIL_STREAK = 0
_CCA_FENSHI_URL = "https://push2ex.eastmoney.com/getStockFenShi"
_CCA_UT = "7eea3edcaed734bea9cbfc24409ed989"
_DIRECT_URL_OPENER = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _urllib_json(url, params, referer, timeout=4.5):
    """直连标准库 urllib 短连接请求（绕过失效 VPN 代理，保留逗号不转义；仅直连失败且存在系统代理时回退）。"""
    global _PROXY_DEAD_UNTIL
    qs = urllib.parse.urlencode(params, safe=",")
    req = urllib.request.Request(
        f"{url}?{qs}",
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": referer,
        },
    )
    try:
        with _DIRECT_URL_OPENER.open(req, timeout=timeout) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except OSError:
        if not urllib.request.getproxies() or time.monotonic() < _PROXY_DEAD_UNTIL:
            raise
        try:
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except OSError:
            _PROXY_DEAD_UNTIL = time.monotonic() + 15.0
            raise


def fetch_intraday_auction_curve(code, trade_date=None):
    """拉取个股 09:15:00~09:25:00 逐笔集合竞价匹配价与累计匹配量（09:25 后当日永久缓存）。"""
    global _CCA_OFFLINE_UNTIL, _CCA_FAIL_STREAK
    if not isinstance(code, str) or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return []
    market, symbol = code.split(".", 1)
    mkt_num = "1" if market == "sh" else "0"
    id_param = f"{symbol}{'1' if market == 'sh' else '2'}"
    now_dt = datetime.now(_CHINA_TZ)
    today_s = now_dt.strftime("%Y-%m-%d")
    hm = now_dt.strftime("%H:%M")
    cache_day = trade_date or today_s
    # Eastmoney getStockFenShi omits dates; never cache Friday's curve under a weekend date.
    if trade_date is None and now_dt.weekday() >= 5:
        return []
    if cache_day == today_s and hm < "09:15":
        return []
    cache_key = (code, cache_day)
    now = time.monotonic()

    with _CCA_LOCK:
        cached = _CCA_CACHE.get(cache_key)
        if cached is not None:
            ts_c, finalized, pts_c = cached
            if finalized or (now - ts_c) < 3.0:
                _CCA_CACHE.move_to_end(cache_key)
                return pts_c
        if now < _CCA_OFFLINE_UNTIL:
            return []
    # This endpoint only serves the latest ticks and has no historical-date parameter.
    if cache_day != today_s:
        return []

    params = {
        "pagesize": "220",
        "ut": _CCA_UT,
        "dpt": "wzfscj",
        "pageindex": "0",
        "id": id_param,
        "sort": "1",
        "ft": "1",
        "code": symbol,
        "market": mkt_num,
    }
    try:
        payload = _urllib_json(_CCA_FENSHI_URL, params, "https://quote.eastmoney.com/", timeout=4.5)
    except Exception:
        with _CCA_LOCK:
            _CCA_FAIL_STREAK += 1
            if _CCA_FAIL_STREAK >= 3:
                _CCA_OFFLINE_UNTIL = time.monotonic() + 15.0
        return []

    with _CCA_LOCK:
        _CCA_FAIL_STREAK = 0

    dnode = (payload or {}).get("data") or {}
    rows = dnode.get("data") or []
    if not rows:
        return []

    try:
        prev_close = float(dnode.get("cp") or 0.0) / 1000.0
    except (TypeError, ValueError):
        return []
    if not math.isfinite(prev_close) or prev_close <= 0:
        return []
    by_sec = {}
    for item in rows:
        try:
            t_int = int(item.get("t") or 0)
            px = float(item.get("p") or 0.0) / 1000.0
            vol_lots = float(item.get("v") or 0.0)
            direction = int(item.get("bs") or 4)
        except (TypeError, ValueError, AttributeError):
            continue
        if t_int < 91500:
            continue
        if t_int > 92505:
            break
        if not math.isfinite(px) or px <= 0 or not math.isfinite(vol_lots) or vol_lots < 0:
            continue
        hh = t_int // 10000
        mm = (t_int // 100) % 100
        ss = t_int % 100
        if mm >= 60 or ss >= 60 or f"{t_int:06d}" > now_dt.strftime("%H%M%S"):
            continue
        t_str = f"{hh:02d}:{mm:02d}:{ss:02d}"
        sec_offset = min(600, max(0, (hh - 9) * 3600 + (mm - 15) * 60 + ss))
        vol_shares = round(max(0.0, vol_lots) * 100.0, 0)
        pct = ((px / prev_close) - 1.0) * 100.0 if prev_close > 0 else 0.0
        by_sec[sec_offset] = {
            "time": t_str,
            "hhmm": t_str[:5],
            "sec": sec_offset,
            "price": round(px, 3),
            "prev_close": round(prev_close, 3),
            "pct": round(pct, 2),
            "vol": vol_shares,
            "amt": round(px * vol_shares, 2),
            "dir": direction,
        }

    pts = [by_sec[k] for k in sorted(by_sec.keys())]
    finalized = bool(pts and pts[-1]["sec"] >= 600 and (
        cache_day < today_s or (now_dt.weekday() < 5 and hm >= "09:26")
    ))
    with _CCA_LOCK:
        _CCA_CACHE[cache_key] = (time.monotonic(), finalized, pts)
        _CCA_CACHE.move_to_end(cache_key)
        while len(_CCA_CACHE) > 128:
            _CCA_CACHE.popitem(last=False)
    return pts


_TICKS_LOCK = threading.Lock()
_TICKS_CACHE = OrderedDict()  # code -> (mono, ticks)
_TICKS_DAYS = {}  # code -> (trade_date_str, fetched_limit) for cache-hit & incremental merge safety
_TICKS_OFFLINE_UNTIL = 0.0
_TICKS_FAIL_STREAK = 0
_TICKS_TTL = 1.5
_OB_LOCK = threading.Lock()
_OB_CACHE = OrderedDict()  # code -> (mono, payload)
_OB_TTL = 0.6


def _intraday_cache_ttl(live_ttl, closed_ttl=60.0):
    now_dt = _quote_now()
    hm = now_dt.strftime("%H:%M")
    return live_ttl if (now_dt.weekday() < 5 and "09:14" <= hm <= "15:06") else closed_ttl
_LIVE_POOL = ThreadPoolExecutor(max_workers=12, thread_name_prefix="live-io")
# Dedicated fast pool so interactive intraday/orderbook requests never queue behind slow market-flow/radar/turnover jobs.
_QUOTE_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="quote-io")


def _fetch_ticks_page(symbol, mkt_num, id_param, pagesize):
    params = {
        "pagesize": str(pagesize),
        "ut": _CCA_UT,
        "dpt": "wzfscj",
        "pageindex": "0",
        "id": id_param,
        "sort": "2",
        "ft": "1",
        "code": symbol,
        "market": mkt_num,
    }
    payload = _urllib_json(_CCA_FENSHI_URL, params, "https://quote.eastmoney.com/", timeout=3.0)
    rows = ((payload or {}).get("data") or {}).get("data") or []
    ticks = []
    for item in rows[:pagesize]:
        try:
            t_int = int(item.get("t") or 0)
            px = float(item.get("p") or 0.0) / 1000.0
            vol_lots = float(item.get("v") or 0.0)
            bs = int(item.get("bs") or 4)
        except (TypeError, ValueError, AttributeError):
            continue
        if not math.isfinite(px) or not math.isfinite(vol_lots) or px <= 0 or vol_lots <= 0:
            continue
        if not 0 <= t_int // 10000 <= 23 or (t_int // 100) % 100 >= 60 or t_int % 100 >= 60:
            continue
        t_str = _fmt_hhmmss_int(t_int)
        ticks.append({
            "time": t_str,
            "hhmm": t_str[:5],
            "price": round(px, 2),
            "lots": round(vol_lots, 1) if vol_lots != int(vol_lots) else int(vol_lots),
            "amt_wan": round(px * vol_lots / 100.0, 2),
            "bs": bs,  # 2=买(红), 1=卖(绿), 4=中性
        })
    return ticks


def fetch_intraday_ticks(code, limit=120):
    """拉取个股最新逐笔成交明细（首次全量，后续增量合并去重），供分时右侧盘口明细展示。"""
    global _TICKS_OFFLINE_UNTIL, _TICKS_FAIL_STREAK
    if not isinstance(code, str) or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return []
    limit = max(10, min(200, int(limit)))
    today_s = datetime.now(_CHINA_TZ).date().isoformat()
    now = time.monotonic()
    prev_ticks = None
    ticks_ttl = _intraday_cache_ttl(_TICKS_TTL)
    with _TICKS_LOCK:
        cached = _TICKS_CACHE.get(code)
        if cached is not None:
            meta = _TICKS_DAYS.get(code)
            same_day = meta is not None and meta[0] == today_s
            covered = meta is not None and meta[1] >= limit
            if same_day and covered and (now - cached[0]) < ticks_ttl:
                _TICKS_CACHE.move_to_end(code)
                return cached[1][:limit]
            if same_day and covered and (now - cached[0]) < 60.0 and cached[1]:
                prev_ticks = cached[1]
        if now < _TICKS_OFFLINE_UNTIL:
            return prev_ticks[:limit] if prev_ticks else []
    market, symbol = code.split(".", 1)
    mkt_num = "1" if market == "sh" else "0"
    id_param = f"{symbol}{'1' if market == 'sh' else '2'}"
    incremental = prev_ticks is not None and limit > 20
    fetch_size = 20 if incremental else limit
    try:
        fresh = _fetch_ticks_page(symbol, mkt_num, id_param, fetch_size)
        if incremental and fresh:
            top = prev_ticks[0]
            top_key = (top["time"], top["price"], top["lots"], top["bs"])
            match_idx = next(
                (i for i, t in enumerate(fresh) if (t["time"], t["price"], t["lots"], t["bs"]) == top_key),
                -1,
            )
            if match_idx >= 0:
                ticks = (fresh[:match_idx] + prev_ticks)[:limit]
            else:
                # Gap larger than incremental batch (e.g. burst > 20 ticks); refetch full window.
                ticks = _fetch_ticks_page(symbol, mkt_num, id_param, limit)[:limit]
        elif incremental:
            ticks = prev_ticks[:limit]
        else:
            ticks = fresh[:limit]
    except Exception:
        with _TICKS_LOCK:
            _TICKS_FAIL_STREAK += 1
            if _TICKS_FAIL_STREAK >= 2:
                _TICKS_OFFLINE_UNTIL = time.monotonic() + 10.0
        return prev_ticks[:limit] if prev_ticks else []
    with _TICKS_LOCK:
        _TICKS_FAIL_STREAK = 0
        _TICKS_CACHE[code] = (time.monotonic(), ticks)
        _TICKS_DAYS[code] = (today_s, limit)
        _TICKS_CACHE.move_to_end(code)
        while len(_TICKS_CACHE) > 64:
            evicted, _ = _TICKS_CACHE.popitem(last=False)
            _TICKS_DAYS.pop(evicted, None)
    return ticks


def _parse_orderbook_from_qt(qt, symbol=""):
    """从腾讯实时快照 qt[9..28] 解析精确五档买卖盘口（价格 / 手数 / 挂单金额万 / 委比 / 内外盘）。"""
    if not qt or len(qt) < 29:
        return None
    sym = str(symbol or (qt[2] if len(qt) > 2 else "")).strip()
    lot_scale = _tx_vol_mult(sym) / 100.0  # 科创板(688/689)原始单位为股，折算为手与其余板块保持一致

    def _f(idx):
        try:
            v = float(qt[idx])
            return v if np.isfinite(v) and v >= 0 else None
        except (TypeError, ValueError, IndexError):
            return None

    asks = []
    bids = []
    ask_lots_sum = 0.0
    bid_lots_sum = 0.0
    ask_wan_sum = 0.0
    bid_wan_sum = 0.0
    for i in range(4, -1, -1):
        p = _f(19 + i * 2)
        raw_v = _f(20 + i * 2)
        v = raw_v * lot_scale if raw_v is not None else None
        amt_w = round(p * v / 100.0, 2) if p is not None and v is not None else None
        ask_lots_sum += v or 0.0
        ask_wan_sum += amt_w or 0.0
        asks.append({"label": f"卖{i + 1}", "price": round(p, 2) if p is not None else None,
                     "lots": int(round(v)) if v is not None else None, "amt_wan": amt_w})
    for i in range(5):
        p = _f(9 + i * 2)
        raw_v = _f(10 + i * 2)
        v = raw_v * lot_scale if raw_v is not None else None
        amt_w = round(p * v / 100.0, 2) if p is not None and v is not None else None
        bid_lots_sum += v or 0.0
        bid_wan_sum += amt_w or 0.0
        bids.append({"label": f"买{i + 1}", "price": round(p, 2) if p is not None else None,
                     "lots": int(round(v)) if v is not None else None, "amt_wan": amt_w})

    if ask_lots_sum <= 0 and bid_lots_sum <= 0:
        return None
    tot_lots = ask_lots_sum + bid_lots_sum
    ask_complete = all(row["amt_wan"] is not None for row in asks)
    bid_complete = all(row["amt_wan"] is not None for row in bids)
    complete = ask_complete and bid_complete
    weibi = round(((bid_lots_sum - ask_lots_sum) / tot_lots) * 100.0, 2) if complete and tot_lots > 0 else None
    outer, inner = _f(7), _f(8)
    return {
        "asks": asks,
        "bids": bids,
        "ask_total_wan": round(ask_wan_sum, 1) if ask_complete else None,
        "bid_total_wan": round(bid_wan_sum, 1) if bid_complete else None,
        "weibi": weibi,
        "complete": complete,
        "outer_vol": int(round(outer * lot_scale)) if outer is not None else None,
        "inner_vol": int(round(inner * lot_scale)) if inner is not None else None,
    }


def fetch_live_orderbook(code):
    """极速盘口接口：复用的长连接 qt.gtimg.cn (~10-16ms) + 并发 push2ex 逐笔 (~120ms)，0.6秒缓存，支撑前端 1 秒高频刷新。"""
    if not isinstance(code, str) or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    now = time.monotonic()
    ob_ttl = _intraday_cache_ttl(_OB_TTL)
    with _OB_LOCK:
        cached = _OB_CACHE.get(code)
        if cached is not None and (now - cached[0]) < ob_ttl:
            _OB_CACHE.move_to_end(code)
            return cached[1]

    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"
    today_s = datetime.now(_CHINA_TZ).date().isoformat()
    recent_ticks = None
    with _TICKS_LOCK:
        tc = _TICKS_CACHE.get(code)
        tm = _TICKS_DAYS.get(code)
        if tc is not None and tm is not None and tm[0] == today_s and (now - tc[0]) < 10.0 and tc[1]:
            recent_ticks = tc[1][:120]

    def _get_qt():
        url = f"https://qt.gtimg.cn/q={sym}"
        try:
            t_req = time.monotonic()
            r = _http_session().get(url, timeout=2.0)
            r.raise_for_status()
            _update_clock_skew((getattr(r, "headers", None) or {}).get("Date"), time.monotonic() - t_req)
            raw = r.content.decode("gbk", errors="ignore")
        except Exception:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            with _DIRECT_URL_OPENER.open(req, timeout=2.5) as resp:
                raw = resp.read().decode("gbk", errors="ignore")
        m = re.search(rf'v_{sym}="([^"]*)"', raw)
        return m.group(1).split("~") if m else []

    f_tk = _QUOTE_POOL.submit(fetch_intraday_ticks, code, 120)
    try:
        qt = _get_qt()
    except Exception:
        qt = []
    try:
        # 已有近 10 秒逐笔缓存时限等 0.15s，防东财抖动拖慢 1 秒盘口；后台任务照常回填缓存供下秒使用
        ticks = f_tk.result(timeout=0.15 if recent_ticks else 1.0) or []
    except TimeoutError:
        ticks = recent_ticks or []
    except Exception:
        ticks = []

    if len(qt) < 33 or qt[2].strip() not in ("", symbol) or (len(qt) > 40 and qt[40].strip() == "D"):
        return None
    ob = _parse_orderbook_from_qt(qt, symbol=symbol)

    def _qf(idx):
        try:
            v = float(qt[idx])
            return v if np.isfinite(v) else None
        except (TypeError, ValueError, IndexError):
            return None

    price = _qf(3)
    prev_close = _qf(4)
    pct_chg = _qf(32)
    if price is None or price <= 0 or prev_close is None or prev_close <= 0 or pct_chg is None:
        return None
    open_p = _qf(5)
    high_p = _qf(33)
    low_p = _qf(34)
    amt_wan = _qf(37)
    turn_v = _qf(38)
    vol_raw = _qf(6)
    amp_v = round((high_p - low_p) / prev_close * 100.0, 2) if (high_p is not None and low_p is not None and high_p > 0 and low_p > 0) else None
    amount_yuan = round(amt_wan * 10000.0, 0) if (amt_wan is not None and amt_wan >= 0) else None
    volume_shares = round(vol_raw * _tx_vol_mult(symbol), 0) if (vol_raw is not None and vol_raw >= 0) else None
    limit_up, limit_down, no_price_limit = _qt_price_limits(qt)
    raw_ts = str(qt[30]).strip() if len(qt) > 30 else ""
    stamp = _quote_stamp(raw_ts)
    if stamp is None or abs((price / prev_close - 1) * 100 - pct_chg) > .06:
        return None
    q_time = stamp.strftime("%H:%M:%S")
    res = {
        "code": code,
        "date": stamp.date().isoformat(),
        "name": str(qt[1]).strip(),
        "quote_ts": raw_ts,
        "quote_time": q_time,
        "price": round(price, 2),
        "open": round(open_p, 2) if (open_p is not None and open_p > 0) else None,
        "high": round(high_p, 2) if (high_p is not None and high_p > 0) else None,
        "low": round(low_p, 2) if (low_p is not None and low_p > 0) else None,
        "prev_close": round(prev_close, 2),
        "pctChg": round(pct_chg, 2),
        "amp": amp_v,
        "turn": round(turn_v, 2) if (turn_v is not None and turn_v >= 0) else None,
        "amount": amount_yuan,
        "volume": volume_shares,
        "no_price_limit": no_price_limit,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "orderbook": ob,
        "ticks": ticks,
    }
    with _OB_LOCK:
        _OB_CACHE[code] = (time.monotonic(), res)
        _OB_CACHE.move_to_end(code)
        while len(_OB_CACHE) > 32:
            _OB_CACHE.popitem(last=False)
    return res


_MINI_INTRA_LOCK = threading.Lock()
_MINI_INTRA_CACHE = OrderedDict()  # (code, day) -> (mono, finalized, payload)


def fetch_intraday_mini_batch(codes):
    """批量拉取轻量分时，保留交易分钟位置，不把缺失时段压成连续数据。"""
    valid = [c for c in dict.fromkeys(codes or []) if isinstance(c, str) and re.fullmatch(r"(?:sh|sz)\.\d{6}", c)][:30]
    if not valid:
        return {}
    now_m = time.monotonic()
    now_dt = datetime.now(_CHINA_TZ)
    today_s = now_dt.strftime("%Y-%m-%d")
    after_close = now_dt.strftime("%H:%M") >= "15:05" or now_dt.weekday() >= 5
    result = {}
    missing = []
    with _MINI_INTRA_LOCK:
        for c in valid:
            ck = (c, today_s)
            ent = _MINI_INTRA_CACHE.get(ck)
            if ent is not None and (ent[1] or (now_m - ent[0]) < 45.0):
                _MINI_INTRA_CACHE.move_to_end(ck)
                result[c] = ent[2]
            else:
                missing.append(c)

    if not missing:
        return result

    def _one(code):
        try:
            intra = fetch_intraday_minute(code, include_auction=False)
        except Exception:
            return code, None, False
        if not isinstance(intra, dict) or intra.get("code", code) != code:
            return code, None, False
        # Never invent a trade date or replace the previous close with the open.
        day, prev, pts = intra.get("date"), intra.get("prev_close"), intra.get("points")
        try:
            if date.fromisoformat(day).isoformat() != day or day > today_s:
                return code, None, False
        except (TypeError, ValueError):
            return code, None, False
        if not isinstance(pts, list) or not pts:
            return code, None, False
        prices = [pt.get("price") if isinstance(pt, dict) else None for pt in pts]
        if any(type(v) not in (float, int) or v <= 0 or not math.isfinite(v) for v in (prev, *prices)):
            return code, None, False
        slots, previous_minute = [], -1
        for pt in pts:
            hm = pt.get("hhmm", "")
            if not isinstance(hm, str) or not re.fullmatch(r"\d{2}:\d{2}", hm):
                return code, None, False
            minute = int(hm[:2]) * 60 + int(hm[3:])
            if int(hm[3:]) > 59 or minute <= previous_minute:
                return code, None, False
            if 570 <= minute <= 690:
                slot = minute - 570
            elif 780 <= minute <= 900:
                slot = minute - 660
            else:
                return code, None, False
            slots.append(slot)
            previous_minute = minute
        # Keep the first/last observation and share indices between price and time.
        indices = range(len(prices)) if len(prices) <= 61 else [round(i * (len(prices) - 1) / 60) for i in range(61)]
        final = after_close and day == today_s and pts[-1].get("hhmm") == "15:00"
        return code, {
            "trade_date": day,
            "prev_close": prev,
            "prices": [prices[i] for i in indices],
            "slots": [slots[i] for i in indices],
            "total_slots": 241,
            "pts_count": len(pts),
        }, final

    for c, item, final in _IO_POOL.map(_one, missing):
        if item is not None:
            result[c] = item
            ck = (c, today_s)
            with _MINI_INTRA_LOCK:
                _MINI_INTRA_CACHE[ck] = (time.monotonic(), final, item)
                _MINI_INTRA_CACHE.move_to_end(ck)
                while len(_MINI_INTRA_CACHE) > 260:
                    _MINI_INTRA_CACHE.popitem(last=False)
    return result


def _auction_intraday(code, include_auction, now_dt):
    # There is no continuous-session minute series yet. Use dated quotes,
    # never yesterday's minutes or an invented 09:30 opening trade.
    today = now_dt.date().isoformat()
    snapshot = fetch_index_quote(code) if code == "sh.000001" else fetch_live_orderbook(code)
    stamp = _quote_stamp((snapshot or {}).get("quote_ts"), now=now_dt)
    cutoff = min(now_dt, now_dt.replace(hour=9, minute=29, second=59))
    if not _is_auction_quote(stamp, cutoff) or (snapshot or {}).get("code") != code:
        snapshot = None
    # 逐笔接口不带日期：没有当日报价佐证时（如工作日休市），不能把上一交易日曲线当成今日竞价。
    auction = fetch_intraday_auction_curve(code, today) if include_auction and (snapshot or _probe_snapshot_date() == today) else []
    price = (snapshot or {}).get("price")
    previous = (snapshot or {}).get("prev_close") or (auction[-1].get("prev_close") if auction else None)
    quote_time = (snapshot or {}).get("quote_time", "")
    if snapshot and not auction and include_auction:
        auction = [{"time": quote_time, "hhmm": quote_time[:5],
                    "sec": stamp.hour * 3600 + stamp.minute * 60 + stamp.second - 33300,
                    "price": price, "pct": snapshot.get("pctChg"), "vol": None, "amt": None,
                    "observed_quote": True}]
    return {
        "code": code, "name": (snapshot or {}).get("name", ""), "date": today,
        "phase": "auction", "data_status": "available" if snapshot or auction else "waiting",
        "quote_time": quote_time, "quote_ts": (snapshot or {}).get("quote_ts"),
        "is_live": True, "prev_close": previous,
        "no_price_limit": (snapshot or {}).get("no_price_limit") is True,
        "limit_up": (snapshot or {}).get("limit_up"), "limit_down": (snapshot or {}).get("limit_down"),
        "quote": {"date": today if snapshot else None, "quote_time": quote_time,
                  "quote_ts": (snapshot or {}).get("quote_ts"), "close": price,
                  "pctChg": (snapshot or {}).get("pctChg"), "open": None, "high": None, "low": None,
                  "no_price_limit": (snapshot or {}).get("no_price_limit") is True,
                  "limit_up": (snapshot or {}).get("limit_up"), "limit_down": (snapshot or {}).get("limit_down"),
                  "amp": None, "turn": None, "amount": None, "volume": None, "is_live": bool(snapshot)},
        "points": [], "auction_points": auction,
        "orderbook": (snapshot or {}).get("orderbook"), "ticks": [],
    }


_MINUTE_KLINE_CACHE = OrderedDict()
_MINUTE_KLINE_LOCK = threading.Lock()
_FIVEDAY_CACHE = OrderedDict()
_FIVEDAY_LOCK = threading.Lock()
_MINUTE_KLINE_TTL = 20.0
_TENCENT_MIN_MAP = {"1分": "m1", "5分": "m5", "15分": "m15", "30分": "m30", "60分": "m60", "120分": "m60"}
_SINA_MIN_SCALE = {"5分": 5, "15分": 15, "30分": 30, "60分": 60, "120分": 60}


def _aggregate_120m(df):
    """按 A 股上下午盘（09:30-11:30 / 13:00-15:00）将 60 分钟 K 线聚合为 120 分钟 K 线。"""
    if df is None or df.empty:
        return df
    work = df.sort_values("date").copy()
    sess = work["date"].dt.strftime("%Y-%m-%d") + np.where(work["date"].dt.hour < 12, " 11:30:00", " 15:00:00")
    work["_sess"] = pd.to_datetime(sess)
    agg = work.groupby("_sess", sort=True).agg(
        date=("_sess", "last"),
        open=("open", "first"),
        high=("high", "max"),
        low=("low", "min"),
        close=("close", "last"),
        volume=("volume", "sum"),
    ).reset_index(drop=True)
    return agg


def fetch_minute_kline(code, interval="60分", count=320):
    """按需拉取单只 A 股分钟级 K 线（1/5/15/30/60/120分）：腾讯 mkline 主源 + 新浪兜底。"""
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None, ""
    m_key = _TENCENT_MIN_MAP.get(interval)
    if not m_key:
        return None, ""
    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"
    req_count = max(60, min(640, int(count * 2 if interval == "120分" else count)))

    now = time.monotonic()
    cache_key = (code, interval)
    with _MINUTE_KLINE_LOCK:
        cached = _MINUTE_KLINE_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _MINUTE_KLINE_TTL:
            _MINUTE_KLINE_CACHE.move_to_end(cache_key)
            return cached[1].copy(), cached[2]

    df = None
    source_label = ""
    # 1) 腾讯 mkline 主源
    try:
        payload = _ifzq_json(
            "/appstock/app/kline/mkline",
            {"param": f"{sym},{m_key},,{req_count}"},
            timeout=4.0,
            retries=1,
        )
        node = (payload.get("data") or {}).get(sym) if isinstance(payload, dict) else None
        raw_rows = node.get(m_key) if isinstance(node, dict) else None
        if isinstance(raw_rows, list) and raw_rows:
            recs = []
            for row in raw_rows:
                if not isinstance(row, (list, tuple)) or len(row) < 6:
                    continue
                ts_raw = str(row[0] or "").strip()
                if len(ts_raw) != 12 or not ts_raw.isdigit():
                    continue
                try:
                    dt = datetime.strptime(ts_raw, "%Y%m%d%H%M")
                    op, cl, hi, lo, vol_lots = float(row[1]), float(row[2]), float(row[3]), float(row[4]), float(row[5])
                except (ValueError, TypeError):
                    continue
                if op <= 0 or cl <= 0 or hi < lo or vol_lots < 0:
                    continue
                recs.append({
                    "date": pd.Timestamp(dt),
                    "open": op,
                    "high": hi,
                    "low": lo,
                    "close": cl,
                    "volume": vol_lots * _tx_vol_mult(symbol),
                })
            if recs:
                df = pd.DataFrame(recs).drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
                source_label = "腾讯分钟K线"
    except Exception:
        df = None

    # 2) 新浪分钟 K 线兜底（支持 5/15/30/60/120 分）
    if (df is None or df.empty) and interval in _SINA_MIN_SCALE:
        scale = _SINA_MIN_SCALE[interval]
        try:
            resp = _http_session().get(
                "https://quotes.sina.cn/cn/api/jsonp_v2.php/var_x=/CN_MarketDataService.getKLineData",
                params={"symbol": sym, "scale": str(scale), "ma": "no", "datalen": str(min(320, req_count))},
                timeout=4.0,
            )
            resp.raise_for_status()
            txt = resp.text
            lpar, rpar = txt.find("("), txt.rfind(")")
            if lpar >= 0 and rpar > lpar:
                arr = json.loads(txt[lpar + 1:rpar])
                recs = []
                for item in (arr if isinstance(arr, list) else []):
                    if not isinstance(item, dict):
                        continue
                    try:
                        dt = pd.Timestamp(item["day"])
                        op, hi, lo, cl = float(item["open"]), float(item["high"]), float(item["low"]), float(item["close"])
                        vol = float(item.get("volume") or 0.0)
                    except (KeyError, ValueError, TypeError):
                        continue
                    if op <= 0 or cl <= 0 or hi < lo or vol < 0:
                        continue
                    recs.append({"date": dt, "open": op, "high": hi, "low": lo, "close": cl, "volume": vol})
                if recs:
                    df = pd.DataFrame(recs).drop_duplicates("date", keep="last").sort_values("date").reset_index(drop=True)
                    source_label = "新浪分钟K线"
        except Exception:
            df = None

    if df is None or df.empty:
        return None, ""
    if interval == "120分":
        df = _aggregate_120m(df)
        source_label = f"{source_label}(120分聚合)"

    with _MINUTE_KLINE_LOCK:
        _MINUTE_KLINE_CACHE[cache_key] = (time.monotonic(), df.copy(), source_label)
        while len(_MINUTE_KLINE_CACHE) > 96:
            _MINUTE_KLINE_CACHE.popitem(last=False)
    return df, source_label


def fetch_fiveday_minute(code):
    """按需拉取单只 A 股近 5 个交易日分时曲线（腾讯 day/query）。"""
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"

    now = time.monotonic()
    with _FIVEDAY_LOCK:
        cached = _FIVEDAY_CACHE.get(code)
        if cached is not None and (now - cached[0]) < _MINUTE_KLINE_TTL:
            _FIVEDAY_CACHE.move_to_end(code)
            return cached[1]

    try:
        payload = _ifzq_json("/appstock/app/day/query", {"code": sym}, timeout=4.0, retries=1)
    except Exception:
        return None

    node = (payload.get("data") or {}).get(sym) if isinstance(payload, dict) else None
    raw_days = node.get("data") if isinstance(node, dict) else None
    if not isinstance(raw_days, list) or not raw_days:
        return None

    # 腾讯按新到旧返回，反转为时间递增顺序
    ordered = [d for d in reversed(raw_days) if isinstance(d, dict) and d.get("data")]
    if not ordered:
        return None

    points = []
    days_meta = []
    for day_item in ordered:
        raw_d = str(day_item.get("date") or "").strip()
        if len(raw_d) != 8 or not raw_d.isdigit():
            continue
        trade_date = f"{raw_d[:4]}-{raw_d[4:6]}-{raw_d[6:8]}"
        try:
            day_prec = float(day_item.get("prec"))
        except (TypeError, ValueError):
            day_prec = None
        start_idx = len(points)
        prev_cum_vol = 0.0
        cum_pv = 0.0
        cum_v_fallback = 0.0
        day_count = 0
        for line in (day_item.get("data") or []):
            parts = str(line).split()
            if len(parts) < 3:
                continue
            hm = parts[0]
            if len(hm) != 4 or not hm.isdigit():
                continue
            if not ("0930" <= hm <= "1130" or "1300" <= hm <= "1500"):
                continue
            try:
                price = float(parts[1])
                cum_lots = float(parts[2])
                cum_amt = float(parts[3]) if len(parts) >= 4 else None
            except (ValueError, TypeError):
                continue
            if price <= 0:
                continue
            cum_shares = cum_lots * _tx_vol_mult(symbol)
            delta_shares = max(0.0, cum_shares - prev_cum_vol)
            prev_cum_vol = max(prev_cum_vol, cum_shares)
            if cum_amt is not None and cum_amt > 0 and cum_shares > 0 and code != "sh.000001":
                avg_px = cum_amt / cum_shares
                if not (price * 0.7 <= avg_px <= price * 1.3):
                    avg_px = price
            else:
                cum_pv += price * delta_shares
                cum_v_fallback += delta_shares
                avg_px = (cum_pv / cum_v_fallback) if cum_v_fallback > 0 else price
            hhmm = f"{hm[:2]}:{hm[2:]}"
            points.append({
                "idx": len(points),
                "date": trade_date,
                "time": hhmm,
                "label": f"{trade_date[5:]} {hhmm}",
                "price": round(price, 3),
                "avg": round(avg_px, 3),
                "volume": round(delta_shares, 0),
            })
            day_count += 1
        if day_count > 0:
            days_meta.append({
                "date": trade_date,
                "prev_close": round(day_prec, 3) if day_prec and day_prec > 0 else None,
                "start_idx": start_idx,
                "count": day_count,
            })

    if not points or not days_meta:
        return None

    base_prev_close = days_meta[0]["prev_close"] or points[0]["price"]
    qt_node = node.get("qt")
    qt = qt_node.get(sym) if isinstance(qt_node, dict) else []
    name = str(qt[1]).strip() if isinstance(qt, list) and len(qt) > 1 and qt[1] else ""
    result = {
        "code": code,
        "name": name,
        "date": days_meta[-1]["date"],
        "prev_close": round(base_prev_close, 3),
        "days": days_meta,
        "points": points,
        "source": "腾讯五日分时",
    }
    with _FIVEDAY_LOCK:
        _FIVEDAY_CACHE[code] = (time.monotonic(), result)
        while len(_FIVEDAY_CACHE) > 64:
            _FIVEDAY_CACHE.popitem(last=False)
    return result


def fetch_intraday_minute(code, include_auction=True):
    """Show dated auction quotes until the first continuous-session minute arrives."""
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    now = _quote_now()
    hm = now.strftime("%H:%M")
    if now.weekday() < 5 and "09:15" <= hm < "09:30":
        return _auction_intraday(code, include_auction, now)
    result = _fetch_continuous_intraday(code, include_auction)
    if now.weekday() < 5 and "09:30" <= hm < "09:31" and (result is None or result.get("date") != now.date().isoformat() or not result["points"]):
        return _auction_intraday(code, include_auction, now)
    return result


_DEFAULT_FETCH_INTRADAY_MINUTE = fetch_intraday_minute
_KLINE_QUOTE_LOCK = threading.Lock()
_KLINE_QUOTE_CACHE = OrderedDict()  # code -> (mono, live_info)


def fetch_kline_live_quote(code):
    """K 线专用极速单股实时快照（跳过 240 分钟分时拉取，复用雷达/3秒内存缓存，耗时 ~35ms）。"""
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    now_dt = _quote_now()
    hm = now_dt.strftime("%H:%M")
    if now_dt.weekday() < 5 and "09:15" <= hm < "09:31":
        return fetch_intraday_minute(code, False)
    now_mono = time.monotonic()
    with _KLINE_QUOTE_LOCK:
        hit = _KLINE_QUOTE_CACHE.get(code)
        if hit is not None and (now_mono - hit[0]) < 3.0:
            _KLINE_QUOTE_CACHE.move_to_end(code)
            return hit[1]
    snap = None
    radar = _RADAR_SINGLETON
    if radar is not None and (now_mono - getattr(radar, "_quotes_at", 0.0)) < 5.0:
        cand = getattr(radar, "_last_quotes", {}).get(code)
        if isinstance(cand, dict) and cand.get("close"):
            snap = cand
    if snap is None:
        snaps = _fetch_tencent_snapshots([code], timeout=1.5, attempts=1)
        snap = snaps.get(code)
    if not isinstance(snap, dict) or not snap.get("date") or not snap.get("close"):
        return None
    prev_c = _num_or_none(snap.get("prev_close"))
    high_v = _num_or_none(snap.get("high"))
    low_v = _num_or_none(snap.get("low"))
    amp = round((high_v - low_v) / prev_c * 100.0, 2) if (prev_c and prev_c > 0 and high_v is not None and low_v is not None) else None
    qts = str(snap.get("quote_ts") or "")
    qtime = f"{qts[8:10]}:{qts[10:12]}:{qts[12:14]}" if len(qts) >= 14 else ""
    today_iso = now_dt.date().isoformat()
    is_live = bool(snap["date"] == today_iso and now_dt.weekday() < 5 and "09:15" <= hm <= "15:05")
    prev_clean = _num_or_none(prev_c, 2)
    quote_obj = {
        "date": snap["date"],
        "open": _num_or_none(snap.get("open"), 2),
        "high": _num_or_none(high_v, 2),
        "low": _num_or_none(low_v, 2),
        "close": _num_or_none(snap.get("close"), 2),
        "prev_close": prev_clean,
        "pctChg": _num_or_none(snap.get("pctChg"), 2),
        "amp": amp,
        "turn": _num_or_none(snap.get("turn"), 3),
        "amount": _num_or_none(snap.get("amount"), 2),
        "volume": _num_or_none(snap.get("volume"), 0),
        "no_price_limit": snap.get("no_price_limit") is True,
        "limit_up": _num_or_none(snap.get("limit_up"), 2),
        "limit_down": _num_or_none(snap.get("limit_down"), 2),
        "is_live": is_live,
        "quote_time": qtime,
        "quote_ts": qts,
    }
    res = {
        "date": snap["date"],
        "is_live": is_live,
        "prev_close": prev_clean,
        "name": (snap.get("name") or "").strip(),
        "quote": quote_obj,
    }
    with _KLINE_QUOTE_LOCK:
        _KLINE_QUOTE_CACHE[code] = (time.monotonic(), res)
        _KLINE_QUOTE_CACHE.move_to_end(code)
        while len(_KLINE_QUOTE_CACHE) > 256:
            _KLINE_QUOTE_CACHE.popitem(last=False)
    return res


def _fetch_continuous_intraday(code, include_auction=True):
    """按需拉取单只 A 股当日实时分时（价格/均价VWAP/分时量）与盘口快照（含可选 09:15~09:25 竞价曲线）。"""
    global _INTRADAY_OFFLINE_UNTIL, _INTRADAY_FAIL_STREAK
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"

    now = time.monotonic()
    intra_ttl = _intraday_cache_ttl(_INTRADAY_TTL)
    cache_key = (code, bool(include_auction))
    with _INTRADAY_LOCK:
        cached = _INTRADAY_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < intra_ttl:
            _INTRADAY_CACHE.move_to_end(cache_key)
            return cached[1]
        if now < _INTRADAY_OFFLINE_UNTIL:
            return None

    # 复用独立极速线程池并发拉取腾讯分时、东财 09:15~09:25 竞价曲线与最新逐笔明细（不被大盘/热榜/雷达排队阻塞）
    need_extra = bool(include_auction and code != "sh.000001")
    guess_day = datetime.now(_CHINA_TZ).date().strftime("%Y-%m-%d")
    ticks_future = _QUOTE_POOL.submit(fetch_intraday_ticks, code, 120) if need_extra else None
    auc_future = _QUOTE_POOL.submit(fetch_intraday_auction_curve, code, guess_day) if (need_extra and datetime.now(_CHINA_TZ).weekday() < 5) else None

    try:
        payload = _ifzq_json(
            "/appstock/app/minute/query",
            {"code": sym},
            timeout=2.5,
            retries=1,
        )
    except Exception:
        with _INTRADAY_LOCK:
            _INTRADAY_FAIL_STREAK += 1
            if _INTRADAY_FAIL_STREAK >= 3:
                _INTRADAY_OFFLINE_UNTIL = time.monotonic() + 10.0
        return None
    with _INTRADAY_LOCK:
        _INTRADAY_FAIL_STREAK = 0

    d_root = payload.get("data") if isinstance(payload, dict) else None
    node = d_root.get(sym) if isinstance(d_root, dict) else None
    if not isinstance(node, dict):
        return None
    mnode = node.get("data") if isinstance(node.get("data"), dict) else {}
    raw_date = str(mnode.get("date") or "").strip()
    try:
        if len(raw_date) != 8 or not raw_date.isascii() or not raw_date.isdigit():
            return None
        trade_date = datetime.strptime(raw_date, "%Y%m%d").date().isoformat()
    except ValueError:
        return None

    qt_node = node.get("qt")
    qt = qt_node.get(sym) if isinstance(qt_node, dict) else []
    if (not isinstance(qt, list) or len(qt) < 31 or str(qt[2] or "").strip() not in ("", symbol)
            or len(qt) > 40 and str(qt[40]).strip() == "D"):
        return None

    def _qt_float(idx):
        if len(qt) <= idx:
            return None
        try:
            v = float(qt[idx])
            return v if np.isfinite(v) else None
        except (TypeError, ValueError):
            return None

    qt_name = str(qt[1]).strip() if len(qt) > 1 and qt[1] else ""
    price_now = _qt_float(3)
    prev_close = _qt_float(4)
    open_p = _qt_float(5)
    pct_chg = _qt_float(32)
    high_p = _qt_float(33)
    low_p = _qt_float(34)
    amt_wan = _qt_float(37)
    turn = _qt_float(38)
    limit_up, limit_down, no_price_limit = _qt_price_limits(qt)
    raw_ts = str(qt[30]).strip() if len(qt) > 30 and qt[30] else ""
    stamp = _quote_stamp(raw_ts)
    if stamp is None or stamp.date().isoformat() != trade_date or prev_close is None or prev_close <= 0:
        return None
    quote_time = stamp.strftime("%H:%M:%S")
    if price_now is not None and (price_now <= 0 or pct_chg is not None
            and abs((price_now / prev_close - 1) * 100 - pct_chg) > .06):
        return None

    # 科创板(688/689)成交量单位已是股，其余板块单位为手(×100转股)
    vol_mult = _tx_vol_mult(symbol)
    raw_mins = mnode.get("data") or []
    if not isinstance(raw_mins, list):
        return None
    points = []
    prev_cum_shares = prev_cum_amount = 0.0
    previous_minute = ""
    quote_minute = stamp.hour * 60 + stamp.minute
    for row_index, row in enumerate(raw_mins):
        parts = str(row).split()
        if len(parts) < 3:
            continue
        hhmm_raw = parts[0]
        if len(hhmm_raw) != 4 or not hhmm_raw.isdigit():
            continue
        if not ("0930" <= hhmm_raw <= "1130" or "1300" <= hhmm_raw <= "1500") or hhmm_raw[2:] > "59":
            continue  # 过滤 15:01~15:30 盘后定价切片，保持分时轴严格对应 09:30~15:00 交易时段
        try:
            px = float(parts[1])
            cum_vol_raw = float(parts[2])
            cum_amt = float(parts[3]) if len(parts) >= 4 else None
        except ValueError:
            continue
        if not (math.isfinite(px) and px > 0 and math.isfinite(cum_vol_raw) and cum_vol_raw >= 0):
            continue
        if cum_amt is not None and not math.isfinite(cum_amt):
            cum_amt = None
        if hhmm_raw > raw_ts[8:12]:
            # The final live bucket uses its end label (10:21 at 10:20:52).
            # Keep completed points; the timestamped quote supplies the current price.
            row_minute = int(hhmm_raw[:2]) * 60 + int(hhmm_raw[2:])
            if row_index == len(raw_mins) - 1 and row_minute == quote_minute + 1:
                continue
            return None
        if cum_amt is not None:
            if cum_amt < prev_cum_amount:
                return None
            prev_cum_amount = cum_amt
        cum_shares = cum_vol_raw * vol_mult
        if hhmm_raw <= previous_minute or cum_shares < prev_cum_shares:
            return None
        previous_minute = hhmm_raw
        bar_vol = cum_shares - prev_cum_shares
        prev_cum_shares = cum_shares
        avg_px = None
        if cum_amt is not None and cum_amt >= 0 and cum_shares > 0 and code != "sh.000001":
            cand = cum_amt / cum_shares
            if 0.5 * px <= cand <= 2.0 * px:
                avg_px = cand
        pct_pt = ((px / prev_close) - 1.0) * 100.0 if prev_close and prev_close > 0 else 0.0
        points.append({
            "hhmm": f"{hhmm_raw[:2]}:{hhmm_raw[2:]}",
            "price": round(px, 3),
            "avg": round(avg_px, 3) if avg_px is not None else None,
            "vol": round(bar_vol, 0),
            "pct": round(pct_pt, 2),
        })

    if not points and price_now is None:
        return None

    if price_now is None and points:
        price_now = points[-1]["price"]
    if open_p is None and points:
        open_p = points[0]["price"]
    if high_p is None and points:
        high_p = max(p["price"] for p in points)
    if low_p is None and points:
        low_p = min(p["price"] for p in points)
    if pct_chg is None and prev_close and price_now:
        pct_chg = (price_now / prev_close - 1.0) * 100.0
    if not no_price_limit and (limit_up is None or limit_down is None) and code != "sh.000001" and prev_close and prev_close > 0:
        ratio = _board_limit_ratio(code, qt_name, trade_date)
        if limit_up is None:
            limit_up = _price_limit(prev_close, ratio)
        if limit_down is None:
            limit_down = _price_limit(prev_close, -ratio)
    amp = ((high_p - low_p) / prev_close * 100.0) if (high_p is not None and low_p is not None and prev_close) else 0.0
    amount_yuan = amt_wan * 10000.0 if amt_wan is not None else None
    quote_volume = _qt_float(6)
    total_shares = quote_volume * vol_mult if quote_volume is not None and quote_volume >= 0 else prev_cum_shares

    now_dt = datetime.now(_CHINA_TZ)
    today_s = now_dt.strftime("%Y-%m-%d")
    hm = now_dt.strftime("%H:%M")
    is_live = (trade_date == today_s) and (now_dt.weekday() < 5) and ("09:15" <= hm <= "15:05")

    if include_auction:
        if auc_future is not None and trade_date == guess_day:
            try:
                auc_pts = auc_future.result(timeout=1.2) or []
            except Exception:
                auc_pts = []
        else:
            auc_pts = fetch_intraday_auction_curve(code, trade_date=trade_date)
    else:
        auc_pts = []
    orderbook = _parse_orderbook_from_qt(qt, symbol=symbol) if (include_auction and code != "sh.000001") else None
    ticks = []
    if ticks_future is not None:
        try:
            ticks = ticks_future.result(timeout=0.8) or []
        except Exception:
            ticks = []

    res = {
        "code": code,
        "name": qt_name,
        "date": trade_date,
        "quote_ts": raw_ts,
        "quote_time": quote_time or (points[-1]["hhmm"] if points else ""),
        "is_live": is_live,
        "prev_close": round(prev_close, 3) if prev_close is not None else None,
        "no_price_limit": no_price_limit,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "quote": {
            "date": trade_date,
            "quote_ts": raw_ts,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": price_now,
            "pctChg": pct_chg,
            "amp": amp,
            "turn": turn,
            "amount": amount_yuan,
            "volume": total_shares,
            "no_price_limit": no_price_limit,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "is_live": is_live,
            "quote_time": quote_time or (points[-1]["hhmm"] if points else ""),
        },
        "points": points,
        "auction_points": auc_pts,
        "orderbook": orderbook,
        "ticks": ticks,
    }
    with _INTRADAY_LOCK:
        _INTRADAY_CACHE[cache_key] = (time.monotonic(), res)
        _INTRADAY_CACHE.move_to_end(cache_key)
        while len(_INTRADAY_CACHE) > 64:
            _INTRADAY_CACHE.popitem(last=False)
    return res


_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = OrderedDict()
_INDEX_OFFLINE_UNTIL = 0.0
_INDEX_TTL = 3.0


def _fetch_sina_snapshots(codes, timeout=4.5):
    """新浪 hq.sinajs.cn 批量实时五档快照兜底（腾讯主源整体异常时触发，不拖慢正常扫描）。"""
    clean = [c for c in dict.fromkeys(codes or []) if isinstance(c, str) and re.fullmatch(r"(?:sh|sz)\.\d{6}", c)]
    if not clean:
        return {}
    out = {}
    sess = _http_session()
    for i in range(0, len(clean), 80):
        chunk = clean[i:i + 80]
        syms = [c.replace(".", "") for c in chunk]
        try:
            resp = sess.get(
                f"https://hq.sinajs.cn/list={','.join(syms)}",
                headers={"Referer": "https://finance.sina.com.cn"},
                timeout=timeout,
            )
            resp.raise_for_status()
            resp.encoding = "gbk"
        except Exception:
            continue
        for line in resp.text.splitlines():
            m = re.match(r'\s*var\s+hq_str_(sh|sz)(\d{6})="([^"]*)";?', line)
            if not m:
                continue
            code = f"{m.group(1)}.{m.group(2)}"
            parts = m.group(3).split(",")
            if len(parts) < 32:
                continue
            try:
                name = parts[0].strip()
                open_p, prev_close, close_p = float(parts[1]), float(parts[2]), float(parts[3])
                high_p, low_p = float(parts[4]), float(parts[5])
                volume, amount = float(parts[8]), float(parts[9])
                date_s, time_s = parts[30].strip(), parts[31].strip()
            except ValueError:
                continue
            if not (re.fullmatch(r"\d{4}-\d{2}-\d{2}", date_s) and re.fullmatch(r"\d{2}:\d{2}:\d{2}", time_s)):
                continue
            if not all(math.isfinite(v) for v in (open_p, prev_close, close_p, high_p, low_p, volume, amount)):
                continue
            if close_p <= 0 or prev_close <= 0:
                continue
            pct_chg = round((close_p / prev_close - 1.0) * 100.0, 2)
            bid_vol, ask_vol = 0.0, 0.0
            for idx_b in (10, 12, 14, 16, 18):
                try:
                    q = float(parts[idx_b])
                    if math.isfinite(q) and q > 0:
                        bid_vol += q / 100.0
                except (IndexError, ValueError):
                    pass
            for idx_a in (20, 22, 24, 26, 28):
                try:
                    q = float(parts[idx_a])
                    if math.isfinite(q) and q > 0:
                        ask_vol += q / 100.0
                except (IndexError, ValueError):
                    pass
            try:
                best_bid, best_bid_shares = float(parts[11]), float(parts[10])
                if not (math.isfinite(best_bid) and math.isfinite(best_bid_shares)):
                    best_bid = best_bid_shares = None
            except (IndexError, ValueError):
                best_bid = best_bid_shares = None
            try:
                best_ask, best_ask_shares = float(parts[21]), float(parts[20])
                if not (math.isfinite(best_ask) and math.isfinite(best_ask_shares)):
                    best_ask = best_ask_shares = None
            except (IndexError, ValueError):
                best_ask = best_ask_shares = None
            ts = date_s.replace("-", "") + time_s.replace(":", "")
            out[code] = {
                "date": date_s,
                "code": code,
                "name": name,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "prev_close": prev_close,
                "volume": volume,
                "amount": amount,
                "turn": float("nan"),
                "pctChg": pct_chg,
                "isST": "1" if "ST" in name.upper() else "0",
                "status": "",
                "is_delisted": False,
                "no_price_limit": False,
                "bid_vol": bid_vol,
                "ask_vol": ask_vol,
                "outer_vol": None,
                "inner_vol": None,
                "limit_up": None,
                "limit_down": None,
                "quote_ts": ts,
                "float_market_cap": None,
                "best_bid": best_bid,
                "best_bid_shares": best_bid_shares,
                "best_ask": best_ask,
                "best_ask_shares": best_ask_shares,
            }
    return out


def _fetch_sina_index_quote(code="sh.000001"):
    """新浪大盘指数快照兜底（仅在腾讯 qt.gtimg.cn 失败时触发）。"""
    snaps = _fetch_sina_snapshots([code], timeout=4.0)
    sn = snaps.get(code)
    if not sn:
        return None
    now_dt = _quote_now()
    stamp = _quote_stamp(sn["quote_ts"], now=now_dt)
    if stamp is None:
        return None
    price, prev_close = sn["close"], sn["prev_close"]
    change = round(price - prev_close, 2)
    auction = _is_auction_quote(stamp, now_dt)
    is_live = now_dt.weekday() < 5 and (_quote_time_status(stamp, now=now_dt) == "live" or auction)
    return {
        "available": True,
        "code": code,
        "name": sn["name"] or "上证指数",
        "price": round(price, 2),
        "prev_close": round(prev_close, 2),
        "open": round(sn["open"], 2),
        "high": round(sn["high"], 2),
        "low": round(sn["low"], 2),
        "change": change,
        "pctChg": round(sn["pctChg"], 2),
        "amount_yi": round(sn["amount"] / 1e8, 2) if sn["amount"] > 0 else None,
        "phase": "auction" if auction else None,
        "date": stamp.date().isoformat(),
        "quote_time": stamp.strftime("%H:%M:%S"),
        "quote_ts": sn["quote_ts"],
        "is_live": is_live,
    }


def fetch_ex_dividends(code):
    """已实施分红送转：[(除权除息日, 每股派息, 每股送转)]，按日期升序；请求失败抛出异常，不当作没有分红。"""
    market, symbol = code.split(".")
    payload = _https_json("https://datacenter.eastmoney.com/securities/api/data/v1/get", {
        "reportName": "RPT_SHAREBONUS_DET", "columns": "SECUCODE,EX_DIVIDEND_DATE,PRETAX_BONUS_RMB,BONUS_RATIO,IT_RATIO",
        "filter": f'(SECUCODE="{symbol}.{market.upper()}")', "sortColumns": "EX_DIVIDEND_DATE", "sortTypes": "-1",
        "pageNumber": 1, "pageSize": 20, "source": "HSF10", "client": "PC",
    }, "https://emweb.securities.eastmoney.com/", timeout=4, retries=1)
    result = payload.get("result")
    if result is None:
        if payload.get("code") == 9201:  # 数据中心明确返回“数据为空”：从未分红。
            return []
        raise RuntimeError("分红送转接口未返回有效数据")
    events = []
    for row in result["data"]:
        day = str(row.get("EX_DIVIDEND_DATE") or "")[:10]
        if row.get("SECUCODE") != f"{symbol}.{market.upper()}" or not _valid_market_date(day, "2100-12-31"):
            continue
        cash, bonus, transfer = (float(row.get(k) or 0) / 10 for k in ("PRETAX_BONUS_RMB", "BONUS_RATIO", "IT_RATIO"))
        if cash + bonus + transfer > 0:
            events.append((day, round(cash, 6), round(bonus + transfer, 6)))
    return sorted(events)


def fetch_index_quote(code="sh.000001"):
    """按需拉取大盘指数（默认上证指数 sh.000001）实时快照，3 秒内存缓存，失败返回 None。"""
    global _INDEX_OFFLINE_UNTIL
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"

    now = time.monotonic()
    with _INDEX_LOCK:
        cached = _INDEX_CACHE.get(code)
        if cached is not None and (now - cached[0]) < _INDEX_TTL:
            return cached[1]
        if now < _INDEX_OFFLINE_UNTIL:
            return None

    # 同花顺官方指数快照优先，额度耗尽或未配置自动切腾讯/新浪兜底
    if hithink.is_available():
        try:
            ht_idx = hithink.fetch_index_snapshot(code)
            if ht_idx:
                with _INDEX_LOCK:
                    _INDEX_CACHE[code] = (time.monotonic(), ht_idx)
                    _INDEX_CACHE.move_to_end(code)
                    while len(_INDEX_CACHE) > 32:
                        _INDEX_CACHE.popitem(last=False)
                return ht_idx
        except Exception:
            pass

    try:
        resp = _http_session().get(f"https://qt.gtimg.cn/q={sym}", timeout=4)
        resp.raise_for_status()
        resp.encoding = "gbk"
        match = re.search(rf'v_{sym}="([^"]*)"', resp.text)
        if not match:
            return None
        parts = match.group(1).split("~")
        if len(parts) < 38:
            return None
        price = float(parts[3])
        prev_close = float(parts[4])
        open_p = float(parts[5])
        change = float(parts[31])
        pct_chg = float(parts[32])
        high_p = float(parts[33])
        low_p = float(parts[34])
        amt_wan = float(parts[37]) if parts[37] else 0.0
    except Exception:
        fb = _fetch_sina_index_quote(code)
        if fb:
            with _INDEX_LOCK:
                _INDEX_CACHE[code] = (time.monotonic(), fb)
                _INDEX_CACHE.move_to_end(code)
            return fb
        with _INDEX_LOCK:
            _INDEX_OFFLINE_UNTIL = time.monotonic() + 20.0
        return None

    if not (math.isfinite(price) and price > 0 and all(
        math.isfinite(v) for v in (prev_close, open_p, change, pct_chg, high_p, low_p, amt_wan)
    )):
        return None
    now_dt = _quote_now()
    stamp = _quote_stamp(parts[30].strip(), now=now_dt)
    if (stamp is None or parts[2].strip() not in ("", symbol) or prev_close <= 0
            or abs(price - prev_close - change) > .02 or abs((price / prev_close - 1) * 100 - pct_chg) > .06):
        return None
    trade_date = stamp.date().isoformat()
    quote_time = stamp.strftime("%H:%M:%S")
    auction = _is_auction_quote(stamp, now_dt)
    is_live = now_dt.weekday() < 5 and (_quote_time_status(stamp, now=now_dt) == "live" or auction)

    res = {
        "available": True,
        "code": code,
        "name": (parts[1].strip() or "上证指数"),
        "price": round(price, 2),
        "prev_close": round(prev_close, 2),
        "open": round(open_p, 2),
        "high": round(high_p, 2),
        "low": round(low_p, 2),
        "change": round(change, 2),
        "pctChg": round(pct_chg, 2),
        "amount_yi": round(amt_wan / 10000.0, 2) if amt_wan > 0 else None,
        "phase": "auction" if auction else None,
        "date": trade_date,
        "quote_time": quote_time,
        "quote_ts": parts[30].strip(),
        "is_live": is_live,
    }
    with _INDEX_LOCK:
        _INDEX_CACHE[code] = (time.monotonic(), res)
        _INDEX_CACHE.move_to_end(code)
        while len(_INDEX_CACHE) > 32:
            _INDEX_CACHE.popitem(last=False)
    return res


def _history_eastmoney(code, start, end, name="", timeout=12, retries=3):
    """东方财富前复权日线接口：返回含换手率、成交额的完整日线（所有板块成交量均以手为单位）。"""
    market, symbol = code.split(".")
    secid = f"{'1' if market == 'sh' else '0'}.{symbol}"
    payload = _https_json(
        "https://push2his.eastmoney.com/api/qt/stock/kline/get",
        {
            "secid": secid,
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
            "klt": "101",
            "fqt": "1",
            "beg": start.replace("-", ""),
            "end": end.replace("-", ""),
        },
        "https://quote.eastmoney.com/",
        timeout=timeout,
        retries=retries,
        allow_failover=False,
    )
    data = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(data, dict):
        raise RuntimeError(f"东方财富未返回 {code} 数据")
    if (("code" in data and str(data["code"]) != symbol)
            or ("market" in data and str(data["market"]) != secid[0])):
        raise RuntimeError(f"东方财富日线与请求的 {code} 代码或市场不符")
    through = min(end, datetime.now(_CHINA_TZ).date().isoformat())
    klines = data.get("klines") or []
    is_st = "1" if "ST" in (name or "").upper() else "0"
    parsed = []
    for line in klines:
        if not isinstance(line, str):
            continue
        parts = line.split(",")
        if len(parts) < 11:
            continue
        d_str = parts[0]
        if not _valid_market_date(d_str, through, start):
            continue
        try:
            open_p = float(parts[1])
            close_p = float(parts[2])
            high_p = float(parts[3])
            low_p = float(parts[4])
            vol_lots = float(parts[5])
            amt_yuan = float(parts[6])
            pct_chg = float(parts[8])
        except ValueError:
            continue
        try:
            turn = float(parts[10])
        except ValueError:
            turn = float("nan")
        parsed.append({
            "date": d_str,
            "code": code,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": close_p,
            "volume": vol_lots * 100.0,
            "amount": amt_yuan,
            "turn": turn,
            "pctChg": pct_chg,
            "isST": is_st,
        })
    cols = ["date", "code", "open", "high", "low", "close", "volume", "amount", "turn", "pctChg", "isST"]
    frame = pd.DataFrame(parsed, columns=cols)
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
        frame = _sanitize_ohlcv(frame.dropna(subset=["close"])).sort_values("date")
    frame["turn_source"] = "东方财富"
    return frame


_THS_TURNOVER_LOCK = threading.Lock()
_THS_TURNOVER_CACHE = {}  # (code, bucket, period) -> (expires_mono, result)


def _ths_turnover(code, cache_bucket, period="last"):
    """读取同花顺日线成交量、成交额与换手率（成功结果缓存，空/失败仅短缓存 20s）。"""
    key = (code, cache_bucket, period)
    now = time.monotonic()
    with _THS_TURNOVER_LOCK:
        hit = _THS_TURNOVER_CACHE.get(key)
        if hit is not None and now < hit[0]:
            return hit[1]
    symbol = code.split(".")[1]
    try:
        response = _http_session().get(
            f"https://d.10jqka.com.cn/v6/line/hs_{symbol}/00/{period}.js",
            headers={"Referer": "https://stockpage.10jqka.com.cn/"}, timeout=3,
        )
        response.raise_for_status()
        callback, _, payload = response.text.partition("(")
        if callback.strip() != f"quotebridge_v6_line_hs_{symbol}_00_{period}":
            return {}
        raw = json.loads(payload.rsplit(")", 1)[0])
        if not isinstance(raw, dict) or not isinstance(raw.get("data"), str):
            return {}
        result = {}
        for line in raw["data"].split(";"):
            fields = line.split(",")
            if len(fields) >= 8 and re.fullmatch(r"[0-9]{8}", fields[0]):
                val = _num_or_none(fields[7], 3)
                if val is not None and val >= 0:
                    day = fields[0]
                    dkey = f"{day[:4]}-{day[4:6]}-{day[6:]}"
                    if dkey in result or (period != "last" and day[:4] != period):
                        return {}
                    result[dkey] = (val, "同花顺", _num_or_none(fields[5], 0), _num_or_none(fields[6], 2))
        ttl = 86400.0 if (period != "last" and result) else (120.0 if result else 20.0)
        with _THS_TURNOVER_LOCK:
            _THS_TURNOVER_CACHE[key] = (time.monotonic() + ttl, result)
            while len(_THS_TURNOVER_CACHE) > 256:
                _THS_TURNOVER_CACHE.pop(next(iter(_THS_TURNOVER_CACHE)))
        return result
    except (requests.RequestException, ValueError, TypeError, KeyError):
        with _THS_TURNOVER_LOCK:
            _THS_TURNOVER_CACHE[key] = (time.monotonic() + 20.0, {})
        return {}


def _clear_ths_turnover_cache():
    with _THS_TURNOVER_LOCK:
        _THS_TURNOVER_CACHE.clear()


_ths_turnover.cache_clear = _clear_ths_turnover_cache


_EM_TURNOVER_OFFLINE_UNTIL = 0.0
_EM_TURNOVER_FAIL_STREAK = 0
_EM_TURNOVER_LOCK = threading.Lock()
_EM_TURNOVER_CACHE = {}  # (code, start, end, bucket) -> (expires_mono, result)


def _em_turnover(code, start, end, cache_bucket):
    global _EM_TURNOVER_OFFLINE_UNTIL, _EM_TURNOVER_FAIL_STREAK
    key = (code, start, end, cache_bucket)
    now = time.monotonic()
    with _EM_TURNOVER_LOCK:
        hit = _EM_TURNOVER_CACHE.get(key)
        if hit is not None and now < hit[0]:
            return hit[1]
        if now < _EM_TURNOVER_OFFLINE_UNTIL:
            return {}
    try:
        frame = _history_eastmoney(code, start, end, timeout=1.6, retries=0)
        result = {
            row.date.strftime("%Y-%m-%d"): (float(row.turn), "东方财富", row.volume, _num_or_none(row.amount, 2))
            for row in frame.itertuples(index=False) if np.isfinite(row.turn) and row.turn >= 0
        }
        with _EM_TURNOVER_LOCK:
            _EM_TURNOVER_FAIL_STREAK = 0
            _EM_TURNOVER_CACHE[key] = (time.monotonic() + (120.0 if result else 30.0), result)
            while len(_EM_TURNOVER_CACHE) > 128:
                _EM_TURNOVER_CACHE.pop(next(iter(_EM_TURNOVER_CACHE)))
        return result
    except (RuntimeError, OSError, TimeoutError):
        with _EM_TURNOVER_LOCK:
            _EM_TURNOVER_FAIL_STREAK += 1
            if _EM_TURNOVER_FAIL_STREAK >= 1:
                _EM_TURNOVER_OFFLINE_UNTIL = time.monotonic() + 120.0
        return {}
    except (ValueError, TypeError, KeyError):
        return {}


_EM_TURNOVER_QUOTE_CACHE = {}  # (code, bucket) -> (expires_mono, result)


def _em_turnover_quote(code, cache_bucket):
    key = (code, cache_bucket)
    now = time.monotonic()
    with _EM_TURNOVER_LOCK:
        hit = _EM_TURNOVER_QUOTE_CACHE.get(key)
        if hit is not None and now < hit[0]:
            return hit[1]
        if now < _EM_TURNOVER_OFFLINE_UNTIL:
            return None
    market, symbol = code.split(".")
    secid = f"{'1' if market == 'sh' else '0'}.{symbol}"
    for host in ("push2", "push2test"):
        try:
            response = _https_json(
                f"https://{host}.eastmoney.com/api/qt/stock/get",
                {"secid": secid, "fltt": 2, "fields": "f47,f48,f57,f86,f168"},
                "https://data.eastmoney.com/", timeout=2, retries=1,
            )
            quote = response.get("data") or {}
            if str(quote.get("f57")) != symbol:
                continue
            turn = _num_or_none(quote.get("f168"), 3)
            volume_lots = _num_or_none(quote.get("f47"), 2)
            ts = _num_or_none(quote.get("f86"), 0)
            if ts and ts > 0 and turn is not None and turn >= 0 and volume_lots is not None and volume_lots > 0:
                res = (datetime.fromtimestamp(ts, _CHINA_TZ).date().isoformat(),
                       turn, volume_lots * 100, _num_or_none(quote.get("f48"), 2))
                with _EM_TURNOVER_LOCK:
                    _EM_TURNOVER_QUOTE_CACHE[key] = (time.monotonic() + 120.0, res)
                    while len(_EM_TURNOVER_QUOTE_CACHE) > 128:
                        _EM_TURNOVER_QUOTE_CACHE.pop(next(iter(_EM_TURNOVER_QUOTE_CACHE)))
                return res
        except (RuntimeError, ValueError, TypeError, AttributeError, OSError, OverflowError):
            continue
    return None


def _same_daily_volume(actual, expected):
    # 腾讯部分日线按整手四舍五入；两边均为逐股数据时必须相等。
    return (actual is not None and expected is not None and actual > 0 and expected > 0
            and (actual == expected or (abs(actual - expected) <= 50 and (actual % 100 == 0 or expected % 100 == 0))))


def fetch_kline_daily_stats(code, days, latest_volume=None):
    if not days or not code or _norm_ashare_code(code) != code:
        return {}
    bucket = int(time.monotonic() // 120)
    today = datetime.now(_CHINA_TZ).date().isoformat()
    volumes = latest_volume if isinstance(latest_volume, dict) else {max(days): latest_volume}

    def usable(day, volume):
        if latest_volume is None and day < today:  # 单独查询历史接口，无待合并的 K 线。
            return volume is not None and volume > 0
        return _same_daily_volume(volume, volumes.get(day))

    # 日线与盘中优先使用一致的流通股本口径。同花顺公开日线使用不同分母，不能覆盖东财原值。
    eastmoney = _em_turnover(code, min(days), max(days), bucket)
    result = {day: (turn, source, amount) for day, (turn, source, volume, amount) in eastmoney.items()
              if day in days and usable(day, volume)}
    if today in days and today not in result and (volumes.get(today) or 0) > 0:
        quote = _em_turnover_quote(code, bucket)
        if quote and quote[0] == today and usable(today, quote[2]):
            result[today] = (quote[1], "东方财富快照", quote[3])
    missing = days.difference(result)
    if not missing:
        return result
    hist_years = {day[:4] for day in missing if day[:4] < today[:4]}
    if not hist_years:
        ths = dict(_ths_turnover(code, bucket))
    else:
        f_last = _LIVE_POOL.submit(_ths_turnover, code, bucket)
        year_futures = [
            _LIVE_POOL.submit(_ths_turnover, code, bucket // 720, year)
            for year in hist_years
        ]
        ths = dict(f_last.result())
        for future in as_completed(year_futures):
            for day, row in future.result().items():
                ths.setdefault(day, row)
    # 若当年较早日期不在 last.js 窗口内，补拉当年全年文件。
    extra_years = {day[:4] for day in missing.difference(ths) if day < today and day[:4] not in hist_years}
    if extra_years:
        extra_futures = [
            _LIVE_POOL.submit(_ths_turnover, code, bucket if year == today[:4] else bucket // 720, year)
            for year in extra_years
        ]
        for future in as_completed(extra_futures):
            for day, row in future.result().items():
                ths.setdefault(day, row)
    result.update({day: (turn, "同花顺公开日线口径", amount)
                   for day, (turn, source, volume, amount) in ths.items()
                   if day in missing and usable(day, volume)})
    return result


def _fill_public_turnover(code, frame, end):
    """同花顺历史线的 turnover 是成交额而非换手率：按成交量独立核验后，用东财/同花顺公开日线补齐缺失的换手率。"""
    if frame is None or frame.empty or "turn" not in frame.columns or "volume" not in frame.columns:
        return frame
    dates = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    missing = frame["turn"].isna() & dates.le(str(end)[:10])
    if not missing.any():
        return frame
    expected = {d: float(v) for d, v, flag in zip(dates, frame["volume"], missing) if flag and pd.notna(v) and v > 0}
    if not expected:
        return frame
    try:
        stats = fetch_kline_daily_stats(code, set(expected), latest_volume=expected)
    except Exception:
        return frame
    if not stats:
        return frame
    out = frame.copy()
    turn = pd.to_numeric(dates.map(lambda d: stats[d][0] if d in stats else None), errors="coerce")
    source = dates.map(lambda d: stats[d][1] if d in stats else None)
    amount = pd.to_numeric(dates.map(lambda d: stats[d][2] if d in stats else None), errors="coerce")
    out.loc[missing, "turn"] = turn[missing]
    out.loc[missing, "turn_source"] = source[missing]
    if "amount" in out.columns:
        fill_amt = missing & out["amount"].isna() & amount.notna()
        out.loc[fill_amt, "amount"] = amount[fill_amt]
    return out


def _history_sina(code, start, end, name=""):
    """新浪财经前复权日线备用源（独立于东财/腾讯，成交量单位为股，叠加 qfq.js 前复权因子）。"""
    market, symbol = code.split(".")
    sym = f"{market}{symbol}"
    today = datetime.now(_CHINA_TZ).date().isoformat()
    ref_end = max(pd.Timestamp(end), pd.Timestamp(today))
    days = min(1023, max(120, (ref_end - pd.Timestamp(start)).days + 45))
    session = _http_session()
    resp = session.get(
        f"https://quotes.sina.cn/cn/api/jsonp_v2.php/var%20_{sym}=/CN_MarketDataService.getKLineData",
        params={"symbol": sym, "scale": "240", "ma": "no", "datalen": str(days)},
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=12,
    )
    resp.raise_for_status()
    m = re.search(r"\((\[.*\])\)", resp.text, re.S)
    if not m:
        raise RuntimeError(f"新浪日线接口未返回 {code} 数据")
    bars = json.loads(m.group(1))
    if not bars:
        raise RuntimeError(f"新浪日线返回空列表: {code}")

    # 拉取前复权因子（按日期降序，价格 / 对应区间因子 = 前复权价）
    qfq_factors = []
    qf_resp = session.get(
        f"https://finance.sina.com.cn/realstock/company/{sym}/qfq.js",
        headers={"Referer": "https://finance.sina.com.cn/"},
        timeout=8,
    )
    if qf_resp.status_code != 200:
        raise RuntimeError(f"新浪前复权因子请求失败 ({qf_resp.status_code}): {code}")
    if qf_resp.status_code == 200:
        qm = re.search(r"(\{.*\})", qf_resp.text, re.S)
        if qm:
            raw_data = json.loads(qm.group(1)).get("data") or []
            for item in raw_data:
                d_s, f_s = item.get("d"), item.get("f")
                if d_s and f_s:
                    fv = float(f_s)
                    if fv > 0:
                        qfq_factors.append((str(d_s), fv))
            qfq_factors.sort(key=lambda x: x[0], reverse=True)
    if not qfq_factors:
        raise RuntimeError(f"新浪未返回可核验的前复权因子: {code}")

    def _factor_for(d_str):
        for fd, fv in qfq_factors:
            if d_str >= fd:
                return fv
        return qfq_factors[-1][1] if qfq_factors else 1.0

    parsed = []
    is_st = "1" if "ST" in (name or "").upper() else "0"
    for bar in bars:
        stamp = bar.get("day") if isinstance(bar, dict) else None
        if not isinstance(stamp, str):
            continue
        d_str = stamp[:10]
        if not _valid_market_date(d_str, today):
            continue
        if len(stamp) != 10:
            try:
                if datetime.fromisoformat(stamp).isoformat(sep=" ") != stamp:
                    continue
            except ValueError:
                continue
        try:
            op = float(bar["open"])
            hi = float(bar["high"])
            lo = float(bar["low"])
            cl = float(bar["close"])
            vol = float(bar["volume"])
        except (KeyError, ValueError, TypeError):
            continue
        raw_amt = _num_or_none(bar.get("amount"), 2)
        fac = _factor_for(d_str)
        if fac != 1.0:
            op, hi, lo, cl = op / fac, hi / fac, lo / fac, cl / fac
        parsed.append({
            "date": d_str,
            "code": code,
            "open": round(op, 4),
            "high": round(hi, 4),
            "low": round(lo, 4),
            "close": round(cl, 4),
            "volume": vol,
            "amount": raw_amt,
            "turn": float("nan"),
            "isST": is_st,
        })
    if not parsed:
        raise RuntimeError(f"新浪日线解析为空: {code}")
    frame = pd.DataFrame(parsed).sort_values("date")
    if frame.date.min() > end:
        raise RuntimeError(f"新浪仅返回近期日线，未覆盖 {code} 请求的历史区间")
    frame["pctChg"] = frame["close"].pct_change().mul(100.0)
    frame = frame[(frame["date"] >= start) & (frame["date"] <= end)].copy()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
        frame = _sanitize_ohlcv(frame.dropna(subset=["close"])).sort_values("date")
    return frame

def _history_frames_agree(left, right):
    """两个独立历史源是否逐日一致：交易日集合相同，成交量（允许腾讯按手取整的差异）与收盘价吻合。"""
    if left is None or right is None or left.empty or right.empty:
        return False
    cols = ("date", "close", "volume")
    if any(c not in left.columns or c not in right.columns for c in cols):
        return False
    a = left.loc[pd.to_numeric(left["volume"], errors="coerce") > 0, list(cols)].copy()
    b = right.loc[pd.to_numeric(right["volume"], errors="coerce") > 0, list(cols)].copy()
    if len(a) < 2 or len(a) != len(b):
        return False
    a["date"] = pd.to_datetime(a["date"]).dt.strftime("%Y-%m-%d")
    b["date"] = pd.to_datetime(b["date"]).dt.strftime("%Y-%m-%d")
    a = a.sort_values("date").reset_index(drop=True)
    b = b.sort_values("date").reset_index(drop=True)
    if not a["date"].equals(b["date"]):
        return False
    va = pd.to_numeric(a["volume"], errors="coerce").to_numpy(float)
    vb = pd.to_numeric(b["volume"], errors="coerce").to_numpy(float)
    ca = pd.to_numeric(a["close"], errors="coerce").to_numpy(float)
    cb = pd.to_numeric(b["close"], errors="coerce").to_numpy(float)
    if not (np.isfinite(va).all() and np.isfinite(vb).all() and np.isfinite(ca).all() and np.isfinite(cb).all()):
        return False
    if not np.all((np.abs(va - vb) <= 50) | (np.abs(va - vb) <= np.maximum(va, vb) * 0.001)):
        return False
    # 前复权基准与舍入位数不同时绝对价会有微小差异（腾讯两位小数），相对误差不得超过 1%。
    return bool(np.all(np.abs(ca - cb) <= np.maximum(0.00501, np.minimum(np.abs(ca), np.abs(cb)) * 0.01)))


def _consensus_history(code, name, start, end):
    """旧缓存与单一历史源冲突时的独立核验：Baostock 与新浪（均精确到分）优先，
    两者不可用时由腾讯作为第二票；只有两个来源逐日一致才返回共识行情，否则返回 None。"""
    frames = {}
    if _baostock_allowed():
        try:
            frames["baostock"] = _query(lambda: _history(code, start, end))
        except Exception:
            _mark_baostock_down()
    try:
        frames["sina"] = _history_sina(code, start, end, name=name)
    except Exception:
        pass
    pair = None
    if "baostock" in frames and "sina" in frames:
        if _history_frames_agree(frames["baostock"], frames["sina"]):
            pair = ("baostock", "sina")
    elif len(frames) == 1:
        try:
            frames["tencent"] = _history_http(code, start, end, name=name)
        except Exception:
            pass
    if pair is None:
        for a, b in (("baostock", "tencent"), ("sina", "tencent")):
            if a in frames and b in frames and _history_frames_agree(frames[a], frames[b]):
                pair = (a, b)
                break
    if pair is None:
        return None
    frame = frames[pair[0]].copy()
    frame["date"] = pd.to_datetime(frame["date"])
    frame = frame.loc[pd.to_numeric(frame["volume"], errors="coerce") > 0].sort_values("date")
    return None if frame.empty else frame


def _dated_st_map(code, start, end):
    """Baostock 官方逐日风险警示状态（仅取日期与 isST 两列）。"""
    result = bs.query_history_k_data_plus(code, "date,isST", start_date=start, end_date=end, frequency="d", adjustflag="2")
    frame = _rows(result)
    if frame.empty:
        return {}
    return {str(d)[:10]: ("1" if str(v) == "1" else "0") for d, v in zip(frame["date"], frame["isST"]) if str(v) in ("0", "1")}


def _correct_constant_st(code, frame):
    """非 Baostock 历史源只带“今日是否 ST”，不能把今日状态套用到整个回补区间：
    在 ST 涨跌幅限制更窄的交易日，涨跌幅明显超出该限制即可证明当日并非 ST。"""
    if frame is None or frame.empty or "isST" not in frame.columns or "pctChg" not in frame.columns:
        return frame
    mask = frame["isST"].astype(str).eq("1")
    if not mask.any():
        return frame
    dates = pd.to_datetime(frame["date"]).dt.strftime("%Y-%m-%d")
    st_ratio = dates.map(lambda d: _board_limit_ratio(code, "ST", d)).astype(float)
    norm_ratio = dates.map(lambda d: _board_limit_ratio(code, "", d)).astype(float)
    pct = pd.to_numeric(frame["pctChg"], errors="coerce").abs()
    flip = mask & st_ratio.lt(norm_ratio) & pct.gt(st_ratio * 100 + 0.6)
    if flip.any():
        frame = frame.copy()
        frame.loc[flip, "isST"] = "0"
    return frame




# 旧版股票池按 -1/-1 排除了正常交易的新股。升级后仅在首次同步刷新，后续复用七天缓存。
_UNIVERSE_RULE_VERSION = "qt-status-v3-302"
_UNIVERSE_REFRESH_LOCK = threading.Lock()


def _get_universe_for_sync(day_str, force=False):
    with _UNIVERSE_REFRESH_LOCK:
        return _load_universe_for_sync(day_str, force)


def _load_universe_for_sync(day_str, force):
    cached = db.cache_universe_load()
    updated_date = db._setting_get("stock_list_updated_date", "")
    if (not force and len(cached) >= 4000 and updated_date
            and db._setting_get("stock_list_rule_version", "") == _UNIVERSE_RULE_VERSION):
        try:
            age_days = (datetime.now(_CHINA_TZ).date() - pd.Timestamp(updated_date).date()).days
            if 0 <= age_days <= 7:
                return cached, updated_date, "本地股票池缓存"
        except Exception:
            pass
    stocks, list_date, list_source = _fetch_stock_list(day_str)
    if stocks.empty:
        return [], list_date, list_source
    if len(cached) >= 1000 and len(stocks) < len(cached) * 0.9:
        raise RuntimeError("在线股票列表明显不完整，已保留本地股票池，请稍后重试")
    # A partial batch can lose existing symbols even when IPOs keep the total unchanged.
    listed = set(stocks["code"])
    missing = [(c, n) for c, n in cached if c not in listed]
    if missing:
        day = _probe_snapshot_date()
        quotes = (_fetch_tencent_snapshots(missing, timeout=4, attempts=1)
                  if _valid_market_date(day, day_str) else {})
        retained = [(c, n) for c, n in missing if not (
            _inactive_snapshot(c, quotes.get(c), day) and quotes[c]["status"] == "D")]
        if retained:
            stocks = pd.concat([stocks, pd.DataFrame(retained, columns=["code", "code_name"])], ignore_index=True)
    db.cache_universe_save(stocks)
    db._setting_set("stock_list_rule_version", _UNIVERSE_RULE_VERSION)
    all_codes = list(stocks[["code", "code_name"]].itertuples(index=False, name=None))
    return all_codes, list_date, list_source


def _index_days(rows, through, *, require_volume=False):
    """只采信有效的指数交易日；兼容仅返回日期的日历，完整日线还需有效成交量。"""
    days = set()
    for row in rows:
        if not isinstance(row, (tuple, list)) or not row or not _valid_market_date(row[0], through):
            continue
        if require_volume or len(row) > 1:
            if len(row) < 6 or isinstance(row[5], bool):
                continue
            try:
                volume = float(row[5])
            except (ValueError, TypeError, OverflowError):
                continue
            if not math.isfinite(volume) or volume <= 0:
                continue
        days.add(row[0])
    return days


def _sina_index_days(end_str):
    """新浪上证指数日线：腾讯行情节点全部不可用时，独立核验交易日历的备用来源。"""
    try:
        resp = _http_session().get(
            "https://quotes.sina.cn/cn/api/json_v2.php/CN_MarketDataService.getKLineData",
            params={"symbol": "sh000001", "scale": "240", "ma": "no", "datalen": "40"},
            headers={"Referer": "https://finance.sina.com.cn/"}, timeout=6,
        )
        resp.raise_for_status()
        bars = [b for b in resp.json() if isinstance(b, dict)]
        return sorted(_index_days(
            [(str(b.get("day"))[:10], None, None, None, None, b.get("volume")) for b in bars], end_str))
    except Exception:
        return []


def _recent_trade_days(end_str, now=None, require_remote=False):
    """查询截止 end_str 的最近已收盘交易日及前一交易日（未满15:00排除当日盘中未收盘Bar）。"""
    if not _valid_market_date(end_str, "2100-12-31", weekdays=False):
        raise ValueError("交易日历截止日期无效")
    now = now or datetime.now(_CHINA_TZ)
    if now.tzinfo is not None:
        now = now.astimezone(_CHINA_TZ)
    last_closed = now.date() - timedelta(days=1 if now.hour < 15 else 0)
    end_str = min(end_str, last_closed.isoformat())
    try:
        payload = _ifzq_json("/appstock/app/fqkline/get", {"param": f"sh000001,day,,{end_str},20,qfq"}, timeout=6, retries=1)
        node = (payload.get("data") or {}).get("sh000001") or {}
        rows = node.get("qfqday") or node.get("day") or []
        days = sorted(_index_days(rows, end_str))
    except Exception:
        days = []

    if not days:
        days = _sina_index_days(end_str)

    if require_remote and not days:
        raise RuntimeError("未取得独立交易日历，不能确认盘中分析的历史基准日")

    if not days:
        # 快速回退：探测 qt.gtimg.cn 截面日期并结合本地 SQLite 已有交易日，避免被 ifzq 限流拖进慢速 Baostock
        snap_d = _probe_snapshot_date()
        local_days = set()
        if _valid_market_date(snap_d, end_str):
            local_days.add(snap_d)
        try:
            db._init_cache()
            with db.connect(timeout=10) as conn:
                for (d_str,) in conn.execute(
                    "SELECT DISTINCT date FROM daily WHERE date <= ? ORDER BY date DESC",
                    (end_str,),
                ):
                    if _valid_market_date(d_str, end_str):
                        local_days.add(d_str)
                        if len(local_days) >= 3:
                            break
        except Exception:
            pass
        days = sorted(local_days)
        # 本地日历可能整日缺失；中间隔着工作日时无法证明两天相邻，不提供“前一日”，改走逐只历史回补。
        if len(days) >= 2 and len(pd.bdate_range(days[-2], days[-1])) != 2:
            days = days[-1:]

    if not days and _baostock_allowed():
        try:
            start_probe = (pd.Timestamp(end_str) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
            def run_idx():
                return _rows(bs.query_history_k_data_plus("sh.000001", "date,code", start_date=start_probe, end_date=end_str, frequency="d"))
            idx_frame = _query(run_idx)
            if not idx_frame.empty:
                if "code" in idx_frame:
                    idx_frame = idx_frame[idx_frame["code"] == "sh.000001"]
                days = sorted({d for d in idx_frame["date"] if _valid_market_date(d, end_str, start_probe)})
        except Exception:
            pass

    if not days:
        raise RuntimeError("无法确认已收盘交易日，未将未知日期标记为同步完成，请稍后重试")
    return days[-1], (days[-2] if len(days) >= 2 else None)


def _live_history_day(snapshots, now):
    """Confirm the prior session independently of the local stock cache."""
    if now.tzinfo is not None:
        now = now.astimezone(_CHINA_TZ)
    today = now.date().isoformat()
    days = [q["date"] for q in snapshots.values() if isinstance(q, dict) and _valid_market_date(q.get("date"), today)]
    if not days:
        return ""
    try:
        before = (date.fromisoformat(max(days)) - timedelta(days=1)).isoformat()
        return _recent_trade_days(before, now=now, require_remote=True)[0]
    except (ValueError, RuntimeError):
        return ""


def _probe_snapshot_date():
    """探测腾讯批量行情接口当前截面所属日期（YYYY-MM-DD）。"""
    try:
        resp = _http_session().get("https://qt.gtimg.cn/q=sh000001", timeout=8)
        resp.raise_for_status()
        resp.encoding = "gbk"
        match = re.search(r'v_sh000001="([^"]*)"', resp.text)
        if not match:
            return ""
        parts = match.group(1).split("~")
        if len(parts) > 30 and parts[2].strip() == "000001":
            stamp = _quote_stamp(parts[30].strip())
            if stamp is not None and stamp.weekday() < 5 and stamp.year >= 1990:
                return stamp.date().isoformat()
    except Exception:
        pass
    return ""


def _closed_snapshot(snap, day):
    """A quote's own timestamp, rather than the index probe, must confirm the close."""
    stamp = snap.get("quote_ts", "")
    parsed = _quote_stamp(stamp)
    return (parsed is not None and parsed.date().isoformat() == snap.get("date") == day
            and stamp[8:12] >= "1500")


def _unlisted_snapshot(code, snap, day):
    return (bool(snap) and snap.get("code") == code and snap.get("date") == day and snap.get("status") == "U"
            and snap.get("volume") == 0 and snap.get("amount") == 0)


def _inactive_snapshot(code, snap, day):
    if (not snap or snap.get("code") != code or snap.get("date") != day
            or snap.get("volume") != 0 or snap.get("amount") != 0):
        return False
    if snap.get("status") == "D":  # A delisted symbol may have only a morning status quote.
        stamp = _quote_stamp(snap.get("quote_ts"))
        return stamp is not None and stamp.date().isoformat() == day
    return snap.get("status") == "S" and _closed_snapshot(snap, day)


def _fetch_tencent_snapshots(codes, progress=None, progress_range=(0.05, 0.55), *, timeout=15, attempts=2,
                             on_batch=None, max_pending=None):
    """复用连接池批量拉取行情（每批 300 只），可限制在途批数并即时处理已完成批次。"""
    code_list = [item[0] if isinstance(item, (tuple, list)) else item for item in codes]
    batches = [code_list[offset:offset + 300] for offset in range(0, len(code_list), 300)]

    def _fetch_batch(batch):
        symbols = [f"{code[:2]}{code[3:]}" for code in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
        resp = None
        for attempt in range(attempts):
            try:
                t_req = time.monotonic()
                resp = _http_session().get(url, timeout=timeout)
                resp.raise_for_status()
                elapsed_s = time.monotonic() - t_req
                _update_clock_skew((getattr(resp, "headers", None) or {}).get("Date"), elapsed_s)
                system_ops.record_source_result("qt.gtimg.cn", True, latency_ms=elapsed_s * 1000.0)
                break
            except Exception as exc:
                if attempt == attempts - 1:
                    system_ops.record_source_result("qt.gtimg.cn", False, error=str(exc))
                    raise
                time.sleep(0.4)
        resp.encoding = "gbk"
        parsed = {}
        requested = set(symbols)
        for symbol, content in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', resp.text):
            parts = content.split("~")
            if symbol not in requested or len(parts) < 39 or parts[2].strip() not in ("", symbol[2:]):
                continue
            ts = parts[30].strip()
            if _quote_stamp(ts) is None:
                continue
            try:
                close_p = float(parts[3])
                prev_close = float(parts[4])
                open_p = float(parts[5])
                vol_raw = float(parts[6])
                pct_chg = float(parts[32])
                high_p = float(parts[33])
                low_p = float(parts[34])
                amt_wan = float(parts[37])
            except ValueError:
                continue
            if not all(math.isfinite(v) for v in (close_p, prev_close, open_p, vol_raw, pct_chg, high_p, low_p, amt_wan)):
                continue
            try:
                turn = float(parts[38])
                if not math.isfinite(turn):
                    turn = float("nan")
            except ValueError:
                turn = float("nan")
            symbol_num = symbol[2:]
            # 腾讯批量快照：科创板(688/689)成交量单位为股，其余板块单位为手(需×100转为股)
            vol_mult_q = _tx_vol_mult(symbol_num)
            volume = vol_raw * vol_mult_q
            amount = amt_wan * 10000.0
            name = parts[1].strip()
            code = f"{symbol[:2]}.{symbol_num}"
            status_flag = parts[40].strip() if len(parts) > 40 else ""
            is_delisted = status_flag == "D"
            outer_raw = _num_or_none(parts[7], 4)
            inner_raw = _num_or_none(parts[8], 4)
            outer_vol = outer_raw * vol_mult_q if outer_raw is not None and outer_raw >= 0 else None
            inner_vol = inner_raw * vol_mult_q if inner_raw is not None and inner_raw >= 0 else None
            limit_up, limit_down, no_price_limit = _qt_price_limits(parts)
            bid_vol = 0.0
            ask_vol = 0.0
            for idx_b in (10, 12, 14, 16, 18):
                try:
                    qty = float(parts[idx_b])
                    if math.isfinite(qty) and qty > 0:
                        bid_vol += qty
                except (IndexError, ValueError):
                    pass
            for idx_a in (20, 22, 24, 26, 28):
                try:
                    qty = float(parts[idx_a])
                    if math.isfinite(qty) and qty > 0:
                        ask_vol += qty
                except (IndexError, ValueError):
                    pass
            parsed[code] = {
                "date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}",
                "code": code,
                "name": name,
                "open": open_p,
                "high": high_p,
                "low": low_p,
                "close": close_p,
                "prev_close": prev_close,
                "volume": volume,
                "amount": amount,
                "turn": turn,
                "pctChg": pct_chg,
                "isST": "1" if "ST" in name.upper() else "0",
                "status": status_flag,
                "is_delisted": is_delisted,
                "no_price_limit": no_price_limit,
                "bid_vol": bid_vol,
                "ask_vol": ask_vol,
                "outer_vol": outer_vol,
                "inner_vol": inner_vol,
                "limit_up": limit_up,
                "limit_down": limit_down,
                "quote_ts": ts,
            }
            # Verify the quoted circulating cap against the independent share-count field.
            # Both must exist; turnover and turnover value cannot establish market cap.
            try:
                cap_yi, float_shares = float(parts[44]), float(parts[72])
                cap_ok = (math.isfinite(cap_yi) and math.isfinite(float_shares)
                          and cap_yi > 0 and float_shares > 0 and close_p > 0
                          and abs(cap_yi - close_p * float_shares / 1e8) <= .011)
            except (IndexError, ValueError):
                cap_ok = False
            parsed[code]["float_market_cap"] = cap_yi * 1e8 if cap_ok else None
            # Preserve BBO prices and convert quantities to shares. Missing is not zero.
            for side, price_idx, qty_idx in (("bid", 9, 10), ("ask", 19, 20)):
                try:
                    book_price = float(parts[price_idx])
                    book_shares = float(parts[qty_idx]) * vol_mult_q
                    if not math.isfinite(book_price) or not math.isfinite(book_shares):
                        raise ValueError()
                except (IndexError, ValueError):
                    book_price = book_shares = None
                parsed[code]["best_" + side] = book_price
                parsed[code]["best_" + side + "_shares"] = book_shares
        return parsed

    snapshots = {}
    total_batches = max(1, len(batches))
    p_start, p_end = progress_range
    if len(batches) == 1:
        try:
            snapshots.update(_fetch_batch(batches[0]))
        except Exception:
            pass
        if not snapshots and len(codes) <= 200:
            snapshots.update(_fetch_sina_snapshots(codes, timeout=min(float(timeout), 5.0)))
        if snapshots and on_batch is not None:
            on_batch(snapshots)
        if progress is not None:
            progress.progress(p_end, text=f"批量行情截面 1/1 批（共 {len(snapshots):,} 只）")
        return snapshots
    limit = len(batches) if max_pending is None else max(1, int(max_pending))
    pending = {_IO_POOL.submit(_fetch_batch, batch) for batch in batches[:limit]}
    remaining = iter(batches[limit:])
    completed = 0
    while pending:
        done, pending = wait(pending, return_when=FIRST_COMPLETED)
        for future in done:
            try:
                batch = future.result()
            except Exception:
                batch = {}
            snapshots.update(batch)
            if batch and on_batch is not None:
                on_batch(batch)
            completed += 1
            if progress is not None:
                ratio = p_start + (p_end - p_start) * (completed / total_batches)
                progress.progress(ratio, text=f"批量行情截面 {completed}/{total_batches} 批（共 {len(snapshots):,} 只）")
            next_batch = next(remaining, None)
            if next_batch is not None:
                pending.add(_IO_POOL.submit(_fetch_batch, next_batch))
    return snapshots


def _board_close_proofs(conn, day, codes):
    """Recheck a claimed suspension only on independent, dated evidence of trading.

    The optional observer stores raw cents. Never write this payload as an adjusted bar.
    """
    if not codes or not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='board_latest'").fetchone():
        return {}
    proofs = {}
    for code in codes:
        row = conn.execute("SELECT quote_ts,payload FROM board_latest WHERE day=? AND code=?", (day, code)).fetchone()
        if not row:
            continue
        try:
            stamp, raw = row
            data = json.loads(raw)
            if (not isinstance(data, dict) or data.get("version") != "board-observer-v1" or data.get("source") != "腾讯行情"
                    or (data.get("code"), data.get("day"), data.get("quote_ts")) != (code, day, stamp)):
                continue
            moment = _quote_stamp(stamp)
            if (not moment or moment.date().isoformat() != day or stamp[8:] < "150000"
                    or not moment <= datetime.fromisoformat(data["received_at"]) <= datetime.now(_CHINA_TZ)):
                continue
            cents = {key: data[key + "_cents"] for key in ("open", "high", "low", "close", "prev_close")}
            if not all(type(value) is int and value > 0 for value in cents.values()):
                continue
            snap = {key: value / 100 for key, value in cents.items()}
            vol, amt, pct = data["volume"], data["amount"], data["pct"]
            if (type(vol) is not int or vol <= 0 or type(amt) not in (int, float) or not math.isfinite(amt) or amt <= 0
                    or type(pct) not in (int, float) or not math.isfinite(pct)
                    or not snap["low"] <= min(snap["open"], snap["close"]) <= max(snap["open"], snap["close"]) <= snap["high"]
                    or not snap["low"] - .01 <= amt / vol <= snap["high"] + .01
                    or abs((snap["close"] / snap["prev_close"] - 1) * 100 - pct) > .00501):
                continue
            up, down = data.get("limit_up_cents"), data.get("limit_down_cents")
            valid_limits = (type(up) is int and type(down) is int and 0 < down < cents["prev_close"] < up
                            and down <= cents["low"] <= cents["high"] <= up)
            proofs[code] = dict(snap, code=code, date=day, quote_ts=stamp, volume=vol, amount=amt, pctChg=pct,
                                limit_up=up / 100 if valid_limits else None, limit_down=down / 100 if valid_limits else None)
        except (ValueError, KeyError, TypeError, OverflowError):
            continue
    return proofs


# Negative probes only: never use this cache as evidence of trading or write it to sync_meta.
_GAP_PROBE_LOCK = threading.Lock()
_GAP_RETRY_AT = OrderedDict()


def _patch_missing_amounts_sohu(codes, start, end, *, pause=0.35, max_batches=220):
    """通过搜狐批量历史接口补齐回补后缺失的真实成交额/换手率（逐行交叉核验成交量一致才写入）。"""
    clean_codes = [c for c in dict.fromkeys(codes or []) if isinstance(c, str) and re.fullmatch(r"(?:sh|sz)\.\d{6}", c)]
    if not clean_codes or not start or not end or end < start:
        return 0
    with db.connect(timeout=30) as conn:
        conn.execute("CREATE TEMP TABLE _amt_need (code TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO _amt_need VALUES (?)", ((c,) for c in clean_codes))
        null_vols = {
            (c, d): float(v)
            for c, d, v in conn.execute(
                "SELECT d.code, d.date, d.volume FROM daily d "
                "JOIN _amt_need n ON n.code = d.code "
                "WHERE d.amount IS NULL AND d.volume > 0 AND d.date BETWEEN ? AND ?",
                (start, end),
            )
        }
    if not null_vols:
        return 0
    need_codes = sorted({c for c, _ in null_vols})
    d_min = min(d for _, d in null_vols).replace("-", "")
    d_max = max(d for _, d in null_vols).replace("-", "")
    sess = _http_session()
    batches = [need_codes[i:i + 25] for i in range(0, len(need_codes), 25)][:max_batches]
    written = 0
    pending = []
    for i, batch in enumerate(batches, 1):
        by_cn = {f"cn_{c.split('.')[1]}": c for c in batch}
        data = None
        for attempt in range(3):
            try:
                r = sess.get(
                    "https://q.stock.sohu.com/hisHq",
                    params={"code": ",".join(by_cn.keys()), "start": d_min, "end": d_max},
                    timeout=10,
                )
                if r.status_code == 503:
                    time.sleep(1.2 * (attempt + 1))
                    continue
                r.raise_for_status()
                data = r.json()
                break
            except Exception:
                break
        if isinstance(data, list):
            for entry in data:
                if not isinstance(entry, dict) or entry.get("status") != 0:
                    continue
                code = by_cn.get(str(entry.get("code") or ""))
                if not code:
                    continue
                for row in (entry.get("hq") or []):
                    if not isinstance(row, list) or len(row) < 10:
                        continue
                    d_s = str(row[0]).strip()
                    db_v = null_vols.get((code, d_s))
                    if db_v is None:
                        continue
                    try:
                        vol_s = float(row[7]) * 100.0
                        amt_y = round(float(row[8]) * 10000.0, 2)
                    except (TypeError, ValueError):
                        continue
                    if not (math.isfinite(amt_y) and amt_y > 0 and math.isfinite(vol_s) and vol_s > 0):
                        continue
                    if abs(vol_s - db_v) > max(200.0, db_v * 0.02):
                        continue
                    turn = None
                    t_raw = str(row[9]).strip().rstrip("%")
                    if t_raw and t_raw != "-":
                        try:
                            tv = float(t_raw)
                            if math.isfinite(tv) and tv >= 0:
                                turn = tv
                        except ValueError:
                            pass
                    pending.append((amt_y, turn, turn, code, d_s))
        if len(pending) >= 5000 or i == len(batches):
            if pending:
                with db.connect(timeout=30) as conn:
                    cur = conn.executemany(
                        "UPDATE daily SET amount = ?, turn = CASE WHEN turn IS NULL AND ? IS NOT NULL THEN ? ELSE turn END "
                        "WHERE code = ? AND date = ? AND amount IS NULL",
                        pending,
                    )
                    written += cur.rowcount
                    if cur.rowcount > 0:
                        conn.execute("INSERT OR REPLACE INTO app_settings(key, value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
                pending.clear()
        if pause > 0 and i < len(batches):
            time.sleep(pause)
    if written > 0:
        db._invalidate_status_cache()
    return written


def update_cache(codes, start, end, progress):
    """方案1：交易日预检 + 批量截面极速日更 + 除权自动校验 + 连接池并发回补 + Baostock 兜底。"""
    db._init_cache()
    if progress is not None:
        progress.progress(0.02, text="正在核验最新已收盘交易日…")
    effective_end, prev_trade_day = _recent_trade_days(end)
    if effective_end < start:
        return {
            "updated": 0, "skipped": len(codes), "failed": 0,
            "failures": [], "source": "无需更新（暂无已收盘数据）",
            "effective_end": effective_end, "snapshot_updated": 0, "backfill_updated": 0, "ex_div": 0,
        }

    with db.connect(timeout=30) as conn:
        conn.execute("CREATE TEMP TABLE wanted (code TEXT PRIMARY KEY)")
        conn.executemany("INSERT OR IGNORE INTO wanted VALUES (?)", ((code,) for code, _ in codes))
        state = {
            row[0]: row[1:]
            for row in conn.execute(
                """
                WITH agg AS (
                    SELECT w.code,
                        (SELECT MIN(date) FROM daily WHERE code=w.code AND volume>0) AS first_d,
                        (SELECT MAX(date) FROM daily WHERE code=w.code AND volume>0) AS last_d
                    FROM wanted w
                )
                SELECT a.code, a.first_d, a.last_d, d.close,
                    CASE WHEN d.turn_source IS NOT NULL THEN d.turn END, m.start_date, m.through_date
                FROM agg a
                LEFT JOIN daily d ON d.code = a.code AND d.date = a.last_d
                LEFT JOIN sync_meta m ON m.code = a.code
                """
            )
        }
        # A resumed stock can have a newly adjusted reference even when its last bar is cached.
        # A discrepancy only triggers a recheck, never an inferred price correction.
        # CROSS JOIN keeps the small wanted list outermost instead of scanning every date.
        breaks = {code: (day, pct) for code, day, pct in conn.execute(
            "SELECT d.code,d.date,d.pctChg FROM wanted w CROSS JOIN daily d ON d.code=w.code "
            "AND d.date=(SELECT MAX(date) FROM daily WHERE code=w.code AND volume>0) "
            "CROSS JOIN daily p ON p.code=d.code AND p.date=(SELECT MAX(date) FROM daily "
            "WHERE code=d.code AND date<d.date AND volume>0) "
            "WHERE d.date<=? AND d.turn_source IS NOT NULL AND p.close>0 AND d.pctChg>-100 "
            "AND ABS(d.close-p.close*(1+d.pctChg/100.))>MAX(.01,p.close*.005)", (effective_end,))}
        # through_date is a processed range, not proof of a bar. Probe only covered gaps by primary key.
        covered_gaps = [code for code, (_, last, _, _, _, through) in state.items()
                        if (not last or last < effective_end) and through and through >= effective_end]
        close_proofs = _board_close_proofs(conn, effective_end, covered_gaps)

    def _valid_close(code, snap):
        # Some older snapshots marked -1/-1 (no price limits) as delisted. Only
        # the explicit exchange state distinguishes them from a trading IPO.
        if (not snap or snap.get("code") != code or snap.get("status") in ("S", "D")
                or (snap.get("is_delisted") and snap.get("status") != "")
                or not _closed_snapshot(snap, effective_end)):
            return False
        try:
            if not all(math.isfinite(snap[k]) and snap[k] > 0 for k in ("open", "high", "low", "close", "prev_close", "volume", "amount")):
                return False
            tolerance = max(.02, snap["close"] * .0005)
            return (snap["low"] <= min(snap["open"], snap["close"]) <= max(snap["open"], snap["close"]) <= snap["high"]
                    and snap["low"] - tolerance <= snap["amount"] / snap["volume"] <= snap["high"] + tolerance
                    and abs((snap["close"] / snap["prev_close"] - 1) * 100 - snap["pctChg"]) <= .00501)
        except (KeyError, TypeError, ValueError, OverflowError):
            return False

    # A processed interval can hide a missing active session even without a board observer.
    # Probe only those gaps, in one batch. Fresh local evidence always bypasses the cooldown.
    unknown = set(covered_gaps).difference(close_proofs)
    if unknown:
        now = time.monotonic()
        with _GAP_PROBE_LOCK:
            pending_gaps = [(c, n) for c, n in codes if c in unknown
                            and _GAP_RETRY_AT.get((db.CACHE_DB, effective_end, c), 0) <= now]
        if pending_gaps:
            observed = _fetch_tencent_snapshots(pending_gaps, progress=None, timeout=4, attempts=1)
            with _GAP_PROBE_LOCK:
                for code, _ in pending_gaps:
                    snap = observed.get(code)
                    key = (db.CACHE_DB, effective_end, code)
                    if _valid_close(code, snap):
                        close_proofs[code] = snap
                        _GAP_RETRY_AT.pop(key, None)
                    else:
                        _GAP_RETRY_AT[key] = now + (21600 if _inactive_snapshot(code, snap, effective_end) else 300)
                        _GAP_RETRY_AT.move_to_end(key)
                while len(_GAP_RETRY_AT) > 8192:
                    _GAP_RETRY_AT.popitem(last=False)

    skipped = 0
    snapshot_candidates = []
    continuing_halts = set()
    confirmed_halts = set()
    backfill_tasks = []
    turn_patch_codes = []
    for code, name in codes:
        first, last, last_close, last_turn, synced_start, synced_through = state.get(
            code, (None, None, None, None, None, None)
        )
        # 新股上市日期可能晚于 start、停牌股最后交易日可能早于 effective_end，借助 sync_meta 避免反复回补
        start_covered = bool((first and first <= start) or (synced_start and synced_start <= start))
        end_covered = bool((last and last >= effective_end) or (synced_through and synced_through >= effective_end))
        if code in breaks:
            backfill_tasks.append((code, name, min(first, start)))
            continue
        if code in close_proofs:
            # Reuse the adjusted history path. Include the old last bar to verify the overlap.
            backfill_tasks.append((code, name, last if start_covered and last else start))
            continue
        if code in unknown:
            # A wider requested start must not bypass the missing-close check.
            skipped += 1
            continue
        if start_covered and end_covered:
            if last == effective_end and last_turn is None:
                turn_patch_codes.append((code, name))
            else:
                skipped += 1
            continue
        if start_covered and prev_trade_day and last == prev_trade_day:
            snapshot_candidates.append((code, name, last_close))
        else:
            fetch_start = start
            if start_covered and last:
                if prev_trade_day and last < prev_trade_day and synced_through == prev_trade_day:
                    continuing_halts.add(code)
                fetch_start = max(start, (pd.Timestamp(last) - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
            backfill_tasks.append((code, name, fetch_start))

    successful, changed, failures = set(), set(), {}
    snapshot_updated, backfill_updated, ex_div_count = 0, 0, 0
    used_snapshot = False
    snap_date = None
    snap_p_end = 0.05

    # 1. 批量截面极速更新：仅缺最新 1 个已收盘交易日的股票，18 次 HTTP 请求即可全部补齐
    if snapshot_candidates:
        snap_date = _probe_snapshot_date()
        if snap_date == effective_end:
            used_snapshot = True
            snap_p_end = 0.55 if backfill_tasks else 0.95
            snaps = _fetch_tencent_snapshots(snapshot_candidates, progress=progress, progress_range=(0.05, snap_p_end))
            snap_rows = []
            name_updates = []
            for code, name, last_close in snapshot_candidates:
                snap = snaps.get(code)
                if _inactive_snapshot(code, snap, effective_end):
                    confirmed_halts.add(code)
                    skipped += 1
                    continue
                if not _valid_close(code, snap):
                    backfill_tasks.append((code, name, max(start, prev_trade_day)))
                    continue
                if snap.get("name") and snap["name"] != name:
                    name_updates.append((code, snap["name"]))
                # 除权/复权连续性校验：比对批量接口昨收价与本地前一交易日收盘价
                if last_close is None or last_close <= 0:
                    continuity_ok = False
                else:
                    # Allow sub-cent rounding of a prior adjusted bar, never a full one-cent dividend.
                    continuity_ok = abs(snap["prev_close"] - float(last_close)) <= .00501
                if continuity_ok:
                    snap["turn_source"] = "腾讯行情"
                    snap_rows.append(snap)
                    snapshot_updated += 1
                    changed.add(code)
                    successful.add(code)
                else:
                    ex_div_count += 1
                    close_proofs[code] = snap
                    first = state.get(code, (None,))[0]
                    backfill_tasks.append((code, name, min(start, first) if first else start))

            if snap_rows:
                db._cache_write(pd.DataFrame(snap_rows))
            if name_updates:
                with db.connect(timeout=30) as conn:
                    conn.executemany("INSERT OR REPLACE INTO stock_names(code, name) VALUES (?, ?)", name_updates)
                    conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
        else:
            # 盘中时段快照已切换至今日，而 effective_end 为前一收盘日：转入快速并发历史回补最近几日
            recent_start = max(start, (pd.Timestamp(prev_trade_day) - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
            for code, name, _ in snapshot_candidates:
                backfill_tasks.append((code, name, recent_start))

    # Only extend a verified suspension by one session. Never bridge an unchecked date.
    if continuing_halts:
        with db.connect(timeout=30) as conn:
            close_proofs.update(_board_close_proofs(conn, effective_end, continuing_halts))
    probe_tasks = [(c, n) for c, n, _ in backfill_tasks if (not state[c][1] or c in continuing_halts) and c not in close_proofs]
    if probe_tasks:
        probe_snaps = _fetch_tencent_snapshots(probe_tasks, progress=None)
        close_proofs.update({c: probe_snaps[c] for c, _ in probe_tasks if _valid_close(c, probe_snaps.get(c))})
        # 未上市代码（状态 U、全天零量额）永远不会产生日线：计为跳过而不是同步失败。
        inactive_codes = {c for c, _ in probe_tasks if _inactive_snapshot(c, probe_snaps.get(c), effective_end)
                          or (_unlisted_snapshot(c, probe_snaps.get(c), effective_end) and not state.get(c, (None,))[1])}
        if inactive_codes:
            backfill_tasks = [t for t in backfill_tasks if t[0] not in inactive_codes]
            confirmed_halts.update(inactive_codes & continuing_halts)
            skipped += len(inactive_codes)
        delisted_codes = {c for c in inactive_codes if not state[c][1] and probe_snaps[c].get("status") == "D"}
        if delisted_codes:
            with db.connect(timeout=30) as conn:
                conn.executemany("DELETE FROM stock_names WHERE code=?", ((c,) for c in delisted_codes))
                conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
            db._invalidate_status_cache()

    def _flush_frames(frames):
        if not frames:
            return
        try:
            db._cache_write(pd.concat(frames, ignore_index=True))
            stale = [(c, d) for fr in frames for c in fr["code"].unique() for d in stale_days.pop(c, ())]
            if stale:
                with db.connect(timeout=30) as conn:
                    conn.executemany("DELETE FROM daily WHERE code=? AND date=?", stale)
                    conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
                db._invalidate_status_cache()
        except ValueError:
            for fr in frames:
                try:
                    db._cache_write(fr)
                except ValueError as exc:
                    c_val = str(fr["code"].iloc[0]) if not fr.empty and "code" in fr.columns else ""
                    if c_val:
                        failures[c_val] = str(exc)
                        successful.discard(c_val)
                        changed.discard(c_val)

    st_check, stale_days, repair_quota = [], {}, [40]
    # 2. 连接池并发历史回补：东方财富 -> 腾讯 fqkline -> 新浪前复权 三级 HTTP 容灾，每 100 只批量写库
    if backfill_tasks:
        em_lock = threading.Lock()
        em_fail_streak = [0]
        tx_fail_streak = [0]
        sn_fail_streak = [0]
        total_bf = len(backfill_tasks)
        base_p = snap_p_end if used_snapshot else 0.05

        # A historical provider may lag a close already observed locally, even on the first sync.
        pending = [code for code, _, _ in backfill_tasks if code not in close_proofs
                   and (not state[code][1] or state[code][1] <= effective_end)]
        if pending:
            with db.connect(timeout=30) as conn:
                close_proofs.update(_board_close_proofs(conn, effective_end, pending))

        def _checked_history(code, fetch_start, frame):
            if frame is None or frame.empty:
                raise RuntimeError("历史源返回空行情，无法确认同步区间完整")
            frame = frame.loc[frame["volume"] > 0].sort_values("date")
            if frame.empty or not frame["code"].eq(code).all() or frame["date"].isna().any() or frame["date"].duplicated().any():
                raise RuntimeError("回补日线代码或日期无效，未覆盖原缓存")
            end_ts = pd.Timestamp(effective_end)
            if frame["date"].max() != end_ts or frame["date"].min() < pd.Timestamp(fetch_start):
                raise RuntimeError("历史源未覆盖收盘日或超出请求区间，未覆盖原缓存")

            # Only read the requested overlap, normally just a handful of days. A full
            # replacement must include every existing day, even without a separate quote.
            first, last, last_close = state[code][:3]
            existing = {}
            if first and first <= effective_end and last >= fetch_start:
                if fetch_start == last:
                    existing = {last: last_close}
                else:
                    with db.connect(timeout=30) as conn:
                        existing = dict(conn.execute(
                            "SELECT date,close FROM daily WHERE code=? AND volume>0 AND date BETWEEN ? AND ? ORDER BY date",
                            (code, fetch_start, effective_end)))
                if not existing.keys() <= set(frame["date"].dt.strftime("%Y-%m-%d")):
                    raise RuntimeError("复权回补缺少原有交易日，未覆盖原缓存")

            if code in breaks:
                day, pct = breaks[code]
                before = frame.loc[frame["date"] < pd.Timestamp(day), "close"]
                price = float(frame.loc[frame["date"] == pd.Timestamp(day), "close"].iloc[0])
                if (before.empty or abs(price - float(before.iloc[-1]) * (1 + pct / 100)) > max(.01, price * .0001)
                        or day == effective_end and abs(price - last_close) > .00501):
                    raise RuntimeError("历史行情未能解释复权断点，已保留原缓存")
            proof = close_proofs.get(code)
            if proof is None:
                return frame, existing
            dated = frame.set_index("date")
            bar = dated.loc[end_ts]
            if (not all(abs(float(bar[k]) - proof[k]) <= .00501 for k in ("open", "high", "low", "close"))
                    or not _same_daily_volume(float(bar["volume"]), proof["volume"])):
                raise RuntimeError("回补日线与已核验收盘量价不一致，未覆盖原缓存")
            amount = bar.get("amount")
            if pd.notna(amount) and not abs(float(amount) - proof["amount"]) <= max(10000., proof["amount"] * .001):
                raise RuntimeError("回补日线成交额与收盘证据冲突，未覆盖原缓存")
            # A qfq previous close can carry fractions of a cent. Accept only returns
            # explained by that exact series or by the verified exchange reference price.
            pct = bar.get("pctChg")
            agrees = pd.isna(pct) or abs(float(pct) - proof["pctChg"]) <= .00501
            previous = dated.loc[dated.index < end_ts, "close"]
            if not previous.empty:
                prev = float(previous.iloc[-1])
                if not abs(prev - proof["prev_close"]) <= .00501:
                    raise RuntimeError("回补日线与已核验昨收复权口径冲突，未覆盖原缓存")
                agrees = agrees or abs(float(pct) - (float(bar["close"]) / prev - 1) * 100) <= .00501
            if not agrees:
                raise RuntimeError("回补日线涨跌幅与收盘证据冲突，未覆盖原缓存")
            frame = frame.copy()
            frame["pctChg"] = frame["pctChg"].astype(float)
            frame.loc[frame["date"] == end_ts, "pctChg"] = proof["pctChg"]
            return frame, existing

        def _fetch_history(task):
            code, name, fetch_start = task
            # 0. 同花顺官方前复权日线优先（自带真实成交额 turnover）；额度耗尽自动熔断并秒切下方兜底链
            if hithink.is_available():
                try:
                    raw_ht = hithink.fetch_daily_history_df(code, fetch_start, effective_end, name=name)
                    if raw_ht is not None and not raw_ht.empty:
                        raw_ht = _fill_public_turnover(code, raw_ht, effective_end)
                        return _checked_history(code, fetch_start, raw_ht)
                except Exception:
                    pass
            with em_lock:
                skip_em = em_fail_streak[0] >= 12
                skip_tx = tx_fail_streak[0] >= 12
                skip_sn = sn_fail_streak[0] >= 12
            if not skip_em:
                try:
                    raw_em = _history_eastmoney(code, fetch_start, effective_end, name=name, timeout=4, retries=1)
                except Exception:
                    with em_lock:
                        em_fail_streak[0] += 1
                else:
                    with em_lock:
                        em_fail_streak[0] = 0
                    try:
                        return _checked_history(code, fetch_start, raw_em)
                    except Exception:
                        pass
            if not skip_tx:
                try:
                    raw_tx = _history_http(code, fetch_start, effective_end, name=name)
                except Exception:
                    with em_lock:
                        tx_fail_streak[0] += 1
                else:
                    with em_lock:
                        tx_fail_streak[0] = 0
                    try:
                        return _checked_history(code, fetch_start, raw_tx)
                    except Exception:
                        pass
            if skip_sn:
                raise RuntimeError("历史行情回补接口均已触发熔断")
            try:
                raw_sn = _history_sina(code, fetch_start, effective_end, name=name)
            except Exception:
                with em_lock:
                    sn_fail_streak[0] += 1
                raise
            with em_lock:
                sn_fail_streak[0] = 0
            return _checked_history(code, fetch_start, raw_sn)

        def _check_adjustment(task, checked, fetch_history):
            nonlocal ex_div_count
            code, name, fetch_start = task
            first, last = state[code][:2]
            frame, existing = checked
            if not first or first > effective_end:
                return frame
            while True:
                if existing:
                    incoming = dict(zip(frame["date"].dt.strftime("%Y-%m-%d"), frame["close"]))
                    if all(px is not None and abs(float(incoming[d]) - px) <= .00501 for d, px in existing.items()):
                        # Keep verified bars, including their precision and turnover, but fill interior gaps.
                        return frame.loc[~frame["date"].dt.strftime("%Y-%m-%d").isin(existing)]
                if last > effective_end:
                    raise RuntimeError("历史复权口径无法与本地后续交易日衔接，已保留原缓存")
                if fetch_start <= first:
                    # A price adjustment must not rewrite historical ST status from today's stock name.
                    old = db._cache_read(code, first, effective_end).set_index("date")
                    frame = frame.copy()
                    mask = frame["date"].isin(old.index)
                    dates = frame.loc[mask, "date"]
                    if not all(_same_daily_volume(v, prev) for v, prev in zip(frame.loc[mask, "volume"], dates.map(old.volume))):
                        raise RuntimeError("复权回补与已有成交量不符，已保留原缓存")
                    frame.loc[mask, "isST"] = dates.map(old.isST)
                    # Do not replace verified exchange returns with estimated returns from adjusted prices.
                    if code in breaks:
                        frame.loc[mask, "pctChg"] = dates.map(old.pctChg).fillna(frame.loc[mask, "pctChg"])
                    return frame
                # A missed adjustment affects the entire earlier range, not just the overlap.
                fetch_start = min(start, first)
                frame, existing = fetch_history((code, name, fetch_start))
                with em_lock:
                    ex_div_count += 1

        def _consensus_repair(task):
            """本地缓存与各历史源冲突时，须两个独立来源逐日一致才整段替换；原有行在新行写入成功后才清理。"""
            code, name, _ = task
            first = state[code][0]
            with em_lock:
                if not first or first > effective_end or repair_quota[0] <= 0:
                    return None
                repair_quota[0] -= 1
            full_start = min(start, first)
            frame = _consensus_history(code, name, full_start, effective_end)
            if frame is None or frame["date"].min() > pd.Timestamp(first):
                return None
            with db.connect(timeout=30) as conn:
                old = {day: (volume, pct, st) for day, volume, pct, st in conn.execute(
                    "SELECT date,volume,pctChg,isST FROM daily WHERE code=? AND volume>0 AND date BETWEEN ? AND ?",
                    (code, full_start, effective_end))}
            days = frame["date"].dt.strftime("%Y-%m-%d")
            ratios = [volume / old[day][0] for day, volume in zip(days, frame["volume"]) if day in old]
            if all(abs(r - 1) <= .005 for r in ratios):
                # 旧成交量只差盘后定价等零头：仍须通过与单一来源相同的收盘、断点和完整性核验。
                frame, _ = _checked_history(code, full_start, frame)
            elif sum(not .1 < r < 10 for r in ratios) >= 3:
                # 多日成交量相差十倍以上，说明旧行来自异常行情源，其日期和断点都不能作为依据。
                if frame["date"].max() == pd.Timestamp(effective_end):
                    proof = close_proofs.get(code)
                    bar = frame.iloc[-1]
                    if proof and (abs(bar["close"] - proof["close"]) > .00501
                                  or not _same_daily_volume(float(bar["volume"]), proof["volume"])):
                        return None
                else:
                    snap = _fetch_tencent_snapshots([(code, name)], timeout=6, attempts=1).get(code) or {}
                    if snap.get("code") != code or snap.get("status") not in ("S", "D"):
                        return None
                stale_days[code] = sorted(set(old).difference(days))
            else:
                return None
            if not frame.get("turn_source", pd.Series(dtype=object)).eq("Baostock").all():
                # 只有 Baostock 带逐日 ST 和官方涨跌幅；其他来源不得覆盖已有记录。
                frame = frame.copy()
                keep = days.isin(old)
                frame.loc[keep, "isST"] = days[keep].map(lambda d: old[d][2])
                if code not in stale_days:
                    frame.loc[keep, "pctChg"] = days[keep].map(lambda d: old[d][1]).fillna(frame.loc[keep, "pctChg"])
            return frame

        def _st_dates_to_verify(code, frame):
            """历史源只给出今日是否 ST。新增历史较长或涉及 ST 时，按日核验。"""
            if frame.empty or frame.get("turn_source", pd.Series(dtype=object)).eq("Baostock").all():
                return []
            first, last = state[code][:2]
            days = [d for d in frame["date"].dt.strftime("%Y-%m-%d")
                    if d < effective_end and not (first and first <= d <= last)]
            return days if len(days) > 10 or days and frame["isST"].astype(str).eq("1").any() else []

        def _fetch_one_backfill(task):
            code = task[0]
            try:
                frame = _check_adjustment(task, _fetch_history(task), _fetch_history)
            except Exception:
                frame = _consensus_repair(task)
                if frame is None:
                    raise
            pending = _st_dates_to_verify(code, frame)
            if pending:
                st_check.append((code, pending))
                frame = _correct_constant_st(code, frame)
            return frame

        batch_frames = []
        with ThreadPoolExecutor(max_workers=10) as pool:
            future_map = {pool.submit(_fetch_one_backfill, t): t for t in backfill_tasks}
            for i, future in enumerate(as_completed(future_map), 1):
                code, name, fetch_start = future_map[future]
                try:
                    frame = future.result()
                    if not frame.empty:
                        batch_frames.append(frame)
                        changed.add(code)
                        backfill_updated += 1
                        if frame.loc[frame["date"] == pd.Timestamp(effective_end), "turn"].isna().any():
                            turn_patch_codes.append((code, name))
                    successful.add(code)
                    failures.pop(code, None)
                except Exception as exc:
                    failures[code] = str(exc)

                if len(batch_frames) >= 100:
                    _flush_frames(batch_frames)
                    batch_frames.clear()
                if progress is not None and (i % 10 == 0 or i == total_bf):
                    ratio = base_p + (0.95 - base_p) * (i / total_bf)
                    progress.progress(ratio, text=f"并发回补历史 {i}/{total_bf}（10 路连接池）")
        if batch_frames:
            _flush_frames(batch_frames)

    # 3. 补齐缺失换手率：若回补降级到腾讯 fqkline（无换手率）或库中最新日换手率为空，用腾讯批量快照极速补齐
    turn_patched = 0
    if turn_patch_codes:
        dedup_patch = list({c: n for c, n in turn_patch_codes}.items())
        with db.connect(timeout=30) as conn:
            stored = {code: (volume, close, low, high) for code, volume, close, low, high in conn.execute(
                "SELECT code, volume, close, low, high FROM daily WHERE date = ? AND turn_source IS NULL", (effective_end,))}
        dedup_patch = [(c, n) for c, n in dedup_patch if c in stored]
        snaps = {c: close_proofs[c] for c, _ in dedup_patch if _num_or_none(close_proofs.get(c, {}).get("turn"), 3) is not None}
        pending_turn = [(c, n) for c, n in dedup_patch if c not in snaps]
        if pending_turn:
            snaps.update(_fetch_tencent_snapshots(pending_turn, progress=progress, progress_range=(0.90, 0.96)))
        exact_updates = []
        for code, _ in dedup_patch:
            snap = snaps.get(code)
            if not snap or snap.get("code") != code or code not in stored or not _closed_snapshot(snap, effective_end):
                continue
            volume, close, low, high = stored[code]
            turn_v = _num_or_none(snap.get("turn"), 3)
            quote_volume = _num_or_none(snap.get("volume"), 0)
            quote_close = _num_or_none(snap.get("close"), 6)
            if (turn_v is not None and turn_v >= 0 and volume and quote_volume and quote_volume > 0
                    and _same_daily_volume(volume, quote_volume) and close and quote_close and quote_close > 0
                    and abs(close - quote_close) <= .00501):
                amount = _num_or_none(snap.get("amount"), 2)
                tolerance = max(.02, close * .0005)
                if not (amount and amount > 0 and low and high and low - tolerance <= amount / quote_volume <= high + tolerance):
                    amount = None
                exact_updates.append((turn_v, amount, code, effective_end, volume, close))
        if exact_updates:
            with db.connect(timeout=30) as conn:
                conn.executemany(
                    f"UPDATE daily SET turn = ?, amount = CASE WHEN ({db.DAILY_AMOUNT_SQL}) > 0 THEN amount ELSE ? END, turn_source = '腾讯行情' "
                    "WHERE code = ? AND date = ? AND turn_source IS NULL AND volume = ? AND close = ?", exact_updates,
                )
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key, value) VALUES ('cache_rev', ?)",
                    (str(time.time_ns()),),
                )
            db._invalidate_status_cache()
            turn_patched = len(exact_updates)
            used_snapshot = True
            for _, _, c, *_ in exact_updates:
                changed.add(c)
        else:
            skipped += len(dedup_patch)

    # 4. 仅针对 HTTPS 均失败的个别残余标的启用历史兜底通道（带硬超时保护，防止 Baostock 假死卡住 94%）
    remaining = [(code, fetch_start) for code, _, fetch_start in backfill_tasks if code not in successful]
    if remaining and _baostock_allowed():
        def checked_baostock(task):
            return _checked_history(task[0], task[2], _history(task[0], task[2], effective_end))

        timed_out = threading.Event()
        bs_ok, bs_changed, bs_fail = set(), set(), {}
        bs_err = []

        def fetch_baostock():
            batch = []
            tot_rem = len(remaining)
            for i, (code, fetch_start) in enumerate(remaining, 1):
                if timed_out.is_set():
                    break
                try:
                    task = (code, "", fetch_start)
                    frame = _check_adjustment(task, checked_baostock(task), checked_baostock)
                except Exception as exc:
                    bs_fail[code] = str(exc)
                else:
                    if timed_out.is_set():
                        break
                    bs_ok.add(code)
                    bs_fail.pop(code, None)
                    if not frame.empty:
                        batch.append(frame)
                        bs_changed.add(code)
                if len(batch) >= 50 and not timed_out.is_set():
                    _flush_frames(batch)
                    batch.clear()
                if progress is not None and not timed_out.is_set() and (i % 10 == 0 or i == tot_rem):
                    progress.progress(0.96 + 0.04 * (i / max(1, tot_rem)), text=f"补齐残余标的 {i}/{tot_rem}")
            if batch and not timed_out.is_set():
                _flush_frames(batch)
        def _run_bs():
            try:
                _query(fetch_baostock)
            except Exception as exc:
                bs_err.append(exc)

        bs_thread = threading.Thread(target=_run_bs, name="sync-baostock-fallback", daemon=True)
        bs_thread.start()
        bs_thread.join(timeout=max(0.05, float(_BAOSTOCK_BACKFILL_TIMEOUT)))
        if bs_thread.is_alive():
            timed_out.set()
            _mark_baostock_down()
        elif bs_err:
            _mark_baostock_down()
        else:
            successful.update(bs_ok)
            changed.update(bs_changed)
            for c_ok in bs_ok:
                failures.pop(c_ok, None)
            failures.update(bs_fail)

    # 回补的历史行不能沿用“今日是否 ST”，按 Baostock 逐日状态校正；单只约 0.05 秒，超出预算则保留推断值。
    if st_check and _baostock_allowed():
        updates = []

        def read_st():
            deadline = time.monotonic() + min(600., max(25., len(st_check) * .15))
            for i, (code, days) in enumerate(st_check, 1):
                if time.monotonic() > deadline:
                    logging.warning("逐日 ST 状态仅核验 %s/%s 只", i - 1, len(st_check))
                    break
                flags = _dated_st_map(code, min(days), max(days))
                updates.extend((flags[d], code, d) for d in days if d in flags)
                if progress is not None and i % 100 == 0:
                    progress.progress(0.99, text=f"核验历史 ST 状态 {i}/{len(st_check)}")
        try:
            _query(read_st)
        except Exception:
            logging.warning("逐日 ST 状态核验中断", exc_info=True)
            _mark_baostock_down()
        if updates:
            with db.connect(timeout=30) as conn:
                conn.executemany("UPDATE daily SET isST=? WHERE code=? AND date=?", updates)
                conn.execute("INSERT OR REPLACE INTO app_settings(key,value) VALUES ('cache_rev', ?)", (str(time.time_ns()),))
            db._invalidate_status_cache()

    # 5. 若因东财限流降级腾讯/新浪历史线留下 amount=NULL，自动走搜狐批量接口交叉核验成交量后补齐真实成交额；
    #    每次同步顺带巡检近 30 日遗留缺失（如上次搜狐 503 漏补），上限 500 只避免拖慢日常同步。
    patch_codes = set(changed) if (backfill_tasks and changed) else set()
    patch_start = start
    if used_snapshot or backfill_tasks:
        try:
            recent_start = max(start, (date.fromisoformat(effective_end) - timedelta(days=30)).isoformat())
            with db.connect(timeout=10) as conn:
                lingering = [
                    r[0] for r in conn.execute(
                        "SELECT DISTINCT code FROM daily WHERE amount IS NULL AND volume > 0 AND date BETWEEN ? AND ? LIMIT 500",
                        (recent_start, effective_end),
                    )
                ]
            if lingering:
                if not patch_codes:
                    patch_start = recent_start
                patch_codes.update(lingering)
        except Exception:
            pass
    if patch_codes:
        try:
            _patch_missing_amounts_sohu(patch_codes, patch_start, effective_end, max_batches=220 if backfill_tasks else 20)
        except Exception:
            pass

    if confirmed_halts:
        # Advance the processed range without inventing an OHLC bar or polling again on every refresh.
        successful.update(confirmed_halts)
        with _GAP_PROBE_LOCK:
            retry_at = time.monotonic() + 21600
            for code in confirmed_halts:
                key = (db.CACHE_DB, effective_end, code)
                _GAP_RETRY_AT[key] = retry_at
                _GAP_RETRY_AT.move_to_end(key)
            while len(_GAP_RETRY_AT) > 8192:
                _GAP_RETRY_AT.popitem(last=False)
    if successful and effective_end >= start:
        with db.connect(timeout=30) as conn:
            conn.executemany(
                "INSERT INTO sync_meta(code,start_date,through_date) VALUES (?,?,?) "
                "ON CONFLICT(code) DO UPDATE SET "
                "start_date=MIN(sync_meta.start_date, excluded.start_date), "
                "through_date=MAX(sync_meta.through_date, excluded.through_date)",
                ((code, start, effective_end) for code in successful),
            )

    if used_snapshot and backfill_tasks:
        source = "批量日更 + 历史回补"
    elif used_snapshot:
        source = "批量增量日更"
    elif backfill_tasks:
        source = "并发历史回补"
    elif unknown:
        source = "未确认收盘成交，保留原有行情"
    else:
        source = "无需更新（已是最新）"
    return {
        "updated": len(changed),
        "skipped": skipped,
        "failed": len(failures),
        "failures": list(failures.items())[:10],
        "source": source,
        "effective_end": effective_end,
        "snapshot_updated": snapshot_updated + turn_patched,
        "backfill_updated": backfill_updated,
        "ex_div": ex_div_count,
    }


class AutoSyncManager:
    """进程级单例：每个交易日收盘后自动增量更新一次全市场行情缓存。"""

    def __init__(self):
        self._state_lock = threading.Lock()
        self._running = False
        self._ratio = 0.0
        self._text = ""
        self._started_at = 0.0
        self._error = ""
        self._retry_after = 0.0
        self._thread = None

    def start(self):
        if self._thread is not None and self._thread.is_alive():
            return
        self._thread = threading.Thread(target=self._loop, name="klineradar-auto-sync", daemon=True)
        self._thread.start()

    def _set_state(self, **kwargs):
        with self._state_lock:
            for k, v in kwargs.items():
                setattr(self, f"_{k}", v)

    def should_run_today(self, now=None, local_status=None, cfg=None):
        now = now or datetime.now(_CHINA_TZ)
        if now.tzinfo is not None:
            now = now.astimezone(_CHINA_TZ)
        cfg = cfg if cfg is not None else db.get_auto_sync_config()
        if not cfg["enabled"]:
            return False, "已关闭"
        today_str = now.strftime("%Y-%m-%d")
        if cfg["last_date"] == today_str:
            return False, "今日已自动更新"
        # 单只股票已更新不能代表全市场同步完成，只有 last_date 的完整任务标记才可跳过。
        if now.weekday() < 5 and now.strftime("%H:%M") >= cfg["sync_time"]:
            return True, "待自动更新"
        # 上一工作日收盘后没有开机：当天（含周末、盘中）补跑一次，成功后不再重复。
        previous = (now - timedelta(days=max(1, now.weekday() - 4) if now.weekday() else 3)).strftime("%Y-%m-%d")
        if cfg["last_date"] and cfg["last_date"] < previous and db._setting_get("auto_sync_catchup_date", "") != today_str:
            return True, "补齐上一交易日"
        if now.weekday() >= 5:
            return False, "周末休市"
        return False, f"等待收盘后 {cfg['sync_time']} 触发"

    def _loop(self):
        # 启动后稍作延迟，让页面完成首次渲染
        time.sleep(2.5)
        while True:
            try:
                now = datetime.now(_CHINA_TZ)
                capture_auction_observations(now=now)
                should_run, _ = self.should_run_today(now)
                with self._state_lock:
                    retry_after = self._retry_after
                if should_run and time.monotonic() >= retry_after:
                    self._execute_sync(trigger_label="收盘后自动更新")
            except Exception as exc:
                self._set_state(error=str(exc))
            time.sleep(30)

    def trigger_now(self):
        with self._state_lock:
            if self._running:
                return False
        if not SYNC_LOCK.acquire(blocking=False):
            return False
        self._set_state(running=True, ratio=0.01, text="后台手动触发：准备同步…", error="")
        try:
            t = threading.Thread(
                target=self._execute_sync,
                kwargs={"trigger_label": "后台手动触发", "lock_held": True},
                name="klineradar-manual-bg-sync",
                daemon=True,
            )
            t.start()
        except Exception:
            self._set_state(running=False)
            SYNC_LOCK.release()
            raise
        return True

    def _execute_sync(self, trigger_label="收盘后自动更新", lock_held=False):
        if not lock_held and not SYNC_LOCK.acquire(blocking=False):
            return
        today_dt = datetime.now(_CHINA_TZ).date()
        today_str = today_dt.strftime("%Y-%m-%d")
        # 本地热库默认覆盖近 380 天（约 260 个交易日），完整支撑年线 MA250、RPS250 与近一年历史龙头扫描
        start_str = (today_dt - timedelta(days=380)).strftime("%Y-%m-%d")
        self._set_state(running=True, ratio=0.02, text=f"{trigger_label}：正在获取最新 A 股股票列表…", started_at=time.monotonic(), error="")

        class _BgProgress:
            def progress(_, ratio, text=""):
                self._set_state(ratio=0.12 + 0.86 * min(1.0, max(0.0, ratio)), text=f"{trigger_label}：{text}")

        try:
            all_codes, list_date, list_source = _get_universe_for_sync(today_str)
            if not all_codes:
                raise RuntimeError("未获取到可用股票列表")
            self._set_state(ratio=0.12, text=f"{trigger_label}：已就绪 {len(all_codes):,} 只标的（{list_source}），正在核对并补齐行情…")
            try:
                refresh_stock_industries([c for c, _ in all_codes])
            except Exception:
                logging.warning("行业目录暂未更新，沿用已有档案", exc_info=True)
            stats = update_cache(all_codes, start_str, today_str, _BgProgress())
            finished_at = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
            eff_end = stats.get("effective_end", today_str)
            info = {
                "time": finished_at,
                "date": eff_end,
                "trigger": trigger_label,
                "updated": stats.get("updated", 0),
                "skipped": stats.get("skipped", 0),
                "failed": stats.get("failed", 0),
                "snapshot_updated": stats.get("snapshot_updated", 0),
                "ex_div": stats.get("ex_div", 0),
                "effective_end": eff_end,
                "source": stats.get("source", "批量增量日更"),
                "status": "warning" if stats.get("failed") else "success",
            }
            # 仅在全部成功且已同步今日（或 15:30 后在线探活确认今天休市）时才标记今日完成；否则 15 分钟后自动补跑
            has_fail = bool(stats.get("failed"))
            now_hm = datetime.now(_CHINA_TZ).strftime("%H:%M")
            confirmed_holiday = False
            if not has_fail and eff_end < today_str and now_hm >= "15:30":
                snap_d = _probe_snapshot_date()
                confirmed_holiday = bool(snap_d and snap_d < today_str)
            if not has_fail and (eff_end >= today_str or confirmed_holiday):
                db._setting_set("auto_sync_last_date", today_str)
            elif not has_fail and (today_dt.weekday() >= 5 or now_hm < db.get_auto_sync_config()["sync_time"]):
                db._setting_set("auto_sync_catchup_date", today_str)
            else:
                self._set_state(retry_after=time.monotonic() + 900)
            db._setting_set("auto_sync_last_info", json.dumps(info, ensure_ascii=False))
            try:
                system_ops.auto_backup_personal_data(overwrite_today=True)
            except Exception:
                logging.warning("收盘同步后自动备份个人数据失败", exc_info=True)
            self._set_state(ratio=1.0, text=f"{trigger_label}完成：更新 {info['updated']} 只，跳过 {info['skipped']} 只")
        except Exception as exc:
            self._set_state(error=str(exc), retry_after=time.monotonic() + 1800)
            info = {
                "time": datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
                "date": today_str,
                "trigger": trigger_label,
                "error": str(exc),
                "status": "error",
            }
            db._setting_set("auto_sync_last_info", json.dumps(info, ensure_ascii=False))
        finally:
            self._set_state(running=False)
            SYNC_LOCK.release()
        if info.get('status') == 'success' and info.get('effective_end') == today_str and now_hm >= '15:00':
            try:
                fetch_market_leaders(days=5, force=True, after_sync=True)
            except Exception:
                logging.exception('盘后龙头观察未完成，可在主线龙头页重试')

    def snapshot(self, local_status=None):
        cfg = db.get_auto_sync_config()
        _, today_status = self.should_run_today(local_status=local_status, cfg=cfg)
        with self._state_lock:
            return {
                "enabled": cfg["enabled"],
                "sync_time": cfg["sync_time"],
                "last_date": cfg["last_date"],
                "last_info": cfg["last_info"],
                "running": self._running,
                "ratio": self._ratio,
                "text": self._text,
                "elapsed": (time.monotonic() - self._started_at) if self._running and self._started_at else 0.0,
                "error": self._error,
                "today_status": "后台同步中…" if self._running else today_status,
            }


_SINGLETON_LOCK = threading.Lock()
_SINGLETON_MGR = None


def get_sync_manager_singleton():
    """纯 Python 进程级单例（不依赖 Streamlit 运行时）。"""
    global _SINGLETON_MGR
    if _SINGLETON_MGR is None:
        with _SINGLETON_LOCK:
            if _SINGLETON_MGR is None:
                mgr = AutoSyncManager()
                mgr.start()
                _SINGLETON_MGR = mgr
    return _SINGLETON_MGR


# ==================== 盘中大单与拉升异动雷达（默认关闭 · 双模式） ====================

_RADAR_TAG_PRIORITY = {"放量点火": 1, "急速拉升": 2, "冲板扫货": 3}
_FEISHU_HOSTS = ("open.feishu.cn", "open.larksuite.com")
_FEISHU_HOOK_RE = re.compile(r"^/open-apis/bot/v2/hook/[A-Za-z0-9_-]{8,128}$")
_FEISHU_COOLDOWN_SEC = 600.0


def _validate_feishu_webhook(url):
    if not isinstance(url, str):
        return False
    u = url.strip()
    if not u or len(u) > 300:
        return False
    try:
        parsed = urllib.parse.urlparse(u)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() in _FEISHU_HOSTS
        and parsed.port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and not parsed.query
        and not parsed.fragment
        and bool(_FEISHU_HOOK_RE.fullmatch(parsed.path or ""))
    )


def _feishu_sign(secret, timestamp):
    string_to_sign = f"{timestamp}\n{secret}".encode("utf-8")
    return base64.b64encode(hmac.new(string_to_sign, digestmod=hashlib.sha256).digest()).decode("utf-8")


_THS_MARKET_ID = {"sh": "17", "sz": "33", "bj": "151"}


def _stock_digits(code):
    return "".join(ch for ch in str(code or "") if ch.isdigit())[-6:]


def _stock_10jqka_url(code):
    raw = str(code or "").strip().lower()
    mkt, digits = "", ""
    if "." in raw:
        mkt, sym = raw.split(".", 1)
        digits = _stock_digits(sym)
    else:
        digits = _stock_digits(raw)
        mkt = "sh" if digits.startswith(("5", "6", "9")) else "bj" if digits.startswith(("4", "8")) else "sz"
    if len(digits) != 6:
        return ""
    mkt_id = _THS_MARKET_ID.get(mkt)
    if mkt_id:
        return f"https://m.10jqka.com.cn/stockpage/{mkt_id}_{digits}/?back_source=hyperlink&share_hxapp=isc"
    return f"https://m.10jqka.com.cn/stockpage/hs_{digits}/"


def send_feishu_webhook(title, content_md, cfg=None, *, action_url="", action_text="网页个股页 →", app_url="amihexin://"):
    """发送飞书群自定义机器人卡片消息；主按钮移动端唤起同花顺 App，次按钮备用网页个股页。"""
    c = cfg if cfg is not None else db.get_radar_feishu_config()
    webhook = str(c.get("webhook") or "").strip()
    secret = str(c.get("secret") or "").strip()
    if not _validate_feishu_webhook(webhook):
        return False, "飞书 Webhook 地址无效（仅允许 https://open.feishu.cn/open-apis/bot/v2/hook/...）"
    elements = [{"tag": "markdown", "content": str(content_md)[:3500]}]
    if isinstance(action_url, str) and action_url.startswith("https://"):
        actions = []
        if isinstance(app_url, str) and app_url.startswith("amihexin://"):
            actions.append({
                "tag": "button",
                "text": {"tag": "plain_text", "content": "唤起同花顺 App"},
                "type": "primary",
                "multi_url": {
                    "url": action_url,
                    "pc_url": action_url,
                    "android_url": app_url,
                    "ios_url": app_url,
                },
            })
        actions.append({
            "tag": "button",
            "text": {"tag": "plain_text", "content": str(action_text)[:40]},
            "type": "default" if actions else "primary",
            "url": action_url,
        })
        elements.append({"tag": "action", "actions": actions})
    elements.append({"tag": "note", "elements": [{"tag": "plain_text", "content": "KLineRadar 盘中雷达 · 仅供研究参考，不构成投资建议"}]})
    payload = {
        "msg_type": "interactive",
        "card": {
            "header": {
                "title": {"tag": "plain_text", "content": str(title)[:100]},
                "template": "red",
            },
            "elements": elements,
        },
    }
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = _feishu_sign(secret, ts)
    try:
        resp = _http_session().post(
            webhook,
            json=payload,
            timeout=6.0,
            allow_redirects=False,
        )
        resp.raise_for_status()
        data = resp.json()
        code = data.get("code", data.get("StatusCode"))
        if code == 0:
            return True, "飞书推送成功"
        return False, str(data.get("msg") or data.get("StatusMessage") or f"飞书返回错误码 {code}")
    except Exception as exc:
        logging.warning("飞书推送失败（error=%s）", type(exc).__name__)
        return False, f"飞书推送异常（{type(exc).__name__}），请检查网络与 Webhook/签名配置"


def _dispatch_radar_feishu(alert, cfg):
    """异步推送「急拉/冲板」飞书卡片，不阻塞雷达扫描线程。"""
    def _send():
        dist_txt = f"{alert['dist_limit']:.2f}%" if alert.get("dist_limit") is not None else "--"
        tag_txt = alert.get("tag") or "急速拉升"
        digits = _stock_digits(alert.get("code")) or str(alert.get("code") or "")
        title = f"⚡ {tag_txt} · {alert['name']} {digits} · {alert['rush_score']}分"
        body = (
            f"**{alert['name']}**  `{digits}`\n"
            f"**触发时间**：{alert.get('time', '--')}\n"
            f"**现价 / 涨幅**：`{alert['price']:.2f}`（`{alert['pctChg']:+.2f}%`）\n"
            f"**距涨停空间**：`{dist_txt}`\n"
            f"**短窗拉升**：`+{alert['d_pct']:.2f}%`（{alert.get('window_sec', 60)} 秒）\n"
            f"**估算主动净买**：`{alert['buy_net_wan']:,} 万`（外盘占比 `{alert['abr']}%`）\n"
            f"**冲板指数**：**{alert['rush_score']}/99**"
        )
        send_feishu_webhook(title, body, cfg, action_url=_stock_10jqka_url(alert.get("code")))
    threading.Thread(target=_send, name="radar-feishu-notify", daemon=True).start()
_RADAR_FOCUS_INTERVAL = 1.0
_RADAR_ALL_INTERVAL = 1.0     # 目标周期；单轮串行调度、最多 6 个在途批次，慢网时不叠加下一轮
_RADAR_HORIZONS = (("p5", 300.0), ("p15", 900.0), ("p30", 1800.0))
_RADAR_MAX_RETRACE_PCT = 0.4  # 距窗口内最高价回落超过 0.4% 视为冲高回落，不报


def _radar_seconds(hhmmss):
    """Elapsed exchange time within a day; the lunch break adds no trading minutes."""
    hour = int(hhmmss[:2])
    seconds = hour * 3600 + int(hhmmss[2:4]) * 60 + int(hhmmss[4:])
    return seconds - 5400 if hour >= 13 else min(seconds, 41400)


def _is_radar_trading_time(now=None):
    """仅在盘中有效连续竞价时段运行（避开 09:30~09:33 开盘杂波与 14:57~15:00 尾盘集合竞价）。"""
    now = now or datetime.now(_CHINA_TZ)
    if now.tzinfo is not None:
        now = now.astimezone(_CHINA_TZ)
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return ("09:33" <= hm < "11:30") or ("13:00" <= hm < "14:57")


def _radar_win_label(seconds):
    minutes, seconds = divmod(max(0, int(round(seconds))), 60)
    return (f"{minutes}分" if minutes else "") + (f"{seconds}秒" if seconds or not minutes else "")


def _calc_limit_up(code, name, snap):
    """优先使用行情自带的精确涨停价，缺失时按板块涨跌幅比例兜底计算。"""
    if snap.get("no_price_limit") or snap.get("is_delisted") or snap.get("status") == "D":
        return 0.0
    limit_up = _num_or_none(snap.get("limit_up"), 4)
    if limit_up is not None and limit_up != 0:
        return max(0.0, limit_up)
    prev_close = _num_or_none(snap.get("prev_close"), 6) or 0.0
    if prev_close <= 0:
        return 0.0
    return _price_limit(prev_close, _board_limit_ratio(code, name, snap.get("date")))


def _cached_hot_code_sets(today_str=None):
    """读取当日内存热榜代码集（纯内存 0ms；跨日自动忽略昨日缓存）。"""
    today_str = today_str or datetime.now(_CHINA_TZ).date().strftime("%Y-%m-%d")
    with _HOT_LOCK:
        if _HOT_CACHE.get("day") != today_str or time.monotonic() - _HOT_CACHE["ts"] >= _HOT_TTL:
            return set(), set()
        data = _HOT_CACHE.get("data")
    return _verified_hot_code_sets(data, today_str)


def _verified_hot_code_sets(data, trade_date):
    if (not data or data.get("available") is not True or data.get("stale") is not False
            or data.get("trade_date") != trade_date):
        return set(), set()

    def _codes(rows):
        return {x["code"] for x in rows if x.get("quote_date") == trade_date
                and x.get("quote_status") in ("live", "snapshot")}

    dual = _codes(data.get("dual") or [])
    single = _codes((data.get("ths") or []) + (data.get("em") or []))
    return dual, single


def _active_flow(outer, inner, base, price):
    """返回外内盘增量占比及按当前价估算的净额；后者不是逐笔成交净额。"""
    d_out = max(0.0, outer - base[4])
    d_in = max(0.0, inner - base[5])
    total = d_out + d_in
    ratio = (d_out / total) if total > 0 else None
    return ratio, (d_out - d_in) * price


_RUSH_TAG_BASE = {"冲板扫货": 16.0, "急速拉升": 11.0, "放量点火": 6.0}


def _calc_rush_score(
    *, tag, dist_limit, is_20cm, is_st, abr_pct, buy_net_wan, d_pct,
    min_delta_wan, hit_count=1, escalated=False, in_hot_dual=False, in_hot_single=False, in_focus=False,
    trade_date=None,
):
    """5 维透明「冲板指数」(1~99 分)：距板空间(35) + 信号连发(25) + 主动买盘(20) + 拉升斜率(10) + 市场共振(10)。"""
    # 1. 距涨停空间（按板块涨跌幅归一化，水下反抽自动归零）
    board_pct = 20.0 if is_20cm else 100 * _board_limit_ratio("", "ST" if is_st else "", trade_date)
    if dist_limit is None or dist_limit < 0:
        s_dist = 0.0
    else:
        rem = float(dist_limit) / board_pct
        if rem <= 0.15:
            s_dist = 35.0
        elif rem >= 1.20:
            s_dist = 0.0
        else:
            s_dist = 35.0 * (1.20 - rem) / (1.20 - 0.15)

    # 2. 信号层级与同日连发/升级接力（最多 25 分）
    base_sig = _RUSH_TAG_BASE.get(tag, 5.0)
    rep_bonus = min(7.5, max(0, int(hit_count) - 1) * 2.5)
    esc_bonus = 1.5 if escalated else 0.0
    s_sig = min(25.0, base_sig + rep_bonus + esc_bonus)

    # 3. 外内盘增量占比(12) + 按当前价估算的主动净买额(8)
    abr_v = max(0.0, min(1.0, (float(abr_pct or 0.0) - 50.0) / 45.0))
    net_ref = max(500.0, float(min_delta_wan or 1000.0))
    net_v = max(0.0, min(1.0, float(buy_net_wan or 0.0) / net_ref))
    s_flow = 12.0 * abr_v + 8.0 * net_v

    # 4. 短线拉升加速度（按板块归一化）
    slope_ref = 3.0 if is_20cm else 2.2
    s_speed = 10.0 * max(0.0, min(1.0, float(d_pct or 0.0) / slope_ref))

    # 5. 市场合力共振（人气热榜 + 盯盘/选股池）
    s_res = (6.0 if in_hot_dual else (3.0 if in_hot_single else 0.0)) + (4.0 if in_focus else 0.0)
    s_res = min(10.0, s_res)

    total = max(1, min(99, int(round(s_dist + s_sig + s_flow + s_speed + s_res))))
    detail = f"距板{round(s_dist)} + 信号{round(s_sig)} + 主买{round(s_flow)} + 增速{round(s_speed)} + 共振{round(s_res)} = {total}"
    return total, detail


class IntradayRadar:
    """盘中异动雷达：默认关闭，盯盘与全市场均以 1 秒为目标周期，失败自动退避。

    判定依据：行情快照的累计成交额、外盘/内盘（主动买卖）增量、精确涨停价与均价，
    并把每条信号写入复盘表，跟踪 5/15/30 分钟及尾盘表现用于校准阈值。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._wake = threading.Event()
        self._enabled = False
        self._auto_all = False
        self._auto_triggered_day = ""
        self._scope = "focus"  # "focus" (自选+选股池) | "all" (全市场)
        self._min_delta_wan = 1000
        self._exclude_st = True
        self._focus_codes = []
        self._monitored_count = 0
        self._rounds = 0
        self._last_poll = ""
        self._error = ""
        self._fail_streak = 0
        self._generation = 0
        self._scan_seconds = 0.0
        self._interval_sec = _RADAR_FOCUS_INTERVAL
        self._received_count = 0
        self._fresh_count = 0
        self._status_text = "已关闭（默认不占后台资源）"
        self._seq = 0
        self._active_day = ""
        self._in_session = False
        self._last_quotes, self._quotes_at = {}, 0.0
        self._history = {}       # code -> deque[(quote_seconds, price, pct, amount, outer, inner, quote_ts)]
        self._cooldown = {}      # code -> (last_alert_mono, priority)
        self._seen_changes = OrderedDict()  # (tm, code, t) -> None，秒级异动流去重
        self._day_hits = {}      # code -> {"count": int, "max_prio": int, "tags": set[str]}
        self._alerts = deque(maxlen=120)
        self._alerts_revision = uuid.uuid4().hex
        self._feishu_cooldown = {}  # code -> last push monotonic timestamp
        self._tracking = {}      # uid -> {"code", "t0", "done", "pclose_px", "pclose_at", "pclose_dirty"}
        self._track_by_code = {}  # code -> [uid]
        self._limit_up_codes = set()  # 当日最新帧处于涨停封板状态的标的，供打板仓实时算板块助攻
        self._all_universe_cache = (0.0, [])
        self._thread = None

    def _flush_pending_pclose(self):
        """将内存中尚未落盘的最新尾盘价批量刷入复盘表，供休市/停用雷达前调用。"""
        pending = []
        with self._lock:
            for uid, info in self._tracking.items():
                dirty = info.get("pclose_dirty")
                if dirty is not None and dirty != info.get("pclose_px"):
                    pending.append((info, uid, dirty))
        if pending:
            try:
                db.radar_log_update([(uid, "pclose", dirty) for _, uid, dirty in pending])
            except Exception as exc:
                logging.warning("雷达尾盘价落盘失败，保留待下轮重试：%s", exc)
                return
            with self._lock:
                for info, _, dirty in pending:
                    info["pclose_px"] = dirty
                    if info.get("pclose_dirty") == dirty:
                        info["pclose_dirty"] = None

    def _ensure_thread(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="klineradar-intraday-radar", daemon=True)
            self._thread.start()

    def configure(self, enabled=None, scope=None, min_delta_wan=None, exclude_st=None, focus_codes=None, auto_all=None):
        persist_auto = None
        persist_delta = None
        with self._lock:
            previous = (self._enabled, self._scope, self._min_delta_wan, self._exclude_st, tuple(self._focus_codes))
            reset_hist = False
            if auto_all is not None:
                self._auto_all = bool(auto_all)
                persist_auto = self._auto_all
                if self._auto_all:
                    if scope is None:
                        scope = "all"
                    if enabled is None:
                        enabled = True
            if scope in ("focus", "all") and scope != self._scope:
                self._scope = scope
                reset_hist = True
            if min_delta_wan is not None:
                self._min_delta_wan = max(100, min(50000, int(min_delta_wan)))
                persist_delta = self._min_delta_wan
            if exclude_st is not None:
                self._exclude_st = bool(exclude_st)
            if focus_codes is not None:
                self._focus_codes = list(dict.fromkeys(focus_codes))[:300]
            if enabled is not None:
                new_en = bool(enabled)
                if new_en != self._enabled:
                    self._enabled = new_en
                    reset_hist = True
                    self._error = ""
                    self._fail_streak = 0
                    self._status_text = "正在建立盘中基线…" if new_en else "已关闭（默认不占后台资源）"
                if new_en:
                    self._auto_triggered_day = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d")
                elif self._auto_all:
                    # 当日手动暂停后，今天内不再自动重启，次日开盘自动恢复
                    self._auto_triggered_day = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d")
            if reset_hist:
                self._history.clear()
                self._last_quotes, self._quotes_at = {}, 0.0
                self._rounds = 0
                self._interval_sec = _RADAR_FOCUS_INTERVAL if self._scope == "focus" else _RADAR_ALL_INTERVAL
                self._scan_seconds = 0.0
                self._received_count = self._fresh_count = 0
            if previous != (self._enabled, self._scope, self._min_delta_wan, self._exclude_st, tuple(self._focus_codes)):
                self._generation += 1
            should_run = self._enabled or self._auto_all
            running_now = self._enabled
            if should_run:
                self._ensure_thread()
        if persist_auto is not None or persist_delta is not None:
            try:
                db.save_radar_auto_config(auto_all=persist_auto, min_delta_wan=persist_delta)
            except Exception:
                pass
        if not running_now:
            self._flush_pending_pclose()
        self._wake.set()
        return self.snapshot()

    def apply_saved_autostart(self):
        """服务启动时读取本地保存的「开盘自动全市」配置，开启后在非盘中零占用休眠、开盘自动监测全市场。"""
        cfg = db.get_radar_auto_config()
        if cfg["auto_all"]:
            return self.configure(enabled=True, scope="all", min_delta_wan=cfg["min_delta_wan"], auto_all=True)
        with self._lock:
            self._min_delta_wan = cfg["min_delta_wan"]
        return self.snapshot()

    def _reset_day_state_locked(self, today_str=""):
        """跨交易日清零旧预警、滑窗、冷却、追踪与异动流去重缓存（需在 self._lock 内调用）。"""
        self._history.clear()
        self._last_quotes, self._quotes_at = {}, 0.0
        self._cooldown.clear()
        self._day_hits.clear()
        self._alerts.clear()
        self._alerts_revision = uuid.uuid4().hex
        self._feishu_cooldown.clear()
        self._tracking.clear()
        self._track_by_code.clear()
        self._limit_up_codes.clear()
        self._seen_changes.clear()
        self._rounds = 0
        self._active_day = today_str
        self._all_universe_cache = (0.0, [])

    def clear_alerts(self):
        with self._lock:
            self._alerts.clear()
            self._alerts_revision = uuid.uuid4().hex
            self._cooldown.clear()
            self._day_hits.clear()
        return self.snapshot()

    def _resolve_targets(self):
        with self._lock:
            scope = self._scope
            focus_codes = list(self._focus_codes)
            tracked = list(self._track_by_code.keys())
            recent = [a["code"] for a in self._alerts]
        wl_codes = [r[0] for r in db.watchlist_load()]
        if scope == "focus":
            merged = wl_codes + focus_codes + tracked
            valid = [c for c in dict.fromkeys(merged) if re.fullmatch(r"(?:sh|sz)\.\d{6}", c) and c != "sh.000001"]
            return valid[:400]
        now_m = time.monotonic()
        with self._lock:
            u_ts, u_codes = self._all_universe_cache
        if u_codes and (now_m - u_ts) < 60.0:
            all_codes = u_codes
        else:
            universe = db.cache_universe_load()
            all_codes = list(dict.fromkeys(c for c, _ in universe if re.fullmatch(r"(?:sh|sz)\.\d{6}", c)))
            with self._lock:
                self._all_universe_cache = (now_m, all_codes)
        universe_set = set(all_codes)
        priority = dict.fromkeys(c for c in wl_codes + focus_codes + recent if c in universe_set)
        return [*priority, *(c for c in all_codes if c not in priority)]

    def _process_snapshots(self, snaps, now_mono=None, now_dt=None, *, generation=None, count_round=True, coverage=None):
        """纯内存滑动窗口增量检测（供后台轮询及单元测试直接调用），返回本轮新异动列表。"""
        now_mono = time.monotonic() if now_mono is None else float(now_mono)
        now_dt = now_dt or _quote_now()
        time_str = now_dt.strftime("%H:%M:%S")
        today_str = now_dt.strftime("%Y-%m-%d")
        new_alerts = []
        track_updates = []

        # 读取已缓存的人气热榜集合（纯内存 0ms，不额外发网络请求）用于市场合力共振加分
        hot_dual_codes, hot_single_codes = _cached_hot_code_sets(today_str)

        with self._lock:
            if generation is not None and (generation != self._generation or not self._enabled):
                return []
            if self._active_day and today_str != self._active_day:
                self._reset_day_state_locked(today_str)
            else:
                self._active_day = today_str
            self._rounds += int(count_round)
            min_delta_yuan = float(self._min_delta_wan) * 10000.0
            exclude_st = self._exclude_st
            focus_set = set(self._focus_codes)

            for code, snap in snaps.items():
                quote_meta = _snapshot_quote_metadata(snap, today_str, now=now_dt)
                if (quote_meta["quote_status"] != "live" or snap.get("code", code) != code
                        or snap.get("status") in ("D", "S")):
                    continue
                if coverage is not None:
                    coverage["fresh"] += 1
                price = float(snap.get("close") or 0.0)
                pct = float(snap.get("pctChg") or 0.0)
                amt = float(snap.get("amount") or 0.0)
                if price <= 0 or not 0 < amt < math.inf:
                    continue
                qts = quote_meta["quote_ts"]
                tick = _radar_seconds(qts[8:])
                previous_frames = self._history.get(code)
                if previous_frames and qts <= previous_frames[-1][6]:
                    continue  # Duplicate or older quotes cannot advance a window or its return ledger.

                # 复盘跟踪：到达 5/15/30 分钟节点记录价格，并严格按因果关系记录触发后当日是否真实触及涨停
                for uid in self._track_by_code.get(code, ()):
                    info = self._tracking.get(uid)
                    if info is None:
                        continue
                    elapsed = tick - info["t0"]
                    if elapsed < 0:
                        continue
                    if info.get("live_stream"):
                        exact_limit = _num_or_none(snap.get("limit_up"), 4)
                        if exact_limit is not None and exact_limit > 0 and info.get("limit_up", 0) <= 0:
                            info["limit_up"] = exact_limit
                            track_updates.append((uid, "hit_limit", 0))
                    if (
                        elapsed > 0.0
                        and not info.get("hit_limit")
                        and info.get("limit_up", 0.0) > 0.0
                        and price >= info["limit_up"] - 0.001
                    ):
                        info["hit_limit"] = True
                        track_updates.append((uid, "hit_limit", 1))
                    for key, secs in _RADAR_HORIZONS:
                        if key in info["done"] or elapsed < secs:
                            continue
                        info["done"].add(key)
                        if elapsed - secs <= 90.0:
                            track_updates.append((uid, key, round(price, 3)))
                    if "1450" <= qts[8:12] < "1457":
                        px_r = round(price, 3)
                        info["pclose_dirty"] = px_r
                        # 尾盘写库节流：同一信号至少间隔 60 秒且价格变化时才落盘，14:57 休市再统一刷最终价
                        if px_r != info.get("pclose_px") and (
                            info.get("pclose_at", 0.0) == 0.0 or (now_mono - info["pclose_at"]) >= 60.0
                        ):
                            track_updates.append((uid, "pclose", px_r))
                            info["pclose_px"] = px_r
                            info["pclose_at"] = now_mono
                            info["pclose_dirty"] = None

                name = snap.get("name") or code
                if exclude_st and "ST" in name.upper():
                    continue

                outer = _num_or_none(snap.get("outer_vol"), 4)
                inner = _num_or_none(snap.get("inner_vol"), 4)
                if outer is None or inner is None or outer < 0 or inner < 0:
                    continue
                hist = self._history.get(code)
                if hist is None:
                    hist = deque(maxlen=240)  # 1 秒采样时仍需完整保留 3 分钟窗口
                    self._history[code] = hist
                if hist and any(value < hist[-1][idx] for value, idx in ((amt, 3), (outer, 4), (inner, 5))):
                    hist.clear()  # 累计计数回退后重新建基线，不能把两段数据拼成净买入。
                while hist and tick - hist[0][0] > 200.0:
                    hist.popleft()
                prev_price = hist[-1][1] if hist else price
                hist.append((tick, price, pct, amt, outer, inner, qts))

                # 该股至少累计 3 个不同行情帧才开始做增量判定，避免冷启动误报
                if len(hist) < 3:
                    continue

                base_1m = hist[bisect_left(hist, tick - 60, key=lambda frame: frame[0])]
                base_3m = hist[bisect_left(hist, tick - 180, key=lambda frame: frame[0])]
                dt_1m = max(1.0, tick - base_1m[0])
                dt_3m = max(1.0, tick - base_3m[0])
                if dt_3m < 15.0:
                    continue

                # 可买性：已封板（含一字板）的股票买不进，不推送；同步维护实时涨停集合供打板仓算板块助攻
                limit_up = _calc_limit_up(code, name, snap)
                if limit_up > 0 and price >= limit_up - 0.001:
                    self._limit_up_codes.add(code)
                    continue
                self._limit_up_codes.discard(code)
                dist_limit = ((limit_up / price - 1.0) * 100.0) if limit_up > 0 else None

                # 防冲高回落：距近 3 分钟最高价回落不超过 0.4%
                hi_3m = max(it[1] for it in hist if tick - it[0] <= 180.0)
                if hi_3m > 0 and (hi_3m - price) / hi_3m * 100.0 > _RADAR_MAX_RETRACE_PCT:
                    continue
                # 须站上当日分时均价（累计成交额 / 累计成交量）
                vol = float(snap.get("volume") or 0.0)
                vwap = (amt / vol) if vol > 0 else 0.0
                if vwap > 0 and price < vwap * 0.999:
                    continue
                if price < prev_price:
                    continue

                d_pct_1m = (price / base_1m[1] - 1) * 100
                d_pct_3m = (price / base_3m[1] - 1) * 100
                d_amt_1m = max(0.0, amt - base_1m[3])
                d_amt_3m = max(0.0, amt - base_3m[3])
                abr_1m, net_1m = _active_flow(outer, inner, base_1m, price)
                abr_3m, net_3m = _active_flow(outer, inner, base_3m, price)

                is_20cm = code.startswith(("sh.688", "sh.689", "sz.300", "sz.301", "sz.302"))
                rush_lo = 16.5 if is_20cm else 8.2
                rush_hi = 19.9 if is_20cm else 9.9

                tag, level = None, "low"
                d_pct_show, d_amt_show, net_show, abr_show, win_s = d_pct_3m, d_amt_3m, net_3m, abr_3m, dt_3m

                if (
                    limit_up > 0 and rush_lo <= pct < rush_hi and d_pct_1m >= 1.2 and d_amt_1m >= min_delta_yuan
                    and abr_1m is not None and abr_1m >= 0.50
                ):
                    tag, level = "冲板扫货", "high"
                    d_pct_show, d_amt_show, net_show, abr_show, win_s = d_pct_1m, d_amt_1m, net_1m, abr_1m, dt_1m
                elif d_pct_1m >= 1.5 and d_amt_1m >= min_delta_yuan and abr_1m is not None and abr_1m >= 0.55:
                    tag, level = "急速拉升", "mid"
                    d_pct_show, d_amt_show, net_show, abr_show, win_s = d_pct_1m, d_amt_1m, net_1m, abr_1m, dt_1m
                elif d_pct_3m >= 2.5 and d_amt_3m >= min_delta_yuan and abr_3m is not None and abr_3m >= 0.55:
                    tag, level = "急速拉升", "mid"
                elif (
                    0.3 <= pct <= 5.5 and d_pct_3m >= 0.8 and d_amt_3m >= min_delta_yuan
                    and abr_3m is not None and abr_3m >= 0.60
                ):
                    tag, level = "放量点火", "low"
                if not tag:
                    continue

                prio = _RADAR_TAG_PRIORITY[tag]
                last_cd = self._cooldown.get(code)
                if last_cd and (now_mono - last_cd[0]) < 180.0 and prio <= last_cd[1]:
                    continue
                self._cooldown[code] = (now_mono, prio)

                self._seq += 1
                amt_wan = int(round(d_amt_show / 10000.0))
                net_wan = int(round(net_show / 10000.0))
                abr_pct = int(round((abr_show or 0.0) * 100.0))
                dist_txt = f"{dist_limit:.1f}%" if dist_limit is not None else "--"

                hit_rec = self._day_hits.setdefault(code, {"count": 0, "max_prio": -1, "tags": set()})
                escalated = (hit_rec["count"] > 0 and prio > hit_rec["max_prio"]) or (len(hit_rec["tags"] | {tag}) >= 2)
                hit_rec["count"] += 1
                hit_rec["max_prio"] = max(hit_rec["max_prio"], prio)
                hit_rec["tags"].add(tag)

                rush_score, score_detail = _calc_rush_score(
                    tag=tag,
                    dist_limit=dist_limit,
                    is_20cm=is_20cm,
                    is_st=("ST" in name.upper()),
                    abr_pct=abr_pct,
                    buy_net_wan=net_wan,
                    d_pct=d_pct_show,
                    min_delta_wan=self._min_delta_wan,
                    hit_count=hit_rec["count"],
                    escalated=escalated,
                    in_hot_dual=(code in hot_dual_codes),
                    in_hot_single=(code in hot_single_codes),
                    in_focus=(code in focus_set),
                    trade_date=today_str,
                )

                quote_time = quote_meta["quote_asof"][11:]
                base_show = base_1m if win_s == dt_1m else base_3m
                uid = f"{today_str}-{qts[8:]}-{code}-{self._seq}"
                alert = {
                    "id": self._seq,
                    "uid": uid,
                    "time": quote_time,
                    "code": code,
                    "name": name,
                    "tag": tag,
                    "level": level,
                    "price": round(price, 2),
                    "pctChg": round(pct, 2),
                    "d_pct": round(d_pct_show, 2),
                    "window_sec": win_s,
                    "d_amt_wan": amt_wan,
                    "buy_net_wan": net_wan,
                    "abr": abr_pct,
                    "dist_limit": round(dist_limit, 2) if dist_limit is not None else None,
                    "limit_up": round(limit_up, 2) if limit_up > 0 else None,
                    "amount_yi": round(amt / 1e8, 2),
                    "re_seal": bool(limit_up > 0 and float(snap.get("high") or 0.0) >= limit_up - 0.011 and price < limit_up - 0.011),
                    "rush_score": rush_score,
                    "score_detail": score_detail,
                    "evidence_version": 1,
                    "hit_limit": 0 if (_num_or_none(snap.get("limit_up"), 4) or 0) > 0 else None,
                    "quote_date": quote_meta["quote_date"],
                    "quote_asof": quote_meta["quote_asof"],
                    "evidence": {"window_sec": win_s, "quote_asof": quote_meta["quote_asof"],
                                 "base_asof": _quote_stamp(base_show[6], now=now_dt).strftime("%Y-%m-%d %H:%M:%S"),
                                 "base_price": base_show[1], "price": price, "return_kind": "price_return",
                                 "detected_at": now_dt.isoformat()},
                    "detail": f"{_radar_win_label(win_s)}+{d_pct_show:.2f}% · 估算主动净买{net_wan:,}万 · 外盘占比{abr_pct}% · 距涨停{dist_txt}",
                }
                new_alerts.append(alert)
                if tag in ("急速拉升", "冲板扫货"):
                    try:
                        fs_cfg = db.get_radar_feishu_config()
                    except Exception:
                        fs_cfg = None
                    if (fs_cfg and fs_cfg.get("enabled") and fs_cfg.get("webhook")
                            and rush_score >= int(fs_cfg.get("min_score", 60))):
                        last_fs = self._feishu_cooldown.get(code, 0.0)
                        if (now_mono - last_fs) >= _FEISHU_COOLDOWN_SEC:
                            self._feishu_cooldown[code] = now_mono
                            _dispatch_radar_feishu(alert, fs_cfg)
                self._tracking[uid] = {
                    "code": code, "t0": tick, "done": set(),
                    "limit_up": _num_or_none(snap.get("limit_up"), 4) or 0.0, "hit_limit": False,
                    "pclose_px": None, "pclose_at": 0.0, "pclose_dirty": None,
                }
                self._track_by_code.setdefault(code, []).append(uid)

            # Tracking is per trading day and cleared by _reset_day_state_locked.
            for al in sorted(new_alerts, key=lambda x: (_RADAR_TAG_PRIORITY.get(x["tag"], 0), x["d_amt_wan"])):
                self._alerts.appendleft(al)
            self._last_poll = time_str

        try:
            if new_alerts:
                db.radar_log_insert(today_str, new_alerts)
            if track_updates:
                db.radar_log_update(track_updates)
        except Exception:
            pass  # 复盘表写入失败不影响实时监测
        return new_alerts

    def _fetch_live_changes(self):
        """拉取全市场盘口异动事件；实际延迟由网络与事件更新时间决定。"""
        params = {
            "type": "8201,8193,4,64",
            "ut": _CCA_UT,
            "pageindex": "0",
            "pagesize": "40",
            "dpt": "wzchanges",
        }
        payload = _urllib_json("https://push2ex.eastmoney.com/getAllStockChanges", params, "https://quote.eastmoney.com/", timeout=3.5)
        data = (payload or {}).get("data") or {}
        # HHMMSS alone cannot establish the trading day; never attach our local date.
        source_day = data.get("date") or data.get("trade_date")
        rows = []
        for row in data.get("allstock") or []:
            if isinstance(row, dict) and (row.get("date") or source_day):
                rows.append({**row, "date": row.get("date") or source_day})
        return rows

    def _ingest_live_changes(self, rows, now_mono, now_dt, focus_set, *, quotes=None, generation=None):
        """核验事件日期与报价后入列，不等待滑动窗口基线。"""
        if not rows:
            return 0
        today_str = now_dt.strftime("%Y-%m-%d")
        dated_rows = []
        for row in rows:
            if not isinstance(row, dict):
                continue
            source_day = str(row.get("date") or "").replace("-", "")
            if source_day == now_dt.strftime("%Y%m%d"):
                dated_rows.append(row)
        if not dated_rows:
            return 0
        codes = [f"{'sh' if row.get('m') == 1 else 'sz'}.{row.get('c')}" for row in dated_rows]
        if quotes is None:
            try:
                quotes = _fetch_tencent_snapshots(list(dict.fromkeys(codes)), timeout=3, attempts=1)
            except Exception:
                quotes = {}
        new_alerts = []
        immediate_hits = []

        with self._lock:
            if generation is not None and (generation != self._generation or not self._enabled):
                return 0
            if self._active_day and today_str != self._active_day:
                self._reset_day_state_locked(today_str)
            else:
                self._active_day = today_str
            scope = self._scope
            exclude_st = self._exclude_st
            min_wan = self._min_delta_wan
            # 先按最新到最旧解析（rows 本身按 tm 降序），同批同只股保留最新/最高优先级一条，避免旧事件抢占冷却把新事件吞掉
            parsed_batch = []
            batch_best = {}
            for item in dated_rows:
                sym = str(item.get("c") or "").strip()
                mkt = item.get("m")
                if mkt not in (0, 1) or len(sym) != 6 or not sym.isdigit():
                    continue
                if not sym.startswith(("00", "30", "60", "68")):
                    continue
                code = f"{'sh' if mkt == 1 else 'sz'}.{sym}"
                if scope == "focus" and code not in focus_set:
                    continue
                name = str(item.get("n") or "").strip() or code
                if exclude_st and "ST" in name.upper():
                    continue
                try:
                    ev_t = int(item.get("t") or 0)
                    tm_int = int(item.get("tm") or 0)
                except (TypeError, ValueError):
                    continue
                try:
                    event_dt = datetime.strptime(today_str + f" {tm_int:06d}", "%Y-%m-%d %H%M%S").replace(tzinfo=_CHINA_TZ)
                except ValueError:
                    continue
                local_now = now_dt.replace(tzinfo=_CHINA_TZ) if now_dt.tzinfo is None else now_dt.astimezone(_CHINA_TZ)
                event_hm = event_dt.strftime("%H:%M")
                if (not 0 <= (local_now - event_dt).total_seconds() <= 90
                        or not ("09:30" <= event_hm <= "11:30" or "13:00" <= event_hm <= "15:00")):
                    continue
                quote = quotes.get(code) or {}
                quote_stamp = _quote_stamp(quote.get("quote_ts"), now=local_now)
                previous = _num_or_none(quote.get("prev_close"), 4)
                quote_price = _num_or_none(quote.get("close"), 4)
                quote_pct = _num_or_none(quote.get("pctChg"), 4)
                if (quote_stamp is None or quote_stamp.date().isoformat() != today_str
                        or quote.get("date") != today_str
                        or not 0 <= (local_now - quote_stamp).total_seconds() <= 90
                        or quote_stamp < event_dt or previous is None or previous <= 0
                        or quote_price is None or quote_price <= 0 or quote_pct is None
                        or abs((quote_price / previous - 1) * 100 - quote_pct) > .06):
                    continue
                dedupe_key = (today_str, tm_int, code, ev_t)
                if dedupe_key in self._seen_changes:
                    continue
                self._seen_changes[dedupe_key] = None
                while len(self._seen_changes) > 500:
                    self._seen_changes.popitem(last=False)

                info_parts = str(item.get("i") or "").split(",")
                price = 0.0
                pct = 0.0
                amt_wan = 0
                source_speed_pct = None
                tag = ""
                level = ""
                detail = ""
                try:
                    if ev_t == 4 and len(info_parts) >= 4:
                        price = float(info_parts[0])
                        pct = float(info_parts[3]) * 100.0
                        tag, level = "冲板扫货", "high"
                        detail = "封涨停板 · 涨停价已核验"
                    elif ev_t == 8201 and len(info_parts) >= 3:
                        pct = float(info_parts[0]) * 100.0
                        price = float(info_parts[1])
                        source_speed_pct = float(info_parts[2]) * 100.0
                        tag, level = "急速拉升", "mid"
                        detail = f"火箭发射 · 实时急拉"
                    elif ev_t in (8193, 64) and len(info_parts) >= 4:
                        price = float(info_parts[1])
                        pct = float(info_parts[2]) * 100.0
                        if pct < -1.0:
                            continue  # 过滤深水下跌中的接飞刀大单，只保留偏多点火
                        amt_wan = int(round(float(info_parts[3]) / 10000.0))
                        floor_wan = max(300, int(min_wan * (0.5 if ev_t == 8193 else 0.6)))
                        if amt_wan < floor_wan:
                            continue
                        tag, level = "放量点火", "low"
                        ev_name = "大笔买入" if ev_t == 8193 else "有大买盘"
                        detail = f"{ev_name} {amt_wan:,}万"
                    else:
                        continue
                except (TypeError, ValueError, IndexError, OverflowError):
                    continue

                if not (math.isfinite(price) and math.isfinite(pct) and price > 0
                        and (source_speed_pct is None or math.isfinite(source_speed_pct))
                        and abs((price / previous - 1) * 100 - pct) <= .08):
                    continue
                limit_up = _num_or_none(quote.get("limit_up"), 4)
                limit_up = limit_up if limit_up is not None and limit_up > 0 else None
                if ev_t == 4 and (limit_up is None or abs(price - limit_up) > .005):
                    continue

                prio = _RADAR_TAG_PRIORITY.get(tag, 1)
                prev_best = batch_best.get(code)
                if prev_best is not None and prio <= prev_best[0]:
                    continue
                batch_best[code] = (prio, tm_int)
                parsed_batch.append((tm_int, code, name, ev_t, price, pct, amt_wan, source_speed_pct, tag, level, detail, prio, limit_up,
                                     quote_stamp.strftime("%Y-%m-%d %H:%M:%S")))

            # 反序入队，使最新时间的事件最终排在 _alerts 最顶部
            for tm_int, code, name, ev_t, price, pct, amt_wan, source_speed_pct, tag, level, detail, prio, limit_up, quote_asof in reversed(parsed_batch):
                prev_cd = self._cooldown.get(code)
                if prev_cd is not None and (now_mono - prev_cd[0]) < 45.0 and prio <= prev_cd[1]:
                    continue
                self._cooldown[code] = (now_mono, prio)

                hit_rec = self._day_hits.get(code)
                if hit_rec is None:
                    hit_rec = {"count": 1, "max_prio": prio, "tags": {tag}}
                    self._day_hits[code] = hit_rec
                else:
                    hit_rec["count"] += 1
                    hit_rec["max_prio"] = max(hit_rec["max_prio"], prio)
                    hit_rec["tags"].add(tag)

                self._seq += 1
                t_str = _fmt_hhmmss_int(tm_int) or now_dt.strftime("%H:%M:%S")
                uid = f"{today_str}-{t_str.replace(':', '')}-{code}-{self._seq}"
                alert = {
                    "id": self._seq,
                    "uid": uid,
                    "time": t_str,
                    "code": code,
                    "name": name,
                    "tag": tag,
                    "level": level,
                    "price": round(price, 2),
                    "pctChg": round(pct, 2),
                    "d_pct": None,
                    "d_amt_wan": None,
                    "buy_net_wan": None,
                    "abr": None,
                    "source_speed_pct": round(source_speed_pct, 4) if source_speed_pct is not None else None,
                    "event_amount_wan": amt_wan if ev_t in (8193, 64) else None,
                    "amount_kind": "buy_trade" if ev_t == 8193 else "buy_order" if ev_t == 64 else None,
                    "dist_limit": 0.0 if ev_t == 4 else None,
                    "rush_score": None,
                    "event_priority": prio,
                    "score_detail": "源事件类型优先级，不是窗口冲板评分",
                    "quote_date": today_str,
                    "quote_asof": today_str + " " + t_str,
                    "evidence": {"event_asof": today_str + " " + t_str,
                                 "quote_asof": quote_asof,
                                 "detected_at": now_dt.isoformat()},
                    "hit_limit": 1 if ev_t == 4 else (0 if limit_up is not None else None),
                    "evidence_version": 1,
                    "detail": detail,
                    "live_stream": True,
                }
                new_alerts.append(alert)
                self._alerts.appendleft(alert)
                if ev_t == 4:
                    already_hit = True
                    immediate_hits.append((uid, "hit_limit", 1))
                else:
                    already_hit = False
                self._tracking[uid] = {
                    "code": code, "t0": _radar_seconds(f"{tm_int:06d}"), "done": set(),
                    "limit_up": limit_up or 0.0, "hit_limit": already_hit,
                    "live_stream": True,
                    "pclose_px": None, "pclose_at": 0.0, "pclose_dirty": None,
                }
                self._track_by_code.setdefault(code, []).append(uid)

            self._last_poll = now_dt.strftime("%H:%M:%S")

        try:
            if new_alerts:
                db.radar_log_insert(today_str, new_alerts)
            if immediate_hits:
                db.radar_log_update(immediate_hits)
        except Exception:
            pass
        return len(new_alerts)

    def _loop(self):
        stream_future = None
        stream_generation = None
        stream_after = 0.0
        stream_rows = []
        while True:
            self._wake.clear()
            now_dt = _quote_now()
            today_s = now_dt.strftime("%Y-%m-%d")
            with self._lock:
                if not self._enabled and self._auto_all and _is_radar_trading_time(now_dt) and self._auto_triggered_day != today_s:
                    # 勾选了「开盘自动全市」且进入新交易日盘中时段：自动开启全市场监测
                    self._enabled = True
                    self._scope = "all"
                    self._auto_triggered_day = today_s
                    self._history.clear()
                    self._rounds = 0
                    self._error = ""
                    self._fail_streak = 0
                    self._status_text = "开盘自动开启 · 正在建立全市场基线…"
                enabled = self._enabled
                scope = self._scope
                generation = self._generation
            if not enabled:
                self._wake.wait(timeout=30.0)
                continue

            if not _is_radar_trading_time(now_dt):
                self._flush_pending_pclose()
                with self._lock:
                    if self._in_session:
                        # 离开连续竞价（11:30 午休或 14:57 收盘）清空滑动窗口，确保午后/次日干净建基线
                        self._history.clear()
                        self._last_quotes, self._quotes_at = {}, 0.0
                        self._rounds = 0
                        self._in_session = False
                    if self._active_day and today_s != self._active_day:
                        self._reset_day_state_locked("")
                    self._status_text = "非盘中时段（09:33~11:30 / 13:00~14:57 自动监测）"
                    self._error = ""
                self._wake.wait(timeout=15.0)
                continue
            with self._lock:
                self._in_session = True

            targets = self._resolve_targets()
            with self._lock:
                self._monitored_count = len(targets)
            if not targets:
                with self._lock:
                    self._status_text = "盯盘池为空：请先执行选股或添加自选股，或切换「全市场」"
                self._wake.wait(timeout=4.0)
                continue

            base_interval = _RADAR_FOCUS_INTERVAL if scope == "focus" else _RADAR_ALL_INTERVAL
            t_start = time.monotonic()
            try:
                # 异动流单请求在途；无可核验日期时降低探测频率，不能阻塞快照扫描。
                if stream_future is None and t_start >= stream_after:
                    stream_future = _LIVE_POOL.submit(self._fetch_live_changes)
                    stream_generation = generation
                    stream_rows = []

                coverage = {"fresh": 0}
                round_quotes = {}
                if scope == "focus":
                    focus_set = set(targets)
                else:
                    with self._lock:
                        focus_set = set(self._focus_codes)

                def process_stream():
                    nonlocal stream_future, stream_after, stream_rows
                    received_at = _quote_now()
                    if stream_future is not None and stream_future.done():
                        try:
                            live_rows = stream_future.result()
                            stream_rows = [row for row in live_rows if isinstance(row, dict)
                                and str(row.get("date") or "").replace("-", "") == received_at.strftime("%Y%m%d")]
                            stream_after = time.monotonic() + (base_interval if stream_rows else 30.0)
                        except Exception:
                            stream_rows = []
                            stream_after = time.monotonic() + 30.0
                        stream_future = None
                    if stream_generation == generation and stream_rows:
                        self._ingest_live_changes(stream_rows, time.monotonic(), received_at, focus_set,
                                                  quotes=round_quotes, generation=generation)

                def process_batch(batch):
                    round_quotes.update(batch)
                    self._process_snapshots(batch, time.monotonic(), _quote_now(),
                                            generation=generation, count_round=False, coverage=coverage)
                    # 核验完成的事件随报价批次立即入列，不等待最慢一批；保留报价供稍后到达的事件复用。
                    process_stream()

                snaps = _fetch_tencent_snapshots(targets, progress=None, timeout=2, attempts=1,
                                                 max_pending=6, on_batch=process_batch)
                process_stream()
                if not snaps:
                    raise RuntimeError("未获取到有效实时快照")
                fresh_count = coverage["fresh"]
                if not fresh_count:
                    raise RuntimeError("快照时间或价格校验未通过")

                with self._lock:
                    if generation != self._generation or not self._enabled:
                        continue
                    self._rounds += 1
                    self._scan_seconds = time.monotonic() - t_start
                    self._last_quotes, self._quotes_at = snaps, time.monotonic()
                    self._received_count, self._fresh_count = len(snaps), fresh_count
                    partial = len(snaps) < len(targets) * .98 or fresh_count < len(targets) * .8
                    self._fail_streak = self._fail_streak + 1 if partial else 0
                    self._interval_sec = min(30.0, base_interval * 2 ** min(self._fail_streak, 5))
                    self._error = f"本轮有效报价：{fresh_count:,}/{len(targets):,}，自动退避" if partial else ""
                    mode_lbl = "盯盘" if scope == "focus" else "全市"
                    self._status_text = (f"{mode_lbl} {len(targets):,}只 · 目标{self._interval_sec:g}秒"
                                         f" · 耗时{self._scan_seconds:.2f}秒")
                    if partial:
                        self._status_text += " · 部分覆盖"
                wait_sec = max(0.1, self._interval_sec - (time.monotonic() - t_start))
            except Exception as exc:
                with self._lock:
                    if generation != self._generation or not self._enabled:
                        continue
                    self._fail_streak += 1
                    fail_streak = self._fail_streak
                    self._scan_seconds = time.monotonic() - t_start
                    self._received_count = self._fresh_count = 0
                    self._interval_sec = min(30.0, base_interval * 2 ** min(fail_streak, 5))
                    self._error = f"拉取波动，已自动退避重试（{exc}）"
                    self._status_text = f"网络抖动 · 自动降速退避中（第 {fail_streak} 次）"
                wait_sec = max(0.1, self._interval_sec - (time.monotonic() - t_start))

            self._wake.wait(timeout=wait_sec)

    def snapshot(self, since=None, *, revision=None):
        now_dt = _quote_now()
        trading = _is_radar_trading_time(now_dt)
        with self._lock:
            alerts = list(self._alerts)
            latest_quotes = {}
            for code in {a["code"] for a in alerts}:
                hist = self._history.get(code)
                if not hist:
                    continue
                frame = hist[-1]
                stamp = _quote_stamp(frame[6], now=now_dt)
                latest_quotes[code] = {
                    "price": round(frame[1], 2), "pctChg": round(frame[2], 2),
                    "amount_yi": round(frame[3] / 1e8, 2),
                    "quote_asof": stamp.strftime("%Y-%m-%d %H:%M:%S") if stamp else "",
                    "quote_status": _quote_time_status(stamp, now_dt.date().isoformat(), now=now_dt),
                }
            max_id = self._seq
            incremental = False
            if (since is not None and 0 <= since <= max_id
                    and revision in (None, self._alerts_revision)):
                alerts = [a for a in alerts if a["id"] > since]
                incremental = True
            try:
                fs_raw = db.get_radar_feishu_config()
            except Exception:
                fs_raw = {"enabled": False, "webhook": "", "secret": "", "min_score": 60}
            return {
                "enabled": self._enabled,
                "auto_all": self._auto_all,
                "feishu": {
                    "enabled": bool(fs_raw.get("enabled")),
                    "has_webhook": bool(fs_raw.get("webhook")),
                    "has_secret": bool(fs_raw.get("secret")),
                    "min_score": int(fs_raw.get("min_score", 60)),
                },
                "scope": self._scope,
                "min_delta_wan": self._min_delta_wan,
                "exclude_st": self._exclude_st,
                "interval_sec": self._interval_sec,
                "scan_seconds": round(self._scan_seconds, 3),
                "received_count": self._received_count,
                "fresh_count": self._fresh_count,
                "monitored_count": self._monitored_count,
                "trading_active": trading,
                "rounds": self._rounds,
                "last_poll": self._last_poll,
                "status_text": self._status_text,
                "error": self._error,
                "max_id": max_id,
                "incremental": incremental,
                "alerts_revision": self._alerts_revision,
                "alerts": alerts,
                "latest_quotes": latest_quotes,
                "limit_up_codes": sorted(self._limit_up_codes),
            }


_RADAR_LOCK = threading.Lock()
_RADAR_SINGLETON = None


def get_radar_singleton():
    global _RADAR_SINGLETON
    if _RADAR_SINGLETON is None:
        with _RADAR_LOCK:
            if _RADAR_SINGLETON is None:
                _RADAR_SINGLETON = IntradayRadar()
    return _RADAR_SINGLETON


# ==================== 个股所属行业与核心概念档案（本地缓存 7 天） ====================

_PROFILE_CACHE = OrderedDict()
_PROFILE_LOCK = threading.Lock()
_PROFILE_OFFLINE_UNTIL = 0.0
_PROFILE_TTL = 86400.0
_PROFILE_VENDOR_WORDS = ("东方财富", "同花顺", "腾讯", "新浪", "百度")
_PROFILE_NON_IND_WORDS = ("板块", "重仓", "减仓", "增仓", "新进", "风格", "盘股", "权重", "新高", "趋势股", "亏损", "首亏", "风险", "回购")
_PROFILE_NON_REGION_WORDS = ("科创", "创业", "主板", "概念", "ST", "北交")


def _parse_stock_profile(code, payload):
    """解析个股核心题材接口，精确分离行业分类、地区、核心概念与主营亮点。"""
    ssbk = (payload or {}).get("ssbk") or []
    hxtc = (payload or {}).get("hxtc") or []
    if not ssbk and not hxtc:
        return None

    industries = []
    seen_ind = set()
    for row in ssbk[:3]:
        raw = str(row.get("BOARD_NAME") or "").strip()
        if not raw or any(w in raw for w in _PROFILE_NON_IND_WORDS):
            continue
        clean = re.sub(r"[ⅠⅡⅢⅣI]+$", "", raw).strip() or raw
        if clean not in seen_ind:
            seen_ind.add(clean)
            industries.append(clean)

    region = ""
    for row in ssbk:
        raw = str(row.get("BOARD_NAME") or "").strip()
        if raw.endswith("板块") and 3 <= len(raw) <= 6 and not any(w in raw for w in _PROFILE_NON_REGION_WORDS):
            region = raw[:-2]
            break

    concepts = []
    seen_con = set()
    for row in ssbk:
        if str(row.get("IS_PRECISE") or "") != "1":
            continue
        raw = str(row.get("BOARD_NAME") or "").strip()
        if not raw or raw in seen_con or any(v in raw for v in _PROFILE_VENDOR_WORDS):
            continue
        seen_con.add(raw)
        concepts.append(raw)

    themes = []
    for row in hxtc:
        kw = str(row.get("KEYWORD") or "").strip()
        cls = str(row.get("KEY_CLASSIF") or "").strip()
        content = re.sub(r"\s+", " ", str(row.get("MAINPOINT_CONTENT") or "")).strip()
        if not kw or kw == "经营范围" or cls == "经营范围" or not content:
            continue
        themes.append({"title": kw, "text": content})

    if not industries and not concepts:
        return None
    return {
        "available": True,
        "code": code,
        "industries": industries,
        "region": region,
        "concepts": concepts,
        "themes": themes,
    }


_CONCEPT_REASON_CACHE = OrderedDict()


def _is_truncated_profile(profile):
    themes = (profile or {}).get("themes") or []
    return any(
        isinstance(t, dict) and len(str(t.get("text") or "")) == 141 and str(t.get("text") or "").endswith("…")
        for t in themes
    )


def fetch_stock_concept_reasons(code, force=False):
    """按需获取个股各概念的东财 F10 入选理由（内存缓存，不改 SQLite 档案表结构）。"""
    if not code or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return {}
    now = time.monotonic()
    if not force:
        with _PROFILE_LOCK:
            cached = _CONCEPT_REASON_CACHE.get(code)
            if cached is not None and (now - cached[0]) < _PROFILE_TTL:
                _CONCEPT_REASON_CACHE.move_to_end(code)
                return dict(cached[1])
            if now < _PROFILE_OFFLINE_UNTIL:
                return {}

    market, num = code.split(".", 1)
    secucode = f"{num}.{market.upper()}"
    reasons = {}
    try:
        payload = _https_json(
            "https://datacenter.eastmoney.com/securities/api/data/v1/get",
            {
                "reportName": "RPT_F10_CORETHEME_BOARDTYPE",
                "columns": "BOARD_NAME,IS_PRECISE,SELECTED_BOARD_REASON",
                "filter": f'(SECUCODE="{secucode}")',
                "pageNumber": 1,
                "pageSize": 80,
            },
            "https://emweb.securities.eastmoney.com/",
            timeout=4,
            retries=1,
        )
        rows = ((payload or {}).get("result") or {}).get("data") or []
        for row in rows:
            name = str(row.get("BOARD_NAME") or "").strip()
            reason = re.sub(r"\s+", " ", str(row.get("SELECTED_BOARD_REASON") or "")).strip()
            if name and reason and name not in reasons:
                reasons[name] = reason
    except (requests.RequestException, RuntimeError, OSError):
        return {}
    except Exception as exc:
        logging.warning("解析个股概念理由失败（%s）：%s", code, exc)
        return {}

    with _PROFILE_LOCK:
        _CONCEPT_REASON_CACHE[code] = (time.monotonic(), dict(reasons))
        _CONCEPT_REASON_CACHE.move_to_end(code)
        while len(_CONCEPT_REASON_CACHE) > 512:
            _CONCEPT_REASON_CACHE.popitem(last=False)
    return reasons


def refresh_stock_industries(codes):
    """批量补齐全市场东财一级行业（3 次请求）；覆盖率不足时行业龙头判断会整体停用。"""
    today = datetime.now(_CHINA_TZ).date()
    known = db.stock_profile_industries_map(codes)
    last = db._setting_get("stock_industry_updated", "") or ""
    if len(known) >= len(codes) * .95 and last >= (today - timedelta(days=7)).isoformat():
        return 0
    industries, page, pages = {}, 1, 1
    while page <= min(pages, 10):
        payload = _https_json("https://datacenter.eastmoney.com/securities/api/data/v1/get", {
            "reportName": "RPT_F10_CORETHEME_BOARDTYPE", "columns": "SECUCODE,BOARD_NAME,BOARD_TYPE", "filter": "(BOARD_RANK=1)",
            "pageNumber": page, "pageSize": 2000, "source": "HSF10", "client": "PC",
        }, "https://emweb.securities.eastmoney.com/", timeout=10, retries=2)
        result = payload.get("result") or {}
        pages = int(result.get("pages") or 0)
        for row in result.get("data") or []:
            symbol, _, market = str(row.get("SECUCODE") or "").partition(".")
            if row.get("BOARD_TYPE") == "行业" and row.get("BOARD_NAME") and market in ("SH", "SZ"):
                industries[f"{market.lower()}.{symbol}"] = str(row["BOARD_NAME"]).strip()
        page += 1
    if len(industries) < 4000 or len(set(industries.values())) < 20:
        raise RuntimeError("行业目录不完整，未更新")
    wanted = set(codes)
    added = db.stock_profile_fill_industries({c: n for c, n in industries.items() if c in wanted})
    db._setting_set("stock_industry_updated", today.isoformat())
    return added


def fetch_stock_profile(code, force=False):
    """获取个股所属行业、地域与核心概念（内存 + SQLite 7 天缓存，断网冷却 30 秒防阻塞）。"""
    global _PROFILE_OFFLINE_UNTIL
    empty = {"available": False, "code": code, "industries": [], "region": "", "concepts": [], "themes": []}
    if not code or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return empty
    now = time.monotonic()
    fallback = None
    if not force:
        with _PROFILE_LOCK:
            cached = _PROFILE_CACHE.get(code)
            if cached is not None and (now - cached[0]) < _PROFILE_TTL and not _is_truncated_profile(cached[1]):
                _PROFILE_CACHE.move_to_end(code)
                return cached[1]
        stored = db.stock_profile_get(code, max_age_days=7)
        if stored is not None:
            if not _is_truncated_profile(stored):
                with _PROFILE_LOCK:
                    _PROFILE_CACHE[code] = (now, stored)
                    _PROFILE_CACHE.move_to_end(code)
                    while len(_PROFILE_CACHE) > 512:
                        _PROFILE_CACHE.popitem(last=False)
                return stored
            fallback = stored
        with _PROFILE_LOCK:
            if now < _PROFILE_OFFLINE_UNTIL:
                return fallback or empty

    market, num = code.split(".", 1)
    sec_code = f"{market.upper()}{num}"
    try:
        payload = _https_json(
            "https://emweb.securities.eastmoney.com/PC_HSF10/CoreConception/PageAjax",
            {"code": sec_code},
            "https://emweb.securities.eastmoney.com/",
            timeout=4,
            retries=1,
        )
        profile = _parse_stock_profile(code, payload)
    except (requests.RequestException, RuntimeError, OSError):
        with _PROFILE_LOCK:
            _PROFILE_OFFLINE_UNTIL = time.monotonic() + 30.0
        profile = None
    except Exception as exc:
        logging.warning("解析个股档案失败（%s）：%s", code, exc)
        profile = None

    if not profile:
        return fallback or empty

    try:
        db.stock_profile_save(code, profile)
    except Exception:
        pass
    with _PROFILE_LOCK:
        _PROFILE_CACHE[code] = (time.monotonic(), profile)
        _PROFILE_CACHE.move_to_end(code)
        while len(_PROFILE_CACHE) > 512:
            _PROFILE_CACHE.popitem(last=False)
    return profile


# ==================== 个股基本面与财务排雷（东财 F10 财报 + 腾讯实时估值） ====================

_FUND_CACHE = OrderedDict()
_FUND_LOCK = threading.Lock()
_FUND_OFFLINE_UNTIL = 0.0
_FUND_TTL = 86400.0
_VAL_CACHE = OrderedDict()
_VAL_LOCK = threading.Lock()
_VAL_TTL = 60.0


def _num_or_none(val, nd=2):
    if val is None or val == "" or val == "--":
        return None
    try:
        v = float(val)
        if not np.isfinite(v):
            return None
        return round(v, nd)
    except (TypeError, ValueError):
        return None


def _parse_stock_financials(code, payload):
    """解析东方财富 F10 ZYZBAjaxNew 返回的最新财报指标与近 4 期趋势。"""
    if not isinstance(payload, dict):
        return None
    rows = payload.get("data") or []
    if not rows or not isinstance(rows[0], dict):
        return None
    r0 = rows[0]
    report_name = str(r0.get("REPORT_DATE_NAME") or "").strip()
    if not report_name:
        return None

    rev = _num_or_none(r0.get("TOTALOPERATEREVE"), 2)
    profit = _num_or_none(r0.get("PARENTNETPROFIT"), 2)
    deduct = _num_or_none(r0.get("KCFJCXSYJLR"), 2)
    eps = _num_or_none(r0.get("EPSJB"), 3)
    bps = _num_or_none(r0.get("BPS"), 2)
    ocf_ps = _num_or_none(r0.get("MGJYXJJE"), 3)
    gross_m = _num_or_none(r0.get("XSMLL"), 2)
    net_m = _num_or_none(r0.get("XSJLL"), 2)
    debt_r = _num_or_none(r0.get("ZCFZL"), 2)
    roe = _num_or_none(r0.get("ROEJQ"), 2)

    ocf_to_eps = None
    if eps is not None and eps > 0.005 and ocf_ps is not None:
        ocf_to_eps = round(ocf_ps / eps, 2)

    # 统计最近连续亏损期数（归母净利润 < 0）
    loss_streak = 0
    for r in rows[:6]:
        p_val = _num_or_none(r.get("PARENTNETPROFIT"), 2)
        if p_val is not None and p_val < 0:
            loss_streak += 1
        else:
            break

    is_financial = bool(gross_m is None and debt_r is not None and debt_r > 80.0)

    quarters = []
    for r in rows[:4]:
        qn = str(r.get("REPORT_DATE_NAME") or "").strip()
        if not qn:
            continue
        p_raw = _num_or_none(r.get("PARENTNETPROFIT"), 2)
        quarters.append({
            "report": qn,
            "rev_yoy": _num_or_none(r.get("TOTALOPERATEREVETZ"), 2),
            "profit_yoy": _num_or_none(r.get("PARENTNETPROFITTZ"), 2),
            "profit_yi": round(p_raw / 1e8, 2) if p_raw is not None else None,
            "roe": _num_or_none(r.get("ROEJQ"), 2),
        })

    return {
        "code": code,
        "report_name": report_name,
        "report_date": str(r0.get("REPORT_DATE") or "")[:10],
        "rev_yi": round(rev / 1e8, 2) if rev is not None else None,
        "rev_yoy": _num_or_none(r0.get("TOTALOPERATEREVETZ"), 2),
        "profit_yi": round(profit / 1e8, 2) if profit is not None else None,
        "profit_yoy": _num_or_none(r0.get("PARENTNETPROFITTZ"), 2),
        "deduct_yi": round(deduct / 1e8, 2) if deduct is not None else None,
        "deduct_yoy": _num_or_none(r0.get("KCFJCXSYJLRTZ"), 2),
        "roe": roe,
        "gross_margin": gross_m,
        "net_margin": net_m,
        "debt_ratio": debt_r,
        "eps": eps,
        "bps": bps,
        "ocf_per_share": ocf_ps,
        "ocf_to_eps": ocf_to_eps,
        "loss_streak": loss_streak,
        "is_financial": is_financial,
        "quarters": quarters,
    }


def _fetch_qt_valuation(code, force=False):
    """通过腾讯 qt.gtimg.cn 获取个股实时估值（PE-TTM/动态PE/PB/总市值/流通市值/量比，60秒缓存）。"""
    now = time.monotonic()
    if not force:
        with _VAL_LOCK:
            cached = _VAL_CACHE.get(code)
            if cached is not None and (now - cached[0]) < _VAL_TTL:
                _VAL_CACHE.move_to_end(code)
                return cached[1]
    market, symbol = code.split(".", 1)
    url = f"https://qt.gtimg.cn/q={market}{symbol}"
    try:
        r = _http_session().get(url, timeout=2.5)
        r.raise_for_status()
        raw = r.content.decode("gbk", errors="ignore")
        m = re.search(r'"([^"]*)"', raw)
        parts = m.group(1).split("~") if m else []
    except Exception:
        return None
    if len(parts) < 50:
        return None
    val = {
        "name": str(parts[1]).strip(),
        "price": _num_or_none(parts[3], 2),
        "turn": _num_or_none(parts[38], 2),
        "pe_dyn": _num_or_none(parts[39], 2),
        "float_mv": _num_or_none(parts[44], 2),
        "total_mv": _num_or_none(parts[45], 2),
        "pb": _num_or_none(parts[46], 2),
        "vol_ratio": _num_or_none(parts[49], 2),
        "pe_ttm": _num_or_none(parts[52], 2) if len(parts) > 52 else None,
        "pe_static": _num_or_none(parts[53], 2) if len(parts) > 53 else None,
    }
    with _VAL_LOCK:
        _VAL_CACHE[code] = (now, val)
        _VAL_CACHE.move_to_end(code)
        while len(_VAL_CACHE) > 128:
            _VAL_CACHE.popitem(last=False)
    return val


def fetch_stock_fundamentals(code, force=False, include_valuation=True):
    """获取个股基本面（东财 F10 财报 7 天缓存 + 腾讯实时估值 60 秒缓存，断网 30 秒冷却保护）。"""
    global _FUND_OFFLINE_UNTIL
    empty = {"available": False, "code": code, "valuation": None, "financial": None}
    if not code or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return empty
    now = time.monotonic()

    # 1. 优先命中内存/SQLite 财报缓存
    financial = None
    if not force:
        with _FUND_LOCK:
            cached = _FUND_CACHE.get(code)
            if cached is not None and (now - cached[0]) < _FUND_TTL:
                _FUND_CACHE.move_to_end(code)
                financial = cached[1]
        if financial is None:
            stored = db.stock_fundamentals_get(code, max_age_days=7)
            if stored is not None:
                financial = stored
                with _FUND_LOCK:
                    _FUND_CACHE[code] = (now, financial)
                    _FUND_CACHE.move_to_end(code)
                    while len(_FUND_CACHE) > 512:
                        _FUND_CACHE.popitem(last=False)

    # 2. 需要网络拉取时并发请求 F10 财报与腾讯实时估值（东财冷却期不影响腾讯估值通道）
    with _FUND_LOCK:
        fin_offline_until = _FUND_OFFLINE_UNTIL
    need_fin = financial is None and (force or now >= fin_offline_until)
    val_fut = _LIVE_POOL.submit(_fetch_qt_valuation, code, force) if include_valuation else None

    if need_fin:
        market, num = code.split(".", 1)
        sec_code = f"{market.upper()}{num}"
        try:
            payload = _https_json(
                "https://emweb.securities.eastmoney.com/PC_HSF10/NewFinanceAnalysis/ZYZBAjaxNew",
                {"type": 0, "code": sec_code},
                "https://emweb.securities.eastmoney.com/",
                timeout=4,
                retries=1,
            )
            financial = _parse_stock_financials(code, payload)
        except (requests.RequestException, RuntimeError, OSError):
            with _FUND_LOCK:
                _FUND_OFFLINE_UNTIL = time.monotonic() + 30.0
            financial = None
        except Exception as exc:
            logging.warning("解析个股财报失败（%s）：%s", code, exc)
            financial = None
        if financial:
            try:
                db.stock_fundamentals_save(code, financial)
            except Exception:
                pass
            with _FUND_LOCK:
                _FUND_CACHE[code] = (time.monotonic(), financial)
                _FUND_CACHE.move_to_end(code)
                while len(_FUND_CACHE) > 512:
                    _FUND_CACHE.popitem(last=False)

    valuation = None
    if val_fut is not None:
        try:
            valuation = val_fut.result(timeout=3.0)
        except Exception:
            valuation = None

    if not financial and not valuation:
        return empty
    return {
        "available": True,
        "code": code,
        "valuation": valuation,
        "financial": financial,
    }


# ==================== 盘面实时监控：板块资金流向 + 两市分时主力资金 + 涨跌家数（东财源 · 盘中 10s 缓存 / 12s 刷新，盘后 20s） ====================

_MFLOW_LOCK = threading.Lock()
_MFLOW_CACHE = {}
_MFLOW_PENDING = {}
_MFLOW_SHARED_MEM = {"mflow_ts": 0.0, "mflow": None, "br_ts": 0.0, "breadth": None}
_MFLOW_PERSIST_TS = {}  # ckey -> last SQLite persist monotonic time
_MFLOW_TTL_LIVE = 10.0
_MFLOW_TTL_IDLE = 20.0
_SFLOW_LOCK = threading.Lock()
_SFLOW_CACHE = OrderedDict()
_SFLOW_TTL_LIVE = 10.0
_SFLOW_TTL_IDLE = 25.0
_THS_FUNDS_LOCK = threading.Lock()
_THS_FUNDS_CACHE = OrderedDict()  # sym -> (ts_mono, payload)


def _fetch_ths_stock_funds(sym):
    """同花顺个股当日资金分档与同行业资金排行（60 秒缓存 + 熔断，免 Key）。"""
    s = str(sym or "").strip()
    if not re.fullmatch(r"\d{6}", s):
        return None
    now = time.monotonic()
    with _THS_FUNDS_LOCK:
        hit = _THS_FUNDS_CACHE.get(s)
        if hit and (now - hit[0]) <= 60.0:
            _THS_FUNDS_CACHE.move_to_end(s)
            return hit[1]
    if _news_fb_is_cooled("ths_real_funds"):
        return None
    try:
        resp = _http_session().get(
            f"https://stockpage.10jqka.com.cn/spService/{s}/Funds/realFunds",
            headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://stockpage.10jqka.com.cn/"},
            timeout=2.5,
        )
        if resp.status_code != 200 or not resp.text.strip():
            return None
        j = resp.json()
        if not isinstance(j, dict):
            return None
        title = j.get("title") if isinstance(j.get("title"), dict) else {}
        field = j.get("field") if isinstance(j.get("field"), dict) else {}
        flash = j.get("flash") if isinstance(j.get("flash"), list) else []

        def _f(v):
            try:
                val = float(str(v).strip())
                return round(val, 2) if math.isfinite(val) else None
            except (TypeError, ValueError):
                return None

        tier_map = {}
        for row in flash:
            if isinstance(row, dict) and row.get("name"):
                tier_map[str(row["name"]).strip()] = _f(row.get("sr"))
        peers = []
        for row in (field.get("hyzdf") or []):
            if not isinstance(row, dict):
                continue
            pcode = _norm_ashare_code(str(row.get("stockcode") or "").strip())
            pname = str(row.get("stockname") or "").strip()
            if not pcode or not pname:
                continue
            peers.append({
                "code": pcode,
                "name": pname,
                "net_wan": _f(row.get("je")),
                "pctChg": _f(row.get("zdf")),
            })
        out = {
            "source": "同花顺资金",
            "total_in": _f(title.get("zlr")),
            "total_out": _f(title.get("zlc")),
            "net_wan": _f(title.get("je")),
            "tiers": {
                "big_in": tier_map.get("大单流入"),
                "big_out": tier_map.get("大单流出"),
                "mid_in": tier_map.get("中单流入"),
                "mid_out": tier_map.get("中单流出"),
                "retail_in": tier_map.get("小单流入"),
                "retail_out": tier_map.get("小单流出"),
            },
            "sector_name": str(field.get("hyname") or "").strip(),
            "sector_net_wan": _f(field.get("hyje")),
            "peers": peers[:10],
        }
        with _THS_FUNDS_LOCK:
            _THS_FUNDS_CACHE[s] = (time.monotonic(), out)
            _THS_FUNDS_CACHE.move_to_end(s)
            while len(_THS_FUNDS_CACHE) > 64:
                _THS_FUNDS_CACHE.popitem(last=False)
        return out
    except Exception:
        _news_fb_mark_failed("ths_real_funds")
        return None


def _is_mflow_trading_time(now=None):
    """A 股盘中连续/集合竞价时段（周一至周五 09:15~11:32, 12:58~15:05）。"""
    dt = now or datetime.now(_CHINA_TZ)
    if dt.tzinfo is not None:
        dt = dt.astimezone(_CHINA_TZ)
    if dt.weekday() >= 5:
        return False
    hm = dt.strftime("%H:%M")
    return ("09:15" <= hm <= "11:32") or ("12:58" <= hm <= "15:05")

_CONCEPT_NOISE_WORDS = (
    "融资融券", "深股通", "沪股通", "富时罗素", "MSCI", "标普", "标准普尔",
    "昨日高振幅", "昨日涨停", "昨日连板", "基金减仓", "基金重仓", "回购计划",
    "证金持股", "破净股", "低价股", "低市净率", "转债标的", "百元股", "微盘股",
    "HS300", "上证180", "上证380", "深成500", "中证500", "央视50", "股权激励",
    "高股息", "参股", "AB股", "AH股", "B股", "QFII", "社保重仓", "预盈预增", "预亏预减",
)


def _parse_sector_rows(raw_diff, board):
    """解析东财行业/概念板块或个股资金流列表，自动过滤细分重复项与杂音标签。"""
    out = []
    seen = set()
    if isinstance(raw_diff, dict):
        raw_diff = list(raw_diff.values())
    for r in raw_diff or []:
        if not isinstance(r, dict):
            continue
        name = str(r.get("f14") or "").strip()
        if not name:
            continue
        if board == "industry" and (name.endswith("Ⅱ") or name.endswith("Ⅲ")):
            continue
        if board == "concept" and any(w in name for w in _CONCEPT_NOISE_WORDS):
            continue
        if board == "stock":
            raw_c = str(r.get("f12") or "").strip()
            norm_c = _norm_ashare_code(raw_c)
            if not norm_c or norm_c in seen:
                continue
            seen.add(norm_c)
            net_raw = _num_or_none(r.get("f62"), 2)
            sup_raw = _num_or_none(r.get("f66"), 2)
            out.append({
                "code": norm_c,
                "name": name.replace(" ", ""),
                "price": _num_or_none(r.get("f2"), 2),
                "pct_chg": _num_or_none(r.get("f3"), 2),
                "turn": _num_or_none(r.get("f8"), 2),
                "net_yi": round(net_raw / 1e8, 2) if net_raw is not None else None,
                "net_pct": _num_or_none(r.get("f184"), 2),
                "super_yi": round(sup_raw / 1e8, 2) if sup_raw is not None else None,
                "sector": str(r.get("f100") or "").strip(),
                "up_cnt": None,
                "down_cnt": None,
                "leader_name": name.replace(" ", ""),
                "leader_code": norm_c,
                "leader_pct": _num_or_none(r.get("f3"), 2),
                **_em_quote_metadata(r),
            })
            continue
        if name in seen:
            continue
        seen.add(name)
        net_raw = _num_or_none(r.get("f62"), 2)
        sup_raw = _num_or_none(r.get("f66"), 2)
        l_raw = str(r.get("f140") or "").strip()
        l_code = _norm_ashare_code(l_raw) if l_raw else None
        out.append({
            "code": str(r.get("f12") or ""),
            "name": name,
            "pct_chg": _num_or_none(r.get("f3"), 2),
            "net_yi": round(net_raw / 1e8, 2) if net_raw is not None else None,
            "net_pct": _num_or_none(r.get("f184"), 2),
            "super_yi": round(sup_raw / 1e8, 2) if sup_raw is not None else None,
            "up_cnt": _num_or_none(r.get("f104"), 0),
            "down_cnt": _num_or_none(r.get("f105"), 0),
            "leader_name": str(r.get("f128") or "").replace(" ", ""),
            "leader_code": l_code,
            "leader_pct": _num_or_none(r.get("f136"), 2),
            **_em_quote_metadata(r),
        })
    return out


def _parse_sina_sector_rows(raw_rows, board, quote_meta):
    """解析新浪财经实时行业/概念板块或个股资金流，字段与东财口径严格对齐，缺失分项保持 None。"""
    out = []
    seen = set()
    if not isinstance(raw_rows, list):
        return out
    qmeta = quote_meta if isinstance(quote_meta, dict) else {"trade_date": "", "quote_asof": "", "quote_status": "unavailable"}
    for r in raw_rows:
        if not isinstance(r, dict):
            continue
        name = str(r.get("name") or "").strip().replace(" ", "")
        if not name:
            continue
        if board == "concept" and any(w in name for w in _CONCEPT_NOISE_WORDS):
            continue
        net_raw = _num_or_none(r.get("netamount"), 2)
        ratio_raw = _num_or_none(r.get("ratioamount"), 6)
        net_yi = round(net_raw / 1e8, 2) if net_raw is not None else None
        net_pct = round(ratio_raw * 100.0, 2) if ratio_raw is not None else None
        if board == "stock":
            norm_c = _norm_ashare_code(r.get("symbol"))
            if not norm_c or norm_c in seen:
                continue
            seen.add(norm_c)
            pct_raw = _num_or_none(r.get("changeratio"), 6)
            pct_chg = round(pct_raw * 100.0, 2) if pct_raw is not None else None
            turn_raw = _num_or_none(r.get("turnover"), 4)
            sup_raw = _num_or_none(r.get("r0_net"), 2)
            out.append({
                "code": norm_c,
                "name": name,
                "price": _num_or_none(r.get("trade"), 2),
                "pct_chg": pct_chg,
                "turn": round(turn_raw / 100.0, 2) if turn_raw is not None else None,
                "net_yi": net_yi,
                "net_pct": net_pct,
                "super_yi": round(sup_raw / 1e8, 2) if sup_raw is not None else None,
                "sector": "",
                "up_cnt": None,
                "down_cnt": None,
                "leader_name": name,
                "leader_code": norm_c,
                "leader_pct": pct_chg,
                **qmeta,
            })
            continue
        if name in seen:
            continue
        seen.add(name)
        pct_raw = _num_or_none(r.get("avg_changeratio"), 6)
        pct_chg = round(pct_raw * 100.0, 2) if pct_raw is not None else None
        l_pct_raw = _num_or_none(r.get("ts_changeratio"), 6)
        l_code = _norm_ashare_code(r.get("ts_symbol")) if r.get("ts_symbol") else None
        out.append({
            "code": str(r.get("category") or "").strip(),
            "name": name,
            "pct_chg": pct_chg,
            "net_yi": net_yi,
            "net_pct": net_pct,
            "super_yi": None,
            "up_cnt": None,
            "down_cnt": None,
            "leader_name": str(r.get("ts_name") or "").replace(" ", ""),
            "leader_code": l_code,
            "leader_pct": round(l_pct_raw * 100.0, 2) if l_pct_raw is not None else None,
            **qmeta,
        })
    return out


def _fetch_sina_market_sectors(board, sort_by, today):
    """东财 push2 限流或返回过时快照时，拉取新浪财经实时板块/个股资金流并用腾讯指数时间戳核验交易日。"""
    if board == "stock":
        url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_ssggzj"
        sort_field = "changeratio" if sort_by == "pct" else "netamount"
        base_params = {"page": 1, "num": 80, "sort": sort_field}
    else:
        url = "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk"
        sort_field = "avg_changeratio" if sort_by == "pct" else "netamount"
        base_params = {"page": 1, "num": 50 if board == "concept" else 45, "sort": sort_field, "fenlei": 1 if board == "concept" else 0}

    def _pull(asc):
        try:
            p = _https_json(url, {**base_params, "asc": asc}, "https://vip.stock.finance.sina.com.cn/", timeout=4.0, retries=1)
            return p if isinstance(p, list) else []
        except Exception:
            return []

    f_in = _LIVE_POOL.submit(_pull, 0)
    f_out = _LIVE_POOL.submit(_pull, 1)
    try:
        raw_in = f_in.result(timeout=4.5)
    except Exception:
        raw_in = []
    try:
        raw_out = f_out.result(timeout=4.5)
    except Exception:
        raw_out = []
    if not raw_in and not raw_out:
        return [], [], {}

    idx_snap = (_fetch_tencent_snapshots(["sh.000001"], timeout=2.5, attempts=1) or {}).get("sh.000001")
    raw_meta = _snapshot_quote_metadata(idx_snap, today) if idx_snap else {}
    q_day = raw_meta.get("quote_date", "")
    q_status = raw_meta.get("quote_status", "unavailable")
    if not q_day or q_status not in ("live", "snapshot"):
        return [], [], {}
    qmeta = {"trade_date": q_day, "quote_asof": raw_meta.get("quote_asof", ""), "quote_status": q_status}
    return _parse_sina_sector_rows(raw_in, board, qmeta), _parse_sina_sector_rows(raw_out, board, qmeta), qmeta


def _fetch_tencent_live_breadth(today, is_live):
    """东财两市涨跌家数限流或陈旧时，基于全市场腾讯实时快照统计当日真实涨跌家数。"""
    try:
        uni = db.cache_universe_load()
        if isinstance(uni, list):
            raw_codes = [
                str(r[0] if isinstance(r, (tuple, list)) and r else (r.get("code") if isinstance(r, dict) else r) or "")
                for r in uni
            ]
        elif uni is not None and not uni.empty and "code" in uni.columns:
            raw_codes = uni["code"].astype(str).tolist()
        else:
            return None
        codes = [c for c in raw_codes if _norm_ashare_code(c)]
        if len(codes) < 1000:
            return None
        snaps = _fetch_tencent_snapshots(codes, timeout=4.5, attempts=1, max_pending=8) or {}
        up = dn = fl = 0
        for s in snaps.values():
            if not isinstance(s, dict):
                continue
            pct = _num_or_none(s.get("pctChg"), 4)
            if pct is None:
                continue
            meta = _snapshot_quote_metadata(s, today)
            if meta.get("quote_date") != today or meta.get("quote_status") not in ("live", "snapshot"):
                continue
            if pct > 0:
                up += 1
            elif pct < 0:
                dn += 1
            else:
                fl += 1
        if up + dn + fl < 1000:
            return None
        return {
            "up": up,
            "down": dn,
            "flat": fl,
            "trade_date": today,
            "quote_status": "live" if is_live else "snapshot",
            "source": "tencent",
        }
    except Exception:
        return None


def _parse_fflow_klines(klines, unit_div=1e8, daily=False):
    """每个行情点保留交易日，缺失的分档保留为空。"""
    points = {}
    for line in klines or []:
        sp = str(line).split(",")
        if len(sp) < 6:
            continue
        ts = sp[0].strip()
        try:
            dt = datetime.strptime(ts, "%Y-%m-%d" if daily else "%Y-%m-%d %H:%M")
        except ValueError:
            continue
        now = datetime.now(_CHINA_TZ)
        if dt.date() > now.date() or (not daily and dt.replace(tzinfo=_CHINA_TZ) > now):
            continue
        if not daily and not (("09:30" <= dt.strftime("%H:%M") <= "11:30") or
                              ("13:00" <= dt.strftime("%H:%M") <= "15:00")):
            continue
        values = [_num_or_none(v, 2) for v in sp[1:6]]
        if values[0] is None:
            continue
        points[dt] = {
            "date": dt.date().isoformat(), "t": dt.strftime("%m-%d" if daily else "%H:%M"),
            **{key: round(v / unit_div, 4 if unit_div == 1e4 else 2) if v is not None else None
               for key, v in zip(("main", "retail", "mid", "big", "super"), values)},
        }
    latest_dt = max(points, default=None)
    pts = [points[dt] for dt in sorted(points) if daily or dt.date() == latest_dt.date()]
    return {"latest": pts[-1] if pts else None, "points": pts}


def _fetch_em_day_flow(secid, secid2=None, unit_div=1e8):
    """东财 push2his 近20日真实5档主力/超大单/大单/中单/小单资金（push2 限流时的高精度备用源）。"""
    params = {
        "lmt": 20, "klt": 101, "secid": secid,
        "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56",
    }
    if secid2:
        params["secid2"] = secid2
    hosts = ("push2his", "push2test") if not secid2 and unit_div == 1e4 else ("push2his",)
    for host in hosts:
        try:
            p = _https_json(
                f"https://{host}.eastmoney.com/api/qt/stock/fflow/daykline/get",
                params,
                "https://data.eastmoney.com/",
                timeout=2.5,
                retries=1,
            )
            d = (p or {}).get("data") or {}
            if not secid2:
                market, code = secid.split(".", 1)
                if str(d.get("code")) != code or (d.get("market") is not None and str(d["market"]) != market):
                    continue
            parsed = _parse_fflow_klines(d.get("klines"), unit_div=unit_div, daily=True)
            if parsed["points"]:
                parsed["period"] = "daily"
                parsed["name"] = str(d.get("name") or "").strip()
                return parsed
        except Exception:
            continue
    return None


def _fetch_em_stock_dist(secid, host):
    """获取东财个股实时 8 档流入/流出成交分布及今日各档净流入与净占比（单位：万元 / %）。"""
    try:
        p = _https_json(
            f"https://{host}.eastmoney.com/api/qt/ulist.np/get",
            {
                "secids": secid, "fltt": 2,
                "fields": "f12,f13,f14,f124,f62,f184,f64,f65,f66,f69,f70,f71,f72,f75,f76,f77,f78,f81,f82,f83,f84,f87",
                "ut": "b2884a393a59ad64002292a3e90d46a5",
            },
            "https://data.eastmoney.com/",
            timeout=2.5,
            retries=1,
        )
        rows = ((p or {}).get("data") or {}).get("diff") or []
        if isinstance(rows, dict):
            rows = list(rows.values())
        d = rows[0] if rows else {}
        if str(d.get("f12")) != secid.split(".", 1)[1] or str(d.get("f13")) != secid.split(".", 1)[0]:
            return None
        def _w(key):
            v = _num_or_none(d.get(key), 2)
            return round(v / 1e4, 4) if v is not None else None
        quote_ts = _num_or_none(d.get("f124"), 0)
        quote_time = datetime.fromtimestamp(quote_ts, _CHINA_TZ) if quote_ts and quote_ts > 0 else None
        result = {
            "name": str(d.get("f14") or "").strip(),
            "date": quote_time.date().isoformat() if quote_time else None,
            "quote_time": quote_time.strftime("%H:%M:%S") if quote_time else None,
            "main_net": _w("f62"), "main_pct": _num_or_none(d.get("f184"), 2),
        }
        for key, inflow, outflow, net, pct in (
            ("super", "f64", "f65", "f66", "f69"),
            ("big", "f70", "f71", "f72", "f75"),
            ("mid", "f76", "f77", "f78", "f81"),
            ("retail", "f82", "f83", "f84", "f87"),
        ):
            result.update({f"{key}_in": _w(inflow), f"{key}_out": _w(outflow),
                           f"{key}_net": _w(net), f"{key}_pct": _num_or_none(d.get(pct), 2)})
        # 部分东财节点的净占比字段错误地返回 +/-100。用完整成交分档的流入合计作分母，
        # 与东财网页的 净流入 / 总成交额 口径一致，缺分档时不推算占比。
        inflows = [result[f"{key}_in"] for key in ("super", "big", "mid", "retail")]
        total = sum(inflows) if all(v is not None for v in inflows) else None
        for key in ("main", "super", "big", "mid", "retail"):
            net = result[f"{key}_net"]
            result[f"{key}_pct"] = round(net / total * 100, 2) if total and total > 0 and net is not None else None
        return result if any(result[f"{key}_net"] is not None for key in ("main", "super", "big", "mid", "retail")) else None
    except Exception:
        return None


def _stock_flow_snapshot(code, snapshot=None):
    """只持久化真实取得的东财分时点；保留最近 64 只，避免整市场积累无限缓存。"""
    db._init_cache()
    with db.connect(timeout=5) as conn:
        if snapshot is not None:
            conn.execute(
                "INSERT OR REPLACE INTO stock_flow_snapshot(code,trade_date,payload_json,saved_at) VALUES (?,?,?,?)",
                (code, snapshot["trade_date"], json.dumps(snapshot, ensure_ascii=False, allow_nan=False),
                 datetime.now(_CHINA_TZ).isoformat()),
            )
            conn.execute("DELETE FROM stock_flow_snapshot WHERE code NOT IN "
                         "(SELECT code FROM stock_flow_snapshot ORDER BY saved_at DESC LIMIT 64)")
            return snapshot
        row = conn.execute("SELECT payload_json FROM stock_flow_snapshot WHERE code=?", (code,)).fetchone()
    try:
        saved = json.loads(row[0]) if row else None
        if not isinstance(saved, dict) or saved.get("code") != code or not isinstance(saved.get("points"), list):
            return None
        keys = ("main", "retail", "mid", "big", "super")
        points = saved["points"]
        if not points or len(points) > 250:
            return None
        lines = [f"{point['date']} {point['t']}," + ",".join(
            str(point.get(key) * 1e4) if isinstance(point.get(key), (int, float)) else "-" for key in keys)
            for point in points]
        parsed = _parse_fflow_klines(lines, unit_div=1e4)
        if len(parsed["points"]) != len(points) or parsed["latest"]["date"] != saved.get("trade_date"):
            return None
        return saved | parsed
    except (ValueError, TypeError, KeyError):
        return None


def fetch_stock_intraday_flow(code, force=False, detail=False):
    """东方财富个股资金流。分时、成交分布和日线各自保留原始口径。"""
    empty = {"available": False, "code": code, "unit": "万", "period": "intraday", "latest": None, "points": [],
             "dist": None, "daily_points": [], "trade_date": None, "intraday_status": "unavailable",
             "intraday_source": "东方财富", "intraday_error": None, "updated_at": None}
    if not code or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return empty
    now = time.monotonic()
    china_now = datetime.now(_CHINA_TZ)
    today = china_now.date().isoformat()
    trading = _is_mflow_trading_time(china_now)
    ttl = _SFLOW_TTL_LIVE if trading else _SFLOW_TTL_IDLE
    ckey = (code, bool(detail))
    phase = _market_phase(china_now)
    prev_good = None
    with _SFLOW_LOCK:
        cached = _SFLOW_CACHE.get(ckey)
        if cached is not None and cached[2][0] == china_now.date():
            prev_good = cached[1]
            if not force and cached[2] == phase and (now - cached[0]) < ttl:
                _SFLOW_CACHE.move_to_end(ckey)
                return cached[1]
        if not prev_good or not prev_good["points"]:
            alt = _SFLOW_CACHE.get((code, not bool(detail)))
            if alt is not None and alt[2][0] == china_now.date() and alt[1]["points"]:
                prev_good = alt[1]
    if not prev_good or not prev_good.get("points"):
        try:
            prev_good = _stock_flow_snapshot(code)
        except (OSError, ValueError, db.sqlite3.Error):
            prev_good = None
    market, num = code.split(".", 1)
    secid = f"{'1' if market == 'sh' else '0'}.{num}"

    error = None
    def _get_intraday():
        nonlocal error
        params = {"lmt": 0, "klt": 1, "secid": secid, "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56", "ut": "b2884a393a59ad64002292a3e90d46a5"}
        for host in ("push2", "push2test"):
            try:
                p = _https_json(
                    f"https://{host}.eastmoney.com/api/qt/stock/fflow/kline/get",
                    params,
                    "https://data.eastmoney.com/", timeout=2.5, retries=1,
                )
                d = (p or {}).get("data") or {}
                if str(d.get("code")) != num or (d.get("market") is not None and str(d["market"]) != secid[0]):
                    error = "东财返回的股票代码不匹配"
                    continue
                parsed = _parse_fflow_klines(d.get("klines"), unit_div=1e4)
                trade_day = (parsed["latest"] or {}).get("date")
                if trade_day and trade_day <= today and (not trading or trade_day == today):
                    error = None
                    return str(d.get("name") or "").strip(), parsed
                error = "东财未返回当前交易时段的有效分时点"
            except Exception as exc:
                error = f"东财分时接口连接失败（{type(exc).__name__}）"
        return "", {"latest": None, "points": []}

    f_day = _LIVE_POOL.submit(_fetch_em_day_flow, secid, None, 1e4) if detail else None
    f_ths = _LIVE_POOL.submit(_fetch_ths_stock_funds, num) if detail else None
    stock_name, parsed = _get_intraday()
    status = "available" if parsed["points"] else "unavailable"
    if not parsed["points"] and prev_good and (prev_good["trade_date"] == today or
            (not trading and prev_good["trade_date"] < today)):
        parsed = {"latest": prev_good["latest"], "points": prev_good["points"]}
        status = "cached"
    if parsed["points"] and parsed["latest"]["date"] < today:
        status = "last_session"
    elif status == "available":
        stamp = datetime.fromisoformat(today + "T" + parsed["latest"]["t"]).replace(tzinfo=_CHINA_TZ)
        if _quote_time_status(stamp, today, china_now) not in ("live", "snapshot"):
            status = "stale"
    dist = None
    if detail or not parsed["points"]:
        dist = _fetch_em_stock_dist(secid, "push2") or _fetch_em_stock_dist(secid, "push2test")
    try:
        em_day = (f_day.result(timeout=4.0) or {}) if f_day else {}
    except Exception:
        if f_day is not None:
            f_day.cancel()
        em_day = {}
    try:
        ths_sector = f_ths.result(timeout=3.0) if f_ths else None
    except Exception:
        if f_ths is not None:
            f_ths.cancel()
        ths_sector = None
    daily_points = [point for point in (em_day.get("points") or [])
                    if point["date"] < today or (point["date"] == today and china_now.hour >= 15)]
    if dist and ((dist.get("date") or "") > today or (trading and dist.get("date") != today)):
        dist = None
    res = empty | {
        "available": bool(parsed["points"] or dist or daily_points or ths_sector),
        "name": stock_name or (dist or {}).get("name") or em_day.get("name") or (prev_good or {}).get("name", ""),
        "latest": parsed["latest"], "points": parsed["points"],
        "trade_date": (parsed["latest"] or {}).get("date"), "intraday_status": status,
        "dist": dist, "daily_points": daily_points, "ths_sector": ths_sector,
        "intraday_error": error,
        "updated_at": (prev_good or {}).get("updated_at") if status in ("cached", "last_session") and error else china_now.isoformat(),
    }
    if parsed["points"] and not error:
        try:
            _stock_flow_snapshot(code, {key: res[key] for key in
                ("code", "name", "latest", "points", "trade_date", "updated_at")})
        except (OSError, ValueError, db.sqlite3.Error):
            pass  # 写缓存失败仍返回本次真实数据，不把它伪装成接口失败。
    with _SFLOW_LOCK:
        _SFLOW_CACHE[ckey] = (time.monotonic(), res, phase)
        _SFLOW_CACHE.move_to_end(ckey)
        while len(_SFLOW_CACHE) > 64:
            _SFLOW_CACHE.popitem(last=False)
    return res


def _mflow_load_persisted(ckey):
    """读取持久化到本地 SQLite 的盘面快照，保证收盘后、休市及重启服务仍保留当日完整数据。"""
    board, sort_by = ckey
    try:
        raw = db._setting_get(f"mflow_snap_{board}_{sort_by}", "")
        snap = json.loads(raw) if raw else None
    except Exception:
        snap = None
    try:
        raw_sh = db._setting_get("mflow_shared", "")
        shared = json.loads(raw_sh) if raw_sh else None
    except Exception:
        shared = None
    return snap, shared


def _mflow_key(flow):
    """同一交易日优先分时，比较行情时间和点数，不按板块请求的先后取值。"""
    latest = flow.get("latest") or {}
    if not flow.get("points") or flow.get("label") or not latest.get("date"):
        return ("", False, "", 0)
    intraday = flow.get("period") == "intraday"
    return (latest["date"], intraday, latest.get("t", "") if intraday else "", len(flow["points"]))


def _mflow_save_persisted(ckey, res, prev_shared=None):
    board, sort_by = ckey
    try:
        if res.get("inflow") or res.get("outflow") or res.get("heatmap"):
            db._setting_set(f"mflow_snap_{board}_{sort_by}", json.dumps(res, ensure_ascii=False))
        mflow = res.get("market_flow") or {}
        br = res.get("breadth")
        if mflow.get("points") or br:
            merged = dict(prev_shared or {})
            old_mf = merged.get("market_flow") or {}
            if _mflow_key(mflow)[0] and _mflow_key(mflow) >= _mflow_key(old_mf):
                merged["market_flow"] = mflow
            if br:
                merged["breadth"] = br
            merged["trade_date"] = _mflow_key(merged.get("market_flow") or {})[0]
            db._setting_set("mflow_shared", json.dumps(merged, ensure_ascii=False))
    except Exception:
        pass


def _local_latest_breadth():
    """本地日线库最新交易日涨跌家数兜底（东财实时接口限流且无持久化家数时使用）。"""
    try:
        with db.connect(timeout=5) as conn:
            row = conn.execute(
                "SELECT date, SUM(pctChg > 0), SUM(pctChg < 0), SUM(pctChg = 0) FROM daily "
                "WHERE date <= ? AND volume > 0 AND close > 0 AND pctChg IS NOT NULL "
                "GROUP BY date ORDER BY date DESC LIMIT 1",
                (datetime.now(_CHINA_TZ).date().isoformat(),),
            ).fetchone()
            if row:
                return {"up": row[1], "down": row[2], "flat": row[3], "trade_date": row[0],
                        "quote_status": "cached", "source": "local"}
    except Exception:
        pass
    return None


def fetch_market_flow(board="industry", sort_by="net", force=False):
    """同一板块及排序的并发刷新共用一次请求，包括上游暂时不可用的结果。"""
    b_low = str(board).strip().lower()
    board = b_low if b_low in ("industry", "concept", "stock") else "industry"
    sort_by = "pct" if str(sort_by).strip().lower() == "pct" else "net"
    ckey = (board, sort_by)
    today = datetime.now(_CHINA_TZ).date().isoformat()
    ttl = _MFLOW_TTL_LIVE if _is_mflow_trading_time() else _MFLOW_TTL_IDLE
    with _MFLOW_LOCK:
        cached = _MFLOW_CACHE.get(ckey)
        if (not force and cached is not None and cached[1].get("fetched_date") == today
                and time.monotonic() - cached[0] < ttl):
            return cached[1]
        pending = _MFLOW_PENDING.get(ckey)
        owner = pending is None
        if owner:
            pending = _MFLOW_PENDING[ckey] = Future()
    if not owner:
        return pending.result()
    try:
        result = _refresh_market_flow(board, sort_by, force)
        with _MFLOW_LOCK:
            _MFLOW_PENDING.pop(ckey, None)
            pending.set_result(result)
        return result
    except BaseException as exc:
        with _MFLOW_LOCK:
            _MFLOW_PENDING.pop(ckey, None)
            pending.set_exception(exc)
        raise


def _refresh_market_flow(board, sort_by, force):
    ckey = (board, sort_by)
    now = time.monotonic()
    today = datetime.now(_CHINA_TZ).date().isoformat()
    is_live = _is_mflow_trading_time()
    with _MFLOW_LOCK:
        cached = _MFLOW_CACHE.get(ckey)
        prev_good = cached[1] if cached is not None else None
    persisted_snap, persisted_shared = _mflow_load_persisted(ckey)
    # 忽略历史遗留的非东财快照，确保始终展示东财口径
    if persisted_snap and persisted_snap.get("source") != "eastmoney":
        persisted_snap = None
    if persisted_shared and (persisted_shared.get("market_flow") or {}).get("label"):
        persisted_shared = {k: v for k, v in persisted_shared.items() if k != "market_flow"}
    if prev_good is None and persisted_snap:
        prev_good = persisted_snap

    if board == "stock":
        fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
        sec_fields = "f12,f14,f2,f3,f8,f62,f184,f66,f100,f124"
        pz = 100
    elif board == "concept":
        fs = "m:90+t:3+f:!50"
        sec_fields = "f12,f14,f3,f62,f184,f66,f104,f105,f128,f140,f136,f124"
        pz = 100
    else:
        fs = "m:90+t:2+f:!50"
        sec_fields = "f12,f14,f3,f62,f184,f66,f104,f105,f128,f140,f136,f124"
        pz = 100
    fid = "f3" if sort_by == "pct" else "f62"
    total_cnt = [0]

    def _get_sectors(po):
        try:
            p = _https_json(
                "https://push2.eastmoney.com/api/qt/clist/get",
                {"pn": 1, "pz": pz, "po": po, "np": 1, "ut": "bd1d9ddb04089700cf9c27f6f7426281", "fltt": 2, "invt": 2, "fid": fid, "fs": fs, "fields": sec_fields},
                "https://data.eastmoney.com/",
                timeout=3.5,
                retries=2,
            )
            data_node = (p or {}).get("data") or {}
            if data_node.get("total"):
                total_cnt[0] = max(total_cnt[0], int(data_node["total"]))
            return _parse_sector_rows(data_node.get("diff") or [], board)
        except Exception:
            return []

    def _get_intraday_flow():
        try:
            p = _https_json(
                "https://push2.eastmoney.com/api/qt/stock/fflow/kline/get",
                {"lmt": 0, "klt": 1, "secid": "1.000001", "secid2": "0.399001", "fields1": "f1,f2,f3,f7", "fields2": "f51,f52,f53,f54,f55,f56"},
                "https://data.eastmoney.com/",
                timeout=3.5,
                retries=2,
            )
            parsed = _parse_fflow_klines(((p or {}).get("data") or {}).get("klines") or [], unit_div=1e8)
            if parsed.get("points"):
                parsed["period"] = "intraday"
                latest_stamp = datetime.strptime(parsed["latest"]["date"] + " " + parsed["latest"]["t"],
                                                 "%Y-%m-%d %H:%M").replace(tzinfo=_CHINA_TZ)
                curve_status = _quote_time_status(latest_stamp)
                parsed["status"] = ("available" if curve_status in ("live", "snapshot") else "stale") if parsed["latest"]["date"] == today else "last_session"
                parsed["updated_at"] = datetime.now(_CHINA_TZ).isoformat()
                if parsed["latest"]["date"] > today or (is_live and parsed["latest"]["date"] != today):
                    return {"latest": None, "points": [], "period": "intraday", "status": "unavailable"}
                return parsed
        except Exception:
            pass
        return {"latest": None, "points": [], "period": "intraday", "status": "unavailable"}

    def _get_breadth():
        try:
            p = _https_json(
                "https://push2.eastmoney.com/api/qt/ulist.np/get",
                {"secids": "1.000001,0.399001", "fltt": 2, "fields": "f12,f104,f105,f106,f124"},
                "https://quote.eastmoney.com/",
                timeout=3.0,
                retries=2,
            )
            diff = ((p or {}).get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            if len(diff) != 2 or {str(x.get("f12")) for x in diff if isinstance(x, dict)} != {"000001", "399001"}:
                return None
            metas = [_em_quote_metadata(x) for x in diff]
            dates = {meta["trade_date"] for meta in metas}
            counts = [[_num_or_none(x.get(field), 0) for field in ("f104", "f105", "f106")] for x in diff]
            if (len(dates) != 1 or not all(meta["quote_status"] in ("live", "snapshot") for meta in metas)
                    or any(value is None or value < 0 for row in counts for value in row)):
                return None
            up, dn, fl = (int(sum(row[i] for row in counts)) for i in range(3))
            if up + dn > 0:
                return {"up": up, "down": dn, "flat": fl, "trade_date": next(iter(dates)),
                        "quote_status": "live" if all(meta["quote_status"] == "live" for meta in metas) else "snapshot"}
        except Exception:
            pass
        return None

    # 共享缓存：盘中 10s / 盘后 30s 复用两市分时与涨跌家数，切换板块时免重复请求
    mf_ttl = 10.0 if is_live else 30.0
    br_ttl = 10.0 if is_live else 30.0
    with _MFLOW_LOCK:
        cached_mf = _MFLOW_SHARED_MEM["mflow"] if ((not force) and _MFLOW_SHARED_MEM["mflow"] and (now - _MFLOW_SHARED_MEM["mflow_ts"]) < mf_ttl) else None
        cached_br = _MFLOW_SHARED_MEM["breadth"] if ((not force) and _MFLOW_SHARED_MEM["breadth"] and (now - _MFLOW_SHARED_MEM["br_ts"]) < br_ttl) else None

    f_in = _LIVE_POOL.submit(_get_sectors, 1)
    f_out = _LIVE_POOL.submit(_get_sectors, 0)
    f_flow = None if cached_mf else _LIVE_POOL.submit(_get_intraday_flow)
    f_br = None if cached_br else _LIVE_POOL.submit(_get_breadth)

    deadline = time.monotonic() + 7.5

    def _wait(fut, default):
        if fut is None:
            return default
        try:
            return fut.result(timeout=max(0.2, deadline - time.monotonic()))
        except Exception:
            return default

    inflow_all = _wait(f_in, [])
    outflow_all = _wait(f_out, [])
    mflow = cached_mf if cached_mf else _wait(f_flow, {"latest": None, "points": [], "period": "intraday"})
    breadth = cached_br if cached_br else _wait(f_br, None)
    if breadth and is_live and breadth.get("trade_date") != today:
        breadth = None

    # 东财 push2 限流断开或回退到测试节点过时快照时，自动无缝切换新浪实时板块/个股资金流 + 腾讯实时涨跌家数
    source = "eastmoney"
    em_sec_rows = inflow_all + outflow_all
    em_sec_dates = {r.get("trade_date", "") for r in em_sec_rows if r.get("trade_date")}
    # 休市日东财返回最近交易日的数据是正常的，不必每次改查新浪。
    latest_session = today if is_live else (_probe_snapshot_date() or today)
    em_sec_stale = bool((not em_sec_rows) or (em_sec_dates != {latest_session}))
    if em_sec_stale:
        sina_in, sina_out, sina_meta = _fetch_sina_market_sectors(board, sort_by, today)
        sina_day = sina_meta.get("trade_date", "")
        if (sina_in or sina_out) and sina_day and ((not is_live) or sina_day == today):
            if (not em_sec_rows) or (sina_day > max(em_sec_dates, default="")):
                inflow_all, outflow_all = sina_in, sina_out
                source = "sina"
                total_cnt[0] = 0
                if breadth is None or (breadth.get("trade_date") != sina_day):
                    br_live = _fetch_tencent_live_breadth(sina_day, is_live)
                    if br_live:
                        breadth = br_live

    now_done = time.monotonic()
    with _MFLOW_LOCK:
        if (not cached_mf) and mflow.get("points"):
            _MFLOW_SHARED_MEM["mflow_ts"] = now_done
            _MFLOW_SHARED_MEM["mflow"] = mflow
        if (not cached_br) and breadth:
            _MFLOW_SHARED_MEM["br_ts"] = now_done
            _MFLOW_SHARED_MEM["breadth"] = breadth

    # 行业、概念和个股使用同一条两市曲线。较早的板块快照不能让行情倒退。
    curves = [(cand or {}).get("market_flow") or {} for cand in (persisted_shared, prev_good)]
    saved = max((mf for mf in curves if _valid_market_date(_mflow_key(mf)[0], today)),
                key=_mflow_key, default={})
    trade_day, intraday, _, _ = _mflow_key(saved)
    if is_live and trade_day != today and source == "eastmoney" and (inflow_all or outflow_all):
        saved, intraday = {}, False
    if not mflow.get("points") and not intraday:
        em_day = _fetch_em_day_flow("1.000001", secid2="0.399001", unit_div=1e8)
        if em_day:
            mflow = {"latest": em_day["latest"], "points": em_day["points"], "period": "daily", "status": "daily"}
    if _mflow_key(saved) > _mflow_key(mflow):
        mflow = saved | {"status": "cached" if trade_day == today else "last_session"}

    if breadth is None:
        # 失败时只复用同日可核验的家数，旧缓存不能作为实时行情参与评分。
        for cand in (prev_good, persisted_shared):
            br = (cand or {}).get("breadth") or {}
            if br.get("trade_date") == today and br.get("quote_status") in ("live", "snapshot"):
                breadth = br | {"quote_status": "cached"}
                break
        else:
            breadth = _local_latest_breadth()
    used_prev_sectors = False
    if not inflow_all and prev_good and prev_good.get("inflow"):
        inflow_all = prev_good["inflow"]
        used_prev_sectors = True
    if not outflow_all and prev_good and prev_good.get("outflow"):
        outflow_all = prev_good["outflow"]
        used_prev_sectors = True

    # 保留东财单页上限（多空各最多 100 条、合计最高 200 条），不再人为截断为 30 条
    hm_map = {}
    for row in inflow_all + outflow_all:
        hm_map[row["code"] if board == "stock" else row["name"]] = row
    heatmap = sorted(
        hm_map.values(),
        key=lambda x: abs(x.get("pct_chg" if sort_by == "pct" else "net_yi"))
        if x.get("pct_chg" if sort_by == "pct" else "net_yi") is not None else -1,
        reverse=True,
    )

    available = bool(inflow_all or outflow_all or mflow.get("points"))
    flow_day = (mflow.get("latest") or {}).get("date")
    sector_rows = list(hm_map.values())
    sector_dates = {row.get("trade_date", "") for row in sector_rows}
    sector_day = next(iter(sector_dates)) if len(sector_dates) == 1 else ""
    sector_verified = bool(sector_day and all(row.get("quote_status") in ("live", "snapshot") for row in sector_rows))
    # A curve date cannot certify unrelated sector quotes, and fetch time cannot certify either.
    trade_date = sector_day if sector_verified else (flow_day if not sector_rows else "")
    dates_conflict = bool(sector_day and flow_day and sector_day != flow_day)
    if source == "sina":
        stale = (used_prev_sectors or not sector_verified or bool(is_live and sector_day != today))
        live_flag = is_live and not stale and sector_day == today
    else:
        stale = (used_prev_sectors or not trade_date or dates_conflict
                 or bool(sector_rows and not sector_verified)
                 or mflow.get("status") in ("cached", "last_session", "stale")
                 or bool(is_live and trade_date != today))
        live_flag = is_live and not stale and flow_day == today and mflow.get("status") == "available"
    res = {
        "available": available,
        "is_live": live_flag,
        "stale": stale,
        "poll_ms": 12000 if is_live else 30000,
        "source": source,
        "board": board,
        "sort_by": sort_by,
        "total": total_cnt[0] or len(heatmap),
        "trade_date": trade_date or (flow_day if not sector_rows else ""),
        "sectors_trade_date": sector_day,
        "sectors_verified": sector_verified,
        "fetched_date": today,
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "breadth": breadth,
        "market_flow": mflow,
        "inflow": inflow_all,
        "outflow": outflow_all,
        "heatmap": heatmap,
    }
    if available:
        now_save = time.monotonic()
        with _MFLOW_LOCK:
            _MFLOW_CACHE[ckey] = (now_save, res)
            last_p = _MFLOW_PERSIST_TS.get(ckey, 0.0)
            # 盘中 3 秒高频轮询时每 30 秒落盘一次 SQLite，避免高频写锁竞争；收盘后或首次立即落盘（新浪兜底不覆盖东财持久化快照）
            should_persist = (source == "eastmoney") and ((not is_live) or (last_p == 0.0) or ((now_save - last_p) >= 30.0))
            if should_persist:
                _MFLOW_PERSIST_TS[ckey] = now_save
        if should_persist:
            _mflow_save_persisted(ckey, res, prev_shared=persisted_shared)
    return res


_HOTMAP_LOCK = threading.Lock()
_HOTMAP_PENDING = None
_HOTMAP_CACHE = {"ts": 0.0, "data": None}
_HOTMAP_TTL_LIVE = 30.0
_HOTMAP_TTL_IDLE = 120.0


def fetch_market_hotmap(force=False):
    """星图的并发刷新共用一次请求，独立的强制刷新仍重新获取数据。"""
    global _HOTMAP_PENDING
    now = time.monotonic()
    today = datetime.now(_CHINA_TZ).date().isoformat()
    is_live = _is_mflow_trading_time()
    ttl = _HOTMAP_TTL_LIVE if is_live else _HOTMAP_TTL_IDLE
    with _HOTMAP_LOCK:
        if ((not force) and _HOTMAP_CACHE["data"] and _HOTMAP_CACHE["data"].get("fetched_date") == today
                and (now - _HOTMAP_CACHE["ts"]) < ttl):
            return _HOTMAP_CACHE["data"]
        pending = _HOTMAP_PENDING
        owner = pending is None
        if owner:
            pending = _HOTMAP_PENDING = Future()
    if not owner:
        return pending.result()
    try:
        result = _refresh_market_hotmap()
        with _HOTMAP_LOCK:
            _HOTMAP_PENDING = None
            pending.set_result(result)
        return result
    except BaseException as exc:
        with _HOTMAP_LOCK:
            _HOTMAP_PENDING = None
            pending.set_exception(exc)
        raise


def _refresh_market_hotmap():
    today = datetime.now(_CHINA_TZ).date().isoformat()
    is_live = _is_mflow_trading_time()
    trade_date = _probe_snapshot_date()

    # Persist only classification metadata; a previous quote's cap is not a live valuation.
    meta_map = {}
    try:
        raw_meta = db._setting_get("mflow_hotmap_meta", "")
        if raw_meta:
            meta_map = json.loads(raw_meta)
    except Exception:
        meta_map = {}
    if not isinstance(meta_map, dict):
        meta_map = {}

    stocks_by_code = {}

    def _ingest_em_rows(diff):
        if isinstance(diff, dict):
            diff = list(diff.values())
        for r in diff or []:
            if not isinstance(r, dict):
                continue
            norm_c = _norm_ashare_code(str(r.get("f12") or "").strip())
            if not norm_c:
                continue
            name = str(r.get("f14") or "").replace(" ", "").strip()
            sec = str(r.get("f100") or "").strip()
            if not name or not sec or sec == "-":
                continue
            meta_map[norm_c] = {"sec": sec}
            quote_meta = _em_quote_metadata(r)
            price, pct = _num_or_none(r.get("f2"), 2), _num_or_none(r.get("f3"), 2)
            if (not trade_date or quote_meta["trade_date"] != trade_date
                    or quote_meta["quote_status"] not in ("live", "snapshot")
                    or price is None or price <= 0 or pct is None):
                continue
            amt_raw = _num_or_none(r.get("f6"), 2)
            cap_raw = _num_or_none(r.get("f21"), 2)
            net_raw = _num_or_none(r.get("f62"), 2)
            cap_yi = round(cap_raw / 1e8, 2) if cap_raw is not None and cap_raw > 0 else None
            amt_yi = round(amt_raw / 1e8, 2) if amt_raw is not None and amt_raw >= 0 else None
            net_yi = round(net_raw / 1e8, 2) if net_raw is not None else None
            stocks_by_code[norm_c] = {
                "c": norm_c, "n": name, "p": price, "pct": pct,
                "cap": cap_yi, "amt": amt_yi, "net": net_yi, "sec": sec,
                "quote_asof": quote_meta["quote_asof"],
            }

    # 仅发 2 次单页 pn=1 请求（流通市值 Top100 + 成交额 Top100），零翻页风控风险
    for idx_q, fid_q in enumerate(("f21", "f6")):
        try:
            p = _https_json(
                "https://push2.eastmoney.com/api/qt/clist/get",
                {
                    "pn": 1, "pz": 100, "po": 1, "np": 1,
                    "ut": "bd1d9ddb04089700cf9c27f6f7426281",
                    "fltt": 2, "invt": 2, "fid": fid_q,
                    "fs": "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23",
                    "fields": "f12,f14,f2,f3,f6,f21,f62,f100,f124",
                },
                "https://quote.eastmoney.com/",
                timeout=3.5,
                retries=2,
            )
            _ingest_em_rows(((p or {}).get("data") or {}).get("diff") or [])
        except Exception:
            pass
        if idx_q == 0:
            time.sleep(0.08)

    # 合并内存里已拉取的东财个股主力资金流（含主力流入/流出 Top200 + 东财行业 f100）
    with _MFLOW_LOCK:
        for (b_k, _), (_, snap_v) in list(_MFLOW_CACHE.items()):
            if b_k != "stock" or not isinstance(snap_v, dict):
                continue
            if (snap_v.get("trade_date") != trade_date or snap_v.get("stale") is not False
                    or snap_v.get("available") is not True):
                continue
            for r in (snap_v.get("inflow") or []) + (snap_v.get("outflow") or []):
                c = r.get("code")
                sec = str(r.get("sector") or "").strip()
                if not c or not sec or sec == "-":
                    continue
                if c in stocks_by_code:
                    if stocks_by_code[c]["net"] is None and r.get("net_yi") is not None:
                        stocks_by_code[c]["net"] = r.get("net_yi")
                    continue
                if (r.get("trade_date") != trade_date or r.get("quote_status") not in ("live", "snapshot")
                        or r.get("price") is None or r.get("pct_chg") is None):
                    continue
                stocks_by_code[c] = {
                    "c": c, "n": r.get("name") or c, "p": r.get("price"),
                    "pct": r.get("pct_chg"), "cap": None, "amt": None,
                    "net": r.get("net_yi"), "sec": sec,
                    "quote_asof": r.get("quote_asof", ""),
                }
                meta_map[c] = {"sec": sec}

    # 补充本地 stock_profile + 历史东财元数据股票，并用极速批量截面补齐实时价格/涨跌幅/成交额/流通市值
    extra_codes = []
    try:
        with db.connect(timeout=5) as conn:
            for c, ind_js in conn.execute("SELECT code, industries_json FROM stock_profile"):
                if not c or c in stocks_by_code:
                    continue
                try:
                    inds = json.loads(ind_js) if ind_js else []
                except Exception:
                    inds = []
                if inds:
                    sec = str(inds[0]).strip()
                    if sec:
                        meta_map.setdefault(c, {"sec": sec})
                        extra_codes.append(c)
    except Exception:
        pass
    extra_seen = set(extra_codes)
    for c in list(meta_map.keys()):
        if c not in stocks_by_code and c not in extra_seen:
            extra_seen.add(c)
            extra_codes.append(c)

    quote_codes = list(dict.fromkeys(list(stocks_by_code) + extra_codes[:900]))
    if quote_codes and trade_date:
        snaps = _fetch_tencent_snapshots(quote_codes, progress=None)
        for c, sp in snaps.items():
            quote_meta = _snapshot_quote_metadata(sp, trade_date)
            if quote_meta["quote_status"] not in ("live", "snapshot"):
                continue
            m_info = meta_map.get(c) or {}
            sec = str(m_info.get("sec") or "").strip()
            if not sec:
                continue
            amount = _num_or_none(sp.get("amount"), 2)
            cap = _num_or_none(sp.get("float_market_cap"), 2)
            amt_yi = round(amount / 1e8, 2) if amount is not None and amount >= 0 else None
            cap_yi = round(cap / 1e8, 2) if cap is not None and cap > 0 else None
            existing = stocks_by_code.get(c) or {}
            stocks_by_code[c] = {
                "c": c, "n": sp.get("name") or c, "p": round(float(sp.get("close") or 0.0), 2),
                "pct": round(float(sp.get("pctChg") or 0.0), 2),
                "cap": cap_yi if cap_yi is not None else existing.get("cap"),
                "amt": amt_yi,
                "net": existing.get("net"),
                "sec": sec,
                "quote_asof": quote_meta["quote_asof"],
            }

    # 按行业聚合并合并「银行Ⅱ / 银行」这类同名后缀重复行业，按流通市值降序排列
    sec_buckets = {}
    for st in stocks_by_code.values():
        st["weight"] = st["cap"] if st["cap"] is not None and st["cap"] > 0 else 1.0
        st["weight_source"] = "market_cap" if st["cap"] is not None and st["cap"] > 0 else "equal"
        sec_clean = re.sub(r"[ⅡⅢ]+$", "", st["sec"]).strip() or st["sec"]
        b = sec_buckets.setdefault(sec_clean, [])
        b.append(st)

    sectors = []
    for sec_name, st_list in sec_buckets.items():
        st_list.sort(key=lambda x: x["weight"], reverse=True)
        def _complete_total(key):
            return round(sum(x[key] for x in st_list), 2) if all(x[key] is not None for x in st_list) else None
        tot_cap, tot_amt, tot_net = (_complete_total(key) for key in ("cap", "amt", "net"))
        sectors.append({
            "name": sec_name,
            "cap": tot_cap,
            "amt": tot_amt,
            "net": tot_net,
            "weight": round(sum(x["weight"] for x in st_list), 2),
            "cap_complete": tot_cap is not None,
            "net_complete": tot_net is not None,
            "stocks": [
                {key: x[key] for key in ("c", "n", "p", "pct", "cap", "amt", "net", "weight", "weight_source", "quote_asof")}
                for x in st_list
            ],
        })
    sectors.sort(key=lambda x: x["weight"], reverse=True)

    if not sectors:
        try:
            raw_old = db._setting_get("mflow_hotmap", "")
            if raw_old:
                old = json.loads(raw_old)
                if old.get("schema_version") == 2:
                    return old | {"stale": True, "is_live": False, "notice": "行情源暂不可用，展示上次已核验快照"}
        except Exception:
            pass
        return {"available": False, "stale": True, "trade_date": trade_date, "notice": "未取得日期和时间可核验的行情",
                "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"), "stock_count": 0, "sector_count": 0, "sectors": []}

    res = {
        "available": True,
        "schema_version": 2,
        "stale": False,
        "trade_date": trade_date,
        "fetched_date": today,
        "is_live": is_live and trade_date == today,
        "notice": "缺失市值保留为空，图块使用独立布局权重",
        "cap_coverage": {"known": sum(st["cap"] is not None for st in stocks_by_code.values()), "total": len(stocks_by_code)},
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "stock_count": sum(len(s["stocks"]) for s in sectors),
        "sector_count": len(sectors),
        "sectors": sectors,
    }
    with _HOTMAP_LOCK:
        _HOTMAP_CACHE["ts"] = time.monotonic()
        _HOTMAP_CACHE["data"] = res
    try:
        db._setting_set("mflow_hotmap", json.dumps(res, ensure_ascii=False))
        meta_to_save = {code: {"sec": value.get("sec", "")} for code, value in list(meta_map.items())[:2500] if isinstance(value, dict)}
        db._setting_set("mflow_hotmap_meta", json.dumps(meta_to_save, ensure_ascii=False))
    except Exception:
        pass
    return res


# ==================== 全市场人气热榜（同花顺 + 东方财富双榜聚合 · 30秒缓存） ====================

_HOT_LOCK = threading.Lock()
_HOT_FETCH_LOCK = threading.Lock()
_HOT_CACHE = {"ts": 0.0, "day": "", "data": None}
_HOT_BG_REFRESHING = False
_HOT_TTL = 30.0


def _norm_ashare_code(raw_code):
    """将 6 位数字或 SH/SZ 前缀代码规范为 sh.xxxxxx / sz.xxxxxx；非沪深 A 股返回 None（排除指数）。"""
    s = re.sub(r"[^0-9A-Za-z]", "", str(raw_code or "")).upper()
    m = re.search(r"(\d{6})$", s)
    if not m:
        return None
    num = m.group(1)
    if s.startswith("SH"):
        return f"sh.{num}" if num.startswith(("60", "68")) else None
    if s.startswith("SZ"):
        return f"sz.{num}" if num.startswith(("00", "30")) else None
    if num.startswith(("60", "68")):
        return f"sh.{num}"
    if num.startswith(("00", "30")):
        return f"sz.{num}"
    return None


def _fmt_hot_heat(val):
    try:
        v = float(val)
    except (TypeError, ValueError):
        return ""
    if not math.isfinite(v) or v <= 0:
        return ""
    if v >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"{v / 1e4:.1f}万"
    return str(int(round(v))) if v > 0 else ""


def _fetch_ths_hot(limit=100):
    """拉取同花顺实时人气热榜（优先走同花顺官方 Financial-API，额度用尽或未配置切原公开接口兜底）。"""
    if hithink.is_available():
        try:
            ht_rows = hithink.fetch_hot_stock_list(limit=limit, period="hour")
            if ht_rows:
                return ht_rows
        except Exception:
            pass
    payload = _https_json(
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock",
        {"stock_type": "a", "type": "hour", "list_type": "normal"},
        "https://eq.10jqka.com.cn/",
        timeout=6,
        retries=2,
    )
    items = ((payload or {}).get("data") or {}).get("stock_list") or []
    if (payload or {}).get("status_code", 0) != 0 or not isinstance(items, list):
        raise RuntimeError("同花顺榜单响应异常")
    out = []
    seen = set()
    for idx, row in enumerate(items, 1):
        if not isinstance(row, dict):
            continue
        code = _norm_ashare_code(row.get("code"))
        if not code or code in seen:
            continue
        seen.add(code)
        tag_obj = row.get("tag") if isinstance(row.get("tag"), dict) else {}
        raw_concepts = tag_obj.get("concept_tag") or []
        concepts = list(dict.fromkeys(c.strip() for c in raw_concepts if isinstance(c, str) and c.strip()))[:4] if isinstance(raw_concepts, list) else []
        pop_tag = str(tag_obj.get("popularity_tag") or "").strip()
        raw_reason = str(row.get("analyse_title") or row.get("analyse") or "").strip()
        reason = re.sub(r"\s+", " ", raw_reason)
        if len(reason) > 160:
            reason = reason[:160] + "…"
        try:
            rank_chg = int(row.get("hot_rank_chg") or 0)
        except (TypeError, ValueError):
            rank_chg = 0
        pct = _num_or_none(row.get("rise_and_fall"), 2)
        try:
            rk_val = int(row.get("order") or idx)
        except (TypeError, ValueError):
            rk_val = idx
        out.append({
            "rank": rk_val,
            "code": code,
            "name": str(row.get("name") or "").strip() or code,
            "pctChg": pct,
            "rank_chg": rank_chg,
            "hot_val": _fmt_hot_heat(row.get("rate")),
            "concepts": concepts,
            "pop_tag": pop_tag,
            "reason": reason,
        })
        if len(out) >= limit:
            break
    return out


def _fetch_em_hot(limit=100):
    """拉取东方财富人气热榜（前 100 名及排名变动；POST 遇断连自动新连接重试一次）。"""
    session = _http_session()
    body = {
        "appId": "appId01",
        "globalId": "786e4c21-70dc-435a-93bb-38",
        "marketType": "",
        "pageNo": 1,
        "pageSize": max(100, limit),
    }
    resp = None
    for attempt in range(2):
        hdrs = {"Referer": "https://guba.eastmoney.com/rank/"}
        if attempt > 0:
            hdrs["Connection"] = "close"
        try:
            resp = session.post(
                "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
                json=body,
                headers=hdrs,
                timeout=4,
            )
            resp.raise_for_status()
            break
        except requests.RequestException:
            if attempt == 1:
                raise
    payload = resp.json()
    items = (payload or {}).get("data") or []
    if not isinstance(items, list):
        raise RuntimeError("东方财富榜单响应异常")
    out = []
    seen = set()
    for idx, row in enumerate(items, 1):
        if not isinstance(row, dict):
            continue
        code = _norm_ashare_code(row.get("sc"))
        if not code or code in seen:
            continue
        seen.add(code)
        try:
            rk = int(row.get("rk") or idx)
        except (TypeError, ValueError):
            rk = idx
        try:
            rc = int(row.get("hisRc") or 0)
        except (TypeError, ValueError):
            rc = 0
        out.append({
            "rank": rk,
            "code": code,
            "name": code,
            "pctChg": None,
            "rank_chg": rc,
            "hot_val": "",
            "concepts": [],
            "pop_tag": "",
            "reason": "",
        })
        if len(out) >= limit:
            break
    return out


def _hot_stock_profiles(codes):
    """Reuse seven-day company profiles; bound cold metadata work so ranks stay responsive."""
    codes = list(dict.fromkeys(codes))
    profiles = db.stock_profiles_get(codes)
    pending = {_IO_POOL.submit(fetch_stock_profile, code): code for code in codes if code not in profiles}
    try:
        for future in as_completed(pending, timeout=3):
            try:
                profiles[pending[future]] = future.result()
            except Exception:
                pass
    except TimeoutError:
        pass
    finally:
        for future in pending:
            future.cancel()
    return {code: value for code, value in profiles.items() if value and value.get("available")}


def _bg_refresh_hot_ranks():
    global _HOT_BG_REFRESHING
    try:
        fetch_hot_ranks(force=True)
    except Exception:
        logging.debug("后台刷新人气热榜失败", exc_info=True)
    finally:
        with _HOT_LOCK:
            _HOT_BG_REFRESHING = False


def fetch_hot_ranks(force=False):
    """Coalesce viewers and preserve explicitly stale ranks when both providers fail."""
    global _HOT_BG_REFRESHING
    requested_at = time.monotonic()
    if not force:
        now0 = _quote_now()
        today0, phase0 = now0.date().isoformat(), _market_phase(now0)
        with _HOT_LOCK:
            cached0 = _HOT_CACHE["data"]
            if (cached0 is not None and not cached0.get("stale") and not cached0.get("source_errors")
                    and _HOT_CACHE.get("day") == today0
                    and _HOT_CACHE.get("phase", phase0) == phase0):
                if requested_at - _HOT_CACHE["ts"] < _HOT_TTL:
                    return cached0
                if not _HOT_BG_REFRESHING:
                    _HOT_BG_REFRESHING = True
                    threading.Thread(target=_bg_refresh_hot_ranks, daemon=True, name="hot-ranks-bg").start()
                return cached0
    # Clock readings can repeat; only a new result proves another request refreshed the cache.
    with _HOT_LOCK:
        observed = _HOT_CACHE["data"]
    with _HOT_FETCH_LOCK:
        now = _quote_now()
        today = now.date().isoformat()
        phase = _market_phase(now)
        with _HOT_LOCK:
            cached = _HOT_CACHE["data"]
            ttl = 5 if cached and (cached.get("stale") or cached.get("source_errors")) else _HOT_TTL
            if (cached is not None and _HOT_CACHE.get("day") == today
                    and _HOT_CACHE.get("phase", phase) == phase
                    and (cached is not observed or (not force and requested_at - _HOT_CACHE["ts"] < ttl))):
                return cached
        result = _refresh_hot_ranks()
        if not any(result["sources"].values()):
            if not cached:
                try:
                    cached = json.loads(db._setting_get("hot_ranks_display", "") or "null")
                except (ValueError, TypeError, sqlite3.Error):
                    cached = None
            if isinstance(cached, dict) and any(cached.get(key) for key in ("ths", "em")):
                failed = result
                result = dict(cached, available=False, stale=True, sources=failed["sources"],
                              source_errors=failed["source_errors"], quote_count=0,
                              notice="上游榜单暂未返回，保留上次排名；旧报价不参与交易评分")
                for key in ("ths", "em", "dual"):
                    result[key] = [dict(row, price=None, pctChg=None, turn=None, amount_yi=None,
                                        quote_status="stale", is_limit_up=False, is_limit_down=False)
                                   for row in cached.get(key, [])]
                result["quote_missing"] = len(result["ths"]) + len(result["em"])
        else:
            try:
                db._setting_set("hot_ranks_display", json.dumps(result, ensure_ascii=False, allow_nan=False))
            except (ValueError, sqlite3.Error):
                pass
        with _HOT_LOCK:
            _HOT_CACHE.update(ts=time.monotonic(), day=today, phase=phase, data=result)
        return result


def _fmt_hot_heat(raw_rate):
    try:
        v = float(raw_rate)
    except (TypeError, ValueError):
        return str(raw_rate or "").strip()
    if not np.isfinite(v) or v <= 0:
        return ""
    if v >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"{v / 1e4:.1f}万"
    return f"{v:.0f}"


def _fetch_ths_hot_plates(plate_type="concept", limit=20):
    """拉取同花顺实时板块热榜（concept 概念热榜 / industry 行业热榜，零 Key 额度消耗）。"""
    if plate_type not in ("concept", "industry"):
        return []
    url = "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/plate"
    headers = {
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/126.0 Safari/537.36",
        "Referer": "https://eq.10jqka.com.cn/",
    }
    try:
        resp = _http_session().get(url, params={"type": plate_type}, headers=headers, timeout=4.5)
        resp.raise_for_status()
        payload = resp.json()
    except Exception:
        return []
    raw_list = (payload.get("data") or {}).get("plate_list") if isinstance(payload, dict) else None
    if not isinstance(raw_list, list):
        return []
    out = []
    seen = set()
    for idx, row in enumerate(raw_list, 1):
        if not isinstance(row, dict):
            continue
        code = str(row.get("code") or "").strip()
        name = str(row.get("name") or "").strip()
        if not name or code in seen:
            continue
        seen.add(code or name)
        try:
            rk = int(row.get("order") or idx)
        except (TypeError, ValueError):
            rk = idx
        try:
            rk_chg = int(row.get("hot_rank_chg") or 0)
        except (TypeError, ValueError):
            rk_chg = 0
        pct = _num_or_none(row.get("rise_and_fall"), 2)
        etf_pct = _num_or_none(row.get("etf_rise_and_fall"), 2)
        etf_code = str(row.get("etf_product_id") or "").strip()
        etf_name = str(row.get("etf_name") or "").strip()
        etf_full = ""
        if len(etf_code) == 6 and etf_code.isdigit():
            etf_full = f"{'sh' if etf_code.startswith(('5', '6')) else 'sz'}.{etf_code}"
        out.append({
            "rank": rk,
            "code": code,
            "name": name,
            "plate_type": plate_type,
            "pctChg": pct,
            "rank_chg": rk_chg,
            "hot_val": _fmt_hot_heat(row.get("rate")),
            "hot_raw": _num_or_none(row.get("rate"), 1),
            "hot_tag": str(row.get("hot_tag") or "").strip(),
            "limit_tag": str(row.get("tag") or "").strip(),
            "etf_name": etf_name,
            "etf_code": etf_full,
            "etf_pct": etf_pct,
            "hot_stocks": [],
        })
        if len(out) >= limit:
            break
    return out


def _refresh_hot_ranks():
    """并发拉取双榜与概念/行业板块热榜，逐只核对行情，再补齐行业和概念资料。"""

    ths_list, em_list = [], []
    plate_concept, plate_industry = [], []
    ths_ok = em_ok = False
    f_ths = _LIVE_POOL.submit(_fetch_ths_hot, 100)
    f_em = _LIVE_POOL.submit(_fetch_em_hot, 100)
    f_plate_c = _LIVE_POOL.submit(_fetch_ths_hot_plates, "concept", 20)
    f_plate_i = _LIVE_POOL.submit(_fetch_ths_hot_plates, "industry", 20)
    deadline = time.monotonic() + 8
    source_errors = {}
    try:
        ths_list = f_ths.result(timeout=max(0., deadline - time.monotonic()))
        ths_ok = bool(ths_list)
        if not ths_ok:
            source_errors["ths"] = "同花顺未返回榜单"
    except Exception as exc:
        f_ths.cancel()
        source_errors["ths"] = f"同花顺请求未成功（{type(exc).__name__}）"
        ths_list = []
    try:
        em_list = f_em.result(timeout=max(0., deadline - time.monotonic()))
        em_ok = bool(em_list)
        if not em_ok:
            source_errors["em"] = "东方财富未返回榜单"
    except Exception as exc:
        f_em.cancel()
        source_errors["em"] = f"东方财富请求未成功（{type(exc).__name__}）"
        em_list = []

    all_codes = list(dict.fromkeys([x["code"] for x in ths_list] + [x["code"] for x in em_list]))
    profile_future = _LIVE_POOL.submit(_hot_stock_profiles, all_codes)
    trade_date = _probe_snapshot_date() if all_codes else ""
    snaps = {}
    if all_codes:
        try:
            snaps = _fetch_tencent_snapshots(all_codes, progress=None, timeout=3, attempts=1)
        except Exception:
            snaps = {}
    try:
        profiles = profile_future.result(timeout=3.5)
    except Exception:
        profile_future.cancel()
        profiles = {}

    ths_by_code = {x["code"]: x for x in ths_list}
    em_by_code = {x["code"]: x for x in em_list}

    def _enrich(item, peer_map, peer_key):
        code = item["code"]
        snap = snaps.get(code) or {}
        peer = peer_map.get(code)
        quote_meta = _snapshot_quote_metadata(snap, trade_date)
        if quote_meta["quote_status"] == "stale" and _is_auction_quote(_quote_stamp(snap.get("quote_ts")), _quote_now()):
            quote_meta["quote_status"] = "auction"
        valid = quote_meta["quote_status"] in ("live", "snapshot", "auction")
        price = _num_or_none(snap.get("close"), 2) if valid else None
        pct = _num_or_none(snap.get("pctChg"), 2) if valid else None
        turn = _num_or_none(snap.get("turn"), 2) if valid else None
        amt_yuan = _num_or_none(snap.get("amount"), 2) if valid else None
        name = (snap.get("name") or "").strip() or item.get("name") or code
        lim_up = _calc_limit_up(code, name, snap) if valid else 0.0
        lim_dn = 0.0
        if valid and not snap.get("no_price_limit"):
            lim_dn = _num_or_none(snap.get("limit_down"), 2) or 0.0
            if lim_dn == 0:
                prev_c = float(snap.get("prev_close") or 0.0)
                ratio = _board_limit_ratio(code, name, snap.get("date"))
                lim_dn = _price_limit(prev_c, -ratio) if prev_c > 0 else 0.0
        profile = profiles.get(code) or {}
        industries = profile.get("industries") or []
        concepts = list(dict.fromkeys((item.get("concepts") or []) + ((peer or {}).get("concepts") or []) + (profile.get("concepts") or [])))
        pop_tag = item.get("pop_tag") or (peer.get("pop_tag") if peer else "") or ""
        reason = item.get("reason") or (peer.get("reason") if peer else "") or ""
        return {
            "rank": item["rank"],
            "code": code,
            "name": name,
            "price": price,
            "pctChg": pct,
            "turn": turn if turn is not None and turn >= 0 else None,
            "amount_yi": round(amt_yuan / 1e8, 2) if amt_yuan is not None and amt_yuan >= 0 else None,
            "rank_chg": int(item.get("rank_chg") or 0),
            "hot_val": item.get("hot_val") or (peer.get("hot_val") if peer else "") or "",
            "concepts": concepts,
            "industries": industries,
            "pop_tag": pop_tag,
            "reason": reason,
            "no_price_limit": bool(valid and snap.get("no_price_limit")),
            "is_limit_up": bool(price is not None and price > 0 and lim_up > 0 and abs(price - lim_up) <= 0.005),
            "is_limit_down": bool(price is not None and price > 0 and lim_dn > 0 and abs(price - lim_dn) <= 0.005),
            "dual": peer is not None,
            peer_key: peer["rank"] if peer else None,
            **quote_meta,
        }

    ths_out = [_enrich(x, em_by_code, "em_rank") for x in ths_list]
    em_out = [_enrich(x, ths_by_code, "ths_rank") for x in em_list]

    # 同时登上已获取的两份榜单，按两榜平均排名排序；共振不代表龙头已确认。
    dual_out = []
    for item in ths_out:
        if item["dual"] and item["em_rank"] is not None:
            avg_rk = (item["rank"] + item["em_rank"]) / 2.0
            dual_out.append({
                **item,
                "ths_rank": item["rank"],
                "avg_rank": round(avg_rk, 1),
            })
    dual_out.sort(key=lambda x: (x["avg_rank"], x["ths_rank"]))
    for i, item in enumerate(dual_out, 1):
        item["rank"] = i

    # 收集并发拉取的概念/行业板块热榜，并反查今日榜内关联热股（零额外行情请求）
    for fut, target in ((f_plate_c, plate_concept), (f_plate_i, plate_industry)):
        try:
            rows = fut.result(timeout=max(0.2, deadline - time.monotonic()))
            if rows:
                target.extend(rows)
        except Exception:
            fut.cancel()

    if plate_concept or plate_industry:
        uniq_stocks = {}
        for row in ths_out + em_out:
            c = row.get("code")
            if c and c not in uniq_stocks:
                uniq_stocks[c] = row
        all_hot_stocks = list(uniq_stocks.values())

        def _attach_hot_stocks(plates, is_industry):
            for pl in plates:
                pname = pl["name"]
                if not pname:
                    continue
                matched = []
                for s in all_hot_stocks:
                    tags = (s.get("industries") or []) if is_industry else ((s.get("concepts") or []) + (s.get("industries") or []))
                    if any(pname == t or (len(pname) >= 2 and (pname in t or t in pname)) for t in tags):
                        matched.append(s)
                matched.sort(key=lambda s: (
                    0 if s.get("is_limit_up") else 1,
                    -(s.get("pctChg") if s.get("pctChg") is not None else -999.0),
                    s.get("rank") or 999,
                ))
                pl["hot_stocks"] = [
                    {
                        "code": s["code"],
                        "name": s["name"],
                        "pctChg": s.get("pctChg"),
                        "is_limit_up": bool(s.get("is_limit_up")),
                    }
                    for s in matched[:4]
                ]

        _attach_hot_stocks(plate_concept, False)
        _attach_hot_stocks(plate_industry, True)

    quote_count = sum(row["quote_status"] in ("live", "snapshot", "auction") for row in ths_out + em_out)
    available = bool((ths_ok or em_ok) and trade_date and quote_count)
    res = {
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "rank_fetched_at": datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S"),
        "trade_date": trade_date,
        "available": available,
        "stale": not available,
        "quote_count": quote_count,
        "quote_missing": len(ths_out) + len(em_out) - quote_count,
        "notice": "" if available else "榜单行情日期或时间未通过核验，暂不参与交易评分",
        "ths": ths_out,
        "em": em_out,
        "dual": dual_out,
        "plate_concept": plate_concept,
        "plate_industry": plate_industry,
        "sources": {"ths_ok": ths_ok, "em_ok": em_ok},
        "source_errors": source_errors,
    }
    return res


# ==================== 09:25 集合竞价选股（盘中 09:25 实时全扫 + 盘后可信竞价台账复盘） ====================

_AUCTION_LOCK = threading.Lock()
_AUCTION_CACHE = OrderedDict()
_AUCTION_TTL = 20.0
_AUCTION_AMOUNT_CACHE = OrderedDict()
_AUCTION_TRENDS_OFFLINE_UNTIL = 0.0
_AUCTION_TRENDS_FAIL_STREAK = 0


def capture_auction_observations(snapshots=None, now=None):
    """Freeze raw matched snapshots independently of screening filters or ranking."""
    now = now or datetime.now(_CHINA_TZ)
    if now.weekday() >= 5 or not "09:25" <= now.strftime("%H:%M") < "09:30":
        return {}
    if snapshots is None:
        codes = [code for code, _ in db.cache_universe_load()
                 if re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", code) and code != "sh.000001"]
        snapshots = _fetch_tencent_snapshots(codes, progress=None) if codes else {}
        now = datetime.now(_CHINA_TZ)
    day = now.date().isoformat()
    observations = {}
    for code, snap in snapshots.items():
        try:
            stamp = _quote_stamp(snap.get("quote_ts", ""), now=now)
            values = [snap[key] for key in ("open", "high", "low", "close", "prev_close", "amount")]
            if any(isinstance(value, bool) for value in values):
                continue
            op, high, low, close, previous, amount = map(float, values)
            if (not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", code) or code == "sh.000001"
                    or snap.get("code", code) != code or snap.get("is_delisted")
                    or snap.get("date") != day or stamp is None or stamp.date().isoformat() != day
                    or not "09:25" <= stamp.strftime("%H:%M") < "09:30"
                    or not 0 <= (now - stamp).total_seconds() <= 120
                    or not all(math.isfinite(x) and x > 0 for x in (op, high, low, close, previous, amount))
                    or not high == low == close == op):
                continue
            if "volume" in snap:
                volume = float(snap["volume"])
                if (isinstance(snap["volume"], bool) or not math.isfinite(volume) or volume <= 0
                        or abs(amount / op - volume) > 100.01):
                    continue
            observations[code] = {"code": code, "open": op, "prev_close": previous,
                                  "amount": amount, "quote_ts": stamp.strftime("%Y%m%d%H%M%S")}
        except (KeyError, TypeError, ValueError, AttributeError, OverflowError):
            continue
    if observations:
        db.auction_observations_save(day, list(observations.values()))
    return observations


def fetch_auction_amount(code, trade_date, opening, previous_close):
    """Read the dated pre-open execution amount; never infer it from rounded lots."""
    global _AUCTION_TRENDS_OFFLINE_UNTIL, _AUCTION_TRENDS_FAIL_STREAK
    now_dt = datetime.now(_CHINA_TZ)
    try:
        day = datetime.strptime(trade_date, "%Y-%m-%d").date()
        opening, previous_close = float(opening), float(previous_close)
        if (not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", code) or day > now_dt.date()
                or not all(math.isfinite(x) and x > 0 for x in (opening, previous_close))
                or day == now_dt.date() and now_dt.strftime("%H:%M") < "09:26"):
            return None
    except (TypeError, ValueError):
        return None
    key = (code, trade_date, opening, previous_close)
    now_mono = time.monotonic()
    with _AUCTION_LOCK:
        cached = _AUCTION_AMOUNT_CACHE.get(key)
        if cached and (cached[1] is not None or now_mono - cached[0] < 30):
            _AUCTION_AMOUNT_CACHE.move_to_end(key)
            return cached[1]
        if now_mono < _AUCTION_TRENDS_OFFLINE_UNTIL:
            return None
    market = 1 if code.startswith("sh.") else 0
    amount = None
    # 优先走同花顺官方集合竞价快照（严格校验开盘价/昨收价与日期），额度耗尽切东财 trends2 兜底
    if hithink.is_available():
        try:
            ht_map = hithink.fetch_auction_amounts_batch([(code, opening, previous_close)], trade_date)
            if code in ht_map:
                amount = ht_map[code]
        except Exception:
            amount = None
    if amount is not None:
        with _AUCTION_LOCK:
            _AUCTION_AMOUNT_CACHE[key] = (time.monotonic(), amount)
            _AUCTION_AMOUNT_CACHE.move_to_end(key)
            while len(_AUCTION_AMOUNT_CACHE) > 2048:
                _AUCTION_AMOUNT_CACHE.popitem(last=False)
        return amount
    try:
        payload = _https_json(
            "https://push2his.eastmoney.com/api/qt/stock/trends2/get",
            {"secid": f"{market}.{code[3:]}",
             "fields1": "f1,f2,f3,f4,f5,f6,f7,f8,f9,f10,f11,f12,f13",
             "fields2": "f51,f52,f53,f54,f55,f56,f57,f58",
             "iscr": 1, "iscca": 1, "ndays": 1,
             "ut": "fa5fd1943c7b386f172d6893dbfba10b"},
            "https://quote.eastmoney.com/", timeout=2, retries=1,
        )
        with _AUCTION_LOCK:
            _AUCTION_TRENDS_FAIL_STREAK = 0
        node = payload.get("data") or {}
        stamp = datetime.fromtimestamp(float(node["time"]), _CHINA_TZ)
        source_previous = float(node["preClose"])
        if (str(node.get("code")) != code[3:] or int(node.get("market", -1)) != market
                or stamp.date() != day or stamp > now_dt
                or not math.isfinite(source_previous) or round(source_previous, 2) != round(previous_close, 2)):
            raise ValueError("auction date or price basis does not match")
        executions = []
        seen = set()
        for raw in node.get("trends") or []:
            fields = raw.split(",")
            point_dt = datetime.strptime(fields[0], "%Y-%m-%d %H:%M").replace(tzinfo=_CHINA_TZ)
            if point_dt.date() != day:
                raise ValueError("mixed trading dates")
            if not "09:26" <= point_dt.strftime("%H:%M") <= "09:29":
                continue
            if point_dt > now_dt or point_dt > stamp or point_dt in seen:
                raise ValueError("future or duplicate pre-open point")
            seen.add(point_dt)
            prices = [float(value) for value in fields[1:5]]
            lots, money = float(fields[5]), float(fields[6])
            if not all(math.isfinite(value) for value in prices + [lots, money]) or min(lots, money) < 0:
                raise ValueError("invalid auction observation")
            if lots == money == 0:
                continue
            if (lots <= 0 or money <= 0 or any(round(value, 2) != round(opening, 2) for value in prices)
                    or abs(money / opening - lots * 100) > 100.01):
                raise ValueError("auction price or volume units do not match")
            executions.append(money)
        # More than one positive bucket has ambiguous incremental/cumulative semantics.
        if len(executions) == 1:
            amount = executions[0]
    except (RuntimeError, requests.RequestException):
        with _AUCTION_LOCK:
            _AUCTION_TRENDS_FAIL_STREAK += 1
            if _AUCTION_TRENDS_FAIL_STREAK >= 3:
                _AUCTION_TRENDS_OFFLINE_UNTIL = time.monotonic() + 15
    except (ValueError, TypeError, KeyError, IndexError, AttributeError, OSError, OverflowError):
        pass
    with _AUCTION_LOCK:
        _AUCTION_AMOUNT_CACHE[key] = (time.monotonic(), amount)
        _AUCTION_AMOUNT_CACHE.move_to_end(key)
        while len(_AUCTION_AMOUNT_CACHE) > 2048:
            _AUCTION_AMOUNT_CACHE.popitem(last=False)
    return amount


def fetch_tencent_auction_amount(code, trade_date, opening, previous_close):
    """Bind the native opening-trade amount to a dated, stable first trade page."""
    now_dt = datetime.now(_CHINA_TZ)
    try:
        day = datetime.strptime(trade_date, "%Y-%m-%d").date()
        opening, previous_close = float(opening), float(previous_close)
        if (not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", code) or day > now_dt.date()
                or not all(math.isfinite(x) and x > 0 for x in (opening, previous_close))
                or day == now_dt.date() and now_dt.strftime("%H:%M") < "09:25"):
            return None
    except (TypeError, ValueError):
        return None
    key = ("trades_0925", code, trade_date, opening, previous_close)
    with _AUCTION_LOCK:
        cached = _AUCTION_AMOUNT_CACHE.get(key)
        if cached and (cached[1] is not None or time.monotonic() - cached[0] < 30):
            _AUCTION_AMOUNT_CACHE.move_to_end(key)
            return cached[1]
    symbol = code.replace(".", "")
    amount = None
    try:
        def _read(action):
            params = {"appn": "detail", "action": action, "c": symbol}
            if action == "data":
                params["p"] = 0
            response = _http_session().get("https://stock.gtimg.cn/data/index.php", params=params,
                headers={"Referer": "https://gu.qq.com/"}, timeout=2)
            response.raise_for_status()
            variable = "time" if action == "timeline" else "data"
            match = re.fullmatch(r"\s*(?:var\s+)?v_detail_" + variable + "_" + symbol
                + r"\s*=\s*(\[.*\])\s*;?\s*", response.text, re.S)
            if match is None:
                raise ValueError("trade response belongs to another symbol")
            value = json.loads(match.group(1))
            if not isinstance(value, list) or len(value) != 2 or not isinstance(value[1], str):
                raise ValueError("invalid trade response")
            return value

        def _timeline():
            value = _read("timeline")
            if type(value[0]) is not int or str(value[0]) != day.strftime("%Y%m%d"):
                raise ValueError("trade date does not match")
            bounds = value[1].split("|", 1)[0].split("~")
            if len(bounds) != 2:
                raise ValueError("missing first-page time range")
            return bounds

        bounds = _timeline()
        page = _read("data")
        if type(page[0]) is not int or page[0] != 0:
            raise ValueError("not the first trade page")
        trades = [row.split("/") for row in page[1].split("|")]
        if (not trades or any(len(row) != 7 for row in trades)
                or bounds[1] != trades[-1][1]
                # The source may label the auction page 09:25:00 but publish its first trade at 09:25:01.
                or not (bounds[0] == trades[0][1] or (bounds[0], trades[0][1]) == ("09:25:00", "09:25:01"))
                or _timeline() != bounds):
            raise ValueError("first trade page changed during capture")
        previous_time = ""
        executions = []
        for index, row in enumerate(trades):
            stamp = datetime.strptime(f"{trade_date} {row[1]}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=_CHINA_TZ)
            if (row[0] != str(index) or stamp.strftime("%H:%M:%S") != row[1]
                    or row[1] < previous_time or stamp > now_dt):
                raise ValueError("unordered or future trade page")
            previous_time = row[1]
            if row[1] >= "09:30:00":
                continue
            price, lots, money = float(row[2]), float(row[4]), float(row[5])
            if (not "09:25:00" <= row[1] < "09:26:00"
                    or not all(math.isfinite(x) and x > 0 for x in (price, lots, money))
                    or not lots.is_integer() or round(price, 2) != round(opening, 2)
                    or abs(money / price - lots * 100) >= 100):
                raise ValueError("opening trade price or volume units do not match")
            executions.append(money)
        # Multiple pre-open aggregates have unproven semantics; do not guess or sum them.
        if len(executions) == 1:
            amount = executions[0]
    except (requests.RequestException, ValueError, TypeError, KeyError, IndexError, AttributeError, OverflowError):
        pass
    with _AUCTION_LOCK:
        _AUCTION_AMOUNT_CACHE[key] = (time.monotonic(), amount)
        _AUCTION_AMOUNT_CACHE.move_to_end(key)
        while len(_AUCTION_AMOUNT_CACHE) > 2048:
            _AUCTION_AMOUNT_CACHE.popitem(last=False)
    return amount


def _calc_auction_score(
    *, open_pct, is_20cm, auc_amt_wan, auc_ratio, pattern,
    in_hot_dual=False, in_hot_single=False, sector_cnt=1, gain_5d=None,
):
    """透明 5 维竞价强度分（1~99）：爆量比(35) + 竞价额(20) + 高开甜点(15) + 形态(15) + 板块人气共振(15) - 高位防追(12)。"""
    # 1. 竞价额占昨日全天成交额比例（5% -> 20% 映射 8..35 分）
    s_ratio = 35.0 * max(0.0, min(1.0, float(auc_ratio) / 18.0))
    # 2. 竞价绝对成交额（1500万 -> 1亿）
    s_amt = 20.0 * max(0.0, min(1.0, float(auc_amt_wan) / 10000.0))
    # 3. 高开甜点度（主板 2.5%~5.0%、双创 3.5%~8.0% 得分最高，过低/过高略减）
    sweet_lo, sweet_hi = (3.0, 8.0) if is_20cm else (2.2, 5.2)
    op = float(open_pct)
    if sweet_lo <= op <= sweet_hi:
        s_gap = 15.0
    elif op < sweet_lo:
        s_gap = 15.0 * max(0.3, op / sweet_lo)
    else:
        s_gap = 15.0 * max(0.35, 1.0 - (op - sweet_hi) / (5.0 if is_20cm else 3.5))
    # 4. 昨日结构与竞价形态
    s_pat = 15.0 if pattern == "弱转强" else (11.0 if pattern == "爆量抢筹" else 7.0)
    # 5. 人气与板块共振
    s_hot = 9.0 if in_hot_dual else (5.0 if in_hot_single else 0.0)
    s_sec = 6.0 if sector_cnt >= 3 else (3.0 if sector_cnt == 2 else 0.0)
    s_res = min(15.0, s_hot + s_sec)
    # 6. 近 5 日涨幅过高防追高扣分
    pen = 12.0 if (gain_5d is not None and float(gain_5d) >= 30.0) else 0.0

    total = max(1, min(99, int(round(s_ratio + s_amt + s_gap + s_pat + s_res - pen))))
    pen_txt = f" - 高位{int(pen)}" if pen > 0 else ""
    detail = f"爆量{round(s_ratio)} + 金额{round(s_amt)} + 高开{round(s_gap)} + 形态{round(s_pat)} + 共振{round(s_res)}{pen_txt} = {total}"
    return total, detail


def _classify_auction_pattern(prev_row, open_pct, auc_amt_wan, auc_ratio, min_amt_wan):
    """按昨日 K 线强弱与今日竞价量能划分精确竞价形态。"""
    prev_pct = prev_row.get("pctChg") if prev_row.get("pctChg_available") is not False else None
    prev_open = float(prev_row.get("open") or 0.0)
    prev_high = float(prev_row.get("high") or 0.0)
    prev_close = float(prev_row.get("close") or 0.0)
    upper_shadow = ((prev_high - prev_close) / prev_close) if prev_close > 0 else 0.0
    weak_prev = ((prev_pct is not None and prev_pct <= 1.5)
                 or (prev_open > 0 and prev_close < prev_open) or upper_shadow >= 0.03)
    if weak_prev and open_pct >= 2.0 and auc_ratio >= 6.0:
        return "弱转强"
    if auc_ratio >= 10.0 and auc_amt_wan >= max(2500.0, float(min_amt_wan) * 1.5):
        return "爆量抢筹"
    return "高开强攻"


def _auto_auction_thresholds(samples):
    """Use verified candidate medians, bounded by the existing screening ranges."""
    values = [(amount / 10000, float(Decimal(str(amount)) * 100 / Decimal(str(previous))))
              for amount, previous in samples
              if amount is not None and math.isfinite(amount) and amount > 0
              and math.isfinite(previous) and previous > 0]
    # ponytail: fewer than five samples use defaults; calibrate bounds after historical validation.
    if len(values) < 5:
        return 1000, 5.0
    return (max(1000, min(3000, math.floor(median(v[0] for v in values)))),
            max(5.0, min(10.0, math.floor(median(v[1] for v in values) * 10) / 10)))


def scan_call_auction(min_amt_wan=1500, min_ratio_pct=5.0, exclude_st=True, exclude_gem=False, force=False,
                      *, auto_filter=False):
    """09:25 集合竞价选股引擎：
    - 09:25~09:29：优先读取当前竞价快照金额，并冻结落库 auction_log。
    - 09:15~09:24：撮合前挂单仍可撤单，拒绝输出失真数据并明确提示待 09:25 锁定。
    - 缺失时：仅对高开预筛候选补取带真实日期的09:26~09:29盘前成交额，拒绝09:30估算。
    - 09:30 之后/盘后：复用可信台账与可核验的盘前成交记录，并明确缺失覆盖。
    """
    min_amt_wan = max(100, min(50000, int(min_amt_wan)))
    min_ratio_pct = max(1.0, min(50.0, float(min_ratio_pct)))
    exclude_st = bool(exclude_st)
    exclude_gem = bool(exclude_gem)
    cache_key = (auto_filter, min_amt_wan, min_ratio_pct, exclude_st, exclude_gem, _market_phase(datetime.now(_CHINA_TZ)))

    now_mono = time.monotonic()
    if not force:
        with _AUCTION_LOCK:
            cached = _AUCTION_CACHE.get(cache_key)
            if cached is not None and (now_mono - cached[0]) < _AUCTION_TTL:
                return cached[1]

    universe = db.cache_universe_load()
    valid_codes = [c for c, _ in universe if re.fullmatch(r"(?:sh|sz)\.\d{6}", c) and c != "sh.000001"]
    if not valid_codes:
        return {
            "mode": "empty", "trade_date": "", "prev_date": "", "snap_time": "",
            "notice": "本地股票列表为空，请先在「数据缓存」同步行情后再使用竞价选股。",
            "scanned": 0, "items": [], "sectors": [],
        }

    snaps = _fetch_tencent_snapshots(valid_codes, progress=None)
    if not snaps:
        return {
            "mode": "error", "trade_date": "", "prev_date": "", "snap_time": "",
            "notice": "暂无法获取实时行情快照，请检查网络连接后重试。",
            "scanned": 0, "items": [], "sectors": [],
        }

    # 从活跃非退市标的中确定精确最新交易日与当前快照时刻
    active_dates = {}
    hhmm_counts = {}
    for s in snaps.values():
        if s.get("is_delisted") or float(s.get("open") or 0.0) <= 0:
            continue
        d_s = s.get("date") or ""
        if d_s:
            active_dates[d_s] = active_dates.get(d_s, 0) + 1
    if not active_dates:
        return {
            "mode": "empty", "trade_date": "", "prev_date": "", "snap_time": "",
            "notice": "暂未获取到有效开盘快照。",
            "scanned": 0, "items": [], "sectors": [],
        }
    trade_date = max(active_dates.items(), key=lambda kv: kv[1])[0]
    for s in snaps.values():
        if s.get("date") == trade_date and not s.get("is_delisted"):
            qts = str(s.get("quote_ts") or "")
            if len(qts) >= 12:
                hm = qts[8:12]
                hhmm_counts[hm] = hhmm_counts.get(hm, 0) + 1
    snap_hhmm = max(hhmm_counts.items(), key=lambda kv: kv[1])[0] if hhmm_counts else "1500"
    snap_time_str = f"{snap_hhmm[:2]}:{snap_hhmm[2:]}" if len(snap_hhmm) == 4 else ""

    # 09:15~09:24 为撮合前阶段，09:20 前可撤单，此时拒绝产出失真榜单
    if "0915" <= snap_hhmm < "0925":
        return {
            "mode": "pre_match",
            "trade_date": trade_date,
            "prev_date": "",
            "snap_time": snap_time_str,
            "notice": f"当前处于集合竞价撮合前（{snap_time_str}），挂单尚未锁定（09:20 前可撤单），请待 09:25:00 后点击「立即扫描」。",
            "scanned": len(snaps),
            "items": [],
            "sectors": [],
        }

    now_dt = _quote_now()
    capture_auction_observations(snaps, now_dt)
    expected_prev = _live_history_day(snaps, now_dt)
    prev_date, prev_map = db.prev_day_summary(trade_date)
    if not expected_prev or prev_date != expected_prev or not prev_map:
        notice = (f"无法独立核验 {trade_date} 的前一交易日，暂不计算竞价昨额比，请稍后重试。"
            if not expected_prev else
            f"{trade_date} 的前一交易日为 {expected_prev}，本地昨日日线尚未对齐（当前 {prev_date or '无数据'}），无法计算竞价昨额比，请先在「数据缓存」执行增量同步。")
        return {
            "mode": "no_history",
            "trade_date": trade_date,
            "prev_date": prev_date or "",
            "expected_prev_date": expected_prev,
            "snap_time": snap_time_str,
            "notice": notice,
            "scanned": len(snaps),
            "items": [],
            "sectors": [],
        }

    is_live_auction = (trade_date == now_dt.date().isoformat()
        and "0925" <= now_dt.strftime("%H%M") < "0930" and "0925" <= snap_hhmm < "0930")

    # 读取双榜人气热榜（若缓存未热且耗时可控，静默尝试拉取一次以便标记人气共振）
    try:
        hot_dual_codes, hot_single_codes = _verified_hot_code_sets(fetch_hot_ranks(force=False), trade_date)
    except Exception:
        hot_dual_codes, hot_single_codes = set(), set()

    # 第一步：全市场甜点高开 + 昨日流动性过滤（严格排除 ST、一字封板、僵尸股）
    candidates = []
    for code, snap in snaps.items():
        if (snap.get("is_delisted") or snap.get("status") in ("D", "S")
                or snap.get("code", code) != code or snap.get("date") != trade_date):
            continue
        name = (snap.get("name") or "").strip() or code
        is_st = "ST" in name.upper()
        if exclude_st and is_st:
            continue
        is_20cm = code.startswith(("sh.688", "sh.689", "sz.300", "sz.301", "sz.302"))
        if exclude_gem and is_20cm:
            continue
        prev_row = prev_map.get(code)
        if not prev_row or not math.isfinite(prev_row["amount"]) or prev_row["amount"] < 5e7:
            continue  # 昨日全天成交额不足 5000 万的冷门股不纳入竞价抢筹
        op = float(snap.get("open") or 0.0)
        pc = float(snap.get("prev_close") or 0.0)
        if op <= 0 or pc <= 0:
            continue
        lim_up = _calc_limit_up(code, name, snap)
        if lim_up > 0 and op >= lim_up - 0.001:
            continue  # 竞价直接一字涨停买不进，排除
        open_pct = float((Decimal(str(op)) / Decimal(str(pc)) - 1) * 100)
        gap_lo, gap_hi = (2.0, 10.5) if is_20cm else ((1.0, 3.5) if is_st else (1.5, 6.5))
        if not (gap_lo <= open_pct <= gap_hi):
            continue
        candidates.append((code, name, is_20cm, snap, prev_row, op, pc, open_pct))

    # A dated pre-open execution can recover missing observations without using 09:30 data.
    exact_auc_amt = {}
    snapshot_codes, trends_codes, ticks_codes, log_codes = set(), set(), set(), set()
    for code, observation in db.auction_observations_load(trade_date).items():
        try:
            snap = snaps.get(code) or {}
            amount = float(observation["amount"])
            stamp = _quote_stamp(observation["quote_ts"])
            if (stamp is not None and stamp.date().isoformat() == trade_date
                    and "09:25" <= stamp.strftime("%H:%M") < "09:30" and stamp <= now_dt
                    and snap.get("date") == trade_date and math.isfinite(amount) and amount > 0
                    and all(math.isfinite(float(observation[key])) and float(observation[key]) > 0
                            and round(float(observation[key]), 2) == round(float(snap[key]), 2)
                            for key in ("open", "prev_close"))):
                exact_auc_amt[code] = amount
                snapshot_codes.add(code)
        except (KeyError, TypeError, ValueError):
            continue
    for code, amount in db.auction_log_verified_amounts(trade_date, snapshots=snaps).items():
        if code not in exact_auc_amt:
            exact_auc_amt[code] = amount
            log_codes.add(code)
    missing = [item for item in candidates if item[0] not in exact_auc_amt]
    if missing and hithink.is_available():
        try:
            ht_auc = hithink.fetch_auction_amounts_batch(
                [(item[0], item[5], item[6]) for item in missing],
                trade_date,
            )
            for code, amount in ht_auc.items():
                exact_auc_amt[code] = amount
                trends_codes.add(code)
            missing = [item for item in missing if item[0] not in exact_auc_amt]
        except Exception:
            pass
    if missing:
        def _recover_auction(item):
            amount = fetch_auction_amount(item[0], trade_date, item[5], item[6])
            if amount is not None:
                return item[0], amount, "trends_0925"
            return item[0], fetch_tencent_auction_amount(item[0], trade_date, item[5], item[6]), "trades_0925"

        # Limit requests to prefiltered candidates; cache raw amounts across filter changes.
        with ThreadPoolExecutor(max_workers=4) as pool:
            for code, amount, source in pool.map(_recover_auction, missing):
                if amount is not None:
                    exact_auc_amt[code] = amount
                    (trends_codes if source == "trends_0925" else ticks_codes).add(code)
    verified_codes = {item[0] for item in candidates if item[0] in exact_auc_amt}
    snapshot_codes.intersection_update(verified_codes)
    log_codes.intersection_update(verified_codes)
    verified_count = len(verified_codes)
    missing_count = len(candidates) - verified_count

    if auto_filter:
        min_amt_wan, min_ratio_pct = _auto_auction_thresholds(
            (exact_auc_amt.get(item[0]), item[4]["amount"]) for item in candidates)

    # 第三步：按精确竞价金额与昨额占比过滤，补齐所属行业板块并统计板块共振
    matched = []
    min_amt_yuan = float(min_amt_wan) * 10000.0
    for code, name, is_20cm, snap, prev_row, op, pc, open_pct in candidates:
        auc_amt = exact_auc_amt.get(code)
        if not auc_amt or not math.isfinite(auc_amt) or auc_amt < min_amt_yuan:
            continue
        auc_ratio = float(Decimal(str(auc_amt)) * 100 / Decimal(str(prev_row["amount"])))
        if auc_ratio < min_ratio_pct:
            continue
        auc_amt_wan = auc_amt / 10000.0  # Preserve the observed amount; only the UI rounds it.
        pattern = _classify_auction_pattern(prev_row, open_pct, auc_amt_wan, auc_ratio, min_amt_wan)
        meta = _snapshot_quote_metadata(snap, trade_date, now=now_dt)
        valid_quote = meta["quote_status"] in ("live", "snapshot")
        cl = float(snap["close"]) if valid_quote else None
        day_pct = float(snap["pctChg"]) if valid_quote else None
        vs_open = (cl / op - 1.0) * 100.0 if valid_quote else None
        exact_limit = None if snap.get("no_price_limit") else _num_or_none(snap.get("limit_up"), 2)
        if not exact_limit or exact_limit <= pc or (valid_quote and cl > exact_limit + .001):
            exact_limit = None
        is_lim_up = abs(cl - exact_limit) <= .001 if valid_quote and exact_limit else None
        matched.append({
            "code": code,
            "name": name,
            "is_20cm": is_20cm,
            "open": round(op, 2),
            "prev_close": round(pc, 2),
            "open_pct": round(open_pct, 2),
            "auc_amt_wan": auc_amt_wan,
            "prev_amt_yi": round(prev_row["amount"] / 1e8, 2),
            "auc_ratio": round(auc_ratio, 2),
            "prev_pct": _num_or_none(prev_row.get("pctChg")) if prev_row.get("pctChg_available") is not False else None,
            "gain_5d": prev_row.get("gain_5d"),
            "pattern": pattern,
            "hot_dual": code in hot_dual_codes,
            "hot_single": code in hot_single_codes,
            "close": round(cl, 2) if valid_quote else None,
            "pctChg": round(day_pct, 2) if valid_quote else None,
            "limit_up": exact_limit,
            "vs_open_pct": round(vs_open, 2) if vs_open is not None else None,
            "is_limit_up": is_lim_up,
        })

    # 读取/按需补齐命中标的的一级行业板块（优先本地 SQLite 缓存，最多补拉 20 只未缓存标的）
    matched_codes = [m["code"] for m in matched]
    ind_map = db.stock_profile_industries_map(matched_codes)
    missing_ind = [c for c in matched_codes if c not in ind_map][:20]
    if missing_ind:
        def _fill_ind(c):
            prof = fetch_stock_profile(c, force=False)
            return c, (prof.get("industries") or []) if prof.get("available") else []

        for c, inds in _IO_POOL.map(_fill_ind, missing_ind):
            if inds:
                ind_map[c] = inds

    sector_counts = {}
    for m in matched:
        inds = ind_map.get(m["code"]) or []
        sec = inds[1] if len(inds) >= 2 else (inds[0] if inds else "")
        m["sector"] = sec
        if sec:
            sector_counts[sec] = sector_counts.get(sec, 0) + 1

    # 第四步：计算 5 维透明竞价强度分并排序
    for m in matched:
        sec_cnt = sector_counts.get(m["sector"], 1) if m["sector"] else 1
        sc, det = _calc_auction_score(
            open_pct=m["open_pct"],
            is_20cm=m["is_20cm"],
            auc_amt_wan=m["auc_amt_wan"],
            auc_ratio=m["auc_ratio"],
            pattern=m["pattern"],
            in_hot_dual=m["hot_dual"],
            in_hot_single=m["hot_single"],
            sector_cnt=sec_cnt,
            gain_5d=m["gain_5d"],
        )
        m["sector_cnt"] = sec_cnt
        m["auc_score"] = sc
        m["score_detail"] = det

    matched.sort(key=lambda x: (x["auc_score"], x["auc_ratio"], x["auc_amt_wan"]), reverse=True)
    top_items = matched[:60]

    # Freeze proven auction observations; later quotes may only update their performance.
    try:
        snapshot_items = [item for item in top_items[:50] if item["code"] in snapshot_codes]
        trends_items = [item for item in top_items[:50] if item["code"] in trends_codes]
        ticks_items = [item for item in top_items[:50] if item["code"] in ticks_codes]
        if snapshot_items:
            db.auction_log_save(trade_date, snapshot_items, source="snapshot_0925")
        if trends_items:
            db.auction_log_save(trade_date, trends_items, source="trends_0925")
        if ticks_items:
            db.auction_log_save(trade_date, ticks_items, source="trades_0925")
        if trade_date < now_dt.date().isoformat() or now_dt.hour >= 15:
            close_updates = []
            for code in db.auction_log_day_codes(trade_date):
                sn = snaps.get(code)
                if (not sn or sn.get("code", code) != code or sn.get("status") in ("S", "D")
                        or not _closed_snapshot(sn, trade_date)
                        or _snapshot_quote_metadata(sn, trade_date, now=now_dt)["quote_status"] != "snapshot"):
                    continue
                cl_v = round(float(sn["close"]), 2)
                lu = None if sn.get("no_price_limit") else _num_or_none(sn.get("limit_up"), 2)
                close_updates.append((cl_v, float(sn["pctChg"]), sn["quote_ts"], lu, code,
                                      sn.get("open"), sn["prev_close"]))
            db.auction_log_update_close(trade_date, close_updates)
    except (sqlite3.Error, ValueError, OSError):
        ledger_failed = True
    else:
        ledger_failed = False

    sectors_summary = [
        {"sector": sec, "count": cnt}
        for sec, cnt in sorted(sector_counts.items(), key=lambda kv: (-kv[1], kv[0]))
        if cnt >= 2
    ][:8]

    if is_live_auction:
        mode = "live_auction"
        notice = f"09:25 真实竞价已锁定（{trade_date} {snap_time_str} · 对比昨日 {prev_date} 全天成交额）· 命中 {len(top_items)} 只"
    else:
        mode = "post_open_exact"
        notice = (f"使用 {trade_date} 可验证的真实竞价成交额（对比昨日 {prev_date}）· 命中 {len(top_items)} 只"
            if verified_count else "暂未取得可验证的09:25竞价数据；不会使用09:30分钟估算，请稍后重试。")
    if not candidates:
        notice = "当前没有符合高开及昨日流动性条件的候选股票。"
    elif missing_count:
        notice += f" · {missing_count}/{len(candidates)} 只候选竞价数据暂不可用，当前结果不完整。"

    if ledger_failed:
        notice += " · 竞价台账写入失败，本次复盘记录可能不完整。"
    if auto_filter and verified_count:
        notice = "已自动筛选 · " + notice
    sources = [source for source, codes in (("snapshot_0925", snapshot_codes), ("trends_0925", trends_codes),
        ("trades_0925", ticks_codes), ("verified_auction_log", log_codes)) if codes]
    res = {
        "mode": mode,
        "trade_date": trade_date,
        "prev_date": prev_date,
        "snap_time": snap_time_str,
        "notice": notice,
        "auction_source": sources[0] if len(sources) == 1 else "mixed" if sources else "unavailable",
        "auction_sources": sources,
        "source_missing": bool(missing_count),
        "auction_candidates": len(candidates),
        "auction_verified": verified_count,
        "auction_missing": missing_count,
        "filters": {"automatic": auto_filter, "min_amt_wan": min_amt_wan, "min_ratio_pct": min_ratio_pct},
        "scanned": len(snaps),
        "items": top_items,
        "sectors": sectors_summary,
    }
    with _AUCTION_LOCK:
        _AUCTION_CACHE[cache_key] = (time.monotonic(), res)
        _AUCTION_CACHE.move_to_end(cache_key)
        while len(_AUCTION_CACHE) > 32:
            _AUCTION_CACHE.popitem(last=False)
    return res


_LEADERS_LOCK = threading.Lock()
_LEADERS_CACHE = {}  # days -> (mono, payload, market phase)
_ZT_DAY_CACHE = {}   # requested yyyymmdd -> (monotonic, complete historical pool)
_LEADERS_TTL = 20.0
_ZT_POOL_URL = "https://push2ex.eastmoney.com/getTopicZTPool"
_ZB_POOL_URL = "https://push2ex.eastmoney.com/getTopicZBPool"
_DT_POOL_URL = "https://push2ex.eastmoney.com/getTopicDTPool"
_SENTIMENT_POOL_CACHE = {}
_TREND_MIDCAP_CACHE = {}  # day_iso -> (monotonic, market phase, snapshots)


def _fetch_sentiment_pools(day_s, today_s, force=False):
    """Fetch verified broken limit-up (炸板) and limit-down (跌停) counts for `day_s`."""
    if not re.fullmatch(r"\d{8}", str(day_s or "")) or day_s > today_s:
        return {"zb_count": None, "dt_count": None}
    ttl = 21600 if day_s < today_s else _LEADERS_TTL
    with _LEADERS_LOCK:
        cached = _SENTIMENT_POOL_CACHE.get(day_s)
        if not force and cached and time.monotonic() - cached[0] < ttl:
            return dict(cached[1])
        _SENTIMENT_POOL_CACHE.pop(day_s, None)

    def _count(url, sort):
        try:
            payload = _urllib_json(url, {
                "ut": _CCA_UT, "dpt": "wz.ztzt", "Pageindex": "0",
                "pagesize": "1", "sort": sort, "date": day_s,
            }, "https://quote.eastmoney.com/", timeout=3.0)
            if not isinstance(payload, dict) or payload.get("rc") != 0:
                return None
            node = payload.get("data")
            if not isinstance(node, dict):
                return None
            qdate = str(node.get("qdate") or "")
            if qdate and qdate != day_s:
                return None
            tc = node.get("tc")
            if isinstance(tc, bool) or not isinstance(tc, int) or not 0 <= tc <= 10000:
                return None
            return tc
        except (OSError, ValueError, TypeError, requests.RequestException):
            return None

    # 优先走同花顺官方炸板池/跌停池（各 1 次 size=1 轻请求），缺失项或额度耗尽自动走东财兜底
    ht_zb = ht_dt = None
    if hithink.is_available():
        try:
            ht_sent = hithink.fetch_sentiment_counts(day_s)
            if isinstance(ht_sent, dict):
                ht_zb = ht_sent.get("zb_count")
                ht_dt = ht_sent.get("dt_count")
        except Exception:
            ht_zb = ht_dt = None
    if ht_zb is not None and ht_dt is not None:
        out = {"zb_count": ht_zb, "dt_count": ht_dt}
        with _LEADERS_LOCK:
            _SENTIMENT_POOL_CACHE[day_s] = (time.monotonic(), dict(out))
            while len(_SENTIMENT_POOL_CACHE) > 25:
                _SENTIMENT_POOL_CACHE.pop(next(iter(_SENTIMENT_POOL_CACHE)))
        return out

    # Dedicated 2-worker pool avoids nested submission into _IO_POOL (which can starve/deadlock when 10-day leaders runs).
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_zb = None if ht_zb is not None else pool.submit(_count, _ZB_POOL_URL, "fbt:asc")
        f_dt = None if ht_dt is not None else pool.submit(_count, _DT_POOL_URL, "fund:asc")
        try:
            zb_cnt = ht_zb if f_zb is None else f_zb.result(timeout=3.2)
        except Exception:
            zb_cnt = ht_zb
        try:
            dt_cnt = ht_dt if f_dt is None else f_dt.result(timeout=3.2)
        except Exception:
            dt_cnt = ht_dt
    out = {"zb_count": zb_cnt, "dt_count": dt_cnt}
    if out["zb_count"] is not None or out["dt_count"] is not None:
        with _LEADERS_LOCK:
            _SENTIMENT_POOL_CACHE[day_s] = (time.monotonic(), dict(out))
            while len(_SENTIMENT_POOL_CACHE) > 25:
                _SENTIMENT_POOL_CACHE.pop(next(iter(_SENTIMENT_POOL_CACHE)))
    return out


def _turnover_health(turn):
    """Classify turnover into A-share relay bands: <5% 偏缩量, 5%–30% 健康换手, >30% 过热高换."""
    if turn is None or isinstance(turn, bool) or not math.isfinite(float(turn)) or float(turn) <= 0:
        return "unknown", ""
    val = float(turn)
    if val < 5.0:
        return "low", "偏缩量"
    if val <= 30.0:
        return "healthy", "健康换手"
    return "hot", "过热高换"


def _compute_sentiment(result, pools, sessions, active, sentiment_counts):
    """Compute verified sentiment cycle metrics (炸板率/跌停/连板晋级率)."""
    zt_count = len(active)
    max_lbc = max((it["current_lbc"] for it in active), default=0)
    zb_count = (sentiment_counts or {}).get("zb_count")
    dt_count = (sentiment_counts or {}).get("dt_count")
    zb_rate = (
        round(100.0 * zb_count / (zt_count + zb_count), 1)
        if zb_count is not None and (zt_count + zb_count) > 0
        else (0.0 if zb_count == 0 else None)
    )

    promo_overall = promo_1to2 = promo_2to3 = promo_high = None
    if len(sessions) >= 2 and sessions[0] in pools and sessions[1] in pools:
        prev_parsed = {}
        for raw in pools[sessions[1]]:
            it = _parse_zt_row(raw, set(), {})
            if it:
                prev_parsed[it["code"]] = it["lbc"]
        active_lbc = {it["code"]: it["current_lbc"] for it in active}

        def _tier(pred):
            base = [c for c, lbc in prev_parsed.items() if pred(lbc)]
            if not base:
                return None
            hit = sum(1 for c in base if active_lbc.get(c) == prev_parsed[c] + 1)
            return {"from": len(base), "to": hit, "rate": round(100.0 * hit / len(base), 1)}

        promo_overall = _tier(lambda lbc: lbc >= 1)
        promo_1to2 = _tier(lambda lbc: lbc == 1)
        promo_2to3 = _tier(lambda lbc: lbc == 2)
        promo_high = _tier(lambda lbc: lbc >= 3)

    if not result.get("complete"):
        phase, tone = "样本待核验", "muted"
    elif (dt_count is not None and dt_count >= 25) or (zt_count < 25 and max_lbc <= 2):
        phase, tone = "冰点防御", "down"
    elif (zb_rate is not None and zb_rate >= 42.0) or (dt_count is not None and dt_count >= 12):
        phase, tone = "分歧加剧", "warn"
    elif zt_count >= 75 and max_lbc >= 5 and (zb_rate is None or zb_rate < 30.0):
        phase, tone = "高潮防分化", "up"
    elif zt_count >= 45 and max_lbc >= 3:
        phase, tone = "活跃发酵", "up"
    else:
        phase, tone = "结构修复", "flat"

    result["sentiment"] = {
        "phase": phase,
        "phase_tone": tone,
        "zt_count": zt_count,
        "zb_count": zb_count,
        "zb_rate": zb_rate,
        "dt_count": dt_count,
        "max_lbc": max_lbc,
        "promo_overall": promo_overall,
        "promo_1to2": promo_1to2,
        "promo_2to3": promo_2to3,
        "promo_high": promo_high,
        "notice": "基于核验涨停/炸板/跌停池及相邻日连板晋级率的数值观察，非买卖指令。",
    }


def _attach_board_ladder(result, active):
    by_board = {}
    first_board_cnt = 0
    for it in active:
        lbc = int(it.get("current_lbc") or 0)
        if lbc <= 1:
            first_board_cnt += 1
            continue
        th_key, th_label = _turnover_health(it.get("turn"))
        tags = it.get("theme_tags") or []
        by_board.setdefault(lbc, []).append({
            "code": it["code"],
            "name": it["name"],
            "sector": it.get("sector") or "",
            "theme": tags[0] if tags else (it.get("sector") or ""),
            "current_lbc": lbc,
            "board_type": it.get("board_type") or "",
            "turn": it.get("turn"),
            "turn_health": th_key,
            "turn_health_label": th_label,
            "amt_yi": it.get("amt_yi"),
            "first_seal": it.get("first_seal") or "",
            "role_tags": list(it.get("role_tags") or []),
        })
    rungs = []
    for boards in sorted(by_board, reverse=True):
        stocks = sorted(by_board[boards], key=lambda x: (x["first_seal"] or "99:99:99", -(x["amt_yi"] or 0.0), x["code"]))
        rungs.append({"boards": boards, "count": len(stocks), "stocks": stocks})
    result["board_ladder"] = {
        "rungs": rungs,
        "multi_board_total": sum(r["count"] for r in rungs),
        "first_board_count": first_board_cnt,
    }


def _prior_ma5(conn, codes, day_iso, expected_previous=None):
    """Only five complete market sessions before the signal may establish MA5."""
    days = [r[0] for r in conn.execute(
        "SELECT DISTINCT date FROM daily WHERE date < ? ORDER BY date DESC LIMIT 5", (day_iso,))]
    if not codes or len(days) != 5 or (expected_previous and days[0] != expected_previous):
        return {}
    if (datetime.fromisoformat(day_iso) - datetime.fromisoformat(days[0])).days > 7 and not expected_previous:
        return {}
    codes_sql = ",".join("?" for _ in codes)
    return dict(conn.execute(
        f"SELECT code, AVG(close) FROM daily WHERE code IN ({codes_sql}) AND date IN (?,?,?,?,?) "
        "AND volume > 0 AND close > 0 GROUP BY code HAVING COUNT(*)=5", [*codes, *days]))


def _leader_quotes(codes, day, force):
    """复用雷达刚完成的一轮，缺的代码才分批补查。缓存命中仍须逐股核验报价时间。"""
    now = time.monotonic()
    clock = _quote_now()
    phase = _market_phase(clock)
    cached = _TREND_MIDCAP_CACHE.get(day)
    if not force and cached and cached[1] == phase and now - cached[0] < _LEADERS_TTL:
        snaps = dict(cached[2])
    else:
        snaps = {}
    radar = _RADAR_SINGLETON
    if radar is not None and _is_radar_trading_time():
        with radar._lock:
            latest = radar._last_quotes if radar._enabled and now - radar._quotes_at <= 3 else {}
        # 整轮刚结束不代表每只股票都新鲜；盘中过期的单股交给下方批量补查。
        cutoff = (clock - timedelta(seconds=45)).strftime('%Y%m%d%H%M%S') if phase[1] in (3, 5) else ''
        for code, q in latest.items():
            stamp = q.get('quote_ts') or ''
            if (code in codes and q.get('date') == day and stamp >= cutoff
                    and (code not in snaps or stamp >= snaps[code]['quote_ts'])):
                snaps[code] = q
        if cutoff and snaps:
            snaps = {c: q for c, q in snaps.items() if q.get('quote_ts', '') >= cutoff}
    missing = sorted(codes - snaps.keys())
    if missing:
        try:
            snaps.update(_fetch_tencent_snapshots(missing, timeout=3, attempts=1, max_pending=6))
        except Exception:
            logging.warning('龙头行情批量核验失败', exc_info=True)
    if len(codes) >= 300 and (force or not cached or cached[1] != phase or now - cached[0] >= _LEADERS_TTL):
        _TREND_MIDCAP_CACHE.clear()
        _TREND_MIDCAP_CACHE[day] = (now, phase, snaps)
    return snaps


def _packed_rows(conn, columns, body, params=()):
    """由 SQLite 一次打包整批结果。逐行取数每行都要重新争抢 GIL，选股线程忙时几百行就要十余秒。"""
    names = [f'c{i}' for i in range(len(columns))]
    fields = ','.join(f'{expr} AS {name}' for expr, name in zip(columns, names))
    row = conn.execute(f"SELECT json_group_array(json_array({','.join(names)})) FROM (SELECT {fields} {body})", params).fetchone()
    return json.loads(row[0])


@lru_cache(maxsize=2)
def _leader_history(db_path, rev, previous):
    # 版本随日线写入变化，收盘回补和除权修正立即失效。缺一个交易日即截断。
    history = {}
    if not previous:
        return history
    dates = {d: i for i, d in enumerate(previous)}
    marks = ','.join('?' for d in dates)
    with db.connect(timeout=3) as conn:
        rows = _packed_rows(conn, ('code', 'date', 'close', 'volume', db.DAILY_AMOUNT_SQL, 'high', 'open'),
                            f'FROM daily WHERE date IN ({marks})', list(dates))
        for c, d, cl, vol, amt, high, op in sorted(rows, key=lambda r: r[1], reverse=True):
            bars = history.setdefault(c, [])
            if len(bars) == dates[d]:
                bars.append((cl, vol, amt, high, op))
    return history


def _leader_universe(day):
    try:
        names = db.cache_universe_load()
        if not names:
            with db.connect(timeout=3) as conn:
                names = conn.execute('SELECT code,NULL FROM daily WHERE date=(SELECT MAX(date) FROM daily WHERE date<=?)',
                                     (day,)).fetchall()
        return {c for c, _ in names if re.fullmatch(r'(?:sh\.(?:60|68)|sz\.(?:00|30))\d{4}', c)}
    except sqlite3.Error:
        return set()


def _leader_industries(conn):
    industries = {}
    for c, raw in _packed_rows(conn, ('code', 'industries_json'), 'FROM stock_profile'):
        try:
            inds = json.loads(raw or '[]')
        except (TypeError, ValueError):
            continue
        if isinstance(inds, list) and inds and isinstance(inds[0], str) and inds[0] != '其他':
            industries[c] = inds[0]
    return industries


def _leader_series(conn, codes, calendar):
    """一次取回候选股在日历范围内的非 ST 日线，供连续性核验复用。"""
    series = {}
    for code, *row in _packed_rows(conn, ('d.code', 'd.date', 'd.close', 'd.high', 'd.pctChg'),
                                   '''FROM json_each(?) j CROSS JOIN daily d ON d.code=j.value
                                      WHERE d.date BETWEEN ? AND ? AND d.volume>0 AND d.isST='0' ''',
                                   (json.dumps(sorted(codes)), calendar[-1], calendar[1])):
        series.setdefault(code, {})[row[0]] = row
    return series


def _leader_sequence(bars, calendar, first, last):
    """由近到远，只取日期连续且相邻收盘价与涨跌幅相符的交易日。"""
    newer = None
    for i in range(first, last + 1):
        day, close, high, pct = bars.get(calendar[i]) or (None, None, None, None)
        if (day != calendar[i] or not ls.positive(close) or not ls.positive(high) or high < close
                or (newer and abs((newer[0] / close - 1) * 100 - newer[1]) > .06)):
            break
        yield i, close, high
        if type(pct) not in (float, int) or not math.isfinite(pct):
            break
        newer = close, pct


def _leader_closes(conn, pairs):
    """按 (代码, 日期) 主键批量读取有成交的收盘价。"""
    rows = _packed_rows(conn, ('d.code', 'd.date', 'd.close'), '''FROM json_each(?) j CROSS JOIN daily d
        ON d.code=json_extract(j.value,'$[0]') AND d.date=json_extract(j.value,'$[1]') WHERE d.volume>0''',
                        (json.dumps(sorted(pairs)),))
    return {(code, day): close for code, day, close in rows}


@lru_cache(maxsize=1)
def _leader_memory(db_path, rev, calendar):
    """按日线版本缓存年度证据；只保留涨停日、行业成交第一和近期成交排名。"""
    start = (date.fromisoformat(calendar[0]) - timedelta(days=365)).isoformat()
    index = {d: i for i, d in enumerate(calendar) if i and d >= start}
    hits, leaders, busy = {}, {}, {}
    with db.connect(timeout=3) as conn:
        conn.execute('BEGIN')
        industries = _leader_industries(conn)
        universe = {r[0] for r in _packed_rows(conn, ('code',), 'FROM stock_names')}
        latest = {r[0] for r in _packed_rows(conn, ('code',), 'FROM daily WHERE date=? AND volume>0', (calendar[1],))}
        if not latest:
            return None
        universe = universe or latest
        total = len(universe)
        # 少数已有档案的股票不能代表全行业；五连板等独立证据仍可使用。
        if len(universe.intersection(industries)) < total * .95:
            industries = {}
        # 顺序读一次，避免按日期反复随机读取百万行。昨收、区间起点按主键取。
        rows = _packed_rows(conn, ('code', 'date', 'close', 'high', 'pctChg', 'isST', db.DAILY_AMOUNT_SQL), '''FROM daily NOT INDEXED
            WHERE (pctChg>=9 OR amount>=1500000000) AND date>=? AND date<? AND volume>0''',
            (start, calendar[0]))
        limit_ups = []
        for code, day, close, high, pct, st, amount in rows:
            i = index.get(day)
            if not i or not ls.positive(close):
                continue
            sector = industries.get(code)
            if sector and ls.positive(amount) and amount >= 15e8:
                key = i, sector
                if key not in leaders or amount > leaders[key][0]:
                    leaders[key] = (amount, [])
                if amount == leaders[key][0]:
                    leaders[key][1].append((code, close, st))
            if (not ls.positive(pct) or pct < 9 or i + 1 >= len(calendar) or high != close
                    or str(st) != '0' or round(close, 2) != close):
                continue
            ratio = _board_limit_ratio(code, trade_date=day)
            if abs(pct - ratio * 100) > 1:
                continue
            limit_ups.append((code, i, close, pct, ratio))
        prior_close = _leader_closes(conn, {(code, calendar[i + 1]) for code, i, *_ in limit_ups})
        for code, i, close, pct, ratio in limit_ups:
            prior = prior_close.get((code, calendar[i + 1]))
            if (ls.positive(prior) and round(prior, 2) == prior
                    and _price_limit(prior, ratio) == close and abs((close / prior - 1) * 100 - pct) <= .06):
                hits.setdefault(code, set()).add(i)
        for day in calendar[1:6]:
            top = _packed_rows(conn, ('code', 'COUNT(*) OVER ()'), f'''FROM daily WHERE date=? AND volume>0
                    AND ({db.DAILY_AMOUNT_SQL})>0 ORDER BY {db.DAILY_AMOUNT_SQL} DESC,code LIMIT 100''', (day,))
            for code, count in top:
                if count >= total * .95:
                    busy[code] = busy.get(code, 0) + 1
        records = {}
        for code, days in hits.items():
            run = 0
            for i in sorted(days, reverse=True):
                run = run + 1 if i + 1 in days else 1
                if run >= 5:
                    records.setdefault(code, []).append((i, run, 0))
        peers = {}
        for code, sector in industries.items():
            peers.setdefault(sector, []).append(code)
        base_close = _leader_closes(conn, {(code, calendar[i + 20]) for (i, _), (_, top) in leaders.items()
                                           if i + 20 < len(calendar) for code, _, st in top if str(st) == '0'})
        series = _leader_series(conn, {code for (i, _), (_, top) in leaders.items() for code, close, _ in top
                                       if ls.positive(base := base_close.get((code, calendar[min(i + 20, len(calendar) - 1)])))
                                       and close >= 1.6 * base}, calendar)
        events = []
        for (i, sector), (_, top) in leaders.items():
            for code, close, st in top:
                if str(st) != '0':
                    continue
                days = hits.get(code, ())
                if all(j in days for j in range(i, i + 5)):
                    continue  # 五板以上已按实际连板高度记录。
                if all(j in days for j in range(i, i + 3)):
                    event = (i, 4 if i + 3 in days else 3, 0)
                elif i + 20 < len(calendar):
                    base = base_close.get((code, calendar[i + 20]))
                    if (not ls.positive(base) or close < 1.6 * base
                            or sum(1 for _ in _leader_sequence(series.get(code, {}), calendar, i, i + 20)) != 21):
                        continue
                    event = (i, 0, round((close / base - 1) * 100, 1))
                else:
                    continue
                # 仅查入围行业。已成交的同业不能缺金额，缺日过多也不认定行业第一。
                events.append((code, sector, event))
        pairs = sorted({(code, calendar[e[0]]) for _, sector, e in events for code in peers[sector]})
        traded = {(code, day): valid for code, day, valid in _packed_rows(
            conn, ('code', 'date', f'({db.DAILY_AMOUNT_SQL})>0'), '''FROM json_each(?) j CROSS JOIN daily
            ON code=json_extract(j.value,'$[0]') AND date=json_extract(j.value,'$[1]') WHERE volume>0''', (json.dumps(pairs),))}
        for code, sector, event in events:
            seen = [traded[key] for c in peers[sector] if (key := (c, calendar[event[0]])) in traded]
            if all(seen) and len(seen) >= 2 and len(seen) >= len(peers[sector]) * .95:
                records.setdefault(code, []).append(event)
        pullbacks = {}
        series = _leader_series(conn, records, calendar)
        for code, events in records.items():
            ages = {i for i, _, _ in events if 5 <= i <= 60}
            if not ages:
                continue
            low, low_day = math.inf, None
            peak = None
            for i, close, high in _leader_sequence(series.get(code, {}), calendar, 1, max(ages)):
                # 倒序读取：低点必须在高点之后，高点不能早于历史入选日。
                if low <= high * .9:
                    peak = (i, low_day)
                if i in ages and peak:
                    pullbacks[code] = (i, *peak)
                    break
                if close < low:
                    low, low_day = close, i
    return records, hits, busy, pullbacks


def _leader_market(day, previous, codes, snaps):
    industries, history = {}, {}
    try:
        history = _leader_history(db.CACHE_DB, db._setting_get('cache_rev', '0'), tuple(previous[:10]))
        with db.connect(timeout=3) as conn:
            industries = _leader_industries(conn)
    except sqlite3.Error:
        logging.warning('龙头市场资料暂不可用', exc_info=True)
    now = _quote_now()
    quotes, inactive = {}, set()
    for code in codes:
        q = snaps.get(code) or {}
        if _inactive_snapshot(code, q, day) or (q.get('code') == code and q.get('date') == day
                and q.get('status') == 'U' and q.get('volume') == q.get('amount') == 0):
            inactive.add(code)
            continue
        if (q.get('code', code) != code or q.get('status') in ('S', 'D', 'U') or not q.get('name')
                or not ls.usable_quote(q)
                or type(q.get('pctChg')) not in (int, float)):
            continue
        meta = _snapshot_quote_metadata(q, day, now)
        if meta['quote_status'] in ('live', 'snapshot'):
            quotes[code] = dict(q, quote_asof=meta['quote_asof'], sector=industries.get(code, ''))
    return dict(history=history, quotes=quotes, inactive=inactive, members={})


def _leader_recent_flow(code, q):
    """复用雷达最近一分钟的外内盘增量；不对单股发起分时请求。"""
    radar = _RADAR_SINGLETON
    if not radar or not q or not _is_radar_trading_time():
        return None
    with radar._lock:
        frames = list(radar._history.get(code, ())) if radar._enabled else []
    stamp = q['quote_ts']
    tick = _radar_seconds(stamp[8:])
    window = [f for f in frames if f[6][:8] == stamp[:8] and f[6] <= stamp and 0 <= tick - f[0] <= 60]
    if len(window) < 3 or window[-1][6] != stamp or tick - window[0][0] < 15:
        return None
    start, end = window[0], window[-1]
    if (end[3] <= start[3] or end[3] != q['amount'] or end[4] != q.get('outer_vol') or end[5] != q.get('inner_vol')
            or any(a[6] >= b[6] or any(b[i] < a[i] for i in (3, 4, 5)) for a, b in zip(window, window[1:]))):
        return None
    return _active_flow(end[4], end[5], start, end[1])[0]


def _leader_theme_members(themes):
    # 库中同一产业可能有多个分支。任一分支超时、缺成分或身份不符，均不据此排中军。
    import review
    if not themes:
        return {}
    members = {}
    remaining = list(themes)
    # 优先走同花顺官方概念/行业成分股，未命中或额度耗尽的题材自动走 review.fetch 兜底
    if hithink.is_available():
        try:
            ht_members = hithink.fetch_theme_members(remaining, ls.family)
            if ht_members:
                members.update(ht_members)
                remaining = [t for t in remaining if t not in members]
        except Exception:
            pass
    if not remaining:
        return members
    deadline = time.monotonic() + 5
    catalog = _IO_POOL.submit(review.fetch, 'themes')
    try:
        entries = catalog.result(timeout=3)['data']['items']
    except (TimeoutError, review.SourceError, KeyError, TypeError):
        catalog.cancel()
        return members
    by_theme = {t: [e for e in entries if ls.family(e['name']) == t] for t in remaining}
    jobs = {str(e['id']): _IO_POOL.submit(review.fetch, 'theme', id=str(e['id']))
            for entries in by_theme.values() for e in entries}
    wait(jobs.values(), timeout=max(0, deadline - time.monotonic()))
    for name, entries in by_theme.items():
        combined = set()
        for item in entries:
            job = jobs[str(item['id'])]
            try:
                data = job.result(timeout=0)['data']
                codes = ls.constituents(data, item['stockCount'])
                if (not codes or str(data.get('id')) != str(item['id']) or data.get('name') != item['name']):
                    break
                combined.update(codes)
            except (TimeoutError, review.SourceError, KeyError, TypeError, ValueError):
                break
        else:
            if combined:
                members[name] = combined
    for job in jobs.values():
        job.cancel()
    return members


def _fetch_trend_midcaps(market, active_codes, mainline_sectors, mainline_themes):
    quotes = market['quotes']
    sectors = {}
    for code, q in quotes.items():
        if q['sector']:
            sectors.setdefault(q['sector'], set()).add(code)
    out = []
    for code, q in quotes.items():
        if (code in active_codes or 'ST' in q['name'].upper() or '退' in q['name'] or q['pctChg'] < 3
                or q['amount'] < 20e8 or not ls.positive(q.get('turn')) or not ls.positive(q.get('limit_up'))
                or q['close'] >= q['limit_up'] - .005 or not ls.positive(q.get('float_market_cap'))
                or q['float_market_cap'] < 100e8):
            continue
        theme = next((t for t in mainline_themes if code in market['members'].get(t, ())), '')
        sector = q['sector']
        cohort = market['members'][theme] - market['inactive'] if theme else sectors.get(sector, set())
        peers = [quotes[c]['pctChg'] for c in cohort if c != code] if cohort.issubset(quotes) else []
        metrics = ls.trend_metrics(q, market['history'].get(code, ()), peers)
        if metrics:
            out.append(dict(code=code, name=q['name'], price=q['close'], pctChg=q['pctChg'],
                            amt_yi=round(q['amount'] / 1e8, 4), cap_yi=round(q['float_market_cap'] / 1e8, 4),
                            turn=round(q['turn'], 2), sector=sector, quote_asof=q['quote_asof'],
                            mainline_match=theme or (sector if sector in mainline_sectors else ''), **metrics))
    out.sort(key=lambda x: (not x['qualified'], not x['mainline_match'], -x['amt_yi'], x['code']))
    return out


def _fmt_hhmmss_int(val):
    try:
        iv = int(val or 0)
        if isinstance(val, bool) or iv != float(val or 0):
            return ""
    except (TypeError, ValueError, OverflowError):
        return ""
    if iv <= 0:
        return ""
    hh = iv // 10000
    mm = (iv // 100) % 100
    ss = iv % 100
    if hh > 23 or mm > 59 or ss > 59:
        return ""
    return f"{hh:02d}:{mm:02d}:{ss:02d}"


_HYBK_FULL_MAP = {
    "计算机设": "计算机设备",
    "自动化设": "自动化设备",
    "汽车零部": "汽车零部件",
    "家电零部": "家电零部件",
    "农产品加": "农产品加工",
    "房地产开": "房地产开发",
    "房地产服": "房地产服务",
    "摩托车及": "摩托车及其他",
    "电子化学": "电子化学品",
    "调味发酵": "调味发酵品",
    "金属新材": "金属新材料",
    "非金属材": "非金属材料",
    "其他电源": "其他电源设备",
    "旅游及景": "旅游及景区",
    "炼化及贸": "炼化及贸易",
    "医疗研发": "医疗研发外包",
}


def _normalize_hybk(raw):
    """还原来源中已知截断的行业名称；行业分类不代表涨停题材归因。"""
    s = str(raw or "").strip()
    if not s:
        return "其他"
    if s in _HYBK_FULL_MAP:
        return _HYBK_FULL_MAP[s]
    s = re.sub(r"[ⅡⅢ]+$", "", s).strip()
    return _HYBK_FULL_MAP.get(s, s or "其他")


def _fetch_zt_pool_day(day_s, today_s, force=False):
    """The request date identifies the pool; qdate is the provider's dataset date."""
    if not re.fullmatch(r"\d{8}", day_s) or day_s > today_s:
        return None
    with _LEADERS_LOCK:
        cached = _ZT_DAY_CACHE.get(day_s)
        if not force and day_s < today_s and cached and time.monotonic() - cached[0] < 21600:
            return cached[1]
        _ZT_DAY_CACHE.pop(day_s, None)
    # The provider sometimes repeats/conflicts rows even inside a single page. Retry
    # a whole independent sort; merging/deduplicating damaged pools would hide gaps.
    for sort in ("c:asc", "lbc:desc", "fbt:asc"):
        rows, seen, total = [], set(), None
        for page in range(50):
            try:
                payload = _urllib_json(_ZT_POOL_URL, {
                    "ut": _CCA_UT, "dpt": "wz.ztzt", "Pageindex": str(page),
                    "pagesize": "200", "sort": sort, "date": day_s,
                }, "https://quote.eastmoney.com/", timeout=5.0)
                if not isinstance(payload, dict) or payload.get("rc") != 0:
                    break
                node = payload.get("data")
                if not isinstance(node, dict) or not isinstance(node.get("pool"), list):
                    break
                count = node.get("tc")
                if isinstance(count, bool) or not isinstance(count, int) or not 0 <= count <= 10000:
                    break
                if total is not None and total != count:
                    break
                total = count
                batch = node["pool"]
                if not batch and len(rows) != total:
                    break
                for row in batch:
                    if not isinstance(row, dict):
                        raise ValueError("Invalid pool row")
                    key = (row.get("m"), row.get("c"))
                    if key in seen:
                        raise ValueError("Repeated pool stock")
                    seen.add(key)
                    rows.append(row)
                if len(rows) > total:
                    break
                if len(rows) == total:
                    with _LEADERS_LOCK:
                        if day_s < today_s and rows:
                            _ZT_DAY_CACHE[day_s] = (time.monotonic(), rows)
                            while len(_ZT_DAY_CACHE) > 25:
                                _ZT_DAY_CACHE.pop(next(iter(_ZT_DAY_CACHE)))
                    return rows
            except (OSError, ValueError, TypeError, requests.RequestException):
                break
    # 东财涨停池不可用时，走同花顺官方涨停池兜底（保留缺失字段为 None，绝不伪造开板次数或成交额）
    if hithink.is_available():
        try:
            ht_pool = hithink.fetch_limit_up_pool(day_s)
            if ht_pool:
                with db.connect(timeout=5) as conn:
                    ind_map = _leader_industries(conn)
                converted = []
                for it in ht_pool:
                    code = hithink.from_thscode(it.get("thscode"))
                    if not code:
                        continue
                    mkt_s, sym = code.split(".", 1)
                    px = _num_or_none(it.get("last_price"), 2)
                    pct = _num_or_none(it.get("price_change_ratio_pct"), 2)
                    lbc = it.get("continue_day_cnt")
                    if px is None or px <= 0 or pct is None or pct <= 0 or isinstance(lbc, bool) or not isinstance(lbc, int) or lbc < 1:
                        continue
                    t_str = str(it.get("limit_up_time") or "").strip()
                    fbt_int = 0
                    if re.fullmatch(r"\d{2}:\d{2}", t_str):
                        fbt_int = int(t_str.replace(":", "") + "00")
                    converted.append({
                        "m": 1 if mkt_s == "sh" else 0,
                        "c": sym,
                        "n": str(it.get("name") or "").strip(),
                        "p": int(round(px * 1000)),
                        "zdp": pct,
                        "lbc": lbc,
                        "fund": _num_or_none(it.get("seal_money"), 2),
                        "fbt": fbt_int or None,
                        "lbt": None,
                        "zbc": None,
                        "amount": None,
                        "ltsz": None,
                        "hs": None,
                        "hybk": ind_map.get(code, ""),
                    })
                if converted:
                    with _LEADERS_LOCK:
                        if day_s < today_s:
                            _ZT_DAY_CACHE[day_s] = (time.monotonic(), converted)
                            while len(_ZT_DAY_CACHE) > 25:
                                _ZT_DAY_CACHE.pop(next(iter(_ZT_DAY_CACHE)))
                    return converted
        except Exception:
            pass
    return None


def _is_excluded_zt_row(row):
    """Skip ST/退, BSE (北交所), and EastMoney suspended-stock sentinel rows outside active HS/SZ boards; keep corrupt rows for validation."""
    if not isinstance(row, dict):
        return False
    name = str(row.get("n") or "").strip()
    if "ST" in name.upper() or "退" in name:
        return True
    sym, mkt = str(row.get("c") or "").strip(), row.get("m")
    if (not isinstance(mkt, bool) and mkt == 0 and len(sym) == 6
            and sym.isascii() and sym.isdigit() and sym.startswith(("43", "83", "87", "88", "92"))):
        return True
    # 东方财富涨停池会把全天停牌连板股保留为占位行（零成交零封单且 zdp=-100/0），跳过以与同花顺实盘口径一致
    if (not isinstance(mkt, bool) and mkt in (0, 1) and name and len(sym) == 6
            and sym.isascii() and sym.isdigit()
            and ((mkt == 1 and sym.startswith(("60", "68"))) or (mkt == 0 and sym.startswith(("00", "30"))))):
        p = None if isinstance(row.get("p"), bool) else _num_or_none(row.get("p"), 4)
        zdp = None if isinstance(row.get("zdp"), bool) else _num_or_none(row.get("zdp"), 4)
        amt = None if isinstance(row.get("amount"), bool) else _num_or_none(row.get("amount"), 4)
        hs = None if isinstance(row.get("hs"), bool) else _num_or_none(row.get("hs"), 4)
        fund = None if isinstance(row.get("fund"), bool) else _num_or_none(row.get("fund"), 4)
        fbt = None if isinstance(row.get("fbt"), bool) else _num_or_none(row.get("fbt"), 4)
        lbt = None if isinstance(row.get("lbt"), bool) else _num_or_none(row.get("lbt"), 4)
        if (p is not None and p > 0 and p % 10 == 0
                and zdp is not None and (zdp <= -99.9 or zdp == 0.0)
                and amt == 0.0 and hs == 0.0 and fund == 0.0 and fbt == 0.0 and lbt == 0.0):
            return True
    return False


def _parse_zt_row(row, hot_dual_codes, hot_rank_map):
    sym, mkt = str(row.get("c") or "").strip(), row.get("m")
    if (isinstance(mkt, bool) or mkt not in (0, 1) or len(sym) != 6 or not sym.isascii() or not sym.isdigit()
            or (mkt == 1 and not sym.startswith(("60", "68")))
            or (mkt == 0 and not sym.startswith(("00", "30")))):
        return None
    code = f"{'sh' if mkt == 1 else 'sz'}.{sym}"
    name = str(row.get("n") or "").strip()
    if not name or "ST" in name.upper() or "退" in name:
        return None
    price = None if isinstance(row.get("p"), bool) else _num_or_none(row.get("p"), 4)
    pct = None if isinstance(row.get("zdp"), bool) else _num_or_none(row.get("zdp"), 4)
    try:
        lbc = int(row["lbc"])
        if (isinstance(row["lbc"], bool) or lbc < 1 or lbc != float(row["lbc"])
                or price is None or price <= 0 or price % 10 or pct is None or pct <= 0):
            return None
    except (KeyError, TypeError, ValueError, OverflowError):
        return None
    def positive(key, divisor=1):
        value = None if isinstance(row.get(key), bool) else _num_or_none(row.get(key), 4)
        return round(value / divisor, 4) if value is not None and value >= 0 else None
    fbt, lbt = _fmt_hhmmss_int(row.get("fbt")), _fmt_hhmmss_int(row.get("lbt"))
    valid_time = lambda value: bool(value and ("09:25:00" <= value <= "11:30:00" or "13:00:00" <= value <= "15:00:00"))
    fbt = fbt if valid_time(fbt) else ""
    lbt = lbt if valid_time(lbt) else ""
    time_conflict = bool(fbt and lbt and lbt < fbt)
    if time_conflict:
        fbt = lbt = ""
    opens = positive("zbc")
    if opens is not None and not opens.is_integer():
        opens = None
    auction_sealed = bool(fbt and fbt <= "09:25:05" and opens == 0)
    return {
        "code": code, "name": name, "sector": _normalize_hybk(row.get("hybk")),
        "price": round(price / 1000, 2), "pctChg": round(pct, 2), "lbc": lbc,
        "board_label": f"{lbc}连板" if lbc >= 2 else "首板", "multi_tag": "",
        "first_seal": fbt, "last_seal": lbt,
        "seal_time_status": "conflict" if time_conflict else "available" if fbt else "unavailable",
        "fbt_int": int(fbt.replace(":", "")) if fbt else 999999,
        "open_times": int(opens) if opens is not None else None,
        "seal_yi": positive("fund", 1e8), "amt_yi": positive("amount", 1e8),
        "cap_yi": positive("ltsz", 1e8), "turn": positive("hs"),
        # An auction seal and low turnover alone cannot establish an all-day one-price board.
        "is_one_word": False, "is_auction_sealed": auction_sealed,
        "hot_dual": code in hot_dual_codes, "hot_rank": hot_rank_map.get(code),
        "role": "", "role_cls": "", "leader_reason": "",
    }


_LEADER_SESSION_CACHE = None
_LEADERS_FETCH_LOCK = threading.Lock()
_LEADER_THEME_CACHE = {}


def _fetch_leader_themes(day_s, today_s, force=False):
    """Date-checked THS limit-up reasons, kept distinct from industry membership."""
    ttl = 21600 if day_s < today_s else _LEADERS_TTL
    with _LEADERS_LOCK:
        cached = _LEADER_THEME_CACHE.get(day_s)
        if not force and cached and time.monotonic() - cached[0] < ttl:
            return cached[1]
        _LEADER_THEME_CACHE.pop(day_s, None)
    records, total = {}, None
    for page in range(1, 51):
        try:
            payload = _https_json("https://data.10jqka.com.cn/dataapi/limit_up/limit_up_pool", {
                "page": page, "limit": 200, "date": day_s, "filter": "HS,GEM2STAR",
                "field": "10,199112,10:14,330329,330325,330324,133971,133970,1968584,3475914,9001",
                "order_field": 330324, "order_type": 0,
            }, "https://data.10jqka.com.cn/", timeout=3, retries=1)
            data = payload.get("data")
            if payload.get("status_code") != 0 or not isinstance(data, dict) or data.get("date") != day_s:
                return None
            info, pagination = data.get("info"), data.get("page") or {}
            count = pagination.get("total")
            if (not isinstance(info, list) or isinstance(count, bool) or not isinstance(count, int)
                    or not 0 <= count <= 10000 or (total is not None and total != count)):
                return None
            total = count
            if not info and len(records) != total:
                return None
            for row in info:
                code = _norm_ashare_code(row.get("code"))
                reason = row.get("reason_type")
                raw_stamp = row["last_limit_up_time"]
                if isinstance(raw_stamp, bool) or not re.fullmatch(r"[0-9]{9,11}", str(raw_stamp)):
                    return None
                stamp = datetime.fromtimestamp(int(raw_stamp), _CHINA_TZ)
                if not code or code in records or stamp.strftime("%Y%m%d") != day_s or stamp > _quote_now():
                    return None
                clock = stamp.strftime("%H:%M:%S")
                if not ("09:25:00" <= clock <= "11:30:00" or "13:00:00" <= clock <= "15:00:00"):
                    return None
                if reason is not None and not isinstance(reason, str):
                    return None
                price = _num_or_none(row.get("latest"), 4)
                if row.get("latest") is not None and (isinstance(row["latest"], bool) or price is None or price <= 0):
                    return None
                records[code] = {"reason": reason or "", "themes": list(dict.fromkeys(
                    part.strip() for part in (reason or "").split("+") if part.strip())),
                    "board_type": str(row.get("limit_up_type") or ""), "source_date": day_s,
                    "price": price}
            if len(records) > total:
                return None
            if len(records) == total:
                with _LEADERS_LOCK:
                    _LEADER_THEME_CACHE[day_s] = (time.monotonic(), records)
                    while len(_LEADER_THEME_CACHE) > 25:
                        _LEADER_THEME_CACHE.pop(next(iter(_LEADER_THEME_CACHE)))
                return records
        except (OSError, ValueError, TypeError, KeyError, AttributeError, OverflowError):
            break
    # 原同花顺网页接口不可用时，走同花顺官方涨停池提取涨停题材原因作为兜底
    if hithink.is_available():
        try:
            ht_pool = hithink.fetch_limit_up_pool(day_s)
            if ht_pool:
                fb_records = {}
                for it in ht_pool:
                    code = hithink.from_thscode(it.get("thscode"))
                    if not code or code in fb_records:
                        continue
                    reason = str(it.get("limit_up_reason") or "").strip()
                    px = _num_or_none(it.get("last_price"), 4)
                    fb_records[code] = {
                        "reason": reason,
                        "themes": list(dict.fromkeys(part.strip() for part in reason.split("+") if part.strip())),
                        "board_type": "",
                        "source_date": day_s,
                        "price": px,
                    }
                if fb_records:
                    with _LEADERS_LOCK:
                        _LEADER_THEME_CACHE[day_s] = (time.monotonic(), fb_records)
                        while len(_LEADER_THEME_CACHE) > 25:
                            _LEADER_THEME_CACHE.pop(next(iter(_LEADER_THEME_CACHE)))
                    return fb_records
        except Exception:
            pass
    return None


def _confirmed_history_pool(day, rows, records):
    """Only reuse a whole closed pool if the independent dated feed confirms every code and price."""
    if not records or not isinstance(rows, list):
        return False
    eligible = [row for row in rows if not _is_excluded_zt_row(row)]
    if len(eligible) != len(records):
        return False
    seen = set()
    for row in eligible:
        item = _parse_zt_row(row, set(), {}) if isinstance(row, dict) else None
        if not item or item["code"] in seen or item["price"] <= 0:
            return False
        match = records.get(item["code"], {})
        if (not isinstance(match, dict) or match.get("source_date") != day
                or isinstance(match.get("price"), bool) or match.get("price") != item["price"]):
            return False
        seen.add(item["code"])
    return True


def _restore_leader_history(sessions, pools, reasons):
    # Never use a saved pool for the latest session, or mix partial provider responses.
    confirmed, missing = {}, []
    for day in sessions[1:]:
        records, rows = reasons.get(day), pools.get(day)
        if records is None:
            continue
        if rows is None:
            if records and all(r.get("price") is not None for r in records.values()):
                missing.append(day)
        elif _confirmed_history_pool(day, rows, records):
            confirmed[day] = sorted(
                (row for row in rows if not _is_excluded_zt_row(row)),
                key=lambda row: (row["m"], str(row["c"])),
            )
        elif (sum(not _is_excluded_zt_row(row) for row in rows) != len(records)
              or any(r.get("price") is not None for r in records.values())):
            # A positive but inconsistent response is not an outage. Never mask it with the archive.
            del pools[day]
            with _LEADERS_LOCK:
                _ZT_DAY_CACHE.pop(day, None)
                _LEADER_THEME_CACHE.pop(day, None)
    if not confirmed and not missing:
        return []
    try:
        archive = json.loads(db._setting_get("leader_history_v1", "{}"))
    except sqlite3.Error:
        return []  # A transient read failure must not overwrite earlier verified days.
    except (TypeError, ValueError):
        archive = {}
    if not isinstance(archive, dict):
        archive = {}
    restored = []
    for day in missing:
        if _confirmed_history_pool(day, archive.get(day), reasons[day]):
            pools[day] = archive[day]
            restored.append(day)
    if confirmed:
        merged = {**archive, **confirmed}
        recent = {day: merged[day] for day in sorted(merged, reverse=True)[:10]}
        try:
            if recent != archive:
                db._setting_set("leader_history_v1", json.dumps(recent, ensure_ascii=False, allow_nan=False))
        except (sqlite3.Error, TypeError, ValueError):
            pass  # Optional history cache; the current verified sample is still usable.
    return restored


def _attach_leader_themes(result, pools, sessions, reasons):
    """Shared theme, current strength, persistence and observed followers are separate evidence."""
    latest = sessions[0]
    result.update({"theme_source": "同花顺涨停原因", "theme_complete": False,
                   "themes": [], "theme_leaders": [], "theme_notice": ""})
    result["theme_complete"] = result["complete"] and len(reasons) == len(sessions)
    if latest not in reasons:
        result["theme_notice"] = "最新交易日题材原因未核验，未用行业分类替代题材主线。"
        _attach_leader_workflow(result, pools, sessions, {})
        return
    rows = {row["code"]: row for row in result["items"]}
    grouped, mismatches, untagged, total_matched = {}, 0, 0, 0
    for ds, records in reasons.items():
        prices = {it["code"]: it["price"] for raw in pools[ds] if (it := _parse_zt_row(raw, set(), {}))}
        mismatches += len(prices.keys() ^ records.keys())
        for code in prices.keys() & records.keys():
            info = records[code]
            if info.get("price") is not None and info["price"] != prices[code]:
                mismatches += 1
                continue
            total_matched += 1
            if not info["themes"]:
                untagged += 1
            if ds == latest and code in rows:
                rows[code]["theme_reason"] = info["reason"]
                rows[code]["theme_tags"] = info["themes"]
                rows[code]["theme_families"] = list(dict.fromkeys(map(ls.family, info['themes'])))
                rows[code]["board_type"] = info.get("board_type", "")
                rows[code]["theme_source_date"] = f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
            for theme in map(ls.family, info['themes']):
                if theme:
                    grouped.setdefault(theme, {}).setdefault(ds, set()).add(code)
    # 盘中新封板个股偶发尚未发布涨停原因（≤2条且≤5%），如实披露且不归入任何题材，不因孤立1只而全盘熔断主线认定。
    bulk_untagged = untagged > 0 and (total_matched == 0 or untagged > max(2, int(total_matched * 0.05)))
    if mismatches or bulk_untagged:
        result["theme_complete"] = False
    themes, leaders = [], []
    for name, history in grouped.items():
        current = [rows[code] for code in history.get(latest, set()) if code in rows and rows[code]["latest_zt"]]
        active_days = sum(len(codes) >= 2 for codes in history.values())
        verified = [row for row in current if row["quote_status"] in ("live", "snapshot")]
        mainline = (result["theme_complete"] and len(verified) == len(current) and len(current) >= 3
                    and active_days >= min(2, len(sessions)))
        themes.append({"theme": name, "count": len(current), "active_days": active_days,
                       "sample_days": len(reasons), "verified_count": len(verified), "is_mainline": mainline,
                       "member_codes": sorted(row["code"] for row in current)})
        if not mainline:
            continue
        height = max((row["current_lbc"] for row in current), default=0)
        for row in current:
            if row["current_lbc"] < 2 or row["current_lbc"] != height or row not in verified:
                continue
            followers = [r for r in verified if r["code"] != row["code"] and row["first_seal"]
                         and r["first_seal"] and r["first_seal"] > row["first_seal"]]
            followers.sort(key=lambda r: (r["first_seal"], r["code"]))
            follow_records = [{"code": r["code"], "name": r["name"], "first_seal": r["first_seal"],
                               "lag_seconds": int((datetime.strptime(r["first_seal"], "%H:%M:%S")
                                                   - datetime.strptime(row["first_seal"], "%H:%M:%S")).total_seconds()),
                               "current_lbc": r["current_lbc"], "quote_asof": r["quote_asof"]}
                              for r in followers]
            leaders.append({"code": row["code"], "name": row["name"], "theme": name,
                            "sector": row["sector"],
                            "role": "题材领涨候选", "current_lbc": row["current_lbc"],
                            "same_theme_sealed": len(current), "later_sealed_count": len(followers),
                            "followers": follow_records, "timing_known_count": sum(bool(r["first_seal"]) for r in verified),
                            "timing_total": len(current),
                            "follow_status": ("首封时间缺失，带动观察未核验" if not row["first_seal"] else
                                              "观察到同题材后续封板" if followers else "暂无同题材后续封板证据"),
                            "active_days": active_days, "first_seal": row["first_seal"],
                            "quote_asof": row["quote_asof"], "reason": row.get("theme_reason", ""),
                            "notice": "后续封板是时间先后证据，不等同于因果带动；题材原因是来源观点。"})
    themes.sort(key=lambda x: (-int(x["is_mainline"]), -x["count"], -x["active_days"], x["theme"]))
    leaders.sort(key=lambda x: (-x["same_theme_sealed"], -x["active_days"], -x["current_lbc"], x["code"], x["theme"]))
    result["themes"], result["theme_leaders"] = themes, leaders
    if not result["theme_complete"]:
        extra = f"，{untagged}条无题材原因" if untagged else ""
        result["theme_notice"] = (f"题材样本未完全核验（{len(reasons)}/{len(sessions)}日，{mismatches}处成分或价格差异{extra}），暂停题材龙头认定。")
    elif untagged:
        result["theme_notice"] = (
            f"样本内另有 {untagged} 条涨停记录暂未公布涨停原因，未参与题材归因。"
            + (" 目前没有同时满足共同题材、活跃持续性和当前连板身位的题材领涨候选。" if not leaders else "")
        )
    elif not leaders:
        result["theme_notice"] = "目前没有同时满足共同题材、活跃持续性和当前连板身位的题材领涨候选。"
    _attach_leader_workflow(result, pools, sessions, grouped)


def _attach_leader_workflow(result, pools, sessions, grouped):
    """Point-in-time pool progression; missing observations never establish a cycle leader."""
    verified = bool(result.get("complete") and result.get("theme_complete"))
    workflow = {"status": "observing" if verified else "paused", "market_breadth": [], "tournaments": [],
                "evidence_date": result.get("trade_date", ""),
                "notice": "按交易日核验题材晋级，不使用事后涨幅倒推买点；数值区间是观察条件，不是胜率或买入指令。"
                          + (" 样本缺失或题材未核验，暂停晋级判断。" if not verified else "")}
    result["workflow"] = workflow
    stages = [
        ("premarket", "题材与周期", "08:30–09:15", "partial",
         "展示已核验涨停池数量与高度变化；缺少完整催化公告、跌停池和高位亏损效应，不能确认题材级别或冰点/主升/退潮。"),
        ("auction", "竞价候选", "09:15–09:25", "unavailable",
         "展开个股按需核验3%–7%高开、竞价原始成交额/前一交易日全天原始成交额8%–15%。9:20后不能撤单不等于已成交；盘后封单不能冒充9:25封单。"),
        ("opening", "开盘突围", "09:30–10:30", "observing",
         "分别展示同题材最早首封与明确换手/T字板最早首封，同刻并列；缺少任一成员的可比时间时不宣布最早。早封不保证次日溢价。"),
        ("divergence", "分歧与晋级", "相邻交易日", "partial",
         "保留前日题材成员，核验连板晋级、未在最新池和梯队断层；分钟采样只观察均线位置，不能证明真实承接、快速回封或板块因果带动。"),
        ("review", "盘后复核", "收盘后", "partial",
         "逐日复核梯队；龙虎榜与异动使用原模块按股查询。公告未自动排雷，席位名称不代表资金真实身份；触及严重异动数值条件不等于自动停牌。"),
    ]
    workflow["stages"] = [{"key": key, "title": title, "time": clock,
                            "status": status if verified else "paused", "summary": summary}
                           for key, title, clock, status, summary in stages]
    parsed = {ds: {it["code"]: it for row in pools.get(ds, [])
                   if (it := _parse_zt_row(row, set(), {}))} for ds in sessions if ds in pools}
    fmt = lambda ds: f"{ds[:4]}-{ds[4:6]}-{ds[6:8]}"
    for ds in reversed(sessions):
        if ds not in parsed:
            continue
        values = list(parsed[ds].values())
        workflow["market_breadth"].append({"date": fmt(ds), "limit_up_count": len(values),
            "multi_board_count": sum(row["lbc"] >= 2 for row in values),
            "highest_board": max((row["lbc"] for row in values), default=0)})
    if result.get('data_status') == 'ok' and result.get('sentiment'):
        workflow['cycle'] = ls.cycle_state(workflow['market_breadth'],
            [{c: it['lbc'] for c, it in parsed[ds].items()} for ds in reversed(sessions) if ds in parsed],
            {r['code']: r for r in result['items']}, result['sentiment'])
    if not verified or not sessions:
        return result
    latest, previous = sessions[0], sessions[1] if len(sessions) >= 2 else ""
    items = {row["code"]: row for row in result["items"]}
    previous_pool = parsed.get(previous, {})
    for theme, history in grouped.items():
        current_codes, previous_codes = history.get(latest, set()), history.get(previous, set())
        if max(len(current_codes), len(previous_codes)) < 2:
            continue
        current = [items[code] for code in sorted(current_codes) if code in items and items[code]["latest_zt"]]
        complete_quotes = (len(current) == len(current_codes)
                           and all(row["quote_status"] in ("live", "snapshot") for row in current))
        ladder_counts = {}
        for row in current:
            if row["quote_status"] in ("live", "snapshot"):
                height = row["current_lbc"]
                ladder_counts[height] = ladder_counts.get(height, 0) + 1
        top = max(ladder_counts, default=0)
        gaps = [height for height in range(1, top) if height not in ladder_counts] if complete_quotes else []
        candidates = []
        for code in sorted(current_codes | previous_codes):
            row = items.get(code)
            if row is None:
                continue
            old = previous_pool.get(code) if code in previous_codes else None
            sealed = bool(code in current_codes and row["latest_zt"])
            quote_ok = row["quote_status"] in ("live", "snapshot")
            if not previous or previous not in parsed:
                progression = "前日样本不足，未核验晋级"
            elif not quote_ok:
                progression = "报价未核验"
            elif not sealed:
                progression = "报价与涨停池冲突，当前封板未确认" if code in current_codes else "未在最新涨停池，不能据此判定退潮"
            elif not old:
                progression = "新进入题材涨停样本"
            elif row["current_lbc"] == old["lbc"] + 1:
                progression = "连板晋级"
            else:
                progression = "仍在最新涨停池"
            candidate = {key: row.get(key) for key in ("code", "name", "quote_status", "quote_asof", "turn", "amt_yi", "cap_yi")}
            candidate.update(pool_metrics_date=row.get("last_zt_date", ""),
                             current_lbc=row["current_lbc"] if sealed else 0,
                             previous_lbc=old["lbc"] if old else None,
                             progression=progression, board_type=row.get("board_type", "") if sealed else "",
                             first_seal=row["first_seal"] if sealed else "", open_times=row["open_times"] if sealed else None)
            candidates.append(candidate)
        candidates.sort(key=lambda row: (-row["current_lbc"], row["code"]))
        def earliest(rows):
            if (not complete_quotes or not rows
                    or any(not isinstance(row["first_seal"], str)
                           or not re.fullmatch(r"(?:09|10|11|13|14|15):[0-5][0-9]:[0-5][0-9]", row["first_seal"])
                           or not ("09:25:00" <= row["first_seal"] <= "11:30:00" or "13:00:00" <= row["first_seal"] <= "15:00:00")
                           for row in rows)):
                return []
            first = min(row["first_seal"] for row in rows)
            return [{key: row[key] for key in ("code", "name", "first_seal")}
                    for row in rows if row["first_seal"] == first and first <= "10:30:00"]
        exchange = [row for row in current if row.get("board_type") in ("换手板", "T字板")
                    and row["turn"] is not None and row["turn"] > 0]
        # Unknown board types can hide an earlier exchange board, so do not select a runner-up.
        exchange_complete = all(row.get("board_type") in ("换手板", "T字板", "一字板")
                                and (row.get("board_type") == "一字板" or row["turn"] is not None and row["turn"] > 0)
                                for row in current)
        daily = [{"date": fmt(ds), "count": len(history.get(ds, set())),
                  "highest_board": max((parsed[ds][code]["lbc"] for code in history.get(ds, set()) if code in parsed[ds]), default=0)}
                 for ds in reversed(sessions) if ds in parsed]
        workflow["tournaments"].append({"theme": theme, "status": "observing" if complete_quotes else "paused",
            "scope": "逐日题材涨停子样本，不含未涨停成员",
            "notice": "题材首次出现仅指所选窗口；前日成员未在最新池不等于资金已出逃。仅剩一只封板也不能证明唯一总龙。"
                      + (" 报价未完整核验，暂停最早封板与完整梯队认定。" if not complete_quotes else "")
                      + (" 最早换手观察的板型或换手证据不全，未比较。" if not exchange_complete else ""),
            "history": daily, "ladder": [{"boards": height, "count": ladder_counts[height]} for height in sorted(ladder_counts, reverse=True)],
            "ladder_gaps": gaps, "ladder_status": "报价未完整核验" if not complete_quotes else
                "暂无当前封板梯队" if not top else "仅首板，尚无接力梯队" if top == 1 else
                "存在梯队缺口" if gaps else "涨停样本内梯队连续（不等于题材健康）",
            "opening_leaders": earliest(current), "exchange_opening_leaders": earliest(exchange) if exchange_complete else [],
            "candidates": candidates})
    workflow["tournaments"].sort(key=lambda row: (-row["history"][-1]["count"], row["theme"]))
    if not any(row["opening_leaders"] for row in workflow["tournaments"]):
        next(stage for stage in workflow["stages"] if stage["key"] == "opening")["status"] = "unavailable"
    return result


def _attach_leader_roles(result, market=None):
    """Keep observed roles distinct from evidence eligible for paper trading."""
    if "workflow" not in result:
        _attach_leader_workflow(result, {}, [], {})
    scopes = {
        "height": "最新样本日全市场涨停池",
        "exchange": "活跃题材当日涨停样本内，按实际板型比较",
        "capacity": "主线题材已核对的沪深成分，含未涨停股",
        "cycle": "分歧低点、连续修复、晋级率与高标反馈",
    }
    criteria = {
        "height": "同高度并列。核对前日晋级、真实板型、封单、回封与当日外内盘；只有身位时仅观察。",
        "exchange": "题材换手板或T字板至少2板。换手5%–30%、开板不超过2次、封单占成交至少1%、当日外盘过半、守住均价且晋级。盘中有可核验的近一分钟增量时，外盘增量也须过半。",
        "capacity": "当日成交额第一且至少15亿，前两日至少一天前三，流通市值不低于中位数，守住均价，回撤不超3%，其余成员至少半数上涨。",
        "cycle": "至少5日，寻找先收缩、再连续两次扩散且晋级率恢复的拐点。前日高标至少一半下跌或市场分歧时不认定。",
    }
    groups = {key: {"key": key, "title": title, "scope": scopes[key], "criteria": criteria[key],
                    "status": "insufficient", "notice": "暂无满足全部条件的已核验候选。", "candidates": []}
              for key, title in (("height", "空间龙"), ("exchange", "换手龙"), ("capacity", "中军龙"), ("cycle", "周期总龙"))}
    result["role_groups"] = list(groups.values())
    rows = {row["code"]: row for row in result["items"]}
    for row in rows.values():
        row["role_tags"] = []
    if not result["complete"]:
        for group in groups.values():
            group.update(status="paused", notice="交易日或涨停池样本不完整，暂停角色认定。")
        return result

    def add(key, row, role, evidence, theme="", extra=None):
        view = {field: row.get(field) for field in ("code", "name", "sector", "current_lbc", "turn", "amt_yi", "cap_yi", "quote_asof", "first_seal")}
        view.update(role=role, theme=theme, evidence=evidence, qualified=row.get('board_verified', False))
        if extra:
            view.update(extra)
        groups[key]["candidates"].append(view)
        if role not in row["role_tags"]:
            row["role_tags"].append(role)

    active = [row for row in rows.values() if row["latest_zt"]]
    height = max((row['current_lbc'] for row in active), default=0)
    cycle = result['workflow'].get('cycle', {})
    groups['cycle']['notice'] = ' · '.join([cycle.get('phase', '周期待核验'), *cycle.get('evidence', [])])
    for row in active:
        quote = market['quotes'].get(row['code'], {})
        recent = _leader_recent_flow(row['code'], quote) if row['current_lbc'] >= 2 else None
        qualified, evidence = ls.seal_quality(row, quote, recent, max_opens=20)
        promoted = row.get('previous_lbc', 0) == row['current_lbc'] - 1 and row['current_lbc'] >= 2
        eligible = qualified and promoted and result['theme_complete'] and row['quote_status'] in ('live', 'snapshot')
        row['board_verified'] = bool(eligible and row['open_times'] <= 2)
        row['opens_only'] = bool(eligible and row['open_times'] > 2)
        row['seal_evidence'] = evidence + ['前一交易日晋级已核对' if promoted else '缺少相邻日晋级证据']
        if height >= 2 and row['current_lbc'] == height and row['quote_status'] in ('live', 'snapshot'):
            add('height', row, '空间龙候选', [f'市场最高 {height} 连板，同高度并列。', *row['seal_evidence']],
                extra={'opens_only': row['opens_only']})
            if row['code'] in cycle.get('candidates', []) and row['board_verified']:
                add('cycle', row, '周期核心观察', [*cycle['evidence'], '从分歧低点连续晋级，最近两天均为最高板。'],
                    extra={'qualified': False})
    for leader in result['theme_leaders']:
        row = rows[leader['code']]
        followed = (leader['active_days'] >= 2 and leader['timing_total'] == leader['timing_known_count']
                    and leader['later_sealed_count'] > 0)
        leader['qualified'] = bool(row.get('board_verified') and followed)
        leader['opens_only'] = bool(row.get('opens_only') and followed)
    if not result.get("theme_complete"):
        for key in ("exchange", "capacity"):
            groups[key].update(status="paused", notice="题材原因或样本未完整核验，暂停该角色认定。")
    else:
        capacity_notes = []
        for theme in result.get("themes", []):
            if not theme["is_mainline"]:
                continue
            current = [rows[code] for code in theme["member_codes"]]
            eligible = [row for row in current if row.get('board_type') in ('换手板', 'T字板')
                        and ls.positive(row['turn']) and row['current_lbc'] >= 2]
            top = max((row['current_lbc'] for row in eligible), default=0)
            comparable = all(row.get('board_type') == '一字板' or (row.get('board_type') in ('换手板', 'T字板')
                             and ls.positive(row['turn'])) for row in current if row['current_lbc'] >= top)
            name = theme['theme']
            for row in eligible:
                if row['current_lbc'] == top and comparable:
                    health, label = _turnover_health(row['turn'])
                    add('exchange', row, '换手龙候选', [f"{name} · {row['board_type']}，换手 {row['turn']:.2f}%，最高 {top} 板。",
                        *row['seal_evidence']], name, extra=dict(turn_health=health, turn_health_label=label,
                        qualified=row['board_verified'] and theme['active_days'] >= 2,
                        opens_only=row['opens_only'] and theme['active_days'] >= 2))
            if name in market['members']:
                members = market['members'][name] - market['inactive']
                winners, reason = ls.capacity(name, members, market['quotes'], market['history'])
                if reason:
                    capacity_notes.append(f'{name}：{reason}')
                for winner in winners:
                    row = rows.get(winner['code'], {})
                    winner['current_lbc'] = row.get('current_lbc', 0)
                    q = market['quotes'][winner['code']]
                    below_limit = ls.positive(q.get('limit_up')) and q['close'] < q['limit_up'] - .005
                    winner['qualified'] = (theme['active_days'] >= 2 and result['complete']
                                           and (below_limit or row.get('board_verified') is True))
                    if row and winner['role'] not in row['role_tags']:
                        row['role_tags'].append(winner['role'])
                    groups['capacity']['candidates'].append(winner)
                continue
            if result.get('members_loading'):
                capacity_notes.append(f'{name}：正在核验题材成分')
                continue
            # 没有完整成分时仍可看涨停子样本，但该标记永不进入模拟仓。
            capacity_notes.append(f'{name}：成分未齐，不能确认全题材中军')
            if not all(ls.positive(r[k]) for r in current for k in ('amt_yi', 'cap_yi')):
                continue
            amount = max(r['amt_yi'] for r in current)
            mid = median(r['cap_yi'] for r in current)
            for row in current:
                if row['amt_yi'] == amount and amount >= 15 and row['cap_yi'] >= mid:
                    add('capacity', row, '中军局部观察', [f'{name}：仅比较 {len(current)} 只涨停股，未核验未涨停成员。'],
                        name, extra={'qualified': False})
        groups['exchange']['notice'] = ('板型、换手与高度先确定观察对象，再核对封板质量。'
            if groups['exchange']['candidates'] else '没有板型、换手和高度均可核实的题材候选。')
        groups['capacity']['notice'] = '；'.join(capacity_notes) or '按题材库分支和当日封板成员去重，核验后比较。'
    for key in ("exchange", "capacity"):
        merged = {}
        for cand in groups[key]["candidates"]:
            code = cand.get("code")
            existing = merged.get(code)
            if existing is None:
                merged[code] = dict(cand, evidence=list(cand.get("evidence") or []))
                continue
            themes = [t for t in str(existing.get("theme") or "").split(" / ") if t]
            t_new = str(cand.get("theme") or "").strip()
            if t_new and t_new not in themes:
                themes.append(t_new)
                existing["theme"] = " / ".join(themes)
            if cand.get("opens_only"):
                existing["opens_only"] = True
            if cand.get("qualified") and not existing.get("qualified"):
                existing["qualified"] = True
                if cand.get("role"):
                    existing["role"] = cand["role"]
            for ev in (cand.get("evidence") or []):
                if ev not in existing["evidence"]:
                    existing["evidence"].append(ev)
        groups[key]["candidates"] = list(merged.values())
    _th_rank = {"healthy": 0, "low": 1, "hot": 2, "unknown": 3}
    for key, group in groups.items():
        if key == "exchange":
            group["candidates"].sort(key=lambda row: (-row["current_lbc"], _th_rank.get(row.get("turn_health", "unknown"), 3), -(row.get("amt_yi") or 0.0), row["code"], row["theme"]))
        else:
            group["candidates"].sort(key=lambda row: (-row["current_lbc"], row["code"], row["theme"]))
        if group["candidates"]:
            group["status"] = "observing"
            if key == "height":
                group["notice"] = "仅表示最新样本日的连板身位；可以与换手或中军观察身份同时显示。"
    return result


def _leader_sessions(days, now):
    """Confirm the sample sessions with the index feed, never with pool qdate/weekdays."""
    global _LEADER_SESSION_CACHE
    if now.tzinfo is not None:
        now = now.astimezone(_CHINA_TZ)
    today = now.date().isoformat()
    phase = _market_phase(now)
    cached = _LEADER_SESSION_CACHE
    if cached and cached[0] == phase and time.monotonic() - cached[1] < 60:
        return cached[2][-days:][::-1]
    payload = _ifzq_json("/appstock/app/fqkline/get", {"param": "sh000001,day,,,280,qfq"}, timeout=4, retries=1)
    node = (payload.get("data") or {}).get("sh000001") or {}
    rows = node.get("day") or node.get("qfqday") or []
    opened = now.weekday() < 5 and now.strftime("%H:%M") >= "09:30"
    through = today if opened else (now.date() - timedelta(days=1)).isoformat()
    sessions = {day.replace("-", "") for day in _index_days(rows, through, require_volume=True)}
    if opened and today.replace("-", "") not in sessions:
        if _probe_snapshot_date() == today:
            sessions.add(today.replace("-", ""))
    if not sessions:
        raise ValueError("无法独立核验交易日，未使用工作日或旧缓存推算")
    values = sorted(sessions)
    _LEADER_SESSION_CACHE = (phase, time.monotonic(), values)
    return values[-days:][::-1]


def _build_market_leaders(days, force, *, after_sync=False):
    now = datetime.now(_CHINA_TZ)
    today_s = now.strftime("%Y%m%d")
    result = {
        "requested_days": days, "days": 0, "available": False, "complete": False,
        "trade_date": "", "date_range": "", "sample_dates": [], "missing_dates": [],
        "updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
        "source": "东方财富涨停池", "quote_source": "腾讯行情",
        "classification": "行业涨停聚类（非题材归因）",
        "ranking_rules": "先核验样本与报价；当前连板高度优先，同高度并列；历史高度和人气不替代当前身位。行业容量按最近样本日成交额。",
        "total_zt": 0, "today_zt": 0, "latest_day_zt": 0,
        "multi_board_cnt": 0, "max_lbc": 0, "current_max_lbc": 0,
        "sectors": [], "core_leaders": [], "items": [], "leader_map": {}, "notice": "",
        "data_status": "unavailable",
    }
    fmt = lambda ds: datetime.strptime(ds, "%Y%m%d").date().isoformat()
    # 批量行情只取当前快照，和日历请求并行。实际比对仍以独立核验的最近交易日为准。
    universe = _leader_universe(now.date().isoformat())
    f_quotes = _LIVE_POOL.submit(_leader_quotes, universe, now.date().isoformat(), force) if universe else None
    try:
        calendar = _leader_sessions(280, now)
        sessions = calendar[:days]
    except Exception:
        sessions = []
        result["notice"] = "无法核验最新交易日，暂停龙头识别；请稍后刷新。"
    if not sessions:
        if f_quotes:
            f_quotes.cancel()
        result["notice"] = result["notice"] or "独立交易日数据为空，暂停龙头识别。"
        return _attach_leader_roles(result)
    latest = sessions[0]
    result["trade_date"] = fmt(latest)
    # 年度记录与行情并行，使用独立交易日历，排除当天和未来数据。
    memory_job = None
    if universe and len(calendar) > 5:
        memory_job = _LIVE_POOL.submit(_leader_memory, db.CACHE_DB, db._setting_get('cache_rev', '0'),
                                      tuple(fmt(d) for d in calendar))
    pools, reasons = {}, {}
    f_sentiment = _IO_POOL.submit(_fetch_sentiment_pools, latest, today_s, force)
    f_members = None
    futures = {_IO_POOL.submit(fetch, ds, today_s, force and ds == latest): (target, ds)
               for ds in sessions for fetch, target in ((_fetch_zt_pool_day, pools), (_fetch_leader_themes, reasons))}
    leaders_deadline = time.monotonic() + 8.0
    try:
        for future in as_completed(futures, timeout=max(0.1, leaders_deadline - time.monotonic())):
            target, ds = futures[future]
            try:
                rows = future.result(timeout=0)
            except Exception:
                continue
            if rows is not None:
                target[ds] = rows
                if target is reasons and ds == latest == today_s and universe:
                    # 报价、历史池还在返回时预取可能的主线，最终以交叉核验的成员为准。
                    possible = {}
                    for code, info in rows.items():
                        for tag in info['themes']:
                            possible.setdefault(ls.family(tag), set()).add(code)
                    names = [t for t, codes in possible.items() if len(codes) >= 3]
                    if names:
                        f_members = _LIVE_POOL.submit(_leader_theme_members, names)
    except TimeoutError:
        for future in futures:
            if not future.done():
                future.cancel()
    try:
        sentiment_counts = f_sentiment.result(timeout=max(0.1, min(3.5, leaders_deadline - time.monotonic())))
    except Exception:
        f_sentiment.cancel()
        sentiment_counts = {"zb_count": None, "dt_count": None}
    received = set(pools)
    restored = _restore_leader_history(sessions, pools, reasons)
    result["restored_dates"] = [fmt(ds) for ds in restored]
    missing = [ds for ds in sessions if ds not in pools]
    reasons = {ds: reasons[ds] for ds in sessions if ds in reasons and ds in pools}
    result["sample_dates"] = [fmt(ds) for ds in sessions if ds in pools]
    result["missing_dates"] = [fmt(ds) for ds in sorted(missing, reverse=True)]
    result["days"] = len(pools)
    result["date_range"] = f"{fmt(sessions[-1])} ~ {fmt(latest)}"
    result["complete"] = not missing and len(pools) == days
    by_code, sec_stats, invalid = {}, {}, 0
    for ds in sessions:
        seen = set()
        for row in pools.get(ds, []):
            it = _parse_zt_row(row, set(), {})
            if not it:
                if _is_excluded_zt_row(row):
                    continue
                invalid += 1
                continue
            code, sec = it["code"], it["sector"]
            if code in seen:
                invalid += 1
                continue
            seen.add(code)
            ss = sec_stats.setdefault(sec, {"sector": sec, "count": 0, "dates": set(), "codes": set()})
            ss["count"] += 1
            ss["dates"].add(ds)
            ss["codes"].add(code)
            rec = by_code.get(code)
            if rec is None:
                by_code[code] = {
                    **it, "zt_days": 1, "max_lbc": it["lbc"], "latest_zt": ds == latest,
                    "today_zt": ds == today_s, "today_lbc": it["lbc"] if ds == today_s else 0,
                    "current_lbc": it["lbc"] if ds == latest else 0,
                    "last_zt_date": fmt(ds), "peak_amt_yi": it["amt_yi"], "peak_seal_yi": it["seal_yi"],
                    "live_price": None, "live_pct": None, "quote_date": "", "quote_asof": "", "quote_status": "unavailable",
                }
            else:
                if len(sessions) >= 2 and ds == sessions[1]:
                    rec["previous_lbc"] = it["lbc"]
                rec["zt_days"] += 1
                rec["max_lbc"] = max(rec["max_lbc"], it["lbc"])
                for field in ("amt_yi", "seal_yi"):
                    vals = [v for v in (rec["peak_" + field], it[field]) if v is not None]
                    rec["peak_" + field] = max(vals) if vals else None
    if invalid:
        result["complete"] = False
    items = list(by_code.values())
    try:
        snaps = f_quotes.result(timeout=max(.05, leaders_deadline - time.monotonic())) if f_quotes else {}
    except TimeoutError:
        f_quotes.cancel()
        snaps = {}
    extra = by_code.keys() - snaps.keys()
    if extra and time.monotonic() < leaders_deadline:
        snaps = {**snaps, **_leader_quotes(extra, fmt(latest), True)}
    codes = universe | by_code.keys()
    market = _leader_market(fmt(latest), [fmt(d) for d in calendar[1:11]], codes, snaps)
    result['coverage'] = dict(total=len(codes), verified=len(market['quotes']),
                              inactive=len(market['inactive']), universe=bool(universe))
    quote_now = datetime.now(_CHINA_TZ)
    conflicts, verified = 0, 0
    for it in items:
        it["multi_tag"] = f"{len(pools)}个可用样本日内{it['zt_days']}次涨停"
        sn = snaps.get(it["code"]) or {}
        price, pct = _num_or_none(sn.get("close"), 4), _num_or_none(sn.get("pctChg"), 4)
        meta = _snapshot_quote_metadata(sn, fmt(latest), now=quote_now)
        if sn.get('code', it['code']) != it['code'] or sn.get('status') in ('S', 'D', 'U'):
            meta['quote_status'] = 'invalid'
        it.update({key: meta[key] for key in ("quote_date", "quote_asof", "quote_status")})
        if meta["quote_status"] not in ("live", "snapshot"):
            continue
        if any(it[field] and f"{it['last_zt_date']} {it[field]}" > meta["quote_asof"]
               for field in ("first_seal", "last_seal")):
            it.update(first_seal="", last_seal="", fbt_int=999999, is_auction_sealed=False,
                      seal_time_status="conflict")
        it["live_price"], it["live_pct"] = round(price, 2), round(pct, 2)
        verified += 1
        if it["latest_zt"]:
            limit = _num_or_none(sn.get("limit_up"), 4)
            if (limit is None or limit <= 0 or abs(price - limit) > 0.005
                    or abs(price - it["price"]) > 0.005):
                # Do not advertise a historical/stale pool seal as an actionable current board.
                it["quote_status"] = "conflict"
                it["latest_zt"] = it["today_zt"] = False
                it["current_lbc"] = it["today_lbc"] = 0
                conflicts += 1
    for it in items:
        it["board_label"] = (f"样本日{it['current_lbc']}板 / 区间最高{it['max_lbc']}板" if it["latest_zt"]
                             else f"区间最高{it['max_lbc']}板（当前未封板）" if it["quote_status"] == "conflict"
                             else f"区间最高{it['max_lbc']}板")
    active = [it for it in items if it["latest_zt"]]
    sectors = []
    for sec_name, ss in sec_stats.items():
        current = [it for it in active if it["sector"] == sec_name]
        verified_current = [it for it in current if it["quote_status"] in ("live", "snapshot")]
        mainline = (sec_name != "其他" and len(ss["codes"]) >= 3 and len(current) >= 2
                    and (len(current) >= 3 or len(ss["dates"]) >= 2))
        sectors.append({"sector": sec_name, "count": ss["count"], "unique_stocks": len(ss["codes"]),
                        "active_days": len(ss["dates"]), "today_zt": sum(it["today_zt"] for it in current),
                        "latest_day_zt": len(current), "max_lbc": max((it["current_lbc"] for it in current), default=0),
                        "verified_latest_count": len(verified_current), "quote_verified": bool(current) and len(verified_current) == len(current),
                        "is_mainline": mainline,
                        "total_amt_yi": round(sum(it["amt_yi"] for it in current), 4) if all(it["amt_yi"] is not None for it in current) else None,
                        "total_seal_yi": round(sum(it["seal_yi"] for it in current), 4) if all(it["seal_yi"] is not None for it in current) else None})
    sectors.sort(key=lambda s: (-int(s["is_mainline"]), -s["latest_day_zt"], -s["active_days"], -s["count"], s["sector"]))
    def assign(group, field, role, cls):
        if not group:
            return
        height = max(it[field] for it in group)
        for it in group:
            if it[field] == height and not it["role"] and it["quote_status"] in ("live", "snapshot"):
                it["role"], it["role_cls"] = role, cls
                it["leader_reason"] = (f"{fmt(latest)} 涨停池 · 当前{it['current_lbc']}连板 · {it['sector']} · "
                    f"样本内{it['zt_days']}次涨停；同高度并列，人气不参与身位排名")
    if result["complete"]:
        assign([it for it in active if it["current_lbc"] >= 2], "current_lbc", "连板高度候选", "role-space")
        assign([it for it in active if it["current_lbc"] >= 2 and not it["is_auction_sealed"] and it["first_seal"] and it["open_times"] is not None], "current_lbc", "换手高度候选", "role-sector")
        for sec in sectors:
            if not sec["is_mainline"]:
                continue
            group = [it for it in active if it["sector"] == sec["sector"]]
            assign([it for it in group if it["current_lbc"] >= 2], "current_lbc", "行业领涨候选", "role-sector")
            assign([it for it in group if it["amt_yi"] is not None and it["amt_yi"] >= 15], "amt_yi", "行业容量候选", "role-mid")
    role_order = {"连板高度候选": 4, "换手高度候选": 3, "行业领涨候选": 2, "行业容量候选": 1}
    items.sort(key=lambda it: (-role_order.get(it["role"], 0), -int(it["latest_zt"]), -it["current_lbc"], -it["zt_days"], -it["max_lbc"], it["code"]))
    core = [it for it in items if it["role"]]
    notice = []
    if restored:
        notice.append("、".join(result["restored_dates"]) + " 历史样本已逐股核对代码与收盘价")
    if missing:
        label = "样本缺失或两源成分、价格冲突：" if received - pools.keys() else "样本缺失："
        notice.append(label + "、".join(result["missing_dates"]) + "；未用更早日期补齐，暂停候选认定")
    if len(sessions) < days:
        notice.append(f"仅核验到{len(sessions)}个交易日，少于请求的{days}日，暂停候选认定")
    if invalid:
        notice.append(f"{invalid}条记录字段异常，暂停候选认定")
    if conflicts:
        notice.append(f"{conflicts}只涨停池与同日报价不一致，已撤销其当前涨停标记及候选资格")
    if verified < len(items):
        notice.append(f"{len(items)-verified}只缺少有效的同日最新报价，不参与候选认定")
    time_conflicts = sum(it["seal_time_status"] == "conflict" for it in items)
    if time_conflicts:
        notice.append(f"{time_conflicts}只封板时间前后冲突或晚于报价，已剔除其时间证据")
    if latest != today_s:
        notice.append(f"展示最近已核验交易日 {fmt(latest)}，不是今日行情")
    result.update({"available": latest in pools, "data_status": "ok" if result["complete"] and not conflicts and verified == len(items) else "degraded",
                   "total_zt": len(items), "today_zt": sum(it["today_zt"] for it in items), "latest_day_zt": len(active),
                   "multi_board_cnt": sum(it["max_lbc"] >= 2 for it in items), "max_lbc": max((it["max_lbc"] for it in items), default=0),
                   "current_max_lbc": max((it["current_lbc"] for it in active), default=0),
                   "sectors": sectors, "items": items, "core_leaders": core, "notice": "；".join(notice),
                   "leader_map": {it["code"]: {"role": it["role"], "role_cls": it["role_cls"], "sector": it["sector"],
                       "lbc": it["current_lbc"], "board_label": it["board_label"], "reason": it["leader_reason"],
                       "quote_asof": it["quote_asof"]} for it in core if it["today_zt"]}})
    _compute_sentiment(result, pools, sessions, active, sentiment_counts)
    _attach_leader_themes(result, pools, sessions, reasons)
    evidence_now = datetime.now(_CHINA_TZ)
    if "09:25" <= evidence_now.strftime("%H:%M") < "09:30" and any(
            _leader_evidence_quote(snap, code, evidence_now.date().isoformat(), evidence_now)["quote_status"] == "auction"
            for code, snap in snaps.items() if code in by_code):
        result["workflow"]["evidence_date"] = evidence_now.date().isoformat()
    mainlines = {t['theme']: t['member_codes'] for t in result['themes'] if t['is_mainline']}
    if mainlines and f_members:
        try:
            verified = f_members.result(timeout=5 if after_sync else .6)
            market['members'] = {t: verified[t] | set(codes) for t, codes in mainlines.items() if t in verified}
        except TimeoutError:
            result['members_loading'] = True  # 页面先显示其余结果，未核验的成分不能用于交易。
    result['pending_themes'] = sorted(mainlines.keys() - market['members'].keys())
    _attach_leader_roles(result, market)
    _attach_board_ladder(result, active)
    result["trend_midcaps"] = (
        _fetch_trend_midcaps(
            market, {it["code"] for it in active},
            [s["sector"] for s in sectors if s.get("is_mainline") and s['quote_verified']],
            mainlines,
        )
        if result["complete"] else []
    )
    result['leader_memory'] = None
    if memory_job and result['complete']:
        try:
            # 380天热库冷启动全表扫描约需 2~3 秒（后续命中 LRU 缓存毫秒级返回），给足首查余量
            memory = memory_job.result(timeout=8.0)
            if memory is not None and market['quotes']:
                result['leader_memory'] = ls.watchlist(market, tuple(map(fmt, calendar)), memory, result,
                                                       *_cached_hot_code_sets(fmt(latest)))
        except (sqlite3.Error, TimeoutError, ValueError, TypeError):
            logging.exception('龙头历史暂不可用')
    try:
        closed = calendar[1:40] if latest == today_s and now.hour < 15 else calendar[:40]
        result['tracking'] = ls.tracking(result, [fmt(d) for d in closed], market['quotes'],
                                         record=latest == today_s and now.hour >= 15)
    except (sqlite3.Error, ValueError, TypeError):
        logging.exception('龙头收盘跟踪暂不可用')
        result['tracking'] = None
    result["updated_at"] = datetime.now(_CHINA_TZ).strftime("%Y-%m-%d %H:%M:%S")
    return result


def fetch_market_leaders(force=False, days=5, *, after_sync=False):
    """Verified limit-up evidence, not a promise of thematic leadership or future returns."""
    days = 1 if int(days or 5) <= 1 else (10 if int(days) >= 10 else 5)

    def cached_result(phase):
        with _LEADERS_LOCK:
            cached = _LEADERS_CACHE.get(days)
        if not cached or cached[2] != phase:
            return None
        prior = cached[1]
        closed = (phase[1] == 6 and prior.get('data_status') == 'ok' and prior.get('theme_complete')
                  and not prior.get('pending_themes') and prior.get('tracking') is not None
                  and prior.get('leader_memory') is not None
                  and prior.get('trade_date') == phase[0].isoformat())
        ttl = 2 if prior.get('members_loading') else 300 if closed else _LEADERS_TTL
        return prior if time.monotonic() - cached[0] < ttl else None

    if not force and (hit := cached_result(_market_phase(datetime.now(_CHINA_TZ)))) is not None:
        return hit
    # ponytail: 仅重建时串行以共用整轮报价；不同周期频繁同时未命中时再拆锁。
    with _LEADERS_FETCH_LOCK:
        phase = _market_phase(datetime.now(_CHINA_TZ))
        if force:
            with _LEADERS_LOCK:
                _LEADERS_CACHE.pop(days, None)
        elif (hit := cached_result(phase)) is not None:
            return hit
        result = _build_market_leaders(days, force, after_sync=after_sync)
        result['snapshot_id'] = str(time.time_ns())
        with _LEADERS_LOCK:
            _LEADERS_CACHE[days] = (time.monotonic(), result, phase)
        return result


def _leader_evidence_quote(snapshot, code, day, now):
    """Only this evidence path accepts a fresh, executed post-auction snapshot."""
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    meta = _snapshot_quote_metadata(snapshot, day, now=now)
    if (snapshot.get("code", code) != code
            or any(isinstance(snapshot.get(key), bool) for key in ("close", "prev_close", "pctChg"))):
        return {**meta, "quote_status": "invalid"}
    if meta["quote_status"] != "stale":
        return meta
    stamp = _quote_stamp(snapshot.get("quote_ts"), now=now)
    try:
        values = [snapshot[key] for key in ("open", "high", "low", "close", "amount", "volume")]
        if (stamp and day == now.date().isoformat() == snapshot.get("date")
                and stamp.weekday() < 5 and "09:25" <= now.strftime("%H:%M") < "09:30"
                and "09:25" <= stamp.strftime("%H:%M") < "09:30"
                and 0 <= (now - stamp).total_seconds() <= 120
                and all(not isinstance(v, bool) and math.isfinite(float(v)) and float(v) > 0 for v in values)
                and all(Decimal(str(v)) == Decimal(str(values[0])) for v in values[1:4])
                and abs(float(values[4]) / float(values[0]) - float(values[5])) <= 100.01):
            meta["quote_status"] = "auction"
    except (KeyError, TypeError, ValueError, OverflowError):
        pass
    return meta


def _leader_candidate_checks(code, day, snapshot, intraday, previous_date, previous,
                             auction_amount=None, auction_source="", *, expected_previous_date=""):
    """Independent observations, never a synthesized buy score or a leadership verdict."""
    now = datetime.now(_CHINA_TZ)
    snapshot = snapshot if isinstance(snapshot, dict) else {}
    previous = previous if isinstance(previous, dict) else {}
    intraday = intraday if isinstance(intraday, dict) else {}
    meta = _leader_evidence_quote(snapshot, code, day, now)
    quote_ok = meta["quote_status"] in ("live", "snapshot", "auction")
    def number(value):
        try:
            value = None if isinstance(value, bool) else float(value)
            return value if value is not None and math.isfinite(value) else None
        except (TypeError, ValueError, OverflowError):
            return None
    opening, basis = number(snapshot.get("open")), number(snapshot.get("prev_close"))
    checks = []
    def add(key, label, status, value, notice):
        checks.append(dict(key=key, label=label, status=status, value=value, notice=notice))
    opening_pct = (opening / basis - 1) * 100 if quote_ok and opening and basis and opening > 0 and basis > 0 else None
    # Compare monetary values before display rounding; these are user-selected observation intervals.
    opening_match = (Decimal(str(basis)) * Decimal("1.03") <= Decimal(str(opening))
                     <= Decimal(str(basis)) * Decimal("1.07")) if opening_pct is not None else False
    add("opening", "高开观察区间", "unavailable" if opening_pct is None else "observed" if opening_match else "not_met",
        f"高开{opening_pct:.4f}%" if opening_pct is not None else "开盘或参考昨收未核验",
        "3%–7%仅为所选观察区间，不是收益保证；开盘涨停不代表全天一字板。")
    prev_amount = number((previous or {}).get("amount"))
    amount = number(auction_amount)
    previous_ok = bool(expected_previous_date and previous_date == expected_previous_date and previous_date < day
                       and (previous or {}).get("code", code) == code and (previous or {}).get("date", previous_date) == previous_date)
    amount_ok = (quote_ok and previous_ok and prev_amount is not None and prev_amount > 0
                 and amount is not None and amount > 0
                 and auction_source in ("snapshot_0925", "trends_0925", "trades_0925", "verified_ledger"))
    if meta["quote_status"] == "auction" and auction_source == "snapshot_0925":
        amount_ok = bool(amount_ok and number(snapshot.get("amount")) == amount)
    if amount_ok:
        raw_amount, raw_previous = Decimal(str(amount)), Decimal(str(prev_amount))
        ratio = raw_amount * 100 / raw_previous
        match = raw_previous * Decimal("0.08") <= raw_amount <= raw_previous * Decimal("0.15")
        add("auction_ratio", "竞价成交额 / 昨日全天额", "observed" if match else "not_met",
            f"{ratio:.6f}%（竞价{amount:.2f}元 / {previous_date}全天{prev_amount:.2f}元）",
            f"原始金额比较8%–15%区间，未用取整展示数重算；来源{auction_source}。不是封单或净流入。")
    else:
        add("auction_ratio", "竞价成交额 / 昨日全天额", "unavailable", "原始竞价成交额或严格前一交易日日线未核验",
            "仅接受带日期的09:25撮合后实际成交金额；不以09:30量、价格×取整手数或盘后封单补算。")
    previous_close, previous_open = number((previous or {}).get("close")), number((previous or {}).get("open"))
    previous_high, previous_pct = number((previous or {}).get("high")), number((previous or {}).get("pctChg"))
    if (previous_ok and opening_pct is not None and previous_close and previous_close > 0
            and previous_open and previous_open > 0 and previous_high and previous_high >= previous_close
            and previous_pct is not None and previous.get("pctChg_available") is not False):
        weak = previous_pct <= 1.5 or previous_close < previous_open or previous_high / previous_close - 1 >= .03
        add("weak_to_strong", "昨日弱势与今日高开观察", "observed" if weak and opening_pct > 0 else "not_met",
            f"昨日涨跌{previous_pct:.4f}%；今日开盘{opening_pct:+.4f}%",
            "只比较昨日收盘结构与今日开盘，不等于分歧日承接、弱转强成功或回封确认。")
    else:
        add("weak_to_strong", "昨日弱势与今日高开观察", "unavailable", "相邻交易日日线或开盘证据不足",
            "前日缺失不使用更早一天替代。")
    points = intraday.get("points") or []
    intraday_quote = intraday.get("quote") or {}
    intraday_quote = dict(intraday_quote) if isinstance(intraday_quote, dict) else {}
    intraday_quote["prev_close"] = (intraday or {}).get("prev_close", intraday_quote.get("prev_close"))
    minute_meta = _snapshot_quote_metadata(intraday_quote, day, now=now)
    valid_points, last_minute = [], ""
    minute_ok = (quote_ok and (intraday or {}).get("code") == code and (intraday or {}).get("date") == day
                 and intraday_quote.get("code", code) == code
                 and intraday.get("quote_ts") == intraday_quote.get("quote_ts")
                 and minute_meta["quote_status"] in ("live", "snapshot")
                 and number(intraday_quote.get("prev_close")) == basis)
    if not isinstance(points, list):
        minute_ok, points = False, []
    for point in points:
        if not isinstance(point, dict):
            minute_ok = False
            break
        hm = point.get("hhmm", "")
        price, average = number(point.get("price")), number(point.get("avg"))
        if (not isinstance(hm, str) or not re.fullmatch(r"(?:09|10|11|13|14|15):[0-5][0-9]", hm)
                or not ("09:30" <= hm <= "11:30" or "13:00" <= hm <= "15:00") or hm <= last_minute
                or price is None or price <= 0 or average is None or average <= 0):
            minute_ok = False
            break
        valid_points.append((hm, price, average))
        last_minute = hm
    stamp = _quote_stamp(intraday_quote.get("quote_ts"), now=now)
    if not valid_points or stamp is None:
        minute_ok = False
    else:
        quote_hm = min(stamp.strftime("%H:%M"), "15:00")
        if "11:30" < quote_hm < "13:00":
            quote_hm = "11:30"
        lag = (datetime.strptime(quote_hm, "%H:%M") - datetime.strptime(last_minute, "%H:%M")).total_seconds()
        minute_ok = bool(minute_ok and 0 <= lag <= 60)
    if minute_ok:
        above = sum(price >= average for _, price, average in valid_points)
        add("vwap", "分钟采样与成交均价", "observed",
            f"{valid_points[0][0]}–{last_minute}共{len(valid_points)}个有效采样，{above}个价格不低于VWAP；末点{valid_points[-1][1]:.3f} / 均价{valid_points[-1][2]:.3f}",
            "仅为源提供的分钟采样；没有分钟最低价和逐笔订单，不能断言未破均线、承接强或快速回封。")
    else:
        add("vwap", "分钟采样与成交均价", "unavailable", "分时日期、报价时刻、分钟顺序或VWAP未完整核验",
            "不把is_live标签、缺失均价、过期或错日分时当作承接证据。")
    for key, label, notice in (
        ("catalyst", "催化级别与业务贴合", "来源题材标签不是发行人公告，尚未逐条核验政策原文、主营贡献及催化时间。"),
        ("disclosure", "减持、解禁与筹码风险", "没有完整公告及持仓成本分布，不能显示已排雷或假设没有风险。"),
        ("limit_orders", "09:25一字与封单共识", "未保存完整题材成员的09:25委托队列与流通市值，无法核验3只一字、最大封单和封单市值比。"),
        ("leadership", "抗分歧与板块号召力", "后封先后与分钟均线不足以证明因果带动；需完整成员分时、逐笔委托和分歧阶段证据，暂不授予总龙结论。"),
    ):
        add(key, label, "unavailable", "证据不足，待核验", notice)
    return {"code": code, "trade_date": day, "quote_asof": meta["quote_asof"],
            "status": "observing" if quote_ok else "paused", "checks": checks,
            "notice": "每项独立核验，不合成为买入分数；缺项不会按通过处理。结果只对应所示日期与报价时刻。"}


def fetch_leader_candidate_evidence(code, day):
    """Read-only, on-demand evidence for one stock; never scan or trade the universe."""
    now = datetime.now(_CHINA_TZ)
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.[0-9]{6}", code):
        raise ValueError("股票代码无效")
    try:
        if not isinstance(day, str) or datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day:
            raise ValueError()
        sessions = _leader_sessions(2, now)
    except (ValueError, TypeError):
        raise ValueError("无法核验所选交易日") from None
    auction_day = day == now.date().isoformat() and "09:25" <= now.strftime("%H:%M") < "09:30"
    if not sessions or day.replace("-", "") != sessions[0] and not auction_day:
        raise ValueError("只核验最新已确认交易日，请刷新主线龙头后重试；未用今日分时填补历史日期")
    prior_sessions = [ds for ds in sessions if ds < day.replace("-", "")]
    expected_previous = datetime.strptime(prior_sessions[0], "%Y%m%d").date().isoformat() if prior_sessions else ""
    with ThreadPoolExecutor(max_workers=2) as pool:
        quote_future = pool.submit(_fetch_tencent_snapshots, [code], timeout=3, attempts=1)
        minute_future = pool.submit(fetch_intraday_minute, code, include_auction=False)
        try:
            snapshot = (quote_future.result() or {}).get(code) or {}
        except Exception:
            snapshot = {}
        try:
            intraday = minute_future.result()
        except Exception:
            intraday = None
    now = datetime.now(_CHINA_TZ)
    meta = _leader_evidence_quote(snapshot, code, day, now)
    if day.replace("-", "") != sessions[0] and meta["quote_status"] != "auction":
        raise ValueError("未取得当日有效的09:25撮合后快照，未将今日假定为交易日")
    try:
        previous_date, previous_map = db.prev_day_summary(day)
        previous = previous_map.get(code) or {}
        observations = db.auction_observations_load(day)
        amount = db.auction_log_verified_amounts(day, snapshots={code: snapshot}).get(code)
        source = "verified_ledger" if amount is not None else ""
    except (OSError, sqlite3.Error, ValueError, TypeError):
        previous_date, previous, observations, amount, source = "", {}, {}, None, ""
    observation = observations.get(code) or {}
    if meta["quote_status"] == "auction":
        amount, source = snapshot["amount"], "snapshot_0925"
    try:
        stamp = _quote_stamp(observation.get("quote_ts"), now=now)
        observed_amount = observation.get("amount")
        if (stamp and stamp.date().isoformat() == day and "09:25" <= stamp.strftime("%H:%M") < "09:30"
                and snapshot.get("date") == day and isinstance(observed_amount, (int, float))
                and not isinstance(observed_amount, bool) and math.isfinite(observed_amount) and observed_amount > 0
                and all(round(float(observation[key]), 2) == round(float(snapshot[key]), 2)
                        for key in ("open", "prev_close"))):
            amount, source = observed_amount, "snapshot_0925"
    except (TypeError, ValueError, KeyError):
        pass
    if amount is None and meta["quote_status"] in ("live", "snapshot", "auction"):
        opening, basis = snapshot.get("open"), snapshot.get("prev_close")
        amount = fetch_auction_amount(code, day, opening, basis)
        source = "trends_0925" if amount is not None else ""
        if amount is None:
            amount = fetch_tencent_auction_amount(code, day, opening, basis)
            source = "trades_0925" if amount is not None else ""
    result = _leader_candidate_checks(code, day, snapshot, intraday, previous_date, previous, amount, source,
                                      expected_previous_date=expected_previous)
    result["fetched_at"] = datetime.now(_CHINA_TZ).isoformat(timespec="seconds")
    return result


# ==================== 公开免 Key 实时资讯兜底（高频缓存 + 单飞去重 + 失败熔断） ====================
_NEWS_FB_LOCK = threading.Lock()
_NEWS_FB_CACHE = OrderedDict()  # key -> (ts_mono, ttl, payload)
_NEWS_FB_INFLIGHT = {}          # key -> threading.Event
_NEWS_FB_COOL_UNTIL = {}        # source_name -> mono_ts
_NEWS_FB_MAX_CACHE = 64
_NEWS_FB_TIMEOUT = 2.8
_NEWS_FB_COOLDOWN_SEC = 120.0
_NEWS_FB_HTML_TAG_RE = re.compile(r"<[^>]+>")
_NEWS_FB_UA = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"


def _news_fb_safe_url(url):
    s = str(url or "").strip()
    return s if s.startswith(("https://", "http://")) else ""


def _news_fb_cache_get(key, *, min_ttl=None):
    now = time.monotonic()
    with _NEWS_FB_LOCK:
        entry = _NEWS_FB_CACHE.get(key)
        if not entry:
            return None
        ts, ttl, val = entry
        eff = ttl if min_ttl is None else min(ttl, min_ttl)
        if now - ts <= eff:
            _NEWS_FB_CACHE.move_to_end(key)
            return val
    return None


def _news_fb_cache_set(key, ttl, val):
    with _NEWS_FB_LOCK:
        _NEWS_FB_CACHE[key] = (time.monotonic(), float(ttl), val)
        _NEWS_FB_CACHE.move_to_end(key)
        while len(_NEWS_FB_CACHE) > _NEWS_FB_MAX_CACHE:
            _NEWS_FB_CACHE.popitem(last=False)


def _news_fb_is_cooled(src_key):
    with _NEWS_FB_LOCK:
        return time.monotonic() < _NEWS_FB_COOL_UNTIL.get(src_key, 0.0)


def _news_fb_mark_failed(src_key):
    with _NEWS_FB_LOCK:
        _NEWS_FB_COOL_UNTIL[src_key] = time.monotonic() + _NEWS_FB_COOLDOWN_SEC


def _news_fb_reset_state():
    with _NEWS_FB_LOCK:
        _NEWS_FB_CACHE.clear()
        _NEWS_FB_COOL_UNTIL.clear()


def _news_fb_run_singleflight(key, loader, *, ttl=30.0, force=False, min_force_ttl=8.0):
    """TTL 缓存 + 单飞合并：同一 key 并发请求只发一次外网 HTTP。"""
    hit = _news_fb_cache_get(key, min_ttl=(min_force_ttl if force else None))
    if hit is not None:
        return hit
    wait_ev = None
    with _NEWS_FB_LOCK:
        ev = _NEWS_FB_INFLIGHT.get(key)
        if ev is not None:
            wait_ev = ev
        else:
            ev = threading.Event()
            _NEWS_FB_INFLIGHT[key] = ev
    if wait_ev is not None:
        wait_ev.wait(timeout=4.0)
        hit = _news_fb_cache_get(key)
        if hit is not None:
            return hit
    try:
        res = loader()
        if isinstance(res, dict) and res.get("available"):
            _news_fb_cache_set(key, ttl, res)
        return res
    finally:
        if wait_ev is None:
            with _NEWS_FB_LOCK:
                done_ev = _NEWS_FB_INFLIGHT.pop(key, None)
            if done_ev is not None:
                done_ev.set()


def _fetch_ths_public_flash(tag_id, limit=30):
    """同花顺公开 7×24 实时快讯（免 Key，含原文链接与关联个股）。"""
    tag_param = str(tag_id) if tag_id in (21103, 21111, 34843) else ""
    resp = _http_session().get(
        "https://news.10jqka.com.cn/tapp/news/push/stock/",
        params={"page": 1, "tag": tag_param, "track": "website", "pagesize": limit},
        headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://news.10jqka.com.cn/realtimenews.html"},
        timeout=_NEWS_FB_TIMEOUT,
    )
    resp.raise_for_status()
    rows = ((resp.json() or {}).get("data") or {}).get("list") or []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts = row.get("ctime") or row.get("rtime")
        dt = None
        try:
            if ts is not None:
                dt = datetime.fromtimestamp(float(ts), tz=_CHINA_TZ)
        except (TypeError, ValueError, OSError):
            dt = None
        raw_tags = []
        for t in (row.get("tags") or []):
            if isinstance(t, dict) and t.get("name"):
                raw_tags.append(str(t["name"]).strip())
        mentions = []
        seen_sym = set()
        for sk in (row.get("stock") or []):
            if not isinstance(sk, dict):
                continue
            sym = str(sk.get("stockCode") or "").strip()
            nm = str(sk.get("name") or "").strip()
            if re.fullmatch(r"\d{6}", sym) and nm and sym not in seen_sym:
                seen_sym.add(sym)
                mentions.append({"symbol": sym, "name": nm})
        imp_raw = str(row.get("import") or "").strip()
        important = imp_raw in ("2", "3", "4", "5") or str(row.get("color") or "").lower() == "red"
        items.append({
            "id": str(row.get("id") or ""),
            "seq": str(row.get("seq") or row.get("id") or ""),
            "encoded_seq": "",
            "title": str(row.get("title") or "").strip(),
            "summary": str(row.get("digest") or "").strip(),
            "url": _news_fb_safe_url(row.get("url") or row.get("shareUrl")),
            "tags": raw_tags[:4],
            "mentions": mentions[:8],
            "important": important,
            "source": "同花顺公开快讯",
            "time_str": dt.strftime("%H:%M") if dt else "",
            "datetime_str": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
            "date_str": dt.strftime("%m-%d") if dt else "",
        })
    return items


def _fetch_em_public_flash(fast_col, limit=30):
    """东方财富公开 7×24 实时快讯（免 Key，保留加红重点标记）。"""
    resp = _http_session().get(
        "https://np-listapi.eastmoney.com/comm/web/getFastNewsList",
        params={
            "client": "web", "biz": "web_724", "fastColumn": str(fast_col),
            "sortEnd": "", "pageSize": limit, "req_trace": str(int(time.time() * 1000)),
        },
        headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://kuaixun.eastmoney.com/"},
        timeout=_NEWS_FB_TIMEOUT,
    )
    resp.raise_for_status()
    rows = ((resp.json() or {}).get("data") or {}).get("fastNewsList") or []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        code_id = str(row.get("code") or "").strip()
        show_t = str(row.get("showTime") or "").strip()
        date_str = show_t[5:10] if len(show_t) >= 16 else ""
        time_str = show_t[11:16] if len(show_t) >= 16 else ""
        important = bool(row.get("titleColor"))
        url = _news_fb_safe_url(row.get("url")) or (f"https://finance.eastmoney.com/a/{code_id}.html" if re.fullmatch(r"\d{10,24}", code_id) else "")
        items.append({
            "id": code_id,
            "seq": code_id,
            "encoded_seq": "",
            "title": str(row.get("title") or "").strip(),
            "summary": str(row.get("summary") or "").strip(),
            "url": url,
            "tags": ["重点"] if important else [],
            "mentions": [],
            "important": important,
            "source": "东方财富7×24",
            "time_str": time_str,
            "datetime_str": show_t,
            "date_str": date_str,
        })
    return items


def _fetch_wscn_public_flash(channel, limit=25):
    """华尔街见闻公开快讯（港股/美股/期货及宏观兜底）。"""
    resp = _http_session().get(
        "https://api-one-wscn.awtmt.com/apiv1/content/lives",
        params={"channel": channel, "client": "pc", "limit": limit, "first_page": "true"},
        timeout=_NEWS_FB_TIMEOUT,
    )
    resp.raise_for_status()
    rows = ((resp.json() or {}).get("data") or {}).get("items") or []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts = row.get("display_time")
        dt = None
        try:
            if ts is not None:
                dt = datetime.fromtimestamp(float(ts), tz=_CHINA_TZ)
        except (TypeError, ValueError, OSError):
            dt = None
        body = str(row.get("content_text") or "").strip()
        if not body and row.get("content"):
            body = re.sub(r"\s+", " ", _NEWS_FB_HTML_TAG_RE.sub(" ", str(row.get("content")))).strip()
        title = str(row.get("title") or "").strip() or body[:52]
        score = int(row.get("score") or 0) if str(row.get("score") or "").isdigit() else 0
        items.append({
            "id": str(row.get("id") or ""),
            "seq": str(row.get("id") or ""),
            "encoded_seq": "",
            "title": title,
            "summary": body,
            "url": _news_fb_safe_url(row.get("uri")),
            "tags": [],
            "mentions": [],
            "important": score >= 2,
            "source": "华尔街见闻",
            "time_str": dt.strftime("%H:%M") if dt else "",
            "datetime_str": dt.strftime("%Y-%m-%d %H:%M:%S") if dt else "",
            "date_str": dt.strftime("%m-%d") if dt else "",
        })
    return items


def _fetch_sina_public_flash(limit=25):
    """新浪财经 7×24 直播流（末级公开兜底）。"""
    resp = _http_session().get(
        "https://zhibo.sina.com.cn/api/zhibo/feed",
        params={"page": 1, "page_size": limit, "zhibo_id": 152, "tag_id": 0, "dire": "f", "dpc": 1},
        headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://finance.sina.com.cn/7x24/"},
        timeout=_NEWS_FB_TIMEOUT,
    )
    resp.raise_for_status()
    rows = ((((resp.json() or {}).get("result") or {}).get("data") or {}).get("feed") or {}).get("list") or []
    items = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        text = re.sub(r"\s+", " ", _NEWS_FB_HTML_TAG_RE.sub(" ", str(row.get("rich_text") or ""))).strip()
        if not text:
            continue
        m_title = re.match(r"【([^】]{2,60})】", text)
        title = m_title.group(1).strip() if m_title else text[:52]
        ct = str(row.get("create_time") or "").strip()
        raw_tags = [str(t.get("name") or "").strip() for t in (row.get("tag") or []) if isinstance(t, dict) and t.get("name")]
        items.append({
            "id": str(row.get("id") or ""),
            "seq": str(row.get("id") or ""),
            "encoded_seq": "",
            "title": title,
            "summary": text,
            "url": _news_fb_safe_url(row.get("docurl")),
            "tags": raw_tags[:3],
            "mentions": [],
            "important": "焦点" in raw_tags,
            "source": "新浪财经7×24",
            "time_str": ct[11:16] if len(ct) >= 16 else "",
            "datetime_str": ct,
            "date_str": ct[5:10] if len(ct) >= 16 else "",
        })
    return items


_FLASH_FALLBACK_ROUTES = {
    21103: (("ths", "同花顺公开快讯 · 兜底", 21103), ("em", "东方财富7×24 · 兜底", "102"), ("sina", "新浪财经7×24 · 兜底", None)),
    21111: (("ths", "同花顺公开快讯 · 兜底", 21111), ("em", "东方财富7×24 · 兜底", "103"), ("sina", "新浪财经7×24 · 兜底", None)),
    34843: (("ths", "同花顺公开快讯 · 兜底", 34843), ("em", "东方财富7×24 · 兜底", "103"), ("sina", "新浪财经7×24 · 兜底", None)),
    21105: (("em", "东方财富港股快讯 · 兜底", "106"), ("wscn", "华尔街见闻 · 兜底", "hk-stock-channel"), ("sina", "新浪财经7×24 · 兜底", None)),
    21107: (("em", "东方财富全球快讯 · 兜底", "105"), ("wscn", "华尔街见闻 · 兜底", "us-stock-channel"), ("sina", "新浪财经7×24 · 兜底", None)),
    33775: (("em", "东方财富商品快讯 · 兜底", "107"), ("wscn", "华尔街见闻 · 兜底", "commodity-channel"), ("sina", "新浪财经7×24 · 兜底", None)),
}


def fetch_news_flash_fallback(*, tag_id=21103, seq="0", force=False):
    """HiThink 不可用时的免 Key 公开 7×24 快讯多级兜底（带 TTL 缓存、单飞去重与失败熔断）。"""
    tid = int(tag_id or 21103)
    if tid not in _FLASH_FALLBACK_ROUTES:
        tid = 21103
    routes = _FLASH_FALLBACK_ROUTES[tid]

    def _load():
        for kind, label, arg in routes:
            cool_key = f"flash:{kind}:{arg}"
            if _news_fb_is_cooled(cool_key):
                continue
            try:
                if kind == "ths":
                    items = _fetch_ths_public_flash(arg, limit=30)
                elif kind == "em":
                    items = _fetch_em_public_flash(arg, limit=30)
                elif kind == "wscn":
                    items = _fetch_wscn_public_flash(arg, limit=25)
                else:
                    items = _fetch_sina_public_flash(limit=25)
                if items:
                    return {
                        "available": True,
                        "fallback": True,
                        "source": label,
                        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
                        "tag_id": tid,
                        "tags": list(hithink.NEWS_FLASH_TAGS),
                        "items": items,
                        "next_seq": "",
                    }
            except Exception:
                _news_fb_mark_failed(cool_key)
                continue
        return {
            "available": False,
            "fallback": True,
            "reason": "公开快讯兜底源暂时不可用，请稍后重试",
            "tag_id": tid,
            "tags": list(hithink.NEWS_FLASH_TAGS),
            "items": [],
            "next_seq": "",
        }

    return _news_fb_run_singleflight(("flash_fb", tid), _load, ttl=30.0, force=force, min_force_ttl=8.0)


def fetch_stock_news_fallback(code_or_ths, *, force=False):
    """HiThink 不可用时的个股公告与关联快讯免 Key 兜底（东方财富公告 + 同花顺公开快讯匹配）。"""
    raw = str(code_or_ths or "").strip().upper()
    if re.fullmatch(r"(?:SH|SZ|BJ)\.\d{6}", raw):
        mkt, sym = raw.split(".", 1)
    elif re.fullmatch(r"\d{6}\.(?:SH|SZ|BJ)", raw):
        sym, mkt = raw.split(".", 1)
    elif re.fullmatch(r"\d{6}", raw):
        sym = raw
        mkt = "SH" if raw.startswith(("6", "9")) and not raw.startswith("92") else ("BJ" if raw.startswith(("43", "83", "87", "88", "92")) else "SZ")
    else:
        return {"available": False, "fallback": True, "reason": "请输入有效的 6 位 A 股代码", "thscode": "", "news": [], "notices": []}

    ths = f"{sym}.{mkt}"
    std_code = f"{mkt.lower()}.{sym}"

    def _load():
        notices = []
        cool_key = "stock:em_notice"
        if not _news_fb_is_cooled(cool_key):
            try:
                resp = _http_session().get(
                    "https://np-anotice-stock.eastmoney.com/api/security/ann",
                    params={"page_size": 20, "page_index": 1, "ann_type": "A", "client_source": "web", "stock_list": sym},
                    headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://data.eastmoney.com/"},
                    timeout=_NEWS_FB_TIMEOUT + 0.5,
                )
                resp.raise_for_status()
                for row in (((resp.json() or {}).get("data") or {}).get("list") or []):
                    if not isinstance(row, dict):
                        continue
                    art_code = str(row.get("art_code") or "").strip()
                    title = str(row.get("title") or row.get("title_ch") or "").strip()
                    dt_s = str(row.get("notice_date") or row.get("display_time") or "").strip()[:10]
                    url = f"https://data.eastmoney.com/notices/detail/{sym}/{art_code}.html" if re.fullmatch(r"[A-Za-z0-9_-]{6,40}", art_code) else ""
                    if title:
                        notices.append({"seq": "", "title": title, "date": dt_s, "url": url})
            except Exception:
                _news_fb_mark_failed(cool_key)

        # 复用已缓存的同花顺公开快讯，零额外耗时提取提及该股的实时新闻
        news = []
        cached_flash = _news_fb_cache_get(("flash_fb", 21103))
        for item in ((cached_flash or {}).get("items") or []):
            if any(m.get("symbol") == sym for m in (item.get("mentions") or [])):
                news.append({
                    "id": item.get("id") or "",
                    "title": item.get("title") or "",
                    "source": item.get("source") or "公开快讯",
                    "summary": item.get("summary") or "",
                    "url": item.get("url") or "",
                    "time_str": f"{item.get('date_str', '')} {item.get('time_str', '')}".strip(),
                    "datetime_str": item.get("datetime_str") or "",
                })
        if not notices and not news:
            return {
                "available": False, "fallback": True, "reason": "公开个股公告兜底源暂不可用",
                "thscode": ths, "code": std_code, "news": [], "notices": [],
            }
        return {
            "available": True,
            "fallback": True,
            "source": "东方财富公告 · 兜底",
            "reason": "",
            "thscode": ths,
            "code": std_code,
            "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
            "news": news,
            "news_has_more": False,
            "news_next_offset": "",
            "notices": notices,
            "notice_types": [],
            "notice_next_ctime": "",
        }

    return _news_fb_run_singleflight(("stock_news_fb", sym), _load, ttl=120.0, force=force, min_force_ttl=15.0)


# ==================== 热门板块实时成分股（同花顺精确口径主源 + 东财板块兜底 + 缓存单飞） ====================
_PLATE_STOCKS_LOCK = threading.Lock()
_PLATE_STOCKS_CACHE = OrderedDict()  # code -> (ts_mono, payload)
_PLATE_STOCKS_INFLIGHT = {}          # code -> threading.Event
_PLATE_STOCKS_MAX = 48
_EM_BOARD_DICT = {"ts": 0.0, "map": {}}  # name -> BKxxxx (10 分钟缓存)

_EM_BOARD_ALIASES = {
    "白酒": ("酿酒行业", "白酒概念"),
    "共封装光学(CPO)": ("CPO概念",),
    "证券": ("证券", "券商概念"),
    "软件开发": ("软件开发",),
    "IT服务": ("互联网服务", "信创"),
    "文化传媒": ("文化传媒",),
    "汽车零部件": ("汽车零部件",),
    "猪肉": ("猪肉概念",),
    "ST板块": ("ST股",),
    "旅游及酒店": ("旅游酒店",),
    "煤炭开采加工": ("煤炭行业",),
    "半导体设备": ("半导体", "半导体概念"),
    "零售": ("商业百货",),
    "机器人概念": ("机器人概念", "人形机器人"),
    "光纤概念": ("光通信模块", "CPO概念"),
}


def _plate_stock_limit_flags(code, name, pct):
    if pct is None:
        return False, False
    nm = str(name or "").upper()
    if code.startswith("bj."):
        lim = 29.5
    elif "ST" in nm:
        lim = 4.85
    elif code.startswith(("sz.30", "sh.68")):
        lim = 19.7
    else:
        lim = 9.85
    return pct >= lim, pct <= -lim


def _parse_ths_blockrank_payload(code, name, plate_type, raw_text):
    m = re.search(r"\((\{.*\})\)", raw_text or "", re.S)
    if not m:
        return None
    j = json.loads(m.group(1))
    blk = j.get("block") if isinstance(j.get("block"), dict) else {}
    rows = j.get("items") if isinstance(j.get("items"), list) else []
    if not rows:
        return None

    def _f(v):
        try:
            s = str(v).strip()
            if not s or s == "-":
                return None
            val = float(s)
            return val if math.isfinite(val) else None
        except (TypeError, ValueError):
            return None

    items = []
    up_cnt = down_cnt = lu_cnt = 0
    for r in rows:
        if not isinstance(r, dict):
            continue
        sym = str(r.get("5") or "").strip()
        std = _norm_ashare_code(sym)
        if not std:
            continue
        sname = str(r.get("55") or "").strip()
        if not sname:
            continue
        price = _f(r.get("10"))
        pct = _f(r.get("199112"))
        turn = _f(r.get("1968584"))
        amt = _f(r.get("19"))
        fcap = _f(r.get("3475914"))
        b_big, s_big = _f(r.get("223")), _f(r.get("224"))
        b_mid, s_mid = _f(r.get("225")), _f(r.get("226"))
        main_net_wan = None
        if None not in (b_big, s_big, b_mid, s_mid):
            main_net_wan = round(((b_big + b_mid) - (s_big + s_mid)) / 1e4, 1)
        is_lu, is_ld = _plate_stock_limit_flags(std, sname, pct)
        if pct is not None:
            if pct > 0:
                up_cnt += 1
            elif pct < 0:
                down_cnt += 1
        if is_lu:
            lu_cnt += 1
        items.append({
            "code": std,
            "name": sname,
            "price": round(price, 2) if price is not None else None,
            "pctChg": round(pct, 2) if pct is not None else None,
            "turn": round(turn, 2) if turn is not None else None,
            "amount_yi": round(amt / 1e8, 2) if amt is not None else None,
            "cap_yi": round(fcap / 1e8, 1) if fcap is not None and fcap > 0 else None,
            "main_net_wan": main_net_wan,
            "is_limit_up": is_lu,
            "is_limit_down": is_ld,
        })
    if not items:
        return None
    blk_pct = _f(blk.get("199112"))
    total_cnt = int(blk.get("subcodeCount") or len(items))
    return {
        "available": True,
        "code": str(code),
        "name": str(blk.get("name") or name or code).strip(),
        "plate_type": plate_type,
        "pctChg": round(blk_pct, 2) if blk_pct is not None else None,
        "total_count": total_cnt,
        "up_count": up_cnt,
        "down_count": down_cnt,
        "limit_up_count": lu_cnt,
        "source": "同花顺板块",
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "items": items,
    }


def _lookup_em_board_code(name, plate_type="concept"):
    nm = str(name or "").strip()
    if not nm:
        return ""
    now = time.monotonic()
    bmap = _EM_BOARD_DICT["map"]
    if not bmap or (now - _EM_BOARD_DICT["ts"]) > 600.0:
        fresh = {}
        for fs, pz in (("m:90+t:2+f:!50", 200), ("m:90+t:3+f:!50", 500)):
            try:
                p = _https_json(
                    "https://push2.eastmoney.com/api/qt/clist/get",
                    {"pn": 1, "pz": pz, "po": 1, "np": 1, "ut": "bd1d9ddb04089700cf9c27f6f7426281", "fltt": 2, "invt": 2, "fid": "f3", "fs": fs, "fields": "f12,f14"},
                    "https://data.eastmoney.com/",
                    timeout=3.5,
                    retries=1,
                )
                for r in (((p or {}).get("data") or {}).get("diff") or []):
                    if isinstance(r, dict) and r.get("f12") and r.get("f14"):
                        fresh[str(r["f14"]).strip()] = str(r["f12"]).strip()
            except Exception:
                pass
        if fresh:
            _EM_BOARD_DICT["map"] = fresh
            _EM_BOARD_DICT["ts"] = now
            bmap = fresh
    if not bmap:
        return ""
    if nm in bmap:
        return bmap[nm]
    for alias in _EM_BOARD_ALIASES.get(nm, ()):
        if alias in bmap:
            return bmap[alias]
    core = nm.replace("概念", "").replace("板块", "").split("(")[0].strip()
    if core:
        if core in bmap:
            return bmap[core]
        for cand_name, cand_bk in bmap.items():
            if core in cand_name or (len(cand_name) >= 2 and cand_name.replace("概念", "") in nm):
                return cand_bk
    return ""


def _fetch_em_plate_stocks(code, name, plate_type):
    bk = _lookup_em_board_code(name, plate_type)
    if not bk:
        return None
    p = _https_json(
        "https://push2.eastmoney.com/api/qt/clist/get",
        {
            "pn": 1, "pz": 100, "po": 1, "np": 1,
            "ut": "bd1d9ddb04089700cf9c27f6f7426281",
            "fltt": 2, "invt": 2, "fid": "f3",
            "fs": f"b:{bk}+f:!50",
            "fields": "f12,f14,f2,f3,f6,f8,f62,f21",
        },
        "https://quote.eastmoney.com/",
        timeout=3.5,
        retries=1,
    )
    data = (p or {}).get("data") or {}
    diff = data.get("diff") or []
    if not diff:
        return None
    items = []
    up_cnt = down_cnt = lu_cnt = 0
    for r in diff:
        if not isinstance(r, dict):
            continue
        std = _norm_ashare_code(str(r.get("f12") or "").strip())
        sname = str(r.get("f14") or "").replace(" ", "").strip()
        if not std or not sname:
            continue
        price = _num_or_none(r.get("f2"), 2)
        pct = _num_or_none(r.get("f3"), 2)
        amt = _num_or_none(r.get("f6"), 2)
        turn = _num_or_none(r.get("f8"), 2)
        net = _num_or_none(r.get("f62"), 2)
        fcap = _num_or_none(r.get("f21"), 2)
        is_lu, is_ld = _plate_stock_limit_flags(std, sname, pct)
        if pct is not None:
            if pct > 0:
                up_cnt += 1
            elif pct < 0:
                down_cnt += 1
        if is_lu:
            lu_cnt += 1
        items.append({
            "code": std,
            "name": sname,
            "price": price,
            "pctChg": pct,
            "turn": turn,
            "amount_yi": round(amt / 1e8, 2) if amt is not None else None,
            "cap_yi": round(fcap / 1e8, 1) if fcap is not None and fcap > 0 else None,
            "main_net_wan": round(net / 1e4, 1) if net is not None else None,
            "is_limit_up": is_lu,
            "is_limit_down": is_ld,
        })
    if not items:
        return None
    return {
        "available": True,
        "code": str(code),
        "name": str(name or code).strip(),
        "plate_type": plate_type,
        "pctChg": None,
        "total_count": int(data.get("total") or len(items)),
        "up_count": up_cnt,
        "down_count": down_cnt,
        "limit_up_count": lu_cnt,
        "source": "东方财富板块 · 兜底",
        "updated_at": datetime.now(_CHINA_TZ).strftime("%H:%M:%S"),
        "items": items,
    }


def _sort_plate_payload(payload, sort_by):
    sb = sort_by if sort_by in ("pct", "amount", "turn", "net") else "pct"
    key_map = {"pct": "pctChg", "amount": "amount_yi", "turn": "turn", "net": "main_net_wan"}
    fld = key_map[sb]
    rows = list(payload.get("items") or [])
    rows.sort(key=lambda r: (r.get(fld) is not None, r.get(fld) if r.get(fld) is not None else -1e18), reverse=True)
    return {**payload, "sort_by": sb, "items": rows}


def fetch_hot_plate_stocks(code, *, name="", plate_type="concept", sort_by="pct", force=False):
    """按板块代码拉取实时成分股：同花顺精确口径主源 + 东财同板块自动兜底（30 秒缓存 + 单飞去重）。"""
    c = str(code or "").strip()
    if not re.fullmatch(r"\d{6}", c):
        return {"available": False, "reason": "无效的板块代码", "code": c, "name": name, "items": []}
    pt = "industry" if str(plate_type or "").strip().lower() == "industry" else "concept"
    sb = sort_by if sort_by in ("pct", "amount", "turn", "net") else "pct"

    ttl = 8.0 if force else 30.0
    now = time.monotonic()
    with _PLATE_STOCKS_LOCK:
        hit = _PLATE_STOCKS_CACHE.get(c)
        if hit and (now - hit[0]) <= ttl:
            _PLATE_STOCKS_CACHE.move_to_end(c)
            return _sort_plate_payload(hit[1], sb)
        ev = _PLATE_STOCKS_INFLIGHT.get(c)
        wait_ev = ev
        if ev is None:
            ev = threading.Event()
            _PLATE_STOCKS_INFLIGHT[c] = ev

    if wait_ev is not None:
        wait_ev.wait(timeout=4.5)
        with _PLATE_STOCKS_LOCK:
            hit = _PLATE_STOCKS_CACHE.get(c)
            if hit:
                return _sort_plate_payload(hit[1], sb)

    try:
        res = None
        if not _news_fb_is_cooled(f"plate_ths:{c}"):
            try:
                resp = _http_session().get(
                    f"https://d.10jqka.com.cn/v2/blockrank/{c}/199112/d100.js",
                    headers={"User-Agent": _NEWS_FB_UA, "Referer": "https://q.10jqka.com.cn/"},
                    timeout=_NEWS_FB_TIMEOUT,
                )
                if resp.status_code == 200:
                    res = _parse_ths_blockrank_payload(c, name, pt, resp.text)
                elif resp.status_code == 403:
                    _news_fb_mark_failed(f"plate_ths:{c}")
            except Exception:
                pass
        if res is None and name:
            try:
                res = _fetch_em_plate_stocks(c, name, pt)
            except Exception:
                res = None
        if res is None:
            return {"available": False, "reason": "暂未拉取到该板块实时成分股，请稍后重试", "code": c, "name": name or c, "plate_type": pt, "sort_by": sb, "items": []}
        with _PLATE_STOCKS_LOCK:
            _PLATE_STOCKS_CACHE[c] = (time.monotonic(), res)
            _PLATE_STOCKS_CACHE.move_to_end(c)
            while len(_PLATE_STOCKS_CACHE) > _PLATE_STOCKS_MAX:
                _PLATE_STOCKS_CACHE.popitem(last=False)
        return _sort_plate_payload(res, sb)
    finally:
        if wait_ev is None:
            with _PLATE_STOCKS_LOCK:
                done = _PLATE_STOCKS_INFLIGHT.pop(c, None)
            if done is not None:
                done.set()
