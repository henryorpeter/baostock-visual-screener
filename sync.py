"""全市场行情同步引擎：交易日预检、批量截面日更、历史并发回补与收盘自动调度。"""
from collections import OrderedDict, deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta
import json
import re
import socket
import threading
import time
import urllib.parse
import urllib.request
import requests
from requests.adapters import HTTPAdapter

try:
    import baostock as bs
except ImportError:
    bs = None
import numpy as np
import pandas as pd

import db


BAOSTOCK_AVAILABLE = None
_BAOSTOCK_RETRY_AFTER = 0.0
_BAOSTOCK_COOLDOWN = 600.0
SYNC_LOCK = threading.Lock()
_BAOSTOCK_LOCK = threading.Lock()
_THREAD_LOCAL = threading.local()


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
    session = getattr(_THREAD_LOCAL, "http_session", None)
    if session is None:
        session = requests.Session()
        adapter = HTTPAdapter(pool_connections=16, pool_maxsize=16)
        session.mount("https://", adapter)
        session.mount("http://", adapter)
        session.headers.update({"User-Agent": "Mozilla/5.0"})
        _THREAD_LOCAL.http_session = session
    return session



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


def _https_json(url, params, referer, timeout=12, retries=3):
    error = None
    session = _http_session()
    for attempt in range(retries):
        try:
            response = session.get(url, params=params, headers={"Referer": referer}, timeout=timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            error = exc
            if attempt < retries - 1:
                time.sleep(0.6 * (attempt + 1))
    raise RuntimeError(f"HTTPS 行情备用源请求失败：{error}")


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
            if code.startswith(("000", "001", "002", "003", "300", "301")):
                market = "sz"
            elif code.startswith(("600", "601", "603", "605", "688", "689")):
                market = "sh"
            else:
                continue
            if name and "退" not in name and not any(x in name for x in ("债", "基", "ETF", "LOF", "指数")):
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
              (300000, 301999)]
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
        for symbol, content in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', response.text):
            fields = content.split("~")
            if len(fields) < 4 or not fields[1] or fields[1] == "N/A":
                continue
            # 腾讯快照第 40 位为交易所状态位：'D'=已退市，'S'=临时停牌，''=正常交易；仅剔除退市股，保留停牌股
            if len(fields) > 40 and fields[40].strip() == "D":
                continue
            if len(fields) > 48 and fields[47] == "-1" and fields[48] == "-1":
                continue
            try:
                if float(fields[3]) <= 0:
                    continue
            except ValueError:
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
    if len(rows) < 1000:
        raise RuntimeError(f"腾讯 HTTPS 仅核验到 {len(rows)} 只股票，列表不完整")
    return pd.DataFrame([{"code": code, "tradeStatus": "1", "code_name": name} for code, name in rows.items()])


def _fetch_stock_list(day):
    global BAOSTOCK_AVAILABLE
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
    frame = frame[frame.code.str.match(r"^(sh\.(600|601|603|605|688|689)|sz\.(000|001|002|003|300|301))\d{3}$")].copy()
    return frame, actual_day, source


def _history(code, start, end):
    result = bs.query_history_k_data_plus(
        code, db.DAILY_FIELDS, start_date=start, end_date=end,
        frequency="d", adjustflag="2"
    )
    frame = _rows(result)
    if frame.empty:
        return frame
    for col in ("open", "high", "low", "close", "volume", "amount", "turn", "pctChg"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.dropna(subset=["close"]).sort_values("date")


_IFZQ_MIRRORS = (
    "https://proxy.finance.qq.com/ifzqgtimg",
    "https://ifzq.gtimg.cn",
    "https://web.ifzq.gtimg.cn",
)


def _ifzq_json(path, params, timeout=6, retries=1):
    """分时与多周期 K 线三节点容灾拉取：任一节点返回 501/超时时自动切换备用节点。"""
    last_err = None
    for base in _IFZQ_MIRRORS:
        try:
            return _https_json(f"{base}{path}", params, "https://gu.qq.com/", timeout=timeout, retries=retries)
        except Exception as exc:
            last_err = exc
    raise last_err or RuntimeError("行情接口所有节点均不可达")


def _history_http(code, start, end, name=""):
    market, symbol = code.split(".")
    days = min(1000, max(60, (pd.Timestamp(end) - pd.Timestamp(start)).days + 30))
    payload = _ifzq_json(
        "/appstock/app/fqkline/get",
        {"param": f"{market}{symbol},day,,,{days},qfq"},
        timeout=10,
        retries=1,
    )
    payload = (payload.get("data") or {}).get(f"{market}{symbol}", {})
    raw_rows = payload.get("qfqday") or payload.get("day") or []
    rows = [row[:6] for row in raw_rows if len(row) >= 6]
    frame = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
    if frame.empty:
        raise RuntimeError(f"腾讯 HTTPS 备用源未返回 {code} 的日线数据")
    frame["code"] = code
    frame["turn"] = float("nan")
    frame["pctChg"] = pd.to_numeric(frame["close"], errors="coerce").pct_change().mul(100)
    frame["isST"] = "1" if "ST" in (name or "").upper() else "0"
    frame = frame[(frame.date >= start) & (frame.date <= end)].copy()
    for col in ("open", "high", "low", "close", "volume"):
        frame[col] = pd.to_numeric(frame[col], errors="coerce")
    # 腾讯 fqkline：科创板(688/689)成交量单位已是股，其余板块单位为手(需×100转为股)
    if not symbol.startswith(("688", "689")):
        frame["volume"] = frame["volume"] * 100.0
    frame["amount"] = frame["close"] * frame["volume"]
    frame["date"] = pd.to_datetime(frame["date"])
    return frame.dropna(subset=["close"]).sort_values("date")


_KLINE_EXT_LOCK = threading.Lock()
_KLINE_EXT_CACHE = OrderedDict()
_KLINE_EXT_OFFLINE_UNTIL = 0.0
_KLINE_EXT_TTL = 900.0  # 15 分钟内存缓存
_KLINE_PERIOD_MAP = {
    "日线": ("day", 800),    # 腾讯 fqkline 上限约 800 根（约 3.3 年日线；>800 会被服务端回退到 640）
    "周线": ("week", 520),   # 约 10 年周线
    "月线": ("month", 240),  # 约 20 年月线
}


def fetch_kline_history(code, interval="日线", end_str=None):
    """按需拉取单只股票多年期前复权日线/周线/月线（腾讯 fqkline），断网或失败返回 None 回退本地 SQLite。"""
    global _KLINE_EXT_OFFLINE_UNTIL
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    if interval not in _KLINE_PERIOD_MAP:
        return None

    now = time.monotonic()
    period_key, count = _KLINE_PERIOD_MAP[interval]
    cache_key = (code, interval)
    with _KLINE_EXT_LOCK:
        cached = _KLINE_EXT_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _KLINE_EXT_TTL:
            _KLINE_EXT_CACHE.move_to_end(cache_key)
            base_df = cached[1]
        elif now < _KLINE_EXT_OFFLINE_UNTIL:
            return None
        else:
            base_df = None

    if base_df is None:
        sym = f"{market}{symbol}"
        try:
            payload = _ifzq_json(
                "/appstock/app/fqkline/get",
                {"param": f"{sym},{period_key},,,{count},qfq"},
                timeout=6,
                retries=1,
            )
            node = (payload.get("data") or {}).get(sym) or {}
            raw_rows = node.get(f"qfq{period_key}") or node.get(period_key) or []
            rows = [r[:6] for r in raw_rows if len(r) >= 6]
            if not rows:
                return None
            df = pd.DataFrame(rows, columns=["date", "open", "close", "high", "low", "volume"])
            for col in ("open", "high", "low", "close", "volume"):
                df[col] = pd.to_numeric(df[col], errors="coerce")
            if not symbol.startswith(("688", "689")):
                df["volume"] = df["volume"] * 100.0
            df["date"] = pd.to_datetime(df["date"], errors="coerce")
            df = df.dropna(subset=["date", "open", "high", "low", "close"]).sort_values("date").reset_index(drop=True)
            if df.empty:
                return None
            base_df = df
            with _KLINE_EXT_LOCK:
                _KLINE_EXT_CACHE[cache_key] = (now, base_df)
                _KLINE_EXT_CACHE.move_to_end(cache_key)
                while len(_KLINE_EXT_CACHE) > 128:
                    _KLINE_EXT_CACHE.popitem(last=False)
        except Exception:
            with _KLINE_EXT_LOCK:
                _KLINE_EXT_OFFLINE_UNTIL = time.monotonic() + 15.0
            return None

    out = base_df
    if end_str:
        out = out[out["date"] <= pd.Timestamp(end_str)].reset_index(drop=True)
    return out if not out.empty else None


_INTRADAY_LOCK = threading.Lock()
_INTRADAY_CACHE = OrderedDict()
_INTRADAY_OFFLINE_UNTIL = 0.0
_INTRADAY_TTL = 1.5  # 1.5 秒实时缓存，配合前端 2 秒原地刷新，紧贴 A 股 3 秒逐笔快照且防并发重复拉取

_CCA_LOCK = threading.Lock()
_CCA_CACHE = OrderedDict()  # (code, trade_date) -> (mono, finalized, points)
_CCA_OFFLINE_UNTIL = 0.0
_CCA_FENSHI_URL = "https://push2ex.eastmoney.com/getStockFenShi"
_CCA_UT = "7eea3edcaed734bea9cbfc24409ed989"


def _urllib_json(url, params, referer, timeout=4.5):
    """使用标准库 urllib（按系统代理短连接请求；保留逗号不转义以兼容 push2ex 多类型参数）。"""
    qs = urllib.parse.urlencode(params, safe=",")
    req = urllib.request.Request(
        f"{url}?{qs}",
        headers={
            "User-Agent": "Mozilla/5.0",
            "Referer": referer,
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8"))


def fetch_intraday_auction_curve(code, trade_date=None):
    """拉取个股 09:15:00~09:25:00 逐笔集合竞价匹配价与累计匹配量（09:25 后当日永久缓存）。"""
    global _CCA_OFFLINE_UNTIL
    if not isinstance(code, str) or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return []
    market, symbol = code.split(".", 1)
    mkt_num = "1" if market == "sh" else "0"
    id_param = f"{symbol}{'1' if market == 'sh' else '2'}"
    cache_day = trade_date or date.today().strftime("%Y-%m-%d")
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
        payload = None

    dnode = (payload or {}).get("data") or {}
    rows = dnode.get("data") or []
    if not rows:
        with _CCA_LOCK:
            _CCA_OFFLINE_UNTIL = time.monotonic() + 15.0
        return []

    prev_close = float(dnode.get("cp") or 0.0) / 1000.0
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
        if t_int > 92559:
            break
        if px <= 0:
            continue
        hh = t_int // 10000
        mm = (t_int // 100) % 100
        ss = t_int % 100
        t_str = f"{hh:02d}:{mm:02d}:{ss:02d}"
        sec_offset = min(600, max(0, (hh - 9) * 3600 + (mm - 15) * 60 + ss))
        vol_shares = round(max(0.0, vol_lots) * 100.0, 0)
        pct = ((px / prev_close) - 1.0) * 100.0 if prev_close > 0 else 0.0
        by_sec[sec_offset] = {
            "time": t_str,
            "hhmm": t_str[:5],
            "sec": sec_offset,
            "price": round(px, 3),
            "pct": round(pct, 2),
            "vol": vol_shares,
            "amt": round(px * vol_shares, 2),
            "dir": direction,
        }

    pts = [by_sec[k] for k in sorted(by_sec.keys())]
    finalized = bool(pts and pts[-1]["sec"] >= 600)
    with _CCA_LOCK:
        _CCA_CACHE[cache_key] = (time.monotonic(), finalized, pts)
        _CCA_CACHE.move_to_end(cache_key)
        while len(_CCA_CACHE) > 128:
            _CCA_CACHE.popitem(last=False)
    return pts


_TICKS_LOCK = threading.Lock()
_TICKS_CACHE = OrderedDict()  # code -> (mono, ticks)
_TICKS_TTL = 1.5


def fetch_intraday_ticks(code, limit=18):
    """拉取个股最新逐笔成交明细（时间 / 成交价 / 手数 / 金额万 / 买卖方向），供分时右侧盘口明细展示。"""
    if not isinstance(code, str) or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return []
    now = time.monotonic()
    with _TICKS_LOCK:
        cached = _TICKS_CACHE.get(code)
        if cached is not None and (now - cached[0]) < _TICKS_TTL:
            _TICKS_CACHE.move_to_end(code)
            return cached[1]
    market, symbol = code.split(".", 1)
    mkt_num = "1" if market == "sh" else "0"
    id_param = f"{symbol}{'1' if market == 'sh' else '2'}"
    params = {
        "pagesize": str(max(10, min(30, int(limit)))),
        "ut": _CCA_UT,
        "dpt": "wzfscj",
        "pageindex": "0",
        "id": id_param,
        "sort": "2",
        "ft": "1",
        "code": symbol,
        "market": mkt_num,
    }
    try:
        payload = _urllib_json(_CCA_FENSHI_URL, params, "https://quote.eastmoney.com/", timeout=3.0)
    except Exception:
        payload = None
    rows = ((payload or {}).get("data") or {}).get("data") or []
    ticks = []
    for item in rows[:limit]:
        try:
            t_int = int(item.get("t") or 0)
            px = float(item.get("p") or 0.0) / 1000.0
            vol_lots = float(item.get("v") or 0.0)
            bs = int(item.get("bs") or 4)
        except (TypeError, ValueError, AttributeError):
            continue
        if px <= 0 or vol_lots <= 0:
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
    with _TICKS_LOCK:
        _TICKS_CACHE[code] = (time.monotonic(), ticks)
        _TICKS_CACHE.move_to_end(code)
        while len(_TICKS_CACHE) > 64:
            _TICKS_CACHE.popitem(last=False)
    return ticks


def _parse_orderbook_from_qt(qt):
    """从腾讯实时快照 qt[9..28] 解析精确五档买卖盘口（价格 / 手数 / 挂单金额万 / 委比 / 内外盘）。"""
    if not qt or len(qt) < 29:
        return None

    def _f(idx):
        try:
            v = float(qt[idx])
            return v if np.isfinite(v) else 0.0
        except (TypeError, ValueError, IndexError):
            return 0.0

    asks = []
    bids = []
    ask_lots_sum = 0.0
    bid_lots_sum = 0.0
    ask_wan_sum = 0.0
    bid_wan_sum = 0.0
    for i in range(4, -1, -1):
        p = _f(19 + i * 2)
        v = _f(20 + i * 2)
        amt_w = round(p * v / 100.0, 2) if p > 0 and v > 0 else 0.0
        ask_lots_sum += v
        ask_wan_sum += amt_w
        asks.append({"label": f"卖{i + 1}", "price": round(p, 2), "lots": int(round(v)), "amt_wan": amt_w})
    for i in range(5):
        p = _f(9 + i * 2)
        v = _f(10 + i * 2)
        amt_w = round(p * v / 100.0, 2) if p > 0 and v > 0 else 0.0
        bid_lots_sum += v
        bid_wan_sum += amt_w
        bids.append({"label": f"买{i + 1}", "price": round(p, 2), "lots": int(round(v)), "amt_wan": amt_w})

    if ask_lots_sum <= 0 and bid_lots_sum <= 0:
        return None
    tot_lots = ask_lots_sum + bid_lots_sum
    weibi = round(((bid_lots_sum - ask_lots_sum) / tot_lots) * 100.0, 2) if tot_lots > 0 else 0.0
    return {
        "asks": asks,
        "bids": bids,
        "ask_total_wan": round(ask_wan_sum, 1),
        "bid_total_wan": round(bid_wan_sum, 1),
        "weibi": weibi,
        "outer_vol": int(round(_f(7))),
        "inner_vol": int(round(_f(8))),
    }


def fetch_intraday_minute(code, include_auction=True):
    """按需拉取单只 A 股当日实时分时（价格/均价VWAP/分时量）与盘口快照（含可选 09:15~09:25 竞价曲线）。"""
    global _INTRADAY_OFFLINE_UNTIL
    if not isinstance(code, str) or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return None
    market, symbol = code.split(".", 1)
    sym = f"{market}{symbol}"

    now = time.monotonic()
    cache_key = (code, bool(include_auction))
    with _INTRADAY_LOCK:
        cached = _INTRADAY_CACHE.get(cache_key)
        if cached is not None and (now - cached[0]) < _INTRADAY_TTL:
            _INTRADAY_CACHE.move_to_end(cache_key)
            return cached[1]
        if now < _INTRADAY_OFFLINE_UNTIL:
            return None

    # 并发拉取腾讯分时快照 + 东财最新逐笔明细（单次总耗时从 ~500ms 压到 ~250ms）
    need_ticks = bool(include_auction and code != "sh.000001")
    ticks_future = None
    ticks_pool = None
    if need_ticks:
        ticks_pool = ThreadPoolExecutor(max_workers=1)
        ticks_future = ticks_pool.submit(fetch_intraday_ticks, code, 18)

    try:
        payload = _ifzq_json(
            "/appstock/app/minute/query",
            {"code": sym},
            timeout=4,
            retries=1,
        )
    except Exception:
        if ticks_pool:
            ticks_pool.shutdown(wait=False)
        with _INTRADAY_LOCK:
            _INTRADAY_OFFLINE_UNTIL = time.monotonic() + 10.0
        return None

    node = (payload.get("data") or {}).get(sym) or {}
    mnode = node.get("data") or {}
    raw_date = str(mnode.get("date") or "").strip()
    if len(raw_date) == 8 and raw_date.isdigit():
        trade_date = f"{raw_date[:4]}-{raw_date[4:6]}-{raw_date[6:8]}"
    else:
        trade_date = date.today().strftime("%Y-%m-%d")

    qt = (node.get("qt") or {}).get(sym) or []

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
    limit_up = _qt_float(47)
    limit_down = _qt_float(48)
    limit_up = round(limit_up, 2) if (limit_up is not None and limit_up > 0) else None
    limit_down = round(limit_down, 2) if (limit_down is not None and limit_down > 0) else None
    raw_ts = str(qt[30]).strip() if len(qt) > 30 and qt[30] else ""
    quote_time = f"{raw_ts[8:10]}:{raw_ts[10:12]}:{raw_ts[12:14]}" if len(raw_ts) >= 14 else ""

    # 科创板(688/689)成交量单位已是股，其余板块单位为手(×100转股)
    vol_mult = 1.0 if symbol.startswith(("688", "689")) else 100.0
    raw_mins = mnode.get("data") or []
    points = []
    prev_cum_shares = 0.0
    weighted_px_sum = 0.0
    for row in raw_mins:
        parts = str(row).split()
        if len(parts) < 3:
            continue
        hhmm_raw = parts[0]
        if len(hhmm_raw) != 4 or not hhmm_raw.isdigit():
            continue
        if hhmm_raw < "0930" or hhmm_raw > "1500":
            continue  # 过滤 15:01~15:30 盘后定价切片，保持分时轴严格对应 09:30~15:00 交易时段
        try:
            px = float(parts[1])
            cum_vol_raw = float(parts[2])
            cum_amt = float(parts[3]) if len(parts) >= 4 else None
        except ValueError:
            continue
        if px <= 0:
            continue
        cum_shares = cum_vol_raw * vol_mult
        bar_vol = max(0.0, cum_shares - prev_cum_shares)
        prev_cum_shares = cum_shares
        weighted_px_sum += px * bar_vol
        avg_px = px
        if cum_amt is not None and cum_shares > 0:
            cand = cum_amt / cum_shares
            if 0.5 * px <= cand <= 2.0 * px:
                avg_px = cand
            elif prev_cum_shares > 0:
                # 大盘指数（如 sh.000001）的 cum_amt/cum_shares 是全市场平均股价而非指数点位，改用成交量加权点位算分时均线
                avg_px = weighted_px_sum / prev_cum_shares
        elif prev_cum_shares > 0:
            avg_px = weighted_px_sum / prev_cum_shares
        pct_pt = ((px / prev_close) - 1.0) * 100.0 if prev_close and prev_close > 0 else 0.0
        points.append({
            "hhmm": f"{hhmm_raw[:2]}:{hhmm_raw[2:]}",
            "price": round(px, 3),
            "avg": round(avg_px, 3),
            "vol": round(bar_vol, 0),
            "pct": round(pct_pt, 2),
        })

    if not points and price_now is None:
        if ticks_pool:
            ticks_pool.shutdown(wait=False)
        return None

    if price_now is None and points:
        price_now = points[-1]["price"]
    if prev_close is None or prev_close <= 0:
        prev_close = open_p or price_now
    if open_p is None and points:
        open_p = points[0]["price"]
    if high_p is None and points:
        high_p = max(p["price"] for p in points)
    if low_p is None and points:
        low_p = min(p["price"] for p in points)
    if pct_chg is None and prev_close and price_now:
        pct_chg = (price_now / prev_close - 1.0) * 100.0
    if (limit_up is None or limit_down is None) and code != "sh.000001" and prev_close and prev_close > 0:
        ratio = 0.20 if code.startswith(("sh.688", "sh.689", "sz.300", "sz.301")) else (0.05 if "ST" in qt_name.upper() else 0.10)
        if limit_up is None:
            limit_up = round(prev_close * (1.0 + ratio), 2)
        if limit_down is None:
            limit_down = round(prev_close * (1.0 - ratio), 2)
    amp = ((high_p - low_p) / prev_close * 100.0) if (high_p is not None and low_p is not None and prev_close) else 0.0
    amount_yuan = amt_wan * 10000.0 if amt_wan is not None else (prev_cum_shares * (price_now or 0.0))

    now_dt = datetime.now()
    today_s = now_dt.strftime("%Y-%m-%d")
    hm = now_dt.strftime("%H:%M")
    is_live = (trade_date == today_s) and (now_dt.weekday() < 5) and ("09:15" <= hm <= "15:05")

    auc_pts = fetch_intraday_auction_curve(code, trade_date=trade_date) if include_auction else []
    has_auc_curve = len(auc_pts) > 1
    # 若 09:15~09:25 逐分钟接口临时断流，不伪造中间价，精准回退为 09:30 首根真实交易所撮合的 09:25 竞价点
    if include_auction and not auc_pts and code != "sh.000001" and points and points[0].get("hhmm") == "09:30":
        p0 = points[0]
        v0 = float(p0.get("vol") or 0.0)
        if p0.get("price", 0) > 0 and v0 > 0:
            auc_pts = [{
                "time": "09:25:00",
                "hhmm": "09:25",
                "sec": 600,
                "price": p0["price"],
                "pct": p0["pct"],
                "vol": round(v0, 0),
                "amt": round(float(p0["price"]) * v0, 2),
                "dir": 4,
            }]

    orderbook = _parse_orderbook_from_qt(qt) if (include_auction and code != "sh.000001") else None
    ticks = []
    if ticks_future is not None:
        try:
            ticks = ticks_future.result(timeout=2.5) or []
        except Exception:
            ticks = []
        finally:
            if ticks_pool:
                ticks_pool.shutdown(wait=False)

    res = {
        "code": code,
        "name": qt_name,
        "date": trade_date,
        "quote_time": quote_time or (points[-1]["hhmm"] if points else ""),
        "is_live": is_live,
        "prev_close": round(prev_close, 3) if prev_close is not None else None,
        "limit_up": limit_up,
        "limit_down": limit_down,
        "quote": {
            "date": trade_date,
            "open": open_p,
            "high": high_p,
            "low": low_p,
            "close": price_now,
            "pctChg": pct_chg,
            "amp": amp,
            "turn": turn,
            "amount": amount_yuan,
            "volume": prev_cum_shares,
            "limit_up": limit_up,
            "limit_down": limit_down,
            "is_live": is_live,
            "quote_time": quote_time or (points[-1]["hhmm"] if points else ""),
        },
        "points": points,
        "auction_points": auc_pts,
        "auction_has_curve": has_auc_curve,
        "orderbook": orderbook,
        "ticks": ticks,
    }
    with _INTRADAY_LOCK:
        _INTRADAY_CACHE[cache_key] = (now, res)
        _INTRADAY_CACHE.move_to_end(cache_key)
        while len(_INTRADAY_CACHE) > 64:
            _INTRADAY_CACHE.popitem(last=False)
    return res


_INDEX_LOCK = threading.Lock()
_INDEX_CACHE = {}
_INDEX_OFFLINE_UNTIL = 0.0
_INDEX_TTL = 3.0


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
        with _INDEX_LOCK:
            _INDEX_OFFLINE_UNTIL = time.monotonic() + 20.0
        return None

    if not (np.isfinite(price) and price > 0):
        return None
    raw_ts = parts[30].strip() if len(parts) > 30 else ""
    trade_date = f"{raw_ts[:4]}-{raw_ts[4:6]}-{raw_ts[6:8]}" if len(raw_ts) >= 8 and raw_ts[:8].isdigit() else date.today().strftime("%Y-%m-%d")
    quote_time = f"{raw_ts[8:10]}:{raw_ts[10:12]}:{raw_ts[12:14]}" if len(raw_ts) >= 14 and raw_ts[:14].isdigit() else ""
    now_dt = datetime.now()
    hm = now_dt.strftime("%H:%M")
    is_live = (trade_date == now_dt.strftime("%Y-%m-%d")) and (now_dt.weekday() < 5) and ("09:15" <= hm <= "15:05")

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
        "date": trade_date,
        "quote_time": quote_time,
        "is_live": is_live,
    }
    with _INDEX_LOCK:
        _INDEX_CACHE[code] = (now, res)
    return res


def _history_eastmoney(code, start, end, name=""):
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
    )
    data = payload.get("data")
    if data is None:
        raise RuntimeError(f"东方财富未返回 {code} 数据")
    klines = data.get("klines") or []
    is_st = "1" if "ST" in (name or "").upper() else "0"
    parsed = []
    for line in klines:
        parts = line.split(",")
        if len(parts) < 11:
            continue
        d_str = parts[0]
        if d_str < start or d_str > end:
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
        frame = frame.dropna(subset=["close"]).sort_values("date")
    return frame


def _history_sina(code, start, end, name=""):
    """新浪财经前复权日线备用源（独立于东财/腾讯，成交量单位为股，叠加 qfq.js 前复权因子）。"""
    market, symbol = code.split(".")
    sym = f"{market}{symbol}"
    days = min(1023, max(120, (pd.Timestamp(end) - pd.Timestamp(start)).days + 45))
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
    try:
        qf_resp = session.get(
            f"https://finance.sina.com.cn/realstock/company/{sym}/qfq.js",
            headers={"Referer": "https://finance.sina.com.cn/"},
            timeout=8,
        )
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
    except Exception:
        qfq_factors = []

    def _factor_for(d_str):
        for fd, fv in qfq_factors:
            if d_str >= fd:
                return fv
        return qfq_factors[-1][1] if qfq_factors else 1.0

    parsed = []
    is_st = "1" if "ST" in (name or "").upper() else "0"
    for bar in bars:
        d_str = str(bar.get("day", ""))[:10]
        if not d_str:
            continue
        try:
            op = float(bar["open"])
            hi = float(bar["high"])
            lo = float(bar["low"])
            cl = float(bar["close"])
            vol = float(bar["volume"])
        except (KeyError, ValueError, TypeError):
            continue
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
            "amount": cl * vol,
            "turn": float("nan"),
            "isST": is_st,
        })
    if not parsed:
        raise RuntimeError(f"新浪日线解析为空: {code}")
    frame = pd.DataFrame(parsed).sort_values("date")
    frame["pctChg"] = frame["close"].pct_change().mul(100.0)
    frame = frame[(frame["date"] >= start) & (frame["date"] <= end)].copy()
    if not frame.empty:
        frame["date"] = pd.to_datetime(frame["date"])
        frame = frame.dropna(subset=["close"]).sort_values("date")
    return frame



def _get_universe_for_sync(day_str, force=False):
    cached = db.cache_universe_load()
    updated_date = db._setting_get("stock_list_updated_date", "")
    if not force and len(cached) >= 4000 and updated_date:
        try:
            age_days = (date.today() - pd.Timestamp(updated_date).date()).days
            if 0 <= age_days <= 7:
                return cached, updated_date, "本地股票池缓存"
        except Exception:
            pass
    stocks, list_date, list_source = _fetch_stock_list(day_str)
    if stocks.empty:
        return [], list_date, list_source
    db.cache_universe_save(stocks)
    all_codes = list(stocks[["code", "code_name"]].itertuples(index=False, name=None))
    return all_codes, list_date, list_source


def _recent_trade_days(end_str, now=None):
    """查询截止 end_str 的最近已收盘交易日及前一交易日（未满15:00排除当日盘中未收盘Bar）。"""
    global BAOSTOCK_AVAILABLE
    days = []
    try:
        payload = _ifzq_json("/appstock/app/fqkline/get", {"param": "sh000001,day,,,20,qfq"}, timeout=6, retries=1)
        node = (payload.get("data") or {}).get("sh000001") or {}
        rows = node.get("qfqday") or node.get("day") or []
        days = sorted({row[0] for row in rows if len(row) >= 1 and row[0] <= end_str})
    except Exception:
        days = []

    if not days:
        # 快速回退：探测 qt.gtimg.cn 截面日期并结合本地 SQLite 已有交易日，避免被 ifzq 限流拖进慢速 Baostock
        snap_d = _probe_snapshot_date()
        local_days = set()
        if snap_d and snap_d <= end_str:
            local_days.add(snap_d)
        try:
            db._init_cache()
            with db.connect(timeout=10) as conn:
                for (d_str,) in conn.execute(
                    "SELECT DISTINCT date FROM daily WHERE date <= ? ORDER BY date DESC LIMIT 5",
                    (end_str,),
                ):
                    if d_str:
                        local_days.add(str(d_str))
        except Exception:
            pass
        days = sorted(local_days)

    if not days and _baostock_allowed():
        try:
            start_probe = (pd.Timestamp(end_str) - pd.Timedelta(days=45)).strftime("%Y-%m-%d")
            def run_idx():
                return _rows(bs.query_history_k_data_plus("sh.000001", "date", start_date=start_probe, end_date=end_str, frequency="d"))
            idx_frame = _query(run_idx)
            if not idx_frame.empty:
                days = sorted({str(d) for d in idx_frame["date"].tolist() if str(d) <= end_str})
        except Exception:
            pass

    now = now or datetime.now()
    today_str = now.strftime("%Y-%m-%d")
    if days and days[-1] == today_str and now.strftime("%H:%M") < "15:00":
        days.pop()
    if not days:
        return end_str, None
    return days[-1], (days[-2] if len(days) >= 2 else None)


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
        if len(parts) > 30:
            ts = parts[30].strip()
            if len(ts) >= 8 and ts[:8].isdigit():
                return f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}"
    except Exception:
        pass
    return ""


def _fetch_tencent_snapshots(codes, progress=None, progress_range=(0.05, 0.55)):
    """8 路并发批量拉取全市场最新交易日截面行情（每次 300 只）。"""
    code_list = [item[0] if isinstance(item, (tuple, list)) else item for item in codes]
    batches = [code_list[offset:offset + 300] for offset in range(0, len(code_list), 300)]

    def _fetch_batch(batch):
        symbols = [f"{code[:2]}{code[3:]}" for code in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(symbols)
        resp = None
        for attempt in range(2):
            try:
                resp = _http_session().get(url, timeout=15)
                resp.raise_for_status()
                break
            except Exception:
                if attempt == 1:
                    raise
                time.sleep(0.4)
        resp.encoding = "gbk"
        parsed = {}
        for symbol, content in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', resp.text):
            parts = content.split("~")
            if len(parts) < 39:
                continue
            ts = parts[30].strip()
            if len(ts) < 8 or not ts[:8].isdigit():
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
            try:
                turn = float(parts[38])
            except ValueError:
                turn = float("nan")
            symbol_num = symbol[2:]
            # 腾讯批量快照：科创板(688/689)成交量单位为股，其余板块单位为手(需×100转为股)
            volume = vol_raw if symbol_num.startswith(("688", "689")) else vol_raw * 100.0
            amount = amt_wan * 10000.0
            name = parts[1].strip()
            code = f"{symbol[:2]}.{symbol_num}"
            status_flag = parts[40].strip() if len(parts) > 40 else ""
            is_delisted = (status_flag == "D") or (len(parts) > 48 and parts[47] == "-1" and parts[48] == "-1")
            vol_mult_q = 1.0 if symbol_num.startswith(("688", "689")) else 100.0
            try:
                outer_vol = max(0.0, float(parts[7])) * vol_mult_q  # 外盘：主动买入成交量
                inner_vol = max(0.0, float(parts[8])) * vol_mult_q  # 内盘：主动卖出成交量
            except (IndexError, ValueError):
                outer_vol = inner_vol = 0.0
            try:
                limit_up = float(parts[47])
                if limit_up <= 0:
                    limit_up = 0.0
            except (IndexError, ValueError):
                limit_up = 0.0
            try:
                limit_down = float(parts[48])
                if limit_down <= 0:
                    limit_down = 0.0
            except (IndexError, ValueError):
                limit_down = 0.0
            bid_vol = 0.0
            ask_vol = 0.0
            for idx_b in (10, 12, 14, 16, 18):
                try:
                    bid_vol += float(parts[idx_b])
                except (IndexError, ValueError):
                    pass
            for idx_a in (20, 22, 24, 26, 28):
                try:
                    ask_vol += float(parts[idx_a])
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
                "bid_vol": bid_vol,
                "ask_vol": ask_vol,
                "outer_vol": outer_vol,
                "inner_vol": inner_vol,
                "limit_up": limit_up,
                "limit_down": limit_down,
                "quote_ts": ts,
            }
        return parsed

    snapshots = {}
    total_batches = max(1, len(batches))
    p_start, p_end = progress_range
    if len(batches) == 1:
        try:
            snapshots.update(_fetch_batch(batches[0]))
        except Exception:
            pass
        if progress is not None:
            progress.progress(p_end, text=f"批量行情截面 1/1 批（共 {len(snapshots):,} 只）")
        return snapshots
    with ThreadPoolExecutor(max_workers=8) as pool:
        futures = [pool.submit(_fetch_batch, b) for b in batches]
        for idx, future in enumerate(as_completed(futures), 1):
            try:
                snapshots.update(future.result())
            except Exception:
                pass
            if progress is not None:
                ratio = p_start + (p_end - p_start) * (idx / total_batches)
                progress.progress(ratio, text=f"批量行情截面 {idx}/{total_batches} 批（共 {len(snapshots):,} 只）")
    return snapshots


def update_cache(codes, start, end, progress):
    """方案1：交易日预检 + 批量截面极速日更 + 除权自动校验 + 连接池并发回补 + Baostock 兜底。"""
    global BAOSTOCK_AVAILABLE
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
                    SELECT w.code, MIN(d.date) AS first_d, MAX(d.date) AS last_d
                    FROM wanted w
                    LEFT JOIN daily d ON d.code = w.code
                    GROUP BY w.code
                )
                SELECT a.code, a.first_d, a.last_d, d.close, d.turn, m.start_date, m.through_date
                FROM agg a
                LEFT JOIN daily d ON d.code = a.code AND d.date = a.last_d
                LEFT JOIN sync_meta m ON m.code = a.code
                """
            )
        }

    skipped = 0
    snapshot_candidates = []
    backfill_tasks = []
    turn_patch_codes = []
    for code, name in codes:
        first, last, last_close, last_turn, synced_start, synced_through = state.get(
            code, (None, None, None, None, None, None)
        )
        # 新股上市日期可能晚于 start、停牌股最后交易日可能早于 effective_end，借助 sync_meta 避免反复回补
        start_covered = bool((first and first <= start) or (synced_start and synced_start <= start))
        end_covered = bool((last and last >= effective_end) or (synced_through and synced_through >= effective_end))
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
                if not snap:
                    backfill_tasks.append((code, name, max(start, prev_trade_day)))
                    continue
                if snap["name"] and snap["name"] != name:
                    name_updates.append((code, snap["name"]))
                # 停牌或无成交标的跳过当日写入，但视为同步成功
                if snap["date"] != effective_end or snap["open"] <= 0 or snap["volume"] <= 0 or snap["close"] <= 0:
                    skipped += 1
                    successful.add(code)
                    continue
                # 除权/复权连续性校验：比对批量接口昨收价与本地前一交易日收盘价
                if last_close is None or last_close <= 0:
                    continuity_ok = False
                else:
                    tol = max(0.02, abs(float(last_close)) * 0.002)
                    continuity_ok = abs(snap["prev_close"] - float(last_close)) <= tol
                if continuity_ok:
                    snap_rows.append(snap)
                    snapshot_updated += 1
                    changed.add(code)
                    successful.add(code)
                else:
                    ex_div_count += 1
                    backfill_tasks.append((code, name, start))

            if snap_rows:
                db._cache_write(pd.DataFrame(snap_rows))
            if name_updates:
                with db.connect(timeout=30) as conn:
                    conn.executemany("INSERT OR REPLACE INTO stock_names(code, name) VALUES (?, ?)", name_updates)
        else:
            # 盘中时段快照已切换至今日，而 effective_end 为前一收盘日：转入快速并发历史回补最近几日
            recent_start = max(start, (pd.Timestamp(prev_trade_day) - pd.Timedelta(days=7)).strftime("%Y-%m-%d"))
            for code, name, _ in snapshot_candidates:
                backfill_tasks.append((code, name, recent_start))

    # 清理本地股票池里历史遗留的已退市僵尸股（仅检查无日线或严重滞后标的，1~2 次批量请求即可完成）
    no_data_tasks = [(code, name) for code, name, _ in backfill_tasks if state.get(code, (None, None, None, None))[1] is None]
    if no_data_tasks:
        probe_snaps = _fetch_tencent_snapshots(no_data_tasks, progress=None)
        delisted_codes = {c for c, _ in no_data_tasks if (probe_snaps.get(c) or {}).get("is_delisted")}
        if delisted_codes:
            backfill_tasks = [t for t in backfill_tasks if t[0] not in delisted_codes]
            skipped += len(delisted_codes)
            with db.connect(timeout=30) as conn:
                conn.executemany("DELETE FROM stock_names WHERE code=?", ((c,) for c in delisted_codes))
            db._invalidate_status_cache()

    # 2. 连接池并发历史回补：东方财富 -> 腾讯 fqkline -> 新浪前复权 三级 HTTP 容灾，每 100 只批量写库
    if backfill_tasks:
        em_lock = threading.Lock()
        em_fail_streak = [0]
        tx_fail_streak = [0]
        sn_fail_streak = [0]
        total_bf = len(backfill_tasks)
        base_p = snap_p_end if used_snapshot else 0.05

        def _fetch_one_backfill(task):
            code, name, fetch_start = task
            with em_lock:
                skip_em = em_fail_streak[0] >= 12
                skip_tx = tx_fail_streak[0] >= 12
                skip_sn = sn_fail_streak[0] >= 12
            if not skip_em:
                try:
                    frame = _history_eastmoney(code, fetch_start, effective_end, name=name)
                    with em_lock:
                        em_fail_streak[0] = 0
                    return frame
                except Exception:
                    with em_lock:
                        em_fail_streak[0] += 1
            if not skip_tx:
                try:
                    frame = _history_http(code, fetch_start, effective_end, name=name)
                    with em_lock:
                        tx_fail_streak[0] = 0
                    return frame
                except Exception:
                    with em_lock:
                        tx_fail_streak[0] += 1
            if skip_sn:
                raise RuntimeError("历史行情回补接口均已触发熔断")
            try:
                frame = _history_sina(code, fetch_start, effective_end, name=name)
                with em_lock:
                    sn_fail_streak[0] = 0
                return frame
            except Exception:
                with em_lock:
                    sn_fail_streak[0] += 1
                raise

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
                        if frame["turn"].isna().any():
                            turn_patch_codes.append((code, name))
                    successful.add(code)
                    failures.pop(code, None)
                except Exception as exc:
                    failures[code] = str(exc)

                if len(batch_frames) >= 100:
                    db._cache_write(pd.concat(batch_frames, ignore_index=True))
                    batch_frames.clear()
                if progress is not None and (i % 10 == 0 or i == total_bf):
                    ratio = base_p + (0.95 - base_p) * (i / total_bf)
                    progress.progress(ratio, text=f"并发回补历史 {i}/{total_bf}（10 路连接池）")
        if batch_frames:
            db._cache_write(pd.concat(batch_frames, ignore_index=True))

    # 3. 补齐缺失换手率：若回补降级到腾讯 fqkline（无换手率）或库中最新日换手率为空，用腾讯批量快照极速补齐
    turn_patched = 0
    if turn_patch_codes:
        dedup_patch = list({c: n for c, n in turn_patch_codes}.items())
        snaps = _fetch_tencent_snapshots(dedup_patch, progress=progress, progress_range=(0.90, 0.96))
        exact_updates = []
        hist_updates = []
        for code, _ in dedup_patch:
            snap = snaps.get(code)
            if not snap:
                continue
            turn_v = snap["turn"]
            if np.isnan(turn_v) or turn_v <= 0 or snap["volume"] <= 0:
                continue
            if snap["date"] == effective_end:
                exact_updates.append((
                    turn_v, snap["amount"], snap["amount"], snap["pctChg"], code, effective_end,
                ))
            # shortcut: 历史缺失换手率按当日快照反推当前流通股本估算，若期间发生定增/解禁存在轻微偏差，仅补填 NULL 不覆盖真实值
            float_shares = snap["volume"] / (turn_v / 100.0)
            if float_shares > 0:
                hist_updates.append((float_shares, code))
        if exact_updates or hist_updates:
            with db.connect(timeout=30) as conn:
                if exact_updates:
                    conn.executemany(
                        "UPDATE daily SET turn = ?, amount = CASE WHEN ? > 0 THEN ? ELSE amount END, pctChg = ? "
                        "WHERE code = ? AND date = ?",
                        exact_updates,
                    )
                if hist_updates:
                    conn.executemany(
                        "UPDATE daily SET turn = ROUND(volume / ? * 100.0, 2) "
                        "WHERE code = ? AND turn IS NULL AND volume > 0",
                        hist_updates,
                    )
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings(key, value) VALUES ('cache_rev', ?)",
                    (str(int(time.time() * 1000)),),
                )
            db._invalidate_status_cache()
            turn_patched = max(len(exact_updates), len(hist_updates))
            used_snapshot = True
            for _, _, _, _, c, _ in exact_updates:
                changed.add(c)
            for _, c in hist_updates:
                changed.add(c)
        else:
            skipped += len(dedup_patch)

    # 4. 仅针对 HTTPS 均失败的个别残余标的启用历史兜底通道（先 3 秒探活避免卡死）
    remaining = [(code, fetch_start) for code, _, fetch_start in backfill_tasks if code not in successful]
    if remaining and _baostock_allowed():
        def fetch_baostock():
            batch = []
            tot_rem = len(remaining)
            for i, (code, fetch_start) in enumerate(remaining, 1):
                try:
                    frame = _history(code, fetch_start, effective_end)
                except Exception as exc:
                    failures[code] = str(exc)
                else:
                    successful.add(code)
                    failures.pop(code, None)
                    if not frame.empty:
                        batch.append(frame)
                        changed.add(code)
                if len(batch) >= 50:
                    db._cache_write(pd.concat(batch, ignore_index=True))
                    batch.clear()
                if progress is not None and (i % 10 == 0 or i == tot_rem):
                    progress.progress(0.96 + 0.04 * (i / max(1, tot_rem)), text=f"补齐残余标的 {i}/{tot_rem}")
            if batch:
                db._cache_write(pd.concat(batch, ignore_index=True))
        try:
            _query(fetch_baostock)
        except Exception:
            _mark_baostock_down()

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

    def should_run_today(self, now=None, local_status=None):
        now = now or datetime.now()
        cfg = db.get_auto_sync_config()
        if not cfg["enabled"]:
            return False, "已关闭"
        if now.weekday() >= 5:
            return False, "周末休市"
        today_str = now.strftime("%Y-%m-%d")
        if cfg["last_date"] == today_str:
            return False, "今日已自动更新"
        local = local_status if local_status is not None else db.cache_status()
        if local["newest"] and local["newest"] >= today_str:
            return False, "今日行情已是最新"
        if now.strftime("%H:%M") < cfg["sync_time"]:
            return False, f"等待收盘后 {cfg['sync_time']} 触发"
        return True, "待自动更新"

    def _loop(self):
        # 启动后稍作延迟，让页面完成首次渲染
        time.sleep(2.5)
        while True:
            try:
                now = datetime.now()
                should_run, _ = self.should_run_today(now)
                if should_run and time.monotonic() >= self._retry_after:
                    self._execute_sync(trigger_label="收盘后自动更新")
            except Exception as exc:
                self._set_state(error=str(exc))
            time.sleep(30)

    def trigger_now(self):
        if self._running or SYNC_LOCK.locked():
            return False
        t = threading.Thread(
            target=self._execute_sync,
            kwargs={"trigger_label": "后台手动触发"},
            name="klineradar-manual-bg-sync",
            daemon=True,
        )
        t.start()
        return True

    def _execute_sync(self, trigger_label="收盘后自动更新"):
        if not SYNC_LOCK.acquire(blocking=False):
            return
        today_dt = date.today()
        today_str = today_dt.strftime("%Y-%m-%d")
        start_str = (today_dt - timedelta(days=210)).strftime("%Y-%m-%d")
        self._set_state(running=True, ratio=0.02, text=f"{trigger_label}：正在获取最新 A 股股票列表…", started_at=time.monotonic(), error="")

        class _BgProgress:
            def progress(_, ratio, text=""):
                self._set_state(ratio=0.12 + 0.86 * min(1.0, max(0.0, ratio)), text=f"{trigger_label}：{text}")

        try:
            all_codes, list_date, list_source = _get_universe_for_sync(today_str)
            if not all_codes:
                raise RuntimeError("未获取到可用股票列表")
            self._set_state(ratio=0.12, text=f"{trigger_label}：已就绪 {len(all_codes):,} 只标的（{list_source}），正在核对并补齐行情…")
            stats = update_cache(all_codes, start_str, today_str, _BgProgress())
            finished_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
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
            now_hm = datetime.now().strftime("%H:%M")
            confirmed_holiday = False
            if not has_fail and eff_end < today_str and now_hm >= "15:30":
                snap_d = _probe_snapshot_date()
                confirmed_holiday = bool(snap_d and snap_d < today_str)
            if not has_fail and (eff_end >= today_str or confirmed_holiday):
                db._setting_set("auto_sync_last_date", today_str)
            else:
                self._set_state(retry_after=time.monotonic() + 900)
            db._setting_set("auto_sync_last_info", json.dumps(info, ensure_ascii=False))
            self._set_state(ratio=1.0, text=f"{trigger_label}完成：更新 {info['updated']} 只，跳过 {info['skipped']} 只")
        except Exception as exc:
            self._set_state(error=str(exc), retry_after=time.monotonic() + 1800)
            info = {
                "time": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                "date": today_str,
                "trigger": trigger_label,
                "error": str(exc),
                "status": "error",
            }
            db._setting_set("auto_sync_last_info", json.dumps(info, ensure_ascii=False))
        finally:
            self._set_state(running=False)
            SYNC_LOCK.release()

    def snapshot(self, local_status=None):
        cfg = db.get_auto_sync_config()
        _, today_status = self.should_run_today(local_status=local_status)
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

_RADAR_TAG_PRIORITY = {"蓄势吸筹": 0, "放量点火": 1, "急速拉升": 2, "冲板扫货": 3}
_RADAR_FOCUS_INTERVAL = 3.0   # 与行情源约 3 秒刷新节拍对齐
_RADAR_ALL_INTERVAL = 8.0     # 全市场约 18 批并发请求，8 秒一轮兼顾速度与防限流
_RADAR_HORIZONS = (("p5", 300.0), ("p15", 900.0), ("p30", 1800.0))
_RADAR_MAX_RETRACE_PCT = 0.4  # 距窗口内最高价回落超过 0.4% 视为冲高回落，不报
_RADAR_TRACK_TTL = 21600.0


def _is_radar_trading_time(now=None):
    """仅在盘中有效连续竞价时段运行（避开 09:30~09:33 开盘杂波与 14:57~15:00 尾盘集合竞价）。"""
    now = now or datetime.now()
    if now.weekday() >= 5:
        return False
    hm = now.strftime("%H:%M")
    return ("09:33" <= hm <= "11:30") or ("13:00" <= hm <= "14:57")


def _radar_win_label(seconds):
    if seconds < 50:
        return f"{int(round(seconds))}秒"
    return f"{max(1, int(round(seconds / 60.0)))}分"


def _calc_limit_up(code, name, snap):
    """优先使用行情自带的精确涨停价，缺失时按板块涨跌幅比例兜底计算。"""
    limit_up = float(snap.get("limit_up") or 0.0)
    if limit_up > 0:
        return limit_up
    prev_close = float(snap.get("prev_close") or 0.0)
    if prev_close <= 0:
        return 0.0
    if code.startswith(("sh.688", "sh.689", "sz.300", "sz.301")):
        ratio = 0.20
    elif "ST" in str(name).upper():
        ratio = 0.05
    else:
        ratio = 0.10
    return round(prev_close * (1.0 + ratio), 2)


def _active_flow(outer, inner, base, price):
    """窗口内主动买卖：返回 (主买占比, 主动买入净额[元])。外盘=主动买入，内盘=主动卖出。"""
    d_out = max(0.0, outer - base[4])
    d_in = max(0.0, inner - base[5])
    total = d_out + d_in
    ratio = (d_out / total) if total > 0 else None
    return ratio, (d_out - d_in) * price


_RUSH_TAG_BASE = {"冲板扫货": 16.0, "急速拉升": 11.0, "放量点火": 6.0, "蓄势吸筹": 3.0}


def _calc_rush_score(
    *, tag, dist_limit, is_20cm, is_st, abr_pct, buy_net_wan, d_pct,
    min_delta_wan, hit_count=1, escalated=False, in_hot_dual=False, in_hot_single=False, in_focus=False,
):
    """5 维透明「冲板指数」(1~99 分)：距板空间(35) + 信号连发(25) + 主动买盘(20) + 拉升斜率(10) + 市场共振(10)。"""
    # 1. 距涨停空间（按板块涨跌幅归一化，水下反抽自动归零）
    board_pct = 20.0 if is_20cm else (5.0 if is_st else 10.0)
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

    # 3. 真实主动买盘纯度(12) + 主动净买额(8)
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
    """盘中大资金异动与急速拉升双模式雷达：默认关闭，支持「精准盯盘(3s)」与「全市场(8s)」。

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
        self._status_text = "已关闭（默认不占后台资源）"
        self._seq = 0
        self._active_day = ""
        self._in_session = False
        self._history = {}       # code -> deque[(mono, price, pct, amount, outer, inner, quote_ts, bid_strong)]
        self._cooldown = {}      # code -> (last_alert_mono, priority)
        self._seen_changes = OrderedDict()  # (tm, code, t) -> None，秒级异动流去重
        self._last_snap_mono = 0.0
        self._day_hits = {}      # code -> {"count": int, "max_prio": int, "tags": set[str]}
        self._alerts = deque(maxlen=120)
        self._tracking = {}      # uid -> {"code", "t0", "done", "pclose_px", "pclose_at", "pclose_dirty"}
        self._track_by_code = {}  # code -> [uid]
        self._thread = None

    def _flush_pending_pclose(self):
        """将内存中尚未落盘的最新尾盘价批量刷入复盘表，供休市/停用雷达前调用。"""
        updates = []
        with self._lock:
            for uid, info in self._tracking.items():
                dirty = info.get("pclose_dirty")
                if dirty is not None and dirty != info.get("pclose_px"):
                    updates.append((uid, "pclose", dirty))
                    info["pclose_px"] = dirty
                    info["pclose_dirty"] = None
        if updates:
            try:
                db.radar_log_update(updates)
            except Exception:
                pass

    def _ensure_thread(self):
        if self._thread is None or not self._thread.is_alive():
            self._thread = threading.Thread(target=self._loop, name="klineradar-intraday-radar", daemon=True)
            self._thread.start()

    def configure(self, enabled=None, scope=None, min_delta_wan=None, exclude_st=None, focus_codes=None, auto_all=None):
        persist_auto = None
        persist_delta = None
        with self._lock:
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
                    self._auto_triggered_day = datetime.now().strftime("%Y-%m-%d")
                elif self._auto_all:
                    # 当日手动暂停后，今天内不再自动重启，次日开盘自动恢复
                    self._auto_triggered_day = datetime.now().strftime("%Y-%m-%d")
            if reset_hist:
                self._history.clear()
                self._rounds = 0
            should_run = self._enabled or self._auto_all
            running_now = self._enabled
        if persist_auto is not None or persist_delta is not None:
            try:
                db.save_radar_auto_config(auto_all=persist_auto, min_delta_wan=persist_delta)
            except Exception:
                pass
        if not running_now:
            self._flush_pending_pclose()
        if should_run:
            self._ensure_thread()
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

    def clear_alerts(self):
        with self._lock:
            self._alerts.clear()
            self._cooldown.clear()
            self._day_hits.clear()
        return self.snapshot()

    def _resolve_targets(self):
        with self._lock:
            scope = self._scope
            focus_codes = list(self._focus_codes)
            tracked = list(self._track_by_code.keys())
        if scope == "focus":
            wl_codes = [r[0] for r in db.watchlist_load()]
            merged = wl_codes + focus_codes + tracked
            valid = [c for c in dict.fromkeys(merged) if re.fullmatch(r"(?:sh|sz)\.\d{6}", c) and c != "sh.000001"]
            return valid[:400]
        universe = db.cache_universe_load()
        return [c for c, _ in universe if re.fullmatch(r"(?:sh|sz)\.\d{6}", c)]

    def _process_snapshots(self, snaps, now_mono=None, now_dt=None):
        """纯内存滑动窗口增量检测（供后台轮询及单元测试直接调用），返回本轮新异动列表。"""
        now_mono = time.monotonic() if now_mono is None else float(now_mono)
        now_dt = now_dt or datetime.now()
        time_str = now_dt.strftime("%H:%M:%S")
        today_str = now_dt.strftime("%Y-%m-%d")
        near_close = now_dt.strftime("%H:%M") >= "14:50"
        new_alerts = []
        track_updates = []

        # 读取已缓存的人气热榜集合（纯内存 0ms，不额外发网络请求）用于市场合力共振加分
        hot_dual_codes, hot_single_codes = set(), set()
        with _HOT_LOCK:
            hot_cached = _HOT_CACHE.get("data")
        if hot_cached:
            hot_dual_codes = {x["code"] for x in (hot_cached.get("dual") or [])}
            hot_single_codes = {x["code"] for x in (hot_cached.get("ths") or [])} | {
                x["code"] for x in (hot_cached.get("em") or [])
            }

        with self._lock:
            if self._active_day and today_str != self._active_day:
                # 跨交易日自动清零旧状态，避免隔夜挂机把昨日旧预警与窗口混入今日
                self._history.clear()
                self._cooldown.clear()
                self._day_hits.clear()
                self._alerts.clear()
                self._tracking.clear()
                self._track_by_code.clear()
                self._rounds = 0
            self._active_day = today_str
            self._rounds += 1
            min_delta_yuan = float(self._min_delta_wan) * 10000.0
            exclude_st = self._exclude_st
            scope = self._scope
            focus_set = set(self._focus_codes)

            for code, snap in snaps.items():
                if snap.get("is_delisted") or snap.get("date") != today_str:
                    continue
                price = float(snap.get("close") or 0.0)
                pct = float(snap.get("pctChg") or 0.0)
                amt = float(snap.get("amount") or 0.0)
                if price <= 0 or amt <= 0:
                    continue

                # 复盘跟踪：到达 5/15/30 分钟节点记录价格，并严格按因果关系记录触发后当日是否真实触及涨停
                for uid in self._track_by_code.get(code, ()):
                    info = self._tracking.get(uid)
                    if info is None:
                        continue
                    elapsed = now_mono - info["t0"]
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
                    if near_close:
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

                qts = str(snap.get("quote_ts") or "")
                outer = float(snap.get("outer_vol") or 0.0)
                inner = float(snap.get("inner_vol") or 0.0)
                bid_vol = float(snap.get("bid_vol") or 0.0)
                ask_vol = float(snap.get("ask_vol") or 0.0)
                bid_strong = bool(bid_vol > 0 and ask_vol > 0 and bid_vol >= ask_vol * 1.5)

                hist = self._history.get(code)
                if hist is None:
                    hist = deque(maxlen=80)
                    self._history[code] = hist
                if hist and qts and hist[-1][6] == qts:
                    continue  # 行情源尚未刷新的重复帧，不参与增量计算
                prev_price = hist[-1][1] if hist else price
                hist.append((now_mono, price, pct, amt, outer, inner, qts, bid_strong))

                # 该股至少累计 3 个不同行情帧才开始做增量判定，避免冷启动误报
                if len(hist) < 3:
                    continue

                base_1m = base_3m = hist[0]
                for item in hist:
                    if now_mono - item[0] <= 190.0:
                        base_3m = item
                        break
                for item in hist:
                    if now_mono - item[0] <= 65.0:
                        base_1m = item
                        break
                dt_1m = max(1.0, now_mono - base_1m[0])
                dt_3m = max(1.0, now_mono - base_3m[0])
                if dt_3m < 15.0:
                    continue

                # 可买性：已封板（含一字板）的股票买不进，不推送
                limit_up = _calc_limit_up(code, name, snap)
                if limit_up > 0 and price >= limit_up - 0.001:
                    continue
                dist_limit = ((limit_up / price - 1.0) * 100.0) if limit_up > 0 else None

                # 防冲高回落：距近 3 分钟最高价回落不超过 0.4%
                hi_3m = max(it[1] for it in hist if now_mono - it[0] <= 190.0)
                if hi_3m > 0 and (hi_3m - price) / hi_3m * 100.0 > _RADAR_MAX_RETRACE_PCT:
                    continue
                # 须站上当日分时均价（累计成交额 / 累计成交量）
                vol = float(snap.get("volume") or 0.0)
                vwap = (amt / vol) if vol > 0 else 0.0
                if vwap > 0 and price < vwap * 0.999:
                    continue
                if price < prev_price:
                    continue

                d_pct_1m = pct - base_1m[2]
                d_pct_3m = pct - base_3m[2]
                d_amt_1m = max(0.0, amt - base_1m[3])
                d_amt_3m = max(0.0, amt - base_3m[3])
                abr_1m, net_1m = _active_flow(outer, inner, base_1m, price)
                abr_3m, net_3m = _active_flow(outer, inner, base_3m, price)

                is_20cm = code.startswith(("sh.688", "sh.689", "sz.300", "sz.301"))
                rush_lo = 16.5 if is_20cm else 8.2
                rush_hi = 19.9 if is_20cm else 9.9

                tag, level = None, "low"
                d_pct_show, d_amt_show, net_show, abr_show, win_s = d_pct_3m, d_amt_3m, net_3m, abr_3m, dt_3m

                if (
                    rush_lo <= pct < rush_hi and d_pct_1m >= 1.2 and d_amt_1m >= min_delta_yuan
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
                elif (
                    scope == "focus"
                    and len(hist) >= 4
                    and dt_3m >= 45.0
                    and -0.5 <= pct <= 4.0
                    and 0.05 <= d_pct_3m < 0.8
                    and d_amt_3m >= min_delta_yuan * 0.6
                    and abr_3m is not None and abr_3m >= 0.65
                    and net_3m >= min_delta_yuan * 0.25
                ):
                    # 蓄势吸筹（仅盯盘模式）：量涨价未涨 + 主动买占绝对优势，且逼近日高或连续3帧买盘厚托
                    day_high = float(snap.get("high") or 0.0)
                    near_high = day_high > 0 and (day_high - price) / day_high * 100.0 <= 0.35
                    sustained_bid = all(it[7] for it in list(hist)[-3:])
                    if near_high or sustained_bid:
                        tag, level = "蓄势吸筹", "pre"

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
                )

                uid = f"{today_str}-{time_str.replace(':', '')}-{code}-{self._seq}"
                alert = {
                    "id": self._seq,
                    "uid": uid,
                    "time": time_str,
                    "code": code,
                    "name": name,
                    "tag": tag,
                    "level": level,
                    "price": round(price, 2),
                    "pctChg": round(pct, 2),
                    "d_pct": round(d_pct_show, 2),
                    "d_amt_wan": amt_wan,
                    "buy_net_wan": net_wan,
                    "abr": abr_pct,
                    "dist_limit": round(dist_limit, 2) if dist_limit is not None else None,
                    "rush_score": rush_score,
                    "score_detail": score_detail,
                    "detail": f"{_radar_win_label(win_s)}+{d_pct_show:.2f}% · 主动买{net_wan:,}万 · 主买{abr_pct}% · 距涨停{dist_txt}",
                }
                new_alerts.append(alert)
                self._tracking[uid] = {
                    "code": code, "t0": now_mono, "done": set(),
                    "limit_up": limit_up, "hit_limit": False,
                    "pclose_px": None, "pclose_at": 0.0, "pclose_dirty": None,
                }
                self._track_by_code.setdefault(code, []).append(uid)

            for uid in [u for u, i in self._tracking.items() if now_mono - i["t0"] > _RADAR_TRACK_TTL]:
                info = self._tracking.pop(uid)
                lst = self._track_by_code.get(info["code"], [])
                if uid in lst:
                    lst.remove(uid)
                if not lst:
                    self._track_by_code.pop(info["code"], None)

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
        """拉取服务端已算好的全市场秒级盘口异动流（火箭发射 / 大笔买入 / 封涨停板 / 有大买盘，~200ms/次）。"""
        params = {
            "type": "8201,8193,4,64",
            "ut": _CCA_UT,
            "pageindex": "0",
            "pagesize": "40",
            "dpt": "wzchanges",
        }
        payload = _urllib_json("https://push2ex.eastmoney.com/getAllStockChanges", params, "https://quote.eastmoney.com/", timeout=3.5)
        return ((payload or {}).get("data") or {}).get("allstock") or []

    def _ingest_live_changes(self, rows, now_mono, now_dt, focus_set):
        """将秒级盘口异动流过滤去重并写入雷达列表（不等待基线、2秒级出信号）。"""
        if not rows:
            return 0
        today_str = now_dt.strftime("%Y-%m-%d")
        hot_dual_codes, hot_single_codes = set(), set()
        with _HOT_LOCK:
            hot_cached = _HOT_CACHE.get("data")
        if hot_cached:
            hot_dual_codes = {x["code"] for x in (hot_cached.get("dual") or [])}
            hot_single_codes = {x["code"] for x in (hot_cached.get("ths") or [])} | {
                x["code"] for x in (hot_cached.get("em") or [])
            }
        new_alerts = []

        with self._lock:
            self._active_day = today_str
            scope = self._scope
            exclude_st = self._exclude_st
            min_wan = self._min_delta_wan
            # 先按最新到最旧解析（rows 本身按 tm 降序），同批同只股保留最新/最高优先级一条，避免旧事件抢占冷却把新事件吞掉
            parsed_batch = []
            batch_best = {}
            for item in rows:
                sym = str(item.get("c") or "").strip()
                mkt = item.get("m")
                if mkt not in (0, 1) or len(sym) != 6 or not sym.isdigit():
                    continue
                if not sym.startswith(("00", "30", "60", "68")):
                    continue
                code = f"{'sh' if mkt == 1 else 'sz'}.{sym}"
                if scope == "focus" and focus_set and code not in focus_set:
                    continue
                name = str(item.get("n") or "").strip() or code
                if exclude_st and "ST" in name.upper():
                    continue
                ev_t = int(item.get("t") or 0)
                tm_int = int(item.get("tm") or 0)
                dedupe_key = (tm_int, code, ev_t)
                if dedupe_key in self._seen_changes:
                    continue
                self._seen_changes[dedupe_key] = None
                while len(self._seen_changes) > 500:
                    self._seen_changes.popitem(last=False)

                info_parts = str(item.get("i") or "").split(",")
                price = 0.0
                pct = 0.0
                amt_wan = 0
                d_pct = 0.0
                tag = ""
                level = ""
                detail = ""
                try:
                    if ev_t == 4 and len(info_parts) >= 4:
                        price = float(info_parts[0])
                        seal_sh = float(info_parts[1])
                        pct = float(info_parts[3]) * 100.0
                        amt_wan = int(round((price * seal_sh) / 10000.0))
                        tag, level = "冲板扫货", "high"
                        detail = f"封涨停板 · 封单约{amt_wan:,}万"
                    elif ev_t == 8201 and len(info_parts) >= 3:
                        pct = float(info_parts[0]) * 100.0
                        price = float(info_parts[1])
                        d_pct = max(1.0, abs(float(info_parts[2]) * 100.0))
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
                except (ValueError, IndexError):
                    continue

                if price <= 0:
                    continue

                prio = _RADAR_TAG_PRIORITY.get(tag, 1)
                prev_best = batch_best.get(code)
                if prev_best is not None and prio <= prev_best[0]:
                    continue
                batch_best[code] = (prio, tm_int)
                parsed_batch.append((tm_int, code, name, ev_t, price, pct, amt_wan, d_pct, tag, level, detail, prio))

            # 反序入队，使最新时间的事件最终排在 _alerts 最顶部
            for tm_int, code, name, ev_t, price, pct, amt_wan, d_pct, tag, level, detail, prio in reversed(parsed_batch):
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

                bonus = (8 if code in hot_dual_codes else (4 if code in hot_single_codes else 0)) + (4 if code in focus_set else 0)
                if ev_t == 4:
                    rush_score = min(99, 88 + bonus)
                elif ev_t == 8201:
                    rush_score = min(96, 72 + min(12, int(max(0.0, pct))) + bonus)
                else:
                    rush_score = min(95, 62 + min(20, int(amt_wan / max(100, min_wan * 0.25))) + bonus)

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
                    "d_pct": round(d_pct, 2),
                    "d_amt_wan": amt_wan,
                    "buy_net_wan": amt_wan,
                    "abr": 75 if ev_t in (4, 8193, 64) else 65,
                    "dist_limit": 0.0 if ev_t == 4 else None,
                    "rush_score": rush_score,
                    "score_detail": f"秒级异动流({tag}) · 触发第{hit_rec['count']}次",
                    "detail": detail,
                    "live_stream": True,
                }
                new_alerts.append(alert)
                self._alerts.appendleft(alert)

            self._last_poll = now_dt.strftime("%H:%M:%S")

        try:
            if new_alerts:
                db.radar_log_insert(today_str, new_alerts)
        except Exception:
            pass
        return len(new_alerts)

    def _loop(self):
        while True:
            self._wake.clear()
            now_dt = datetime.now()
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
            if not enabled:
                self._wake.wait(timeout=30.0)
                continue

            if not _is_radar_trading_time(now_dt):
                self._flush_pending_pclose()
                with self._lock:
                    if self._in_session:
                        # 离开连续竞价（11:30 午休或 14:57 收盘）清空滑动窗口，确保午后/次日干净建基线
                        self._history.clear()
                        self._rounds = 0
                        self._in_session = False
                    if self._active_day and today_s != self._active_day:
                        self._alerts.clear()
                        self._cooldown.clear()
                        self._day_hits.clear()
                        self._tracking.clear()
                        self._track_by_code.clear()
                        self._active_day = ""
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
                # 1. 优先拉取服务端秒级异动流（~200ms，2.5秒一轮，无需等基线即可出信号）
                with self._lock:
                    focus_set = set(self._focus_codes) if scope == "focus" else set()
                live_ok = False
                try:
                    live_rows = self._fetch_live_changes()
                    if live_rows:
                        self._ingest_live_changes(live_rows, time.monotonic(), now_dt, focus_set)
                        live_ok = True
                except Exception:
                    live_ok = False

                # 2. 按原周期并行执行腾讯快照监测（支撑蓄势吸筹、5/15/30m 复盘追踪及兜底检测）
                now_m = time.monotonic()
                if (now_m - self._last_snap_mono) >= base_interval or not live_ok:
                    snaps = _fetch_tencent_snapshots(targets, progress=None)
                    if snaps:
                        self._process_snapshots(snaps, time.monotonic(), now_dt)
                        self._last_snap_mono = time.monotonic()
                    elif not live_ok:
                        raise RuntimeError("未获取到实时快照与异动流")

                with self._lock:
                    self._fail_streak = 0
                    self._error = ""
                    mode_lbl = "精准盯盘" if scope == "focus" else "全市场极速雷达"
                    if live_ok:
                        self._status_text = f"{mode_lbl} · 秒级异动流 2.5秒/轮（{len(targets):,} 只）"
                    elif self._rounds < 3:
                        self._status_text = f"{mode_lbl} · 建立基线 {self._rounds}/2（{len(targets)} 只）"
                    else:
                        self._status_text = f"{mode_lbl} · 监测 {len(targets):,} 只 · {int(base_interval)}秒/轮"
                poll_pace = 2.5 if live_ok else base_interval
                wait_sec = max(0.4, poll_pace - (time.monotonic() - t_start))
            except Exception as exc:
                with self._lock:
                    self._fail_streak += 1
                    fail_streak = self._fail_streak
                    self._error = f"拉取波动，已自动退避重试（{exc}）"
                    self._status_text = f"网络抖动 · 自动降速退避中（第 {fail_streak} 次）"
                wait_sec = min(30.0, 10.0 * fail_streak)

            self._wake.wait(timeout=wait_sec)

    def snapshot(self, since=None):
        now_dt = datetime.now()
        trading = _is_radar_trading_time(now_dt)
        with self._lock:
            alerts = list(self._alerts)
            max_id = self._seq
            incremental = False
            if since is not None and 0 <= since <= max_id:
                alerts = [a for a in alerts if a["id"] > since]
                incremental = True
            return {
                "enabled": self._enabled,
                "auto_all": self._auto_all,
                "scope": self._scope,
                "min_delta_wan": self._min_delta_wan,
                "exclude_st": self._exclude_st,
                "interval_sec": int(_RADAR_FOCUS_INTERVAL if self._scope == "focus" else _RADAR_ALL_INTERVAL),
                "monitored_count": self._monitored_count,
                "trading_active": trading,
                "rounds": self._rounds,
                "last_poll": self._last_poll,
                "status_text": self._status_text,
                "error": self._error,
                "max_id": max_id,
                "incremental": incremental,
                "alerts": alerts,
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

_PROFILE_CACHE = {}
_PROFILE_LOCK = threading.Lock()
_PROFILE_OFFLINE_UNTIL = 0.0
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
        themes.append({"title": kw, "text": content[:140] + ("…" if len(content) > 140 else "")})
        if len(themes) >= 4:
            break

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


def fetch_stock_profile(code, force=False):
    """获取个股所属行业、地域与核心概念（内存 + SQLite 7 天缓存，断网冷却 30 秒防阻塞）。"""
    global _PROFILE_OFFLINE_UNTIL
    empty = {"available": False, "code": code, "industries": [], "region": "", "concepts": [], "themes": []}
    if not code or code == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
        return empty
    now = time.monotonic()
    if not force:
        with _PROFILE_LOCK:
            cached = _PROFILE_CACHE.get(code)
            if cached is not None:
                return cached
        stored = db.stock_profile_get(code, max_age_days=7)
        if stored is not None:
            with _PROFILE_LOCK:
                if len(_PROFILE_CACHE) > 512:
                    _PROFILE_CACHE.clear()
                _PROFILE_CACHE[code] = stored
            return stored
        with _PROFILE_LOCK:
            if now < _PROFILE_OFFLINE_UNTIL:
                return empty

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
    except Exception:
        with _PROFILE_LOCK:
            _PROFILE_OFFLINE_UNTIL = time.monotonic() + 30.0
        profile = None

    if not profile:
        return empty

    try:
        db.stock_profile_save(code, profile)
    except Exception:
        pass
    with _PROFILE_LOCK:
        if len(_PROFILE_CACHE) > 512:
            _PROFILE_CACHE.clear()
        _PROFILE_CACHE[code] = profile
    return profile


# ==================== 全市场人气热榜（同花顺 + 东方财富双榜聚合 · 30秒缓存） ====================

_HOT_LOCK = threading.Lock()
_HOT_CACHE = {"ts": 0.0, "data": None}
_HOT_TTL = 30.0


def _norm_ashare_code(raw_code):
    """将 6 位数字或 SH/SZ 前缀代码规范为 sh.xxxxxx / sz.xxxxxx；非沪深 A 股返回 None。"""
    s = re.sub(r"[^0-9A-Za-z]", "", str(raw_code or "")).upper()
    m = re.search(r"(\d{6})$", s)
    if not m:
        return None
    num = m.group(1)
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
    if v >= 1e8:
        return f"{v / 1e8:.2f}亿"
    if v >= 1e4:
        return f"{v / 1e4:.1f}万"
    return str(int(round(v))) if v > 0 else ""


def _fetch_ths_hot(limit=100):
    """拉取同花顺实时人气热榜（含概念标签、人气亮点与异动原因）。"""
    payload = _https_json(
        "https://dq.10jqka.com.cn/fuyao/hot_list_data/out/hot_list/v1/stock",
        {"stock_type": "a", "type": "hour", "list_type": "normal"},
        "https://eq.10jqka.com.cn/",
        timeout=6,
        retries=1,
    )
    items = ((payload or {}).get("data") or {}).get("stock_list") or []
    out = []
    seen = set()
    for idx, row in enumerate(items, 1):
        code = _norm_ashare_code(row.get("code"))
        if not code or code in seen:
            continue
        seen.add(code)
        tag_obj = row.get("tag") or {}
        concepts = [str(c).strip() for c in (tag_obj.get("concept_tag") or []) if str(c).strip()][:4]
        pop_tag = str(tag_obj.get("popularity_tag") or "").strip()
        raw_reason = str(row.get("analyse_title") or row.get("analyse") or "").strip()
        reason = re.sub(r"\s+", " ", raw_reason)
        if len(reason) > 160:
            reason = reason[:160] + "…"
        try:
            rank_chg = int(row.get("hot_rank_chg") or 0)
        except (TypeError, ValueError):
            rank_chg = 0
        try:
            pct = float(row.get("rise_and_fall"))
        except (TypeError, ValueError):
            pct = None
        out.append({
            "rank": int(row.get("order") or idx),
            "code": code,
            "name": str(row.get("name") or "").strip() or code,
            "pctChg": round(pct, 2) if pct is not None else None,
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
    """拉取东方财富人气热榜（前 100 名及排名变动）。"""
    session = _http_session()
    resp = session.post(
        "https://emappdata.eastmoney.com/stockrank/getAllCurrentList",
        json={
            "appId": "appId01",
            "globalId": "786e4c21-70dc-435a-93bb-38",
            "marketType": "",
            "pageNo": 1,
            "pageSize": max(100, limit),
        },
        headers={"Referer": "https://guba.eastmoney.com/rank/"},
        timeout=6,
    )
    resp.raise_for_status()
    payload = resp.json()
    items = (payload or {}).get("data") or []
    out = []
    seen = set()
    for idx, row in enumerate(items, 1):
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


def fetch_hot_ranks(force=False):
    """并发拉取同花顺 + 东方财富人气热榜，并批量补齐实时行情、换手/成交额与双榜共振标记。"""
    now = time.monotonic()
    if not force:
        with _HOT_LOCK:
            if _HOT_CACHE["data"] is not None and (now - _HOT_CACHE["ts"]) < _HOT_TTL:
                return _HOT_CACHE["data"]

    ths_list, em_list = [], []
    ths_ok = em_ok = False
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ths = pool.submit(_fetch_ths_hot, 100)
        f_em = pool.submit(_fetch_em_hot, 100)
        try:
            ths_list = f_ths.result()
            ths_ok = bool(ths_list)
        except Exception:
            ths_list = []
        try:
            em_list = f_em.result()
            em_ok = bool(em_list)
        except Exception:
            em_list = []

    all_codes = list(dict.fromkeys([x["code"] for x in ths_list] + [x["code"] for x in em_list]))
    snaps = {}
    if all_codes:
        try:
            snaps = _fetch_tencent_snapshots(all_codes, progress=None)
        except Exception:
            snaps = {}

    ths_by_code = {x["code"]: x for x in ths_list}
    em_by_code = {x["code"]: x for x in em_list}

    def _enrich(item, peer_map, peer_key):
        code = item["code"]
        snap = snaps.get(code) or {}
        peer = peer_map.get(code)
        price = float(snap.get("close") or 0.0) if snap else 0.0
        pct = snap.get("pctChg") if snap else item.get("pctChg")
        turn = snap.get("turn") if snap else None
        if turn is not None and (isinstance(turn, float) and not np.isfinite(turn)):
            turn = None
        amt_yuan = float(snap.get("amount") or 0.0) if snap else 0.0
        name = (snap.get("name") or "").strip() or item.get("name") or code
        lim_up = _calc_limit_up(code, name, snap) if snap else 0.0
        lim_dn = float(snap.get("limit_down") or 0.0) if snap else 0.0
        if lim_dn <= 0 and snap:
            prev_c = float(snap.get("prev_close") or 0.0)
            ratio = 0.20 if code.startswith(("sh.688", "sh.689", "sz.300", "sz.301")) else (0.05 if "ST" in name.upper() else 0.10)
            lim_dn = round(prev_c * (1.0 - ratio), 2) if prev_c > 0 else 0.0
        concepts = item.get("concepts") or (peer.get("concepts") if peer else []) or []
        pop_tag = item.get("pop_tag") or (peer.get("pop_tag") if peer else "") or ""
        reason = item.get("reason") or (peer.get("reason") if peer else "") or ""
        return {
            "rank": item["rank"],
            "code": code,
            "name": name,
            "price": round(price, 2) if price > 0 else None,
            "pctChg": round(float(pct), 2) if pct is not None else None,
            "turn": round(float(turn), 2) if turn is not None else None,
            "amount_yi": round(amt_yuan / 1e8, 2) if amt_yuan > 0 else None,
            "rank_chg": int(item.get("rank_chg") or 0),
            "hot_val": item.get("hot_val") or (peer.get("hot_val") if peer else "") or "",
            "concepts": concepts,
            "pop_tag": pop_tag,
            "reason": reason,
            "is_limit_up": bool(price > 0 and lim_up > 0 and price >= lim_up - 0.001),
            "is_limit_down": bool(price > 0 and lim_dn > 0 and price <= lim_dn + 0.001),
            "dual": peer is not None,
            peer_key: peer["rank"] if peer else None,
        }

    ths_out = [_enrich(x, em_by_code, "em_rank") for x in ths_list]
    em_out = [_enrich(x, ths_by_code, "ths_rank") for x in em_list]

    # 双榜共振：同时登上同花顺与东方财富前 50 名的市场核心人气龙头，按两榜平均排名排序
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

    res = {
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "ths": ths_out,
        "em": em_out,
        "dual": dual_out,
        "sources": {"ths_ok": ths_ok, "em_ok": em_ok},
    }
    if ths_ok or em_ok:
        with _HOT_LOCK:
            _HOT_CACHE["ts"] = time.monotonic()
            _HOT_CACHE["data"] = res
    return res


# ==================== 09:25 集合竞价选股（盘中 09:25 实时全扫 + 盘后 09:30 首帧精确复盘） ====================

_AUCTION_LOCK = threading.Lock()
_AUCTION_CACHE = {}
_AUCTION_TTL = 20.0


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
    prev_pct = float(prev_row.get("pctChg") or 0.0)
    prev_open = float(prev_row.get("open") or 0.0)
    prev_high = float(prev_row.get("high") or 0.0)
    prev_close = float(prev_row.get("close") or 0.0)
    upper_shadow = ((prev_high - prev_close) / prev_close) if prev_close > 0 else 0.0
    weak_prev = (prev_pct <= 1.5) or (prev_open > 0 and prev_close < prev_open) or (upper_shadow >= 0.03)
    if weak_prev and open_pct >= 2.0 and auc_ratio >= 6.0:
        return "弱转强"
    if auc_ratio >= 10.0 and auc_amt_wan >= max(2500.0, float(min_amt_wan) * 1.5):
        return "爆量抢筹"
    return "高开强攻"


def scan_call_auction(min_amt_wan=1500, min_ratio_pct=5.0, exclude_st=True, exclude_gem=False, force=False):
    """09:25 集合竞价选股引擎：
    - 09:25~09:29：直接用全市场实时快照的精确竞价成交额 1.5 秒扫全 A 股，并冻结落库 auction_log。
    - 09:15~09:24：撮合前挂单仍可撤单，拒绝输出失真数据并明确提示待 09:25 锁定。
    - 09:30 之后/盘后：先筛全市场甜点高开液态候选股，再并发拉取其 09:30 首根真实竞价帧（绝不用全天成交额冒充竞价额）。
    """
    min_amt_wan = max(100, min(50000, int(min_amt_wan)))
    min_ratio_pct = max(1.0, min(50.0, float(min_ratio_pct)))
    exclude_st = bool(exclude_st)
    exclude_gem = bool(exclude_gem)
    cache_key = (min_amt_wan, round(min_ratio_pct, 1), exclude_st, exclude_gem)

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

    prev_date, prev_map = db.prev_day_summary(trade_date)
    if not prev_map:
        return {
            "mode": "no_history",
            "trade_date": trade_date,
            "prev_date": "",
            "snap_time": snap_time_str,
            "notice": f"本地数据库缺少 {trade_date} 之前的昨日日线数据，无法计算竞价爆量比，请先在「数据缓存」执行增量同步。",
            "scanned": len(snaps),
            "items": [],
            "sectors": [],
        }

    is_live_auction = ("0925" <= snap_hhmm < "0930")

    # 读取双榜人气热榜（若缓存未热且耗时可控，静默尝试拉取一次以便标记人气共振）
    hot_dual_codes, hot_single_codes = set(), set()
    try:
        hot_data = fetch_hot_ranks(force=False)
        hot_dual_codes = {x["code"] for x in (hot_data.get("dual") or [])}
        hot_single_codes = {x["code"] for x in (hot_data.get("ths") or [])} | {
            x["code"] for x in (hot_data.get("em") or [])
        }
    except Exception:
        pass

    # 第一步：全市场甜点高开 + 昨日流动性过滤（严格排除 ST、一字封板、僵尸股）
    candidates = []
    for code, snap in snaps.items():
        if snap.get("is_delisted") or snap.get("date") != trade_date:
            continue
        name = (snap.get("name") or "").strip() or code
        is_st = "ST" in name.upper()
        if exclude_st and is_st:
            continue
        is_20cm = code.startswith(("sh.688", "sh.689", "sz.300", "sz.301"))
        if exclude_gem and is_20cm:
            continue
        prev_row = prev_map.get(code)
        if not prev_row or prev_row["amount"] < 5e7:
            continue  # 昨日全天成交额不足 5000 万的冷门股不纳入竞价抢筹
        op = float(snap.get("open") or 0.0)
        pc = float(snap.get("prev_close") or 0.0)
        if op <= 0 or pc <= 0:
            continue
        lim_up = _calc_limit_up(code, name, snap)
        if lim_up > 0 and op >= lim_up - 0.001:
            continue  # 竞价直接一字涨停买不进，排除
        open_pct = (op / pc - 1.0) * 100.0
        gap_lo, gap_hi = (2.0, 10.5) if is_20cm else ((1.0, 3.5) if is_st else (1.5, 6.5))
        if not (gap_lo <= open_pct <= gap_hi):
            continue
        candidates.append((code, name, is_20cm, snap, prev_row, op, pc, open_pct, lim_up))

    # 第二步：获取精确 09:25 竞价成交额（09:25~09:29 直取 snap["amount"]；09:30 后精确取 09:30 首根分时竞价帧）
    exact_auc_amt = {}
    if is_live_auction:
        for code, _n, _20, snap, _pr, _op, _pc, _opct, _lu in candidates:
            exact_auc_amt[code] = float(snap.get("amount") or 0.0)
    else:
        # 盘后/盘中复盘：优先按「人气热榜 + 当日成交额」挑选最具流动性的前 65 只，并发拉取 09:30 首分钟真实竞价额
        candidates.sort(
            key=lambda x: (
                1 if x[0] in hot_dual_codes else (0.5 if x[0] in hot_single_codes else 0),
                float(x[3].get("amount") or 0.0),
            ),
            reverse=True,
        )
        probe_list = candidates[:65]

        def _probe_0930_amt(item):
            c = item[0]
            try:
                intra = fetch_intraday_minute(c, include_auction=False)
                if intra and intra.get("date") == trade_date and intra.get("points"):
                    p0 = intra["points"][0]
                    if p0.get("hhmm") == "09:30" and float(p0.get("vol") or 0.0) > 0:
                        return c, float(p0["price"]) * float(p0["vol"])
            except Exception:
                pass
            return c, 0.0

        with ThreadPoolExecutor(max_workers=12) as pool:
            for c, amt_0930 in pool.map(_probe_0930_amt, probe_list):
                if amt_0930 > 0:
                    exact_auc_amt[c] = amt_0930
        candidates = [x for x in probe_list if x[0] in exact_auc_amt]

    # 第三步：按精确竞价金额与昨额占比过滤，补齐所属行业板块并统计板块共振
    matched = []
    min_amt_yuan = float(min_amt_wan) * 10000.0
    for code, name, is_20cm, snap, prev_row, op, pc, open_pct, lim_up in candidates:
        auc_amt = exact_auc_amt.get(code, 0.0)
        if auc_amt < min_amt_yuan:
            continue
        auc_ratio = (auc_amt / prev_row["amount"]) * 100.0
        if auc_ratio < min_ratio_pct:
            continue
        auc_amt_wan = round(auc_amt / 10000.0, 1)
        pattern = _classify_auction_pattern(prev_row, open_pct, auc_amt_wan, auc_ratio, min_amt_wan)
        cl = float(snap.get("close") or op)
        day_pct = float(snap.get("pctChg") or open_pct)
        vs_open = ((cl / op - 1.0) * 100.0) if (not is_live_auction and op > 0 and cl > 0) else None
        is_lim_up = bool(not is_live_auction and lim_up > 0 and cl >= lim_up - 0.001)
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
            "prev_pct": round(float(prev_row["pctChg"]), 2),
            "gain_5d": prev_row.get("gain_5d"),
            "pattern": pattern,
            "hot_dual": code in hot_dual_codes,
            "hot_single": code in hot_single_codes,
            "close": round(cl, 2),
            "pctChg": round(day_pct, 2),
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

        with ThreadPoolExecutor(max_workers=6) as pool:
            for c, inds in pool.map(_fill_ind, missing_ind):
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

    # 09:25 实时竞价时段自动冻结落库；盘后同步回填收盘表现用于 30 日复盘统计
    try:
        if is_live_auction and top_items:
            db.auction_log_save(trade_date, top_items[:50])
        elif not is_live_auction:
            close_updates = [
                (
                    round(float(snaps[m["code"]]["close"]), 2),
                    round(float(snaps[m["code"]]["pctChg"]), 2),
                    1 if m["is_limit_up"] else 0,
                    trade_date,
                    m["code"],
                )
                for m in top_items
                if m["code"] in snaps and float(snaps[m["code"]].get("close") or 0) > 0
            ]
            if top_items:
                db.auction_log_save(trade_date, top_items[:50])
            if close_updates:
                db.auction_log_update_close(trade_date, close_updates)
    except Exception:
        pass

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
        notice = f"已还原 {trade_date} 09:30 首帧真实竞价成交额（对比昨日 {prev_date}，绝不用全天额冒充）· 可直接对照盘中/收盘检验胜率"

    res = {
        "mode": mode,
        "trade_date": trade_date,
        "prev_date": prev_date,
        "snap_time": snap_time_str,
        "notice": notice,
        "scanned": len(snaps),
        "items": top_items,
        "sectors": sectors_summary,
    }
    with _AUCTION_LOCK:
        _AUCTION_CACHE[cache_key] = (time.monotonic(), res)
    return res


_LEADERS_LOCK = threading.Lock()
_LEADERS_CACHE = {}  # days -> (mono, payload)
_ZT_DAY_CACHE = {}   # yyyymmdd -> list[dict] (历史交易日永久缓存，仅当日实时刷新)
_LEADERS_TTL = 20.0
_ZT_POOL_URL = "https://push2ex.eastmoney.com/getTopicZTPool"


def _fmt_hhmmss_int(val):
    try:
        iv = int(val or 0)
    except (TypeError, ValueError):
        return ""
    if iv <= 0:
        return ""
    hh = iv // 10000
    mm = (iv // 100) % 100
    ss = iv % 100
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
    "汽车服务": "汽车服务",
    "医疗研发": "医疗研发外包",
}


def _normalize_hybk(raw):
    """还原东财涨停池 4 字截断的申万二级行业全称，并去掉末尾罗马数字 Ⅱ/Ⅲ。"""
    s = str(raw or "").strip()
    if not s:
        return "其他"
    if s in _HYBK_FULL_MAP:
        return _HYBK_FULL_MAP[s]
    s = re.sub(r"[ⅡⅢ]+$", "", s).strip()
    return _HYBK_FULL_MAP.get(s, s or "其他")


def _fetch_zt_pool_day(day_s, today_s, force_today=False):
    """拉取单个交易日东财涨停池；历史日期永久缓存，当日按需实时拉取。"""
    if day_s < today_s:
        with _LEADERS_LOCK:
            cached = _ZT_DAY_CACHE.get(day_s)
            if cached is not None:
                return cached
    params = {
        "ut": _CCA_UT,
        "dpt": "wz.ztzt",
        "Pageindex": "0",
        "pagesize": "200",
        "sort": "lbc:desc",
        "date": day_s,
    }
    payload = None
    for _ in range(2):
        try:
            payload = _urllib_json(_ZT_POOL_URL, params, "https://quote.eastmoney.com/", timeout=5.0)
            break
        except Exception:
            payload = None
    rows = ((payload or {}).get("data") or {}).get("pool") or []
    if day_s < today_s and rows:
        with _LEADERS_LOCK:
            _ZT_DAY_CACHE[day_s] = rows
            while len(_ZT_DAY_CACHE) > 25:
                _ZT_DAY_CACHE.pop(next(iter(_ZT_DAY_CACHE)))
    return rows


def _parse_zt_row(row, hot_dual_codes, hot_rank_map):
    sym = str(row.get("c") or "").strip()
    mkt = row.get("m")
    if mkt not in (0, 1) or len(sym) != 6 or not sym.isdigit():
        return None
    if not sym.startswith(("00", "30", "60", "68")):
        return None
    code = f"{'sh' if mkt == 1 else 'sz'}.{sym}"
    name = str(row.get("n") or "").strip() or code
    sector = _normalize_hybk(row.get("hybk"))
    price = round(float(row.get("p") or 0.0) / 1000.0, 2)
    pct = round(float(row.get("zdp") or 0.0), 2)
    amt_yi = round(float(row.get("amount") or 0.0) / 1e8, 2)
    seal_yi = round(float(row.get("fund") or 0.0) / 1e8, 2)
    cap_yi = round(float(row.get("ltsz") or 0.0) / 1e8, 1)
    turn = round(float(row.get("hs") or 0.0), 2)
    lbc = max(1, int(row.get("lbc") or 1))
    fbt_int = int(row.get("fbt") or 150000)
    lbt_int = int(row.get("lbt") or fbt_int)
    zbc = max(0, int(row.get("zbc") or 0))
    zttj = row.get("zttj") or {}
    z_days = int(zttj.get("days") or lbc)
    z_ct = int(zttj.get("ct") or lbc)
    is_one_word = bool(fbt_int <= 92505 and zbc == 0 and turn < 3.0)
    board_label = f"{lbc}连板" if lbc >= 2 else "首板"
    multi_tag = f"{z_days}天{z_ct}板" if z_ct > lbc else ""
    return {
        "code": code,
        "name": name,
        "sector": sector,
        "price": price,
        "pctChg": pct,
        "lbc": lbc,
        "board_label": board_label,
        "multi_tag": multi_tag,
        "first_seal": _fmt_hhmmss_int(fbt_int),
        "last_seal": _fmt_hhmmss_int(lbt_int),
        "fbt_int": fbt_int,
        "open_times": zbc,
        "seal_yi": seal_yi,
        "amt_yi": amt_yi,
        "turn": turn,
        "cap_yi": cap_yi,
        "is_one_word": is_one_word,
        "hot_dual": code in hot_dual_codes,
        "hot_rank": hot_rank_map.get(code),
        "role": "",
        "role_cls": "",
        "leader_reason": "",
    }


def _fetch_multi_day_leaders(days, hot_dual_codes, hot_rank_map, force=False):
    """近 N 个交易日（5日/10日）多周期主线板块持续性与真实板块龙头识别（联动今日实时涨跌幅）。"""
    today = date.today()
    today_s = today.strftime("%Y%m%d")
    cand_days = []
    for off in range(days * 2 + 8):
        d = today - timedelta(days=off)
        if d.weekday() < 5:
            cand_days.append(d.strftime("%Y%m%d"))
        if len(cand_days) >= days + 4:
            break

    # 并发拉取候选交易日涨停池（历史日命中永久缓存 0ms，仅当日实时请求）
    day_pools = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {pool.submit(_fetch_zt_pool_day, ds, today_s, force): ds for ds in cand_days}
        for fut in as_completed(futs):
            ds = futs[fut]
            try:
                rows = fut.result()
                if rows:
                    day_pools[ds] = rows
            except Exception:
                pass

    valid_days = sorted(day_pools.keys(), reverse=True)[:days]
    if not valid_days:
        return {
            "days": days,
            "trade_date": "",
            "date_range": "",
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "total_zt": 0,
            "today_zt": 0,
            "multi_board_cnt": 0,
            "max_lbc": 0,
            "sectors": [],
            "core_leaders": [],
            "items": [],
            "leader_map": {},
            "notice": "暂未获取到近期交易日涨停池数据，请稍后刷新重试。",
        }

    latest_day = valid_days[0]
    oldest_day = valid_days[-1]
    fmt_d = lambda s: f"{s[:4]}-{s[4:6]}-{s[6:8]}" if len(s) == 8 else s

    by_code = {}
    sec_stats = {}  # sec -> {zt_days_total, active_days: set, today_zt, max_lbc, total_amt_yi, codes: set}

    for ds in valid_days:
        is_latest = (ds == latest_day)
        for row in day_pools[ds]:
            it = _parse_zt_row(row, hot_dual_codes, hot_rank_map)
            if not it:
                continue
            code = it["code"]
            sec = it["sector"]
            ss = sec_stats.setdefault(sec, {
                "sector": sec, "count": 0, "active_days": set(), "today_zt": 0,
                "max_lbc": 0, "total_amt_yi": 0.0, "total_seal_yi": 0.0, "codes": set(),
            })
            ss["count"] += 1
            ss["active_days"].add(ds)
            if is_latest:
                ss["today_zt"] += 1
            ss["max_lbc"] = max(ss["max_lbc"], it["lbc"])
            ss["total_amt_yi"] += it["amt_yi"]
            ss["total_seal_yi"] += it["seal_yi"]
            ss["codes"].add(code)

            rec = by_code.get(code)
            if rec is None:
                by_code[code] = {
                    **it,
                    "zt_days": 1,
                    "max_lbc": it["lbc"],
                    "today_zt": is_latest,
                    "today_lbc": it["lbc"] if is_latest else 0,
                    "last_zt_date": fmt_d(ds),
                    "peak_amt_yi": it["amt_yi"],
                    "peak_seal_yi": it["seal_yi"],
                    "all_one_word": it["is_one_word"],
                    "live_price": it["price"],
                    "live_pct": it["pctChg"] if is_latest else None,
                }
            else:
                rec["zt_days"] += 1
                rec["max_lbc"] = max(rec["max_lbc"], it["lbc"])
                rec["lbc"] = rec["max_lbc"]
                rec["peak_amt_yi"] = max(rec["peak_amt_yi"], it["amt_yi"])
                rec["peak_seal_yi"] = max(rec["peak_seal_yi"], it["seal_yi"])
                rec["all_one_word"] = rec["all_one_word"] and it["is_one_word"]
                if it["multi_tag"] and not rec["multi_tag"]:
                    rec["multi_tag"] = it["multi_tag"]

    items = list(by_code.values())
    for it in items:
        it["is_one_word"] = it["all_one_word"]
        it["board_label"] = f"最高{it['max_lbc']}板" if it["max_lbc"] >= 2 else "首板"
        it["multi_tag"] = f"近{len(valid_days)}日{it['zt_days']}板"
        it["amt_yi"] = round(it["peak_amt_yi"], 2)
        it["seal_yi"] = round(it["peak_seal_yi"], 2)

    # 批量补齐核心股票今日实时现价与涨跌幅（1 次腾讯快照请求 ~120ms，看清老龙头今日是晋级还是分歧休整）
    items.sort(key=lambda x: (-x["max_lbc"], -x["zt_days"], -x["peak_amt_yi"]))
    probe_codes = [x["code"] for x in items[:100]]
    try:
        live_snaps = _fetch_tencent_snapshots(probe_codes, progress=None) or {}
    except Exception:
        live_snaps = {}
    for it in items:
        sn = live_snaps.get(it["code"])
        if sn and float(sn.get("close") or 0) > 0:
            it["live_price"] = round(float(sn["close"]), 2)
            it["live_pct"] = round(float(sn.get("pctChg") or 0.0), 2)
            it["price"] = it["live_price"]
            it["pctChg"] = it["live_pct"]

    # 1. 聚类多周期持续主线板块
    sectors = []
    min_sec_boards = max(4, days)
    for sec_name, ss in sec_stats.items():
        act_d = len(ss["active_days"])
        sectors.append({
            "sector": sec_name,
            "count": ss["count"],
            "unique_stocks": len(ss["codes"]),
            "active_days": act_d,
            "today_zt": ss["today_zt"],
            "max_lbc": ss["max_lbc"],
            "total_amt_yi": round(ss["total_amt_yi"], 1),
            "total_seal_yi": round(ss["total_seal_yi"], 1),
            "is_mainline": (ss["count"] >= min_sec_boards and act_d >= 2) or ss["today_zt"] >= 3,
        })
    sectors.sort(key=lambda s: (-int(s["is_mainline"]), -s["active_days"], -s["count"], -s["max_lbc"], -s["total_amt_yi"]))

    sec_groups = {}
    for it in items:
        sec_groups.setdefault(it["sector"], []).append(it)

    def _m_rank(x):
        return (
            x["max_lbc"],
            x["zt_days"],
            1 if x["hot_dual"] else 0,
            1 if x["today_zt"] else 0,
            round(x["peak_amt_yi"] * 0.4 + x["peak_seal_yi"], 3),
        )

    # 2. 认定周期总龙（全市场近 N 日最高连板换手总龙头）
    max_lbc = max((x["max_lbc"] for x in items), default=0)
    if max_lbc >= 2:
        turn_cands = [x for x in items if not x["is_one_word"] and x["max_lbc"] >= 2]
        top_all = max(turn_cands or items, key=_m_rank)
        top_all["role"] = "周期总龙"
        top_all["role_cls"] = "role-space"
        st_txt = "今日连板" if top_all["today_zt"] else (f"今日{top_all['live_pct']:+.1f}%" if top_all["live_pct"] is not None else "")
        top_all["leader_reason"] = f"近{len(valid_days)}日最高{top_all['max_lbc']}连板({top_all['zt_days']}次涨停) · 峰值成交{top_all['peak_amt_yi']:.1f}亿 · {st_txt}"

    # 3. 逐个主线板块认定「板块龙头」与「中军龙」（确保每个主线板块都有清晰龙头，不因单日分歧就消失）
    for sec in sectors[:10]:
        if not sec["is_mainline"]:
            continue
        grp = sec_groups.get(sec["sector"]) or []
        if not grp:
            continue
        turn_grp = [x for x in grp if not x["is_one_word"]]
        top_sec = max(turn_grp or grp, key=_m_rank)
        if not top_sec["role"]:
            top_sec["role"] = "板块龙头"
            top_sec["role_cls"] = "role-sector"
            top_sec["leader_reason"] = (
                f"{sec['sector']}({sec['active_days']}天活跃·{sec['count']}板次)核心龙 · "
                f"最高{top_sec['max_lbc']}板 · 近{len(valid_days)}日{top_sec['zt_days']}涨停"
            )
        cap_cands = [x for x in grp if not x["role"] and x["peak_amt_yi"] >= 15.0]
        if cap_cands:
            mid = max(cap_cands, key=lambda x: (x["peak_amt_yi"], x["zt_days"], 1 if x["hot_dual"] else 0))
            mid["role"] = "中军龙"
            mid["role_cls"] = "role-mid"
            mid["leader_reason"] = f"{sec['sector']}容量中军 · 峰值成交{mid['peak_amt_yi']:.1f}亿 · 近{len(valid_days)}日{mid['zt_days']}涨停"

    role_order = {"周期总龙": 5, "板块龙头": 4, "中军龙": 3, "": 0}
    items.sort(key=lambda x: (-role_order.get(x["role"], 0), -x["max_lbc"], -x["zt_days"], -int(x["today_zt"]), -x["peak_amt_yi"]))
    core_leaders = [x for x in items if x["role"]]
    core_leaders.sort(key=lambda x: (-role_order.get(x["role"], 0), -x["max_lbc"], -x["zt_days"], -x["peak_amt_yi"]))

    leader_map = {
        x["code"]: {
            "role": x["role"],
            "role_cls": x["role_cls"],
            "sector": x["sector"],
            "lbc": x["max_lbc"],
            "board_label": x["board_label"],
            "reason": x["leader_reason"],
        }
        for x in core_leaders
    }

    today_zt_total = sum(1 for x in items if x["today_zt"])
    return {
        "days": len(valid_days),
        "trade_date": fmt_d(latest_day),
        "date_range": f"{fmt_d(oldest_day)} ~ {fmt_d(latest_day)}",
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "total_zt": len(items),
        "today_zt": today_zt_total,
        "multi_board_cnt": sum(1 for x in items if x["max_lbc"] >= 2),
        "max_lbc": max_lbc,
        "sectors": sectors[:14],
        "core_leaders": core_leaders,
        "items": items[:120],
        "leader_map": leader_map,
        "notice": "",
    }


def fetch_market_leaders(force=False, days=5):
    """拉取全市场真实涨停池，支持「近5日主线 / 近10日主线 / 今日涨停」客观识别主线板块与真实龙头。"""
    days = 1 if int(days or 5) <= 1 else (10 if int(days) >= 10 else 5)
    now_mono = time.monotonic()
    if not force:
        with _LEADERS_LOCK:
            cached = _LEADERS_CACHE.get(days)
            if cached is not None and (now_mono - cached[0]) < _LEADERS_TTL:
                return cached[1]

    hot_dual_codes, hot_rank_map = set(), {}
    try:
        hot_data = fetch_hot_ranks(force=False)
        hot_dual_codes = {x["code"] for x in (hot_data.get("dual") or [])}
        for idx, x in enumerate(hot_data.get("dual") or [], 1):
            hot_rank_map[x["code"]] = idx
        for src_key in ("ths", "em"):
            for idx, x in enumerate(hot_data.get(src_key) or [], 1):
                c = x["code"]
                if c not in hot_rank_map or idx < hot_rank_map[c]:
                    hot_rank_map[c] = idx
    except Exception:
        pass

    if days > 1:
        res = _fetch_multi_day_leaders(days, hot_dual_codes, hot_rank_map, force=force)
        with _LEADERS_LOCK:
            _LEADERS_CACHE[days] = (time.monotonic(), res)
        return res

    pool_rows = []
    qdate = ""
    today = date.today()
    for offset in range(8):
        day_s = (today - timedelta(days=offset)).strftime("%Y%m%d")
        params = {
            "ut": _CCA_UT,
            "dpt": "wz.ztzt",
            "Pageindex": "0",
            "pagesize": "200",
            "sort": "lbc:desc",
            "date": day_s,
        }
        try:
            payload = _urllib_json(_ZT_POOL_URL, params, "https://quote.eastmoney.com/", timeout=5.0)
        except Exception:
            payload = None
        dnode = (payload or {}).get("data") or {}
        rows = dnode.get("pool") or []
        if rows:
            pool_rows = rows
            qdate = str(dnode.get("qdate") or day_s)
            break

    if not pool_rows:
        return {
            "days": 1,
            "trade_date": "",
            "date_range": "",
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "total_zt": 0,
            "today_zt": 0,
            "multi_board_cnt": 0,
            "max_lbc": 0,
            "sectors": [],
            "core_leaders": [],
            "items": [],
            "leader_map": {},
            "notice": "暂未获取到最新交易日涨停池数据，请稍后刷新重试。",
        }

    trade_date = f"{qdate[:4]}-{qdate[4:6]}-{qdate[6:8]}" if len(qdate) == 8 and qdate.isdigit() else qdate
    items = []
    for row in pool_rows:
        it = _parse_zt_row(row, hot_dual_codes, hot_rank_map)
        if it:
            it["today_zt"] = True
            it["zt_days"] = 1
            it["max_lbc"] = it["lbc"]
            it["live_price"] = it["price"]
            it["live_pct"] = it["pctChg"]
            items.append(it)

    # 1. 按真实涨停家数聚类主线板块（>=3 家涨停才认定为主线，绝不给孤立涨停贴假龙头）
    sec_groups = {}
    for it in items:
        sec_groups.setdefault(it["sector"], []).append(it)

    sectors = []
    for sec_name, grp in sec_groups.items():
        max_lbc_s = max(x["lbc"] for x in grp)
        tot_amt = round(sum(x["amt_yi"] for x in grp), 1)
        tot_seal = round(sum(x["seal_yi"] for x in grp), 1)
        sectors.append({
            "sector": sec_name,
            "count": len(grp),
            "max_lbc": max_lbc_s,
            "total_amt_yi": tot_amt,
            "total_seal_yi": tot_seal,
            "is_mainline": len(grp) >= 3,
        })
    sectors.sort(key=lambda s: (-s["count"], -s["max_lbc"], -s["total_seal_yi"]))

    def _rank_key(x):
        return (
            x["lbc"],
            1 if x["hot_dual"] else 0,
            -x["fbt_int"],
            round(x["seal_yi"] + x["amt_yi"] * 0.25, 3),
        )

    # 2. 客观认定「空间总龙」（全市场最高连板，且区分换手真总龙 vs 无量一字空间板）
    max_lbc = max((x["lbc"] for x in items), default=0)
    if max_lbc >= 2:
        turn_candidates = [x for x in items if not x["is_one_word"] and x["lbc"] >= 2]
        top_all = max(items, key=_rank_key)
        if top_all["is_one_word"]:
            top_all["role"] = "一字空间板"
            top_all["role_cls"] = "role-oneword"
            top_all["leader_reason"] = f"全市场最高{top_all['lbc']}连板(无量一字) · 封单{top_all['seal_yi']:.1f}亿"
            if turn_candidates:
                space_turn = max(turn_candidates, key=_rank_key)
                space_turn["role"] = "空间总龙"
                space_turn["role_cls"] = "role-space"
                space_turn["leader_reason"] = f"换手最高{space_turn['lbc']}连板 · 成交{space_turn['amt_yi']:.1f}亿 · {space_turn['sector']}"
        else:
            top_all["role"] = "空间总龙"
            top_all["role_cls"] = "role-space"
            mt = f"({top_all['multi_tag']})" if top_all["multi_tag"] else ""
            top_all["leader_reason"] = f"全市场最高{top_all['lbc']}连板{mt} · 封单{top_all['seal_yi']:.1f}亿 · 成交{top_all['amt_yi']:.1f}亿"

    # 3. 逐个主线板块（涨停 >= 3 家）认定「板块龙头 / 换手龙头」与「中军龙（成交额 >= 15 亿）」
    for sec in sectors:
        if not sec["is_mainline"]:
            continue
        grp = sec_groups[sec["sector"]]
        sec_cnt = sec["count"]
        top_sec = max(grp, key=_rank_key)
        if not top_sec["role"]:
            if top_sec["is_one_word"]:
                top_sec["role"] = "一字领涨"
                top_sec["role_cls"] = "role-oneword"
                top_sec["leader_reason"] = f"{sec['sector']}({sec_cnt}涨停)一字领封 · 封单{top_sec['seal_yi']:.1f}亿"
                turn_grp = [x for x in grp if not x["is_one_word"]]
                if turn_grp:
                    t_lead = max(turn_grp, key=_rank_key)
                    if not t_lead["role"]:
                        t_lead["role"] = "换手龙头"
                        t_lead["role_cls"] = "role-sector"
                        t_lead["leader_reason"] = f"{sec['sector']}({sec_cnt}涨停)换手身位龙 · {t_lead['board_label']} · {t_lead['first_seal'][:5]}封"
            else:
                top_sec["role"] = "板块龙头"
                top_sec["role_cls"] = "role-sector"
                top_sec["leader_reason"] = f"{sec['sector']}({sec_cnt}涨停)身位龙 · {top_sec['board_label']} · {top_sec['first_seal'][:5]}封 · 封单{top_sec['seal_yi']:.1f}亿"

        # 中军容量龙：主线板块内成交额 >= 15 亿且最大的大容量核心
        cap_cands = [x for x in grp if not x["role"] and x["amt_yi"] >= 15.0]
        if cap_cands:
            mid_lead = max(cap_cands, key=lambda x: (x["amt_yi"], x["lbc"], 1 if x["hot_dual"] else 0))
            mid_lead["role"] = "中军龙"
            mid_lead["role_cls"] = "role-mid"
            mt = f" · {mid_lead['multi_tag']}" if mid_lead["multi_tag"] else ""
            mid_lead["leader_reason"] = f"{sec['sector']}容量中军 · 成交{mid_lead['amt_yi']:.1f}亿 · 封单{mid_lead['seal_yi']:.1f}亿{mt}"

    # 排序：连板高 -> 有龙头角色 -> 首封早 -> 封单大
    role_order = {"空间总龙": 5, "板块龙头": 4, "换手龙头": 4, "中军龙": 3, "一字空间板": 2, "一字领涨": 1, "": 0}
    items.sort(key=lambda x: (-x["lbc"], -role_order.get(x["role"], 0), x["fbt_int"], -x["seal_yi"]))

    core_leaders = [x for x in items if x["role"]]
    core_leaders.sort(key=lambda x: (-role_order.get(x["role"], 0), -x["lbc"], -x["amt_yi"]))

    leader_map = {
        x["code"]: {
            "role": x["role"],
            "role_cls": x["role_cls"],
            "sector": x["sector"],
            "lbc": x["lbc"],
            "board_label": x["board_label"],
            "reason": x["leader_reason"],
        }
        for x in core_leaders
    }

    res = {
        "days": 1,
        "trade_date": trade_date,
        "date_range": trade_date,
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "total_zt": len(items),
        "today_zt": len(items),
        "multi_board_cnt": sum(1 for x in items if x["lbc"] >= 2),
        "max_lbc": max_lbc,
        "sectors": sectors[:12],
        "core_leaders": core_leaders,
        "items": items,
        "leader_map": leader_map,
        "notice": "",
    }
    with _LEADERS_LOCK:
        _LEADERS_CACHE[1] = (time.monotonic(), res)
    return res


_YOUZI_LOCK = threading.Lock()
_YOUZI_CACHE = {}  # exclude_gem -> (mono, payload)
_YOUZI_TTL = 25.0

YOUZI_STYLES = {
    "low_suck": {
        "key": "low_suck",
        "name": "龙头分歧低吸",
        "master": "养家 / 赵老哥",
        "desc": "主线核心龙头分歧承接、不追一字板，沿 MA5/MA10 寻找低吸买点",
    },
    "mid_trend": {
        "key": "mid_trend",
        "name": "主线中军趋势",
        "master": "章盟主 / 方新侠",
        "desc": "主线大容量中军（≥15亿）标准多头主升，沿 5/10 日线稳步推升",
    },
    "hot_break": {
        "key": "hot_break",
        "name": "人气共振突破",
        "master": "陈小群 / 92科比",
        "desc": "双榜前 35 高辨识度核心，放量突破近 10 日平台或弱转强加速",
    },
    "low_catch": {
        "key": "low_catch",
        "name": "主线低位补涨",
        "master": "低位首启流派",
        "desc": "前 5 主线板块内近 10 日涨幅 ≤22% 的低位趋势首启股，安全垫更厚",
    },
}


def _calc_ema_last(vals, span):
    if not vals:
        return 0.0
    k = 2.0 / (span + 1.0)
    ema = vals[0]
    for v in vals[1:]:
        ema = v * k + ema * (1.0 - k)
    return ema


def scan_youzi_picks(exclude_gem=False, force=False):
    """四大游资流派 × 主线龙头 × 双榜人气 × 日线趋势量化融合选股（全部基于真实数据，自动给出买点区间与 MA5/MA10 防守位）。"""
    exclude_gem = bool(exclude_gem)
    now_mono = time.monotonic()
    if not force:
        with _YOUZI_LOCK:
            cached = _YOUZI_CACHE.get(exclude_gem)
            if cached is not None and (now_mono - cached[0]) < _YOUZI_TTL:
                return cached[1]

    # 1. 并发获取近 5 日主线龙头 + 实时双榜人气热榜
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_ldr = pool.submit(fetch_market_leaders, force=force, days=5)
        f_hot = pool.submit(fetch_hot_ranks, force=False)
        ldr_data = f_ldr.result() or {}
        hot_data = f_hot.result() or {}

    mainline_secs = {s["sector"]: s for s in (ldr_data.get("sectors") or []) if s.get("is_mainline")}
    top5_secs = {s["sector"] for s in (ldr_data.get("sectors") or [])[:5] if s.get("is_mainline")}
    ldr_by_code = {x["code"]: x for x in (ldr_data.get("items") or [])}

    hot_dual_rank = {}
    hot_best_rank = {}
    hot_meta = {}
    for idx, x in enumerate(hot_data.get("dual") or [], 1):
        c = x["code"]
        hot_dual_rank[c] = idx
        hot_best_rank[c] = idx
        hot_meta[c] = x
    for key in ("ths", "em"):
        for idx, x in enumerate(hot_data.get(key) or [], 1):
            c = x["code"]
            if c not in hot_best_rank or idx < hot_best_rank[c]:
                hot_best_rank[c] = idx
            if c not in hot_meta:
                hot_meta[c] = x

    # 候选池：近 5 日主线/活跃涨停股 + 双榜全部 + 东财/同花顺前 80（约 180~240 只全市场最高辨识度标的）
    cand_codes = []
    seen_c = set()
    for c in list(ldr_by_code.keys()) + list(hot_dual_rank.keys()) + [x["code"] for x in (hot_data.get("ths") or [])[:80]] + [x["code"] for x in (hot_data.get("em") or [])[:80]]:
        if c in seen_c or c == "sh.000001" or not re.fullmatch(r"(?:sh|sz)\.\d{6}", c):
            continue
        if exclude_gem and c.startswith(("sh.688", "sh.689", "sz.300", "sz.301")):
            continue
        seen_c.add(c)
        cand_codes.append(c)

    if not cand_codes:
        return {
            "updated_at": datetime.now().strftime("%H:%M:%S"),
            "trade_date": ldr_data.get("trade_date") or "",
            "mainlines": [],
            "styles": list(YOUZI_STYLES.values()),
            "counts": {k: 0 for k in YOUZI_STYLES},
            "items": [],
            "notice": "暂未获取到主线与热榜候选数据，请稍后刷新重试。",
        }

    # 2. 一次批量拉取实时快照 + 一次批量 SQL 读取近 130 天日线 + 本地行业映射
    with ThreadPoolExecutor(max_workers=2) as pool:
        f_snaps = pool.submit(_fetch_tencent_snapshots, cand_codes, None)
        f_bars = pool.submit(db.recent_daily_batch, cand_codes, 130)
        snaps = f_snaps.result() or {}
        bars_map = f_bars.result() or {}
    ind_map = db.stock_profile_industries_map(cand_codes)

    picks = []
    style_counts = {k: 0 for k in YOUZI_STYLES}

    for code in cand_codes:
        snap = snaps.get(code)
        if not snap or snap.get("is_delisted"):
            continue
        name = (snap.get("name") or "").strip() or (ldr_by_code.get(code) or {}).get("name") or (hot_meta.get(code) or {}).get("name") or code
        if "ST" in name.upper():
            continue
        px = float(snap.get("close") or 0.0)
        op = float(snap.get("open") or 0.0)
        hi = float(snap.get("high") or px)
        lo = float(snap.get("low") or px)
        pct = float(snap.get("pctChg") or 0.0)
        amt_yi = float(snap.get("amount") or 0.0) / 1e8
        turn = float(snap.get("turn") or 0.0)
        snap_date = snap.get("date") or ""
        if px <= 0 or op <= 0 or amt_yi < 1.5:
            continue

        # 严格排除已封死涨停（买不进）或跌停股
        lim_up = _calc_limit_up(code, name, snap)
        lim_dn = float(snap.get("limit_down") or 0.0)
        if lim_up > 0 and px >= lim_up - 0.001:
            continue
        if lim_dn > 0 and px <= lim_dn + 0.001:
            continue

        hist = list(bars_map.get(code) or [])
        if len(hist) < 20:
            continue
        # 若本地库尚未包含今日日线，将实时快照拼成最新一根日线参与 MA/MACD 计算
        if snap_date and hist[-1]["date"] < snap_date:
            hist.append({
                "date": snap_date, "open": op, "high": hi, "low": lo,
                "close": px, "volume": float(snap.get("volume") or 0.0),
                "amount": amt_yi * 1e8, "pctChg": pct,
            })
        elif snap_date and hist[-1]["date"] == snap_date:
            hist[-1] = {**hist[-1], "open": op, "high": max(hist[-1]["high"], hi), "low": min(hist[-1]["low"], lo) if hist[-1]["low"] > 0 else lo, "close": px, "amount": amt_yi * 1e8, "pctChg": pct}

        closes = [b["close"] for b in hist if b["close"] > 0]
        if len(closes) < 20:
            continue
        ma5 = sum(closes[-5:]) / 5.0
        ma10 = sum(closes[-10:]) / 10.0
        ma20 = sum(closes[-20:]) / 20.0
        ma60 = sum(closes[-60:]) / 60.0 if len(closes) >= 60 else ma20

        # 基础趋势护栏：跌破 MA10 超过 2.5% 且跌破 MA20 的破位股直接淘汰
        if px < ma10 * 0.975 and px < ma20:
            continue

        bias_ma5 = (px / ma5 - 1.0) * 100.0 if ma5 > 0 else 0.0
        bias_ma10 = (px / ma10 - 1.0) * 100.0 if ma10 > 0 else 0.0
        high_10d = max(b["high"] for b in hist[-11:-1]) if len(hist) >= 11 else max(closes[-10:])
        gain_5d = ((px / closes[-6]) - 1.0) * 100.0 if len(closes) >= 6 and closes[-6] > 0 else 0.0
        gain_10d = ((px / closes[-11]) - 1.0) * 100.0 if len(closes) >= 11 and closes[-11] > 0 else gain_5d
        avg_amt5 = sum(b["amount"] for b in hist[-6:-1]) / 5.0 if len(hist) >= 6 else amt_yi * 1e8
        vol_ratio = (amt_yi * 1e8 / avg_amt5) if avg_amt5 > 0 else 1.0

        # MACD 多头判定
        ema12 = _calc_ema_last(closes[-40:], 12)
        ema26 = _calc_ema_last(closes[-40:], 26)
        dif = ema12 - ema26
        macd_bull = dif >= 0

        # 确定所属板块（优先主线涨停池申万二级，其次本地 profile 行业）
        ldr = ldr_by_code.get(code)
        sector = (ldr or {}).get("sector") or ""
        if not sector:
            inds = ind_map.get(code) or []
            sector = _normalize_hybk(inds[1] if len(inds) >= 2 else (inds[0] if inds else ""))
            if sector == "其他":
                sector = ""
        sec_info = mainline_secs.get(sector)
        in_mainline = sec_info is not None

        h_dual = code in hot_dual_rank
        h_rank = hot_best_rank.get(code)
        role = (ldr or {}).get("role") or ""
        max_lbc = int((ldr or {}).get("max_lbc") or 0)
        zt_days = int((ldr or {}).get("zt_days") or 0)
        peak_amt = max(amt_yi, float((ldr or {}).get("peak_amt_yi") or 0.0))

        # 逐一匹配 4 大游资流派（严格硬条件，不凑数）
        matched_styles = []
        # 1. 龙头分歧低吸（养家 / 赵老哥）
        if (
            in_mainline
            and (role in ("周期总龙", "板块龙头", "中军龙") or max_lbc >= 2 or zt_days >= 2)
            and (h_dual or (h_rank is not None and h_rank <= 60))
            and ma5 > ma10 > ma20
            and px >= ma10 * 0.988
            and -5.5 <= pct <= 6.5
            and -3.5 <= bias_ma5 <= 6.5
        ):
            matched_styles.append("low_suck")

        # 2. 主线中军趋势（章盟主 / 方新侠）
        if (
            (in_mainline or (h_dual and hot_dual_rank[code] <= 40))
            and peak_amt >= 15.0
            and px >= ma5 * 0.992
            and ma5 > ma10 > ma20
            and ma20 >= ma60 * 0.98
            and macd_bull
            and -2.0 <= pct <= 7.5
            and bias_ma5 <= 7.5
        ):
            matched_styles.append("mid_trend")

        # 3. 人气共振突破（陈小群 / 92科比）
        if (
            (h_dual or (h_rank is not None and h_rank <= 35))
            and (in_mainline or zt_days >= 1)
            and 0.8 <= pct <= 8.5
            and px > ma5
            and ma5 > ma20
            and (px >= high_10d * 0.97 or vol_ratio >= 1.15)
            and bias_ma5 <= 9.0
        ):
            matched_styles.append("hot_break")

        # 4. 主线低位补涨（低位首启）
        if (
            sector in top5_secs
            and gain_10d <= 22.0
            and 1.2 <= pct <= 8.5
            and px > ma5
            and ma5 >= ma10 * 0.99
            and px > ma20
            and amt_yi >= 2.0
            and ((h_rank is not None and h_rank <= 100) or vol_ratio >= 1.25)
        ):
            matched_styles.append("low_catch")

        if not matched_styles:
            continue

        # 买点位置客观判定
        if -2.5 <= bias_ma5 <= 3.0:
            buy_zone, zone_cls = "贴近MA5低吸", "zone-ideal"
            zone_pts = 15
        elif bias_ma5 < -2.5 and px >= ma10 * 0.988:
            buy_zone, zone_cls = "回踩MA10支撑", "zone-ideal"
            zone_pts = 14
        elif 3.0 < bias_ma5 <= 6.5:
            buy_zone, zone_cls = "沿趋势健康", "zone-ok"
            zone_pts = 11
        else:
            buy_zone, zone_cls = "偏高慎追", "zone-warn"
            zone_pts = 5

        # 5 维透明综合决策分 (0~100)
        s_main = min(25, 10 + (sec_info["active_days"] * 3 if sec_info else 0) + (min(5, sec_info["count"] // 6) if sec_info else 0)) if in_mainline else 8
        s_ldr = 20 if role in ("周期总龙", "板块龙头") else (16 if role == "中军龙" else min(15, max_lbc * 4 + zt_days * 2))
        s_hot = 20 if (h_dual and hot_dual_rank[code] <= 20) else (16 if h_dual else (12 if (h_rank and h_rank <= 50) else (8 if h_rank else 3)))
        s_trend = (12 if (px >= ma5 and ma5 > ma10 > ma20) else 8) + (5 if ma20 >= ma60 else 2) + (3 if macd_bull else 0)
        score = min(99, int(s_main + s_ldr + s_hot + s_trend + zone_pts))

        primary_style = matched_styles[0]
        for st_k in matched_styles:
            style_counts[st_k] = style_counts.get(st_k, 0) + 1

        # 透明入选理由 + 风险警示
        reasons = []
        if in_mainline:
            reasons.append(f"{sector}({sec_info['active_days']}天主线·{sec_info['count']}板次)")
        if role:
            reasons.append(f"{role}(最高{max_lbc}板)")
        elif zt_days >= 1:
            reasons.append(f"近5日{zt_days}涨停")
        if h_dual:
            reasons.append(f"双榜#{hot_dual_rank[code]}")
        elif h_rank:
            reasons.append(f"热榜#{h_rank}")
        reasons.append(f"均线多头·乖离MA5 {bias_ma5:+.1f}%")

        warn = ""
        if gain_5d >= 30.0:
            warn = f"近5日+{gain_5d:.0f}%"
        elif bias_ma5 > 6.5:
            warn = f"偏离MA5 +{bias_ma5:.1f}%"

        picks.append({
            "code": code,
            "name": name,
            "sector": sector or "主线热点",
            "in_mainline": in_mainline,
            "role": role,
            "role_cls": (ldr or {}).get("role_cls") or "",
            "style": primary_style,
            "style_name": YOUZI_STYLES[primary_style]["name"],
            "style_master": YOUZI_STYLES[primary_style]["master"],
            "styles": matched_styles,
            "score": score,
            "price": round(px, 2),
            "pctChg": round(pct, 2),
            "amt_yi": round(amt_yi, 2),
            "turn": round(turn, 2),
            "ma5": round(ma5, 2),
            "ma10": round(ma10, 2),
            "bias_ma5": round(bias_ma5, 1),
            "gain_5d": round(gain_5d, 1),
            "gain_10d": round(gain_10d, 1),
            "buy_zone": buy_zone,
            "zone_cls": zone_cls,
            "hot_dual": h_dual,
            "hot_rank": h_rank,
            "max_lbc": max_lbc,
            "zt_days": zt_days,
            "warn": warn,
            "reason": " · ".join(reasons),
        })

    picks.sort(key=lambda x: (-x["score"], -len(x["styles"]), -x["amt_yi"]))
    mainline_list = [
        {"sector": s["sector"], "count": s["count"], "active_days": s["active_days"]}
        for s in (ldr_data.get("sectors") or [])[:6]
        if s.get("is_mainline")
    ]
    res = {
        "updated_at": datetime.now().strftime("%H:%M:%S"),
        "trade_date": ldr_data.get("trade_date") or "",
        "mainlines": mainline_list,
        "styles": list(YOUZI_STYLES.values()),
        "counts": style_counts,
        "items": picks[:50],
        "notice": "",
    }
    with _YOUZI_LOCK:
        _YOUZI_CACHE[exclude_gem] = (time.monotonic(), res)
    return res
