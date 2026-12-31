"""A-share practical arbitrage & high-edge opportunity engines:
1. 14:30 Tail-Buy Overnight Arbitrage Radar (尾盘精选雷达)
2. Convertible Bond Stock-Bond Linkage T+0 & Double-Low Ranking (可转债债股联动 + 双低榜)
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date
from functools import lru_cache
import logging
import math
import re
import sqlite3
import statistics
import threading
import time

import db
import sync

_TAIL_FRAME_LOCK = threading.Lock()
_TAIL_FRAME_CACHE = (0.0, None, None)  # 采集时刻、交易阶段、全市场快照

_PROF_LOCK = threading.Lock()
_PROF_CACHE = (0.0, {})  # (mono, dict[code, profile])

_CB_CAT_LOCK = threading.Lock()
_CB_CAT_CACHE = (0.0, [], None)
_CB_LIVE_LOCK = threading.Lock()
_CB_LIVE_CACHE = (0.0, None, None)


def _is_live_session(now=None):
    dt = now or sync._quote_now()
    return dt.weekday() < 5 and sync._market_phase(dt)[1] in (1, 2, 3, 5)


def _ttl(live_sec=15.0, closed_sec=120.0):
    return live_sec if _is_live_session() else closed_sec


def _finite(val):
    if val is None or isinstance(val, bool):
        return None
    try:
        v = float(val)
        return v if math.isfinite(v) else None
    except (TypeError, ValueError):
        return None


def _is_20cm(code):
    return isinstance(code, str) and code.startswith(("sz.30", "sh.68"))


def _board_tag(code):
    if not isinstance(code, str):
        return "主板"
    if code.startswith("sz.30"):
        return "创业20cm"
    if code.startswith("sh.68"):
        return "科创20cm"
    return "主板"


def _outer_ratio(q):
    out_v = _finite(q.get("outer_vol"))
    in_v = _finite(q.get("inner_vol"))
    if (out_v is None or in_v is None or out_v < 0 or in_v < 0 or out_v + in_v <= 0
            or abs(out_v + in_v - q["volume"]) > max(100, q["volume"] * .01)):
        return None
    return (out_v / (out_v + in_v)) * 100.0


def _float_cap_yi(q):
    cap = _finite(q.get("float_market_cap"))
    if cap is not None and cap > 0:
        return round(cap / 1e8, 1), False
    amt = _finite(q.get("amount"))
    turn = _finite(q.get("turn"))
    if amt is not None and turn is not None and amt > 0 and turn > 0.05:
        return round((amt / (turn / 100.0)) / 1e8, 1), True
    return None, False


# ==================== 1. 14:30 尾盘精选雷达 ====================

def _tail_history_stats(db_path, cache_ver, before_day):
    # 以独立交易日历为准，全市场漏同步一天也不能拿更早的日线补位。
    try:
        calendar = sync._leader_sessions(22, sync._quote_now())
        dates = tuple(date.fromisoformat(d).isoformat() for d in calendar if d < before_day.replace("-", ""))[:20]
        return _tail_stats_for_sessions(db_path, cache_ver, dates)
    except (sqlite3.Error, OSError, TypeError, ValueError):
        logging.warning("尾盘交易日历或日线暂不可用", exc_info=True)
        return {}


@lru_cache(maxsize=2)
def _tail_stats_for_sessions(db_path, cache_ver, dates):
    history = sync._leader_history(db_path, cache_ver, dates)
    stats = {}
    for code, rows in history.items():
        valid5 = len(rows) >= 5 and all(sync.ls.positive(r[0]) and sync.ls.positive(r[1]) for r in rows[:5])
        valid20 = valid5 and len(rows) == 20 and all(sync.ls.positive(r[0]) and sync.ls.positive(r[1]) for r in rows[5:])
        stats[code] = {
            "ma5": sum(r[0] for r in rows[:5]) / 5 if valid5 else None,
            "ma20": sum(r[0] for r in rows) / 20 if valid20 else None,
            "high20": max(r[3] for r in rows) if valid20 and all(sync.ls.positive(r[3]) and r[3] >= r[0] for r in rows) else None,
            "avg_vol5": sum(r[1] for r in rows[:5]) / 5 if valid5 else None,
            "days": len(rows),
        }
    return stats


def _cached_hot_sectors(day):
    """只引用同一交易日、已核验的板块，扫描不额外请求行情。"""
    with sync._LEADERS_LOCK:
        cached = [sync._LEADERS_CACHE.get(k) for k in (5, 1, 10)]
    now = sync._quote_now()
    for hit in cached:
        if not hit or time.monotonic() - hit[0] >= (sync._LEADERS_TTL if _is_live_session(now) else 300):
            continue
        payload = hit[1]
        if payload.get("complete") and payload.get("trade_date") == day and hit[2] == sync._market_phase(now):
            return {s["sector"] for s in payload.get("sectors") or []
                    if s.get("quote_verified") and (s.get("verified_latest_count") or 0) >= 2
                    and s.get("sector") and s["sector"] != "其他"}
    return set()


def _score_tail_candidates(snaps, hist_map, *, mode="standard", exclude_kcb=False, hot_sectors=None, profile_map=None):
    """纯函数：根据实时全市场快照与 20 日历史特征筛选并打分尾盘套利池。"""
    relaxed = mode == "relaxed"
    hot_sectors = hot_sectors or set()
    profile_map = profile_map or {}
    items = []
    scanned = 0

    for code, q in (snaps or {}).items():
        if (not isinstance(q, dict) or q.get("code") != code or q.get("status") in ("D", "S", "U")
                or not sync.ls.usable_quote(q)):
            continue
        if exclude_kcb and code.startswith("sh.68"):
            continue
        if q.get("is_delisted") or str(q.get("isST") or "0") == "1":
            continue
        name = str(q.get("name") or "").strip()
        if "ST" in name.upper() or "退" in name:
            continue

        px = _finite(q.get("close"))
        prev_c = _finite(q.get("prev_close"))
        hi = _finite(q.get("high"))
        lo = _finite(q.get("low"))
        pct = _finite(q.get("pctChg"))
        turn = _finite(q.get("turn"))
        amt = _finite(q.get("amount"))
        vol = _finite(q.get("volume"))
        if pct is None or turn is None:
            continue
        if abs((px / prev_c - 1) * 100 - pct) > .06:
            continue
        scanned += 1

        # 剔除已封涨停（买不进）
        lu = _finite(q.get("limit_up"))
        if lu is not None and lu > 0 and px >= lu - 0.005:
            continue

        is20 = _is_20cm(code)
        min_pct = 1.0 if relaxed else 1.8
        max_pct = (11.5 if is20 else 8.0) if relaxed else (8.5 if is20 else 6.5)
        if not (min_pct <= pct <= max_pct):
            continue

        amt_yi = amt / 1e8
        if amt_yi < (0.8 if relaxed else 1.2):
            continue
        if not ((2.0 if relaxed else 3.0) <= turn <= (25.0 if relaxed else 20.0)):
            continue

        vw = amt / vol
        vwap_bias = ((px / vw) - 1.0) * 100.0
        if vwap_bias < (-0.35 if relaxed else 0.0):
            continue

        span = hi - lo
        close_pos = ((px - lo) / span * 100.0) if span > 1e-6 else (100.0 if px >= prev_c else 50.0)
        if close_pos < (60.0 if relaxed else 70.0):
            continue

        out_r = _outer_ratio(q)
        if not relaxed and out_r is not None and out_r < 50.0:
            continue

        h = hist_map.get(code) or {}
        avg_v5 = h.get("avg_vol5")
        vol_ratio = (vol / avg_v5) if (avg_v5 and avg_v5 > 0) else None
        if not relaxed and (vol_ratio is None or vol_ratio < 1.05):
            continue

        ma5, ma20, high20 = h.get("ma5"), h.get("ma20"), h.get("high20")
        above_ma5 = bool(ma5 and px >= ma5)
        above_ma20 = bool(ma20 and px >= ma20)
        near_breakout = bool(high20 and high20 > 0 and px >= high20 * 0.985)
        # 剔除暴涨远离 20 日线过热的末端追高风险
        if ma20 and ma20 > 0 and px > ma20 * 1.28:
            continue

        float_yi, cap_est = _float_cap_yi(q)
        industries = profile_map.get(code)
        industry = industries[0].strip() if isinstance(industries, list) and industries and isinstance(industries[0], str) else ""
        hot_theme = industry in hot_sectors

        # 多维综合评分（满分 100）
        score = 48.0
        # 1. 收盘强度（贴近当日高点不留上影）
        score += min(14.0, max(0.0, (close_pos - 60.0) * 0.35))
        # 2. 站稳全天均价优势
        score += min(10.0, max(0.0, vwap_bias * 4.0))
        # 3. 黄金涨幅区间加分（主板 2.5%~5.0%，20cm 3.5%~7.0%）
        sweet_lo, sweet_hi = (3.5, 7.0) if is20 else (2.5, 5.2)
        if sweet_lo <= pct <= sweet_hi:
            score += 8.0
        # 4. 放量温和倍增
        if vol_ratio is not None:
            if 1.2 <= vol_ratio <= 3.0:
                score += 9.0
            elif vol_ratio > 3.0:
                score += 5.0
            elif vol_ratio >= 1.05:
                score += 3.0
        # 5. 主动外盘占优
        if out_r is not None and out_r >= 52.0:
            score += min(9.0, (out_r - 50.0) * 0.45)
        # 6. 均线多头与突破加分
        if above_ma5 and above_ma20:
            score += 6.0
        if near_breakout:
            score += 6.0
        if hot_theme:
            score += 5.0
        if float_yi is not None and 20.0 <= float_yi <= 220.0:
            score += 4.0
        score = round(min(99.0, max(1.0, score)), 1)

        tags = []
        if vwap_bias >= 0.3:
            tags.append("站稳均价")
        if close_pos >= 85.0:
            tags.append("光头强势")
        if vol_ratio is not None and vol_ratio >= 1.3:
            tags.append(f"放量{vol_ratio:.1f}x")
        if out_r is not None and out_r >= 55.0:
            tags.append("外盘抢筹")
        if near_breakout:
            tags.append("近20日突破")
        elif above_ma5 and above_ma20:
            tags.append("多头顺势")
        if hot_theme:
            tags.append("热点助攻")
        if is20:
            tags.append("20cm弹性")

        items.append({
            "code": code,
            "name": name,
            "board": _board_tag(code),
            "industry": industry,
            "price": round(px, 2),
            "pctChg": round(pct, 2),
            "vwap": round(vw, 2),
            "vwap_bias_pct": round(vwap_bias, 2),
            "close_pos_pct": round(close_pos, 1),
            "turn": round(turn, 2),
            "amt_yi": round(amt_yi, 2),
            "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
            "outer_ratio": round(out_r, 1) if out_r is not None else None,
            "float_cap_yi": float_yi,
            "cap_estimated": cap_est,
            "score": score,
            "tags": tags[:4],
            "quote_date": q.get("date"),
            "quote_time": str(q.get("quote_ts") or "")[8:14],
        })

    items.sort(key=lambda x: (-x["score"], -x["amt_yi"], x["code"]))
    return items[:60], scanned


def _cached_profile_map(codes):
    """5 分钟内存缓存全市场行业档案，避免每次 15 秒扫描重复读 5,000+ 行 SQLite。"""
    global _PROF_CACHE
    now_m = time.monotonic()
    with _PROF_LOCK:
        if _PROF_CACHE[1] and (now_m - _PROF_CACHE[0]) < 300.0:
            return _PROF_CACHE[1]
    try:
        pm = db.stock_profile_industries_map(codes) or {}
    except Exception:
        pm = {}
    if pm:
        with _PROF_LOCK:
            _PROF_CACHE = (time.monotonic(), pm)
    return pm


def _refresh_tail_frame(force=False):
    """并发拉取全市场实时快照 + 20 日均线/均量 + 行业档案，供标准/放宽多模式零开销共用。"""
    now_dt = sync._quote_now()
    today_s = now_dt.date().isoformat()
    codes = sync._leader_universe(today_s)
    if not codes:
        return None, "股票池尚未初始化，请先同步基础行情"

    cache_ver = db._cache_version()
    db_path = str(db.CACHE_DB)
    # 三路并发：全市场行情(~850ms) 与 20 日历史 SQL(~280ms) + 行业档案(内存 0ms) 重叠执行
    with ThreadPoolExecutor(max_workers=3) as pool:
        f_snaps = pool.submit(sync._leader_quotes, codes, today_s, force)
        f_hist = pool.submit(_tail_history_stats, db_path, cache_ver, today_s)
        f_prof = pool.submit(_cached_profile_map, codes)
        snaps = f_snaps.result() or {}
        hist_today = f_hist.result() or {}
        profile_map = f_prof.result() or {}

    if not snaps:
        return None, "暂未获取到全市场实时快照，请稍后重试"

    now = sync._quote_now()
    valid = {c: q for c, q in snaps.items() if isinstance(q, dict) and c in codes
             and sync._leader_evidence_quote(q, c, q.get("date"), now)["quote_status"] in ("live", "snapshot", "auction")}
    if not valid:
        return None, "行情时间或价格待核验，请稍后重试"
    trade_date = max(q["date"] for q in valid.values())
    day_snaps = {c: q for c, q in valid.items() if q["date"] == trade_date}
    hist_map = hist_today if trade_date == today_s else _tail_history_stats(db_path, cache_ver, trade_date)
    hot_sectors = _cached_hot_sectors(trade_date)

    frame = {
        "trade_date": trade_date,
        "day_snaps": day_snaps,
        "hist_map": hist_map,
        "profile_map": profile_map,
        "hot_sectors": hot_sectors,
        "updated_at": now.strftime("%H:%M:%S"),
    }
    return frame, ""


def fetch_tail_buy_radar(mode="standard", exclude_kcb=False, force=False):
    """各模式共用同一轮报价，过期或跨交易阶段时等本轮刷新结果。"""
    global _TAIL_FRAME_CACHE
    mode = "relaxed" if str(mode).strip().lower() == "relaxed" else "standard"
    exclude_kcb = bool(exclude_kcb)
    with _TAIL_FRAME_LOCK:
        cached_at, phase, frame = _TAIL_FRAME_CACHE
        current = sync._market_phase(sync._quote_now())
        if force or not frame or phase != current or time.monotonic() - cached_at >= _ttl():
            _TAIL_FRAME_CACHE = (0.0, None, None)
            frame, err = _refresh_tail_frame(force=force)
            if frame is None:
                return {"available": False, "error": err, "items": []}
            if sync._market_phase(sync._quote_now()) != current:
                return {"available": False, "error": "交易时段切换，请稍后刷新", "items": []}
            _TAIL_FRAME_CACHE = (time.monotonic(), current, frame)

    now_dt = sync._quote_now()
    today_s = now_dt.date().isoformat()
    hm = now_dt.strftime("%H:%M")
    trade_date = frame["trade_date"]

    if mode == "standard" and not any(row["avg_vol5"] for row in frame["hist_map"].values()):
        return {"available": False, "error": "近五个交易日数据不全，请同步日线后刷新", "items": []}
    items, scanned = _score_tail_candidates(
        frame["day_snaps"],
        frame["hist_map"],
        mode=mode,
        exclude_kcb=exclude_kcb,
        hot_sectors=frame["hot_sectors"],
        profile_map=frame["profile_map"],
    )

    is_golden = now_dt.weekday() < 5 and "14:25" <= hm < "15:00" and trade_date == today_s
    is_live = _is_live_session(now_dt) and trade_date == today_s
    if is_golden:
        phase_label = "14:25–15:00 黄金尾盘窗口"
        phase_tone = "golden"
    elif is_live:
        phase_label = f"盘中实时预演 ({hm}) · 建议 14:25 后锁定"
        phase_tone = "live"
    else:
        phase_label = f"{trade_date} 午间快照" if trade_date == today_s and hm < "13:00" else f"{trade_date} 收盘快照"
        phase_tone = "closed"

    return {
        "available": True,
        "mode": mode,
        "exclude_kcb": exclude_kcb,
        "trade_date": trade_date,
        "is_live": is_live,
        "is_golden_window": is_golden,
        "phase_label": phase_label,
        "phase_tone": phase_tone,
        "scanned_count": scanned,
        "matched_count": len(items),
        "updated_at": frame["updated_at"],
        "items": items,
    }


# ==================== 2. 可转债 · 债股联动 T+0 + 双低轮动榜 ====================

def _bond_prefix(bond_code):
    c = str(bond_code or "").strip()
    if not re.fullmatch(r"[0-9]{6}", c):
        return ""
    if c.startswith(("11", "13")):
        return f"sh.{c}"
    if c.startswith("12"):
        return f"sz.{c}"
    return ""


def _stock_prefix(stock_code):
    c = str(stock_code or "").strip()
    if not re.fullmatch(r"\d{6}", c):
        return ""
    if c.startswith(("60", "68")):
        return f"sh.{c}"
    if c.startswith(("00", "30")):
        return f"sz.{c}"
    return ""


def _fetch_cbond_catalog(force=False):
    """拉取同花顺全量可转债目录（含最新修正转股价、发行规模、到期日），缓存 6 小时。"""
    global _CB_CAT_CACHE
    now_m = time.monotonic()
    today_s = sync._quote_now().date().isoformat()
    with _CB_CAT_LOCK:
        if not force and _CB_CAT_CACHE[2] == today_s and _CB_CAT_CACHE[1] and (now_m - _CB_CAT_CACHE[0]) < 21600.0:
            return _CB_CAT_CACHE[1]

    url = "https://data.10jqka.com.cn/ipo/kzz/"
    try:
        r = sync._http_session().get(
            url,
            headers={"Referer": "https://data.10jqka.com.cn/", "User-Agent": "Mozilla/5.0"},
            timeout=8.0,
        )
        r.raise_for_status()
        payload = r.json()
    except Exception:
        logging.warning("同花顺可转债目录拉取失败", exc_info=True)
        return []

    raw_list = payload.get("list") if isinstance(payload, dict) else []
    catalog = []
    seen = set()
    for row in raw_list or []:
        if not isinstance(row, dict):
            continue
        b_num = str(row.get("bond_code") or "").strip()
        s_num = str(row.get("code") or "").strip()
        b_code = _bond_prefix(b_num)
        s_code = _stock_prefix(s_num)
        if not b_code or not s_code or b_code in seen:
            continue
        list_dt = str(row.get("listing_date") or "").strip()[:10]
        exp_dt = str(row.get("expire_date") or "").strip()[:10]
        if not list_dt or list_dt > today_s:
            continue
        if exp_dt and exp_dt <= today_s:
            continue
        conv_p = _finite(row.get("price"))
        if conv_p is None or conv_p <= 0:
            continue
        remain_yi = _finite(row.get("issue_total"))  # quota 是每股配售额，不是规模
        seen.add(b_code)
        catalog.append({
            "bond_code": b_code,
            "bond_num": b_num,
            "bond_name": str(row.get("bond_name") or b_num).strip(),
            "stock_code": s_code,
            "stock_num": s_num,
            "stock_name": str(row.get("name") or s_num).strip(),
            "convert_price": round(conv_p, 3),
            "remain_yi": round(remain_yi, 2) if remain_yi is not None and remain_yi > 0 else None,
            "listing_date": list_dt,
            "expire_date": exp_dt,
        })

    if catalog:
        with _CB_CAT_LOCK:
            _CB_CAT_CACHE = (time.monotonic(), catalog, today_s)
    return catalog


def _fetch_cb_qt_snapshots(bond_codes):
    """复用腾讯 qt.gtimg.cn 长连接并发批量拉取全部可转债实时行情（每批 200 只，~150ms）。"""
    batches = [bond_codes[i:i + 200] for i in range(0, len(bond_codes), 200)]

    def _one(batch):
        syms = [f"{c[:2]}{c[3:]}" for c in batch]
        url = "https://qt.gtimg.cn/q=" + ",".join(syms)
        r = sync._http_session().get(url, timeout=4.0)
        r.raise_for_status()
        r.encoding = "gbk"
        out = {}
        req_set = set(syms)
        for sym, body in re.findall(r'v_((?:sh|sz)\d{6})="([^"]*)"', r.text):
            if sym not in req_set:
                continue
            parts = body.split("~")
            if len(parts) < 39:
                continue
            ts = parts[30].strip()
            now = sync._quote_now()
            stamp = sync._quote_stamp(ts, now)
            if sync._quote_time_status(stamp, now=now) not in ("live", "snapshot") and not sync._is_auction_quote(stamp, now):
                continue
            status_flag = parts[40].strip() if len(parts) > 40 else ""
            if status_flag in ("D", "U", "S"):
                continue
            px = _finite(parts[3])
            prev_c = _finite(parts[4])
            pct = _finite(parts[32])
            hi = _finite(parts[33])
            lo = _finite(parts[34])
            amt_wan = _finite(parts[37])
            turn = _finite(parts[38])
            if (px is None or px <= 0 or prev_c is None or prev_c <= 0 or pct is None
                    or abs((px / prev_c - 1) * 100 - pct) > .06):
                continue
            code = f"{sym[:2]}.{sym[2:]}"
            out[code] = {
                "code": code,
                "name": parts[1].strip(),
                "date": f"{ts[:4]}-{ts[4:6]}-{ts[6:8]}",
                "quote_time": f"{ts[8:10]}:{ts[10:12]}:{ts[12:14]}" if len(ts) >= 14 else "",
                "price": round(px, 3),
                "prev_close": round(prev_c, 3),
                "pctChg": round(pct, 2),
                "high": round(hi, 3) if hi is not None else None,
                "low": round(lo, 3) if lo is not None else None,
                "amt_yi": round((amt_wan or 0.0) / 10000.0, 3),
                "turn": round(turn, 2) if turn is not None else None,
            }
        return out

    merged = {}
    if not batches:
        return merged
    with ThreadPoolExecutor(max_workers=min(6, len(batches))) as pool:
        futs = [pool.submit(_one, b) for b in batches]
        for fut in as_completed(futs):
            try:
                merged.update(fut.result() or {})
            except Exception:
                logging.warning("可转债批量报价批次失败", exc_info=True)
    return merged


def _build_cbond_rankings(catalog, bond_snaps, stock_snaps, today_dt):
    """纯函数：融合转债条款 + 债股双边实时快照，产出债股联动、双低轮动、活跃强债三榜单。"""
    dates = set()
    for b in bond_snaps.values():
        try:
            day = date.fromisoformat(b["date"])
        except (KeyError, TypeError, ValueError):
            continue
        if day <= today_dt and day.weekday() < 5:
            dates.add(day.isoformat())
    latest_date = max(dates, default="")
    rows = []

    for meta in catalog:
        b = bond_snaps.get(meta["bond_code"])
        s = stock_snaps.get(meta["stock_code"])
        if (not latest_date or not isinstance(b, dict) or not isinstance(s, dict)
                or b.get("code") != meta["bond_code"] or s.get("code") != meta["stock_code"]
                or any(q.get("date") != latest_date or q.get("is_delisted") or q.get("status") in ("S", "D", "U") for q in (b, s))
                or not sync.ls.positive(b.get("amt_yi")) or not sync.ls.positive(s.get("amount"))):
            continue
        s_px, s_pct = _finite(s.get("close")), _finite(s.get("pctChg"))
        b_px, b_pct = _finite(b.get("price")), _finite(b.get("pctChg"))
        conv_p = _finite(meta.get("convert_price"))
        if s_pct is None or b_pct is None or not all(sync.ls.positive(x) for x in (s_px, b_px, conv_p)):
            continue
        conv_val = (100.0 * s_px) / conv_p
        if conv_val <= 0:
            continue
        prem_rt = ((b_px / conv_val) - 1.0) * 100.0
        double_low = b_px + prem_rt
        lag_pct = s_pct - b_pct

        s_lu = _finite(s.get("limit_up"))
        s_sealed = bool(s_lu and s_lu > 0 and s_px >= s_lu - 0.005)
        s_near_lu = bool(s_lu and s_lu > s_px and not s_sealed and ((s_lu / s_px) - 1.0) * 100.0 <= 2.5)
        s_amt_yi = round((_finite(s.get("amount")) or 0.0) / 1e8, 2)

        years_left = None
        if meta.get("expire_date"):
            try:
                exp_d = date.fromisoformat(meta["expire_date"])
                years_left = round(max(0.0, (exp_d - today_dt).days / 365.0), 2)
            except ValueError:
                years_left = None

        s_name = str(s.get("name") or meta["stock_name"]).strip()
        is_distressed = ("ST" in s_name.upper()) or b_px < 75.0

        # 目录只有发行规模；换手足够时由成交额、换手率和价格反推已扣除转股的剩余规模。
        remain_yi, size_basis = meta.get("remain_yi"), "发行规模"
        turn = _finite(b.get("turn"))
        if turn and turn >= .5 and remain_yi:
            left = b["amt_yi"] / turn * 100 / b_px * 100
            if 0 < left <= remain_yi * 1.03:
                remain_yi, size_basis = round(min(left, remain_yi), 2), "剩余规模（按换手率推算）"

        signal = ""
        signal_tone = "neutral"
        if is_distressed:
            signal = "ST/低价风险"
            signal_tone = "neutral"
        elif s_sealed and b_pct < 16.0:
            signal = "正股涨停·T+0联动"
            signal_tone = "hot"
        elif s_near_lu and lag_pct >= 1.5:
            signal = "正股冲板·滞涨套利"
            signal_tone = "hot"
        elif s_pct >= 4.0 and lag_pct >= 2.0 and prem_rt <= 40.0:
            signal = "正股领涨·跟涨窗口"
            signal_tone = "up"
        elif b_px <= 122.0 and prem_rt <= 22.0 and years_left is not None and years_left >= 0.5:
            signal = "优质双低"
            signal_tone = "calm"
        elif (remain_yi or 99.0) <= 3.0 and (b.get("amt_yi") or 0.0) >= 1.0:
            signal = "小盘活跃"
            signal_tone = "up"

        rows.append({
            "bond_code": meta["bond_code"],
            "bond_num": meta["bond_num"],
            "bond_name": b.get("name") or meta["bond_name"],
            "bond_price": round(b_px, 3),
            "bond_pct": round(b_pct, 2),
            "bond_amt_yi": round(b["amt_yi"], 2),
            "bond_turn": b.get("turn"),
            "stock_code": meta["stock_code"],
            "stock_num": meta["stock_num"],
            "stock_name": s_name,
            "stock_price": round(s_px, 2),
            "stock_pct": round(s_pct, 2),
            "stock_amt_yi": s_amt_yi,
            "stock_sealed": s_sealed,
            "stock_near_limit": s_near_lu,
            "is_distressed": is_distressed,
            "convert_price": round(conv_p, 2),
            "convert_value": round(conv_val, 2),
            "premium_rt": round(prem_rt, 2),
            "double_low": round(double_low, 2),
            "lag_pct": round(lag_pct, 2),
            "remain_yi": remain_yi,
            "size_basis": size_basis if remain_yi else "",
            "years_left": years_left,
            "expire_date": meta.get("expire_date") or "",
            "signal": signal,
            "signal_tone": signal_tone,
        })

    # 1. 债股联动 T+0 榜：正股涨停 / 冲板 / 大涨且转债涨幅滞后优先，ST/违约风险债降权排后
    linkage_pool = [r for r in rows if not r["is_distressed"] and (r["stock_sealed"] or r["stock_near_limit"] or r["stock_pct"] >= 2.5 or r["lag_pct"] >= 2.5)]
    if len(linkage_pool) < 15:
        linkage_pool = [r for r in rows if not r["is_distressed"]]
    linkage = sorted(
        linkage_pool,
        key=lambda r: (
            int(r["is_distressed"]),
            -int(r["stock_sealed"]),
            -int(r["stock_near_limit"]),
            -int(r["stock_pct"] >= 4.0 and r["premium_rt"] <= 45.0),
            -r["lag_pct"],
            -r["stock_pct"],
        ),
    )[:35]

    # 2. 双低轮动榜：剔除 ST/违约低价债与半年内临期债
    dbl_pool = [
        r for r in rows
        if not r["is_distressed"] and r["bond_price"] >= 85.0 and r["years_left"] is not None and r["years_left"] >= 0.5 and r["bond_amt_yi"] >= 0.03
    ]
    double_low_list = sorted(dbl_pool, key=lambda r: (r["double_low"], r["bond_price"]))[:40]

    # 3. 日内活跃强债榜：按成交额与换手率盯高流动性 T+0 活跃债
    active_list = sorted(rows, key=lambda r: (-r["bond_amt_yi"], -abs(r["bond_pct"])))[:35]

    prices = [r["bond_price"] for r in rows]
    prems = [r["premium_rt"] for r in rows]
    dbls = [r["double_low"] for r in rows]
    summary = {
        "total_active": len(rows),
        "stock_zt_cnt": sum(1 for r in rows if r["stock_sealed"]),
        "linkage_hot_cnt": sum(1 for r in rows if r["signal_tone"] == "hot"),
        "median_price": round(statistics.median(prices), 2) if prices else None,
        "median_premium": round(statistics.median(prems), 2) if prems else None,
        "median_double_low": round(statistics.median(dbls), 2) if dbls else None,
    }
    return {
        "trade_date": latest_date,
        "summary": summary,
        "linkage": linkage,
        "double_low": double_low_list,
        "active": active_list,
    }


def _refresh_cbond_live():
    catalog = _fetch_cbond_catalog(force=False)
    if not catalog:
        return {"available": False, "error": "暂无法获取可转债条款目录，请稍后重试", "linkage": [], "double_low": [], "active": []}

    today_dt = sync._quote_now().date()
    today_s = today_dt.isoformat()
    # 单次漏报或早盘尚未成交的转债，下一轮仍要能恢复。
    bond_codes = [m["bond_code"] for m in catalog]
    stock_codes = list(dict.fromkeys(m["stock_code"] for m in catalog))

    with ThreadPoolExecutor(max_workers=2) as pool:
        f_bonds = pool.submit(_fetch_cb_qt_snapshots, bond_codes)
        f_stocks = pool.submit(sync._fetch_tencent_snapshots, stock_codes, None, (0.0, 1.0), timeout=5, attempts=1, max_pending=6)
        bond_snaps = f_bonds.result() or {}
        stock_snaps = f_stocks.result() or {}

    if not bond_snaps:
        return {"available": False, "error": "暂未获取到可转债实时行情，请稍后重试", "linkage": [], "double_low": [], "active": []}

    now = sync._quote_now()
    stock_snaps = {c: s for c, s in stock_snaps.items() if isinstance(s, dict)
                   and sync._leader_evidence_quote(s, c, s.get("date"), now)["quote_status"] in ("live", "snapshot", "auction")}
    built = _build_cbond_rankings(catalog, bond_snaps, stock_snaps, today_dt)
    if not built["summary"]["total_active"]:
        return {"available": False, "error": "暂无同日有效的转债和正股报价，请稍后重试", **built}
    return {
        "available": True,
        "is_live": _is_live_session(now) and built["trade_date"] == today_s,
        "is_lunch": built["trade_date"] == today_s and sync._market_phase(now)[1] == 4,
        "updated_at": now.strftime("%H:%M:%S"),
        **built,
    }


def fetch_cbond_arbitrage(force=False):
    global _CB_LIVE_CACHE
    with _CB_LIVE_LOCK:
        cached_at, phase, result = _CB_LIVE_CACHE
        current = sync._market_phase(sync._quote_now())
        if not force and result and phase == current and time.monotonic() - cached_at < _ttl(10.0):
            return result
        _CB_LIVE_CACHE = (0.0, None, None)
        result = _refresh_cbond_live()
        if current != sync._market_phase(sync._quote_now()):
            return {"available": False, "error": "交易时段切换，请稍后刷新"}
        if result.get("available"):
            _CB_LIVE_CACHE = (time.monotonic(), current, result)
        return result


def warm_caches():
    """启动后后台静默预热可转债目录与尾盘 20 日历史，不阻塞服务启动。"""
    def _warm_tail_hist():
        try:
            today_s = sync._quote_now().date().isoformat()
            codes = sync._leader_universe(today_s)
            _tail_history_stats(str(db.CACHE_DB), db._cache_version(), today_s)
            if codes:
                _cached_profile_map(codes)
        except Exception:
            pass

    def _warm_cb():
        try:
            _fetch_cbond_catalog(force=False)
        except Exception:
            pass

    threading.Thread(target=_warm_tail_hist, daemon=True, name="arb-warm-tail").start()
    threading.Thread(target=_warm_cb, daemon=True, name="arb-warm-cb").start()
