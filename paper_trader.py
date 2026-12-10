"""精选好票 + 全自动模拟测试盘 + 历史零未来函数回放 + 画线风控 + 微信买卖推送引擎。"""
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from functools import lru_cache
import json
import math
import threading
import time
from urllib.parse import urlparse

import numpy as np
import pandas as pd
import requests

import charts
import db
import engine
import patterns
import sync


_CHINA_TZ = timezone(timedelta(hours=8))
_PICK_IO_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="paper-io")
_BACKTEST_LOCK = threading.Lock()

DEFAULT_STRATEGIES = [
    "海龟突破策略",
    "阻力位突破策略",
    "高旗形整理策略",
    "多金叉共振",
    "2560战法",
    "涨停回马枪策略",
    "涨停洗盘策略",
    "强势洗盘弱转强",
]

DEFAULT_CONFIG = {
    "enabled": False,
    "initial_cash": 100000.0,
    "max_positions": 5,
    "max_pos_pct": 20.0,
    "stop_loss_pct": 5.0,
    "trailing_activate_pct": 8.0,
    "trailing_drop_pct": 2.5,
    "max_hold_days": 15,
    "min_score": 55,
    "use_drawing_filter": True,
    "use_fundamental_filter": True,
    "exclude_st": True,
    "exclude_gem_star": False,
    "min_amount_yi": 1.0,
    "strategies": list(DEFAULT_STRATEGIES),
    "commission_rate": 0.00025,
    "stamp_duty_rate": 0.0005,
    "slippage_bps": 5.0,
    "notify_enabled": False,
    "notify_channel": "pushplus",
    "notify_token": "",
}

_VALID_CHANNELS = {"pushplus", "serverchan", "wecom"}


def _now_cn():
    return datetime.now(_CHINA_TZ)


def _clamp_float(val, default, lo, hi):
    try:
        if isinstance(val, bool):
            return default
        v = float(val)
        if not math.isfinite(v):
            return default
        return max(lo, min(hi, v))
    except (TypeError, ValueError, OverflowError):
        return default


def _clamp_int(val, default, lo, hi):
    try:
        if isinstance(val, bool):
            return default
        v = int(val)
        return max(lo, min(hi, v))
    except (TypeError, ValueError, OverflowError):
        return default


def _normalize_config(raw):
    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get("enabled"), bool):
        cfg["enabled"] = raw["enabled"]
    cfg["initial_cash"] = _clamp_float(raw.get("initial_cash"), cfg["initial_cash"], 10000.0, 1e8)
    cfg["max_positions"] = _clamp_int(raw.get("max_positions"), cfg["max_positions"], 1, 20)
    cfg["max_pos_pct"] = _clamp_float(raw.get("max_pos_pct"), cfg["max_pos_pct"], 5.0, 100.0)
    cfg["stop_loss_pct"] = _clamp_float(raw.get("stop_loss_pct"), cfg["stop_loss_pct"], 1.0, 30.0)
    cfg["trailing_activate_pct"] = _clamp_float(raw.get("trailing_activate_pct"), cfg["trailing_activate_pct"], 2.0, 100.0)
    cfg["trailing_drop_pct"] = _clamp_float(raw.get("trailing_drop_pct"), cfg["trailing_drop_pct"], 0.5, 20.0)
    cfg["max_hold_days"] = _clamp_int(raw.get("max_hold_days"), cfg["max_hold_days"], 0, 120)
    cfg["min_score"] = _clamp_int(raw.get("min_score"), cfg["min_score"], 0, 95)
    for bkey in ("use_drawing_filter", "use_fundamental_filter", "exclude_st", "exclude_gem_star", "notify_enabled"):
        if isinstance(raw.get(bkey), bool):
            cfg[bkey] = raw[bkey]
    cfg["min_amount_yi"] = _clamp_float(raw.get("min_amount_yi"), cfg["min_amount_yi"], 0.0, 200.0)
    cfg["commission_rate"] = _clamp_float(raw.get("commission_rate"), cfg["commission_rate"], 0.0, 0.005)
    cfg["stamp_duty_rate"] = _clamp_float(raw.get("stamp_duty_rate"), cfg["stamp_duty_rate"], 0.0, 0.005)
    cfg["slippage_bps"] = _clamp_float(raw.get("slippage_bps"), cfg["slippage_bps"], 0.0, 100.0)
    if isinstance(raw.get("strategies"), list):
        valid = list(dict.fromkeys(s for s in raw["strategies"] if isinstance(s, str) and s in engine.STRATEGIES))
        if valid:
            cfg["strategies"] = valid
    ch = str(raw.get("notify_channel") or cfg["notify_channel"]).strip().lower()
    cfg["notify_channel"] = ch if ch in _VALID_CHANNELS else "pushplus"
    if "notify_token" in raw and isinstance(raw["notify_token"], str):
        cfg["notify_token"] = raw["notify_token"].strip()[:512]
    return cfg


def get_config():
    raw = db._setting_get("paper_config", "")
    if not raw:
        return dict(DEFAULT_CONFIG)
    try:
        return _normalize_config(json.loads(raw))
    except Exception:
        return dict(DEFAULT_CONFIG)


def save_config(patch):
    cur = get_config()
    if isinstance(patch, dict):
        merged = dict(cur)
        for k, v in patch.items():
            # 前端提交脱敏占位或空串时不覆盖已存 Token，显式传 clear_token=True 才清空
            if k == "notify_token" and isinstance(v, str) and (v == "" or v.startswith("••••")):
                continue
            merged[k] = v
        if patch.get("clear_token") is True:
            merged["notify_token"] = ""
        cur = _normalize_config(merged)
    db._setting_set("paper_config", json.dumps(cur, ensure_ascii=False))
    # 若当前模拟账户为空白（无持仓且无交割记录），同步更新初始资金与可用现金，所见即所得
    if isinstance(patch, dict) and "initial_cash" in patch:
        if not db.paper_positions_load() and not db.paper_trades_load(limit=1):
            db.paper_account_reset(cur["initial_cash"])
    return cur


def public_config(cfg=None):
    c = dict(cfg or get_config())
    tok = c.get("notify_token") or ""
    c["has_notify_token"] = bool(tok)
    c["notify_token_masked"] = ("••••" + tok[-4:]) if len(tok) >= 6 else ("••••" if tok else "")
    c.pop("notify_token", None)
    return c


# ==================== A 股撮合费用与涨跌停规则 ====================

def calc_buy_fee(amount, cfg):
    comm = max(5.0, amount * float(cfg.get("commission_rate", 0.00025)))
    transfer = amount * 0.00001
    return round(comm + transfer, 2)


def calc_sell_fee(amount, cfg):
    comm = max(5.0, amount * float(cfg.get("commission_rate", 0.00025)))
    transfer = amount * 0.00001
    stamp = amount * float(cfg.get("stamp_duty_rate", 0.0005))
    return round(comm + transfer + stamp, 2)


def is_limit_up(code, name, pct_chg, price=None, limit_up_px=None):
    if limit_up_px and price and limit_up_px > 0 and price >= limit_up_px - 0.005:
        return True
    if pct_chg is None or not math.isfinite(float(pct_chg)):
        return False
    lim = engine._limit_pct_threshold(code, name)
    return float(pct_chg) >= lim - 0.15


def is_limit_down(code, name, pct_chg, price=None, limit_down_px=None):
    if limit_down_px and price and limit_down_px > 0 and price <= limit_down_px + 0.005:
        return True
    if pct_chg is None or not math.isfinite(float(pct_chg)):
        return False
    lim = engine._limit_pct_threshold(code, name)
    return float(pct_chg) <= -(lim - 0.15)


# ==================== 微信推送通道（PushPlus / Server酱 / 企微） ====================

def _validate_wecom_url(url):
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "qyapi.weixin.qq.com"
        and parsed.path == "/cgi-bin/webhook/send"
        and "key=" in (parsed.query or "")
    )


def send_wechat_notify(title, content, cfg=None):
    """发送微信买卖通知；返回 (ok: bool, message: str)。"""
    c = cfg or get_config()
    channel = str(c.get("notify_channel") or "pushplus").lower()
    token = str(c.get("notify_token") or "").strip()
    if not token:
        return False, "未配置微信推送 Token / Webhook"
    try:
        if channel == "pushplus":
            resp = requests.post(
                "https://www.pushplus.plus/send",
                json={"token": token, "title": title[:80], "content": content, "template": "markdown"},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == 200:
                return True, "PushPlus 推送成功"
            return False, str(data.get("msg") or "PushPlus 返回失败")
        if channel == "serverchan":
            resp = requests.post(
                f"https://sctapi.ftqq.com/{token}.send",
                data={"title": title[:80], "desp": content},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == 0:
                return True, "Server酱推送成功"
            return False, str(data.get("message") or "Server酱返回失败")
        if channel == "wecom":
            if not _validate_wecom_url(token):
                return False, "企业微信 Webhook 地址无效（仅允许 https://qyapi.weixin.qq.com/cgi-bin/webhook/send?key=...）"
            resp = requests.post(
                token,
                json={"msgtype": "markdown", "markdown": {"content": f"### {title}\n{content}"}},
                timeout=10,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode") == 0:
                return True, "企业微信推送成功"
            return False, str(data.get("errmsg") or "企业微信返回失败")
        return False, f"不支持的推送通道: {channel}"
    except Exception as exc:
        return False, f"微信推送异常: {exc}"


# ==================== 画线结构评估（严格截断至 as_of_date，零未来函数） ====================

def _evaluate_drawing_context(df_cut, price, stop_loss_pct):
    """基于截至当日的 K 线运行 patterns.analyze_kline，给出避坑过滤、结构加分及动态支撑止损/阻力止盈。"""
    out = {
        "reject": False,
        "reject_reason": "",
        "score_delta": 0.0,
        "tags": [],
        "support": None,
        "resistance": None,
        "stop_loss": round(price * (1.0 - stop_loss_pct / 100.0), 2),
        "take_profit": None,
        "note": "",
    }
    if df_cut is None or len(df_cut) < 35 or price <= 0:
        out.update(reject=True, reject_reason="画线所需行情不足，未通过风控")
        return out
    try:
        kdf = charts._resample_kline(df_cut.tail(220), "日线", already_resampled=True, for_drawing=True)
        if len(kdf) < 35:
            raise ValueError("画线所需有效行情不足")
        ana = patterns.analyze_kline(kdf, interval="日线", for_drawing=True)
    except Exception:
        out.update(reject=True, reject_reason="画线计算失败，未通过风控")
        return out

    # 1. 水平支撑与阻力
    supports = []
    resistances = []
    for item in (ana.get("sr") or []):
        lvl = item.get("price")
        if lvl is None or not math.isfinite(float(lvl)) or float(lvl) <= 0:
            continue
        lvl = float(lvl)
        if lvl < price * 0.998:
            supports.append(lvl)
        elif lvl > price * 1.002:
            resistances.append(lvl)

    nearest_sup = max(supports) if supports else None
    nearest_res = min(resistances) if resistances else None
    out["support"] = round(nearest_sup, 2) if nearest_sup else None
    out["resistance"] = round(nearest_res, 2) if nearest_res else None

    # 阻力天花板检查：上方 3% 以内即强阻力位 -> 避坑不追高
    if nearest_res is not None:
        up_room_pct = (nearest_res / price - 1.0) * 100.0
        out["take_profit"] = round(nearest_res * 0.992, 2)
        if up_room_pct < 3.0:
            out["reject"] = True
            out["reject_reason"] = f"上方 {up_room_pct:.1f}% 即强阻力位 {nearest_res:.2f}"
            return out
        if up_room_pct >= 10.0:
            out["score_delta"] += 8.0
            out["tags"].append(f"上方空间+{up_room_pct:.0f}%")

    # 2. 近 5 根内顶背离拦截
    divergences = list(ana.get("divergences") or [])
    volume_div = (ana.get("volume") or {}).get("divergence")
    if volume_div:
        divergences.append({"kind": volume_div, "i2": len(kdf) - 1})
    for div in divergences:
        kind = str(div.get("kind") or "").lower()
        idx_end = div.get("i2")
        if "bear" in kind or "顶" in str(div.get("label") or ""):
            if idx_end is None or idx_end >= len(kdf) - 6:
                out["reject"] = True
                out["reject_reason"] = "近期出现顶背离"
                return out
        elif "bull" in kind or "底" in str(div.get("label") or ""):
            if idx_end is None or idx_end >= len(kdf) - 8:
                out["score_delta"] += 9.0
                out["tags"].append("底背离共振")

    # 3. 通道检查：处于下降通道上轨压制 -> 避坑；上升通道 -> 加分
    ch = ana.get("channel")
    if isinstance(ch, dict):
        if ch.get("kind") == "down":
            upper_now = ch.get("upper_now") or ch.get("y2_upper")
            if upper_now and price >= float(upper_now) * 0.98:
                out["reject"] = True
                out["reject_reason"] = "受下降通道上轨压制"
                return out
            out["score_delta"] -= 6.0
        elif ch.get("kind") == "up":
            out["score_delta"] += 8.0
            out["tags"].append("上升通道")

    # 4. 箱体突破与等幅目标位
    bx = ana.get("box")
    if isinstance(bx, dict):
        st = str(bx.get("status") or "")
        if "向上突破" in st or "突破" in st:
            out["score_delta"] += 12.0
            out["tags"].append("箱体突破")
        bx_lo = bx.get("low")
        if bx_lo and float(bx_lo) < price:
            nearest_sup = max(nearest_sup or 0.0, float(bx_lo))
            out["support"] = round(nearest_sup, 2)
        target_up = bx.get("target_up")
        if target_up and float(target_up) > price * 1.05:
            out["take_profit"] = round(min(out["take_profit"], float(target_up)) if out["take_profit"] else float(target_up), 2)

    # 5. 回踩支撑加分与动态支撑止损
    if nearest_sup is not None:
        sup_dist_pct = (1.0 - nearest_sup / price) * 100.0
        if 0.2 <= sup_dist_pct <= 4.2:
            out["score_delta"] += 10.0
            out["tags"].append(f"贴近支撑 {nearest_sup:.2f}")
        # 动态止损：支撑位下方 1.5%，但不超过用户硬止损红线、也不近于 2%
        hard_stop = price * (1.0 - stop_loss_pct / 100.0)
        dyn_stop = nearest_sup * 0.985
        if hard_stop <= dyn_stop <= price * 0.98:
            out["stop_loss"] = round(dyn_stop, 2)

    # 6. 缠论买卖点
    chan = ana.get("chan") or {}
    sigs = chan.get("signals") or []
    for sig in sigs[-3:]:
        s_idx = sig.get("idx")
        if s_idx is not None and s_idx < len(kdf) - 6:
            continue
        lbl = str(sig.get("label") or "")
        if "买" in lbl:
            out["score_delta"] += 11.0
            out["tags"].append(f"缠论{lbl}")
            break
        if "卖" in lbl:
            out["reject"] = True
            out["reject_reason"] = f"触发缠论{lbl}"
            return out

    note_parts = list(out["tags"][:3])
    if out["support"]:
        note_parts.append(f"撑{out['support']:.2f}")
    if out["resistance"]:
        note_parts.append(f"阻{out['resistance']:.2f}")
    out["note"] = " · ".join(note_parts)
    return out


# ==================== 4 层漏斗精选好票 ====================

def select_good_stocks(cfg=None, as_of_date=None, live=True, top_n=12):
    """4 层漏斗精选好票：多策略共振 -> 画线结构把关 -> 实时资金/主线加权 -> 基本面排雷。"""
    c = cfg or get_config()
    if as_of_date and as_of_date < _now_cn().date().isoformat():
        live = False
    db_rows, db_newest, db_rev = db._cache_version()
    newest = as_of_date or db_newest
    if not newest:
        return {"date": "", "items": [], "rejected": [], "summary": "本地暂无日线缓存，请先同步行情"}

    start_dt = (pd.Timestamp(newest) - pd.Timedelta(days=240)).strftime("%Y-%m-%d")
    strategies = [s for s in (c.get("strategies") or DEFAULT_STRATEGIES) if s in engine.STRATEGIES]
    if not strategies:
        strategies = list(DEFAULT_STRATEGIES)

    universe = db.cache_universe_load()
    if not universe:
        return {"date": newest, "items": [], "rejected": [], "summary": "本地暂无股票池缓存，请先同步行情"}
    frames = engine.load_market_arrays(start_dt, newest, db_rows, db_newest, db_rev)
    if not frames:
        return {"date": newest, "items": [], "rejected": [], "summary": f"{newest} 区间暂无日线缓存"}

    raw_df, _ = engine.screen(
        universe,
        frames,
        strategies,
        min_change=0.0,
        min_turn=0.5,
        max_turn=30.0,
        window_start=start_dt,
        exclude_st=bool(c.get("exclude_st", True)),
        exclude_gem_star=bool(c.get("exclude_gem_star", False)),
        min_amount=float(c.get("min_amount_yi", 1.0)),
    )
    if raw_df is None or raw_df.empty:
        return {"date": newest, "items": [], "rejected": [], "summary": f"{newest} 暂无满足初筛条件的标的"}

    # 第一层：按个股聚合多策略共振
    grouped = {}
    for _, r in raw_df.iterrows():
        code = str(r["代码"])
        ent = grouped.setdefault(code, {
            "code": code,
            "name": str(r["名称"]),
            "close": float(r["收盘"]),
            "pctChg": float(r["涨跌幅%"]),
            "turn": float(r["换手率%"]) if pd.notna(r["换手率%"]) else None,
            "amount_yi": float(r["成交额(亿)"]) if pd.notna(r["成交额(亿)"]) else 0.0,
            "strategies": [],
            "reasons": [],
        })
        ent["strategies"].append(str(r["策略"]))
        ent["reasons"].append(str(r["信号说明"]))

    cands = []
    for ent in grouped.values():
        hit_cnt = len(ent["strategies"])
        # 剔除当日已封涨停买不进的票
        if is_limit_up(ent["code"], ent["name"], ent["pctChg"]):
            continue
        # 基础策略共振分（40 ~ 72）
        base = 42.0 + min(26.0, (hit_cnt - 1) * 11.0)
        if 1.5 <= ent["pctChg"] <= 7.0:
            base += 6.0  # 温和放量上涨优于暴涨追高
        elif ent["pctChg"] > 8.5:
            base -= 5.0
        if ent["turn"] is not None and 2.0 <= ent["turn"] <= 15.0:
            base += 5.0
        if ent["amount_yi"] >= 3.0:
            base += 4.0
        ent["base_score"] = base
        cands.append(ent)

    cands.sort(key=lambda x: (len(x["strategies"]), x["base_score"], x["amount_yi"]), reverse=True)
    shortlist = cands[:28]
    if not shortlist:
        return {"date": newest, "items": [], "rejected": [], "summary": f"{newest} 初筛标的均已涨停或不可买"}

    # 第三层：并发拉取全站五大模块实时上下文（盘面监控 + 主线龙头 + 竞价选股 + 人气热榜 + 实时快照）
    live_snaps = {}
    hot_dual = set()
    hot_single_top = set()
    leader_map = {}
    leader_sectors = []
    inflow_sectors = []
    outflow_sectors = set()
    stock_inflow_map = {}
    stock_outflow_set = set()
    auction_map = {}
    market_context = None

    data_warnings = []
    fund_futures = {}
    use_fund = bool(c.get("use_fundamental_filter", True)) and live

    def _load_auction_today():
        # 优先复用内存缓存与 SQLite auction_log，避免冷启动拖慢选股
        with sync._AUCTION_LOCK:
            for _, (_, cached_auc) in sync._AUCTION_CACHE.items():
                if cached_auc and cached_auc.get("trade_date") == _now_cn().date().isoformat() and cached_auc.get("items"):
                    return cached_auc.get("items") or []
        try:
            with db.connect(timeout=10) as conn:
                rows = conn.execute(
                    "SELECT code, pattern, auc_score FROM auction_log WHERE day = ? ORDER BY auc_score DESC",
                    (_now_cn().date().isoformat(),),
                ).fetchall()
            if rows:
                return [{"code": r[0], "pattern": r[1] or "竞价强票", "auc_score": r[2]} for r in rows]
        except Exception:
            pass
        return []

    if live:
        # One shared deadline includes all providers. Executor context exit used to wait for timed-out jobs.
        deadline = time.monotonic() + 8.0

        def _result(future, label):
            try:
                result = future.result(timeout=max(0.0, deadline - time.monotonic()))
                if not result or isinstance(result, dict) and result.get("available") is False:
                    data_warnings.append(f"{label}数据暂不可用")
                return result or {}
            except Exception:
                future.cancel()
                data_warnings.append(f"{label}数据缺失或超时")
                return {}

        pool = _PICK_IO_POOL
        f_snap = pool.submit(sync._fetch_tencent_snapshots, [x["code"] for x in shortlist], None)
        f_hot = pool.submit(sync.fetch_hot_ranks, False)
        f_ldr = pool.submit(sync.fetch_market_leaders, False, 5)
        f_mflow_ind = pool.submit(sync.fetch_market_flow, "industry", "net", False)
        f_mflow_stk = pool.submit(sync.fetch_market_flow, "stock", "net", False)
        f_auc = pool.submit(_load_auction_today)
        if use_fund:
            fund_futures = {
                x["code"]: pool.submit(sync.fetch_stock_fundamentals, x["code"], include_valuation=False)
                for x in shortlist
            }

        try:
            live_snaps = _result(f_snap, "实时快照")
        except Exception:
            live_snaps = {}
        try:
            hot = _result(f_hot, "人气热榜")
            hot_dual = {x["code"] for x in (hot.get("dual") or []) if x.get("code")}
            for k in ("ths", "em"):
                for x in (hot.get(k) or [])[:30]:
                    if x.get("code"):
                        hot_single_top.add(x["code"])
        except Exception:
            pass
        try:
            ldr = _result(f_ldr, "主线龙头")
            for lcode, info in (ldr.get("leader_map") or {}).items():
                if isinstance(info, dict):
                    leader_map[lcode] = info.get("role") or "龙头"
            leader_sectors = [
                str(s.get("name") or s.get("sector") or "").strip()
                for s in (ldr.get("sectors") or [])[:6]
                if (s.get("name") or s.get("sector"))
            ]
        except Exception:
            pass
        try:
            mf_ind = _result(f_mflow_ind, "行业资金")
            inflow_sectors = [str(x.get("name") or "").strip() for x in (mf_ind.get("inflow") or [])[:10] if x.get("name")]
            outflow_sectors = {str(x.get("name") or "").strip() for x in (mf_ind.get("outflow") or [])[:5] if x.get("name")}
            br = mf_ind.get("breadth") or {}
            up_cnt = int(br.get("up") or 0)
            down_cnt = int(br.get("down") or 0)
            tot_br = up_cnt + down_cnt
            up_ratio = (up_cnt / tot_br) if tot_br > 0 else 0.5
            mf_latest = (mf_ind.get("market_flow") or {}).get("latest") or {}
            main_flow_yi = float(mf_latest.get("main")) if mf_latest.get("main") is not None and math.isfinite(float(mf_latest.get("main"))) else None
            if up_ratio >= 0.55 or (main_flow_yi is not None and main_flow_yi >= 50.0):
                regime, regime_tone, regime_delta = "偏强进攻", "up", 2.0
            elif up_ratio < 0.35 and (main_flow_yi is None or main_flow_yi <= -120.0):
                regime, regime_tone, regime_delta = "偏弱防守", "down", -6.0
            else:
                regime, regime_tone, regime_delta = "结构震荡", "flat", 0.0
            market_context = {
                "regime": regime,
                "regime_tone": regime_tone,
                "regime_delta": regime_delta,
                "up_cnt": up_cnt,
                "down_cnt": down_cnt,
                "main_flow_yi": round(main_flow_yi, 1) if main_flow_yi is not None else None,
                "inflow_sectors": inflow_sectors[:3],
                "leader_sectors": leader_sectors[:3],
                "auction_cnt": 0,
                "hot_dual_cnt": len(hot_dual),
            }
        except Exception:
            market_context = None
        try:
            mf_stk = _result(f_mflow_stk, "个股资金")
            for x in (mf_stk.get("inflow") or [])[:80]:
                if x.get("code") and x.get("net_yi") is not None:
                    stock_inflow_map[x["code"]] = float(x["net_yi"])
            for x in (mf_stk.get("outflow") or [])[:50]:
                if x.get("code"):
                    stock_outflow_set.add(x["code"])
        except Exception:
            pass
        try:
            auc_items = _result(f_auc, "竞价") or []
            for x in auc_items:
                if x.get("code"):
                    auction_map[x["code"]] = str(x.get("pattern") or "竞价强票")
            if market_context is not None:
                market_context["auction_cnt"] = len(auction_map)
        except Exception:
            pass

    leader_sec_set = set(leader_sectors)
    inflow_sec_set = set(inflow_sectors)
    regime_delta = float((market_context or {}).get("regime_delta") or 0.0)

    # 一次性读取候选股历史 K 线供画线过滤
    acct = db.paper_account_get(c["initial_cash"])
    pos_list = db.paper_positions_load()
    mv = sum(p["shares"] * p["cost_price"] for p in pos_list)
    total_eq = max(acct["cash"] + mv, float(c["initial_cash"]))
    per_budget = min(acct["cash"], total_eq * (float(c["max_pos_pct"]) / 100.0))

    picked = []
    rejected = []
    stop_loss_pct = float(c.get("stop_loss_pct", 5.0))
    use_draw = bool(c.get("use_drawing_filter", True))

    for ent in shortlist:
        code = ent["code"]
        signal_date = frames[code][0][-1]
        if signal_date != newest:
            rejected.append({"code": code, "name": ent["name"], "reason": f"行情仅更新至 {signal_date}，未通过时效检查"})
            continue
        price = ent["close"]
        pct = ent["pctChg"]
        snap = live_snaps.get(code)
        if snap and (not snap.get("date") or not newest <= snap["date"] <= _now_cn().date().isoformat()):
            data_warnings.append(f"{code}实时快照日期不匹配，使用本地日线")
            snap = None
        if snap and not (all(isinstance(snap.get(k), (int, float)) and math.isfinite(snap[k]) for k in ("close", "pctChg")) and snap["close"] > 0):
            data_warnings.append(f"{code}实时快照行情字段无效，使用本地日线")
            snap = None
        if live and snap and snap.get("close", 0) > 0:
            if snap.get("is_delisted"):
                continue
            price = float(snap["close"])
            pct = float(snap["pctChg"])
            if is_limit_up(code, ent["name"], pct, price=price, limit_up_px=snap.get("limit_up")):
                rejected.append({"code": code, "name": ent["name"], "reason": "盘中已涨停封板"})
                continue

        score = ent["base_score"]
        tags = []
        draw_info = {
            "stop_loss": round(price * (1.0 - stop_loss_pct / 100.0), 2),
            "take_profit": None,
            "support": None,
            "resistance": None,
            "note": "",
        }

        if use_draw:
            dates, op, hi, lo, cl, vol, *_ = frames[code]
            df_cut = pd.DataFrame({"date": dates[-220:], "open": op[-220:], "high": hi[-220:],
                                   "low": lo[-220:], "close": cl[-220:], "volume": vol[-220:]})
            di = _evaluate_drawing_context(df_cut, price, stop_loss_pct)
            if di["reject"]:
                rejected.append({"code": code, "name": ent["name"], "reason": di["reject_reason"]})
                continue
            score += di["score_delta"]
            tags.extend(di["tags"])
            draw_info = di

        if live:
            score += regime_delta
            # 1. 竞价选股共振
            if code in auction_map:
                score += 8.0
                tags.append(f"竞价·{auction_map[code]}")
            # 2. 主线龙头 & 主线板块共振
            if code in leader_map:
                score += 8.0
                tags.append(f"主线{leader_map[code]}")
            # 3. 盘面监控：个股主力资金 + 行业板块资金流向 + 主线板块匹配
            if code in stock_inflow_map:
                net_yi = stock_inflow_map[code]
                score += 7.0
                tags.append(f"主力+{net_yi:.1f}亿")
            elif code in stock_outflow_set:
                score -= 8.0
            try:
                prof = db.stock_profile_get(code, max_age_days=30) or {}
                inds = prof.get("industries") or []
                matched_in = next((ind for ind in inds if ind in inflow_sec_set), None)
                matched_ldr = next((ind for ind in inds if ind in leader_sec_set), None)
                matched_out = next((ind for ind in inds if ind in outflow_sectors), None)
                if matched_in:
                    score += 6.0
                    tags.append(f"资金板块·{matched_in}")
                elif matched_out:
                    score -= 5.0
                if matched_ldr and code not in leader_map:
                    score += 5.0
                    tags.append(f"主线板块·{matched_ldr}")
            except Exception:
                pass
            # 4. 人气热榜共振（双榜 + 单榜 Top30）
            if code in hot_dual:
                score += 6.0
                tags.append("双榜人气")
            elif code in hot_single_top:
                score += 3.0
                tags.append("热榜Top30")
            # 5. 实时盘口主动买比
            if snap:
                ov = float(snap.get("outer_vol") or 0.0)
                iv = float(snap.get("inner_vol") or 0.0)
                if ov + iv > 0:
                    abr = ov / (ov + iv)
                    if abr >= 0.58:
                        score += 5.0
                        tags.append(f"主买{abr * 100:.0f}%")

        # 第四层：基本面排雷（仅实时模式前排标的）
        if use_fund:
            try:
                fund = _result(fund_futures[code], f"{code}财报")
                fin = fund.get("financial") or {}
                if not fin:
                    rejected.append({"code": code, "name": ent["name"], "reason": "财报数据缺失或超时，未通过基本面排雷"})
                    continue
                risk_values = [q.get("profit_yi") for q in (fin.get("quarters") or [])[:2]]
                risk_values.append(fin.get("loss_streak"))
                if not fin.get("is_financial"):
                    risk_values.append(fin.get("debt_ratio"))
                if (len(fin.get("quarters") or []) < 2 or not fin.get("report_date")
                        or fin["report_date"] > _now_cn().date().isoformat()
                        or any(not isinstance(v, (int, float)) or not math.isfinite(v) for v in risk_values)):
                    rejected.append({"code": code, "name": ent["name"], "reason": "财报关键字段不完整，未通过基本面排雷"})
                    continue
                if fin:
                    if (fin.get("loss_streak") or 0) >= 2:
                        rejected.append({"code": code, "name": ent["name"], "reason": f"基本面排雷：连续{fin['loss_streak']}期亏损"})
                        continue
                    if not fin.get("is_financial") and (fin.get("debt_ratio") or 0) >= 85.0:
                        rejected.append({"code": code, "name": ent["name"], "reason": f"基本面排雷：负债率{fin['debt_ratio']:.0f}%"})
                        continue
                    if (fin.get("roe") or 0) >= 10.0 and (fin.get("profit_yoy") or 0) > 0:
                        score += 5.0
                        tags.append("业绩优良")
            except Exception:
                rejected.append({"code": code, "name": ent["name"], "reason": "财报数据无效，未通过基本面排雷"})
                continue

        final_score = int(round(max(1.0, min(99.0, score))))
        exec_px = price * (1.0 + float(c.get("slippage_bps", 5.0)) / 10000.0)
        sug_shares = int(per_budget // (exec_px * 100.0)) * 100 if exec_px > 0 and per_budget > 0 else 0
        q_date = (snap.get("date") if live and snap and snap.get("date") else None) or newest
        picked.append({
            "code": code,
            "name": ent["name"],
            "price": round(price, 2),
            "pctChg": round(pct, 2),
            "quote_date": q_date,
            "signal_date": signal_date,
            "quote_source": "腾讯行情" if snap and snap.get("date") == q_date else "本地日线",
            "fundamental_status": "checked" if use_fund else "not_checked",
            "financial_report_date": fin.get("report_date") if use_fund else None,
            "financial_source": "东方财富 F10" if use_fund else None,
            "turn": round(ent["turn"], 2) if ent["turn"] is not None else None,
            "amount_yi": round(ent["amount_yi"], 2),
            "score": final_score,
            "strategies": ent["strategies"],
            "strategy_main": ent["strategies"][0],
            "tags": tags[:5],
            "support": draw_info["support"],
            "resistance": draw_info["resistance"],
            "stop_loss": draw_info["stop_loss"],
            "take_profit": draw_info["take_profit"],
            "draw_note": draw_info["note"],
            "suggest_shares": sug_shares,
            "reason": "；".join(ent["reasons"][:2]),
        })

    picked.sort(key=lambda x: (x["score"], len(x["strategies"]), x["amount_yi"]), reverse=True)
    picked = picked[:top_n]
    for future in fund_futures.values():
        future.cancel()
    return {
        "date": newest,
        "updated_at": _now_cn().strftime("%H:%M:%S"),
        "market_context": market_context,
        "data_warnings": list(dict.fromkeys(data_warnings)),
        "items": picked,
        "rejected": rejected[:10],
        "summary": f"精选 {len(picked)} 只（画线/排雷剔除 {len(rejected)} 只）" + ("；部分外部数据未获取" if data_warnings else ""),
    }


# ==================== 绩效统计工具 ====================

def _compute_metrics(initial_cash, total_equity, equity_rows, trades):
    total_ret = ((total_equity / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
    # 最大回撤
    max_dd = 0.0
    peak = initial_cash
    for row in equity_rows:
        eq = float(row.get("total_equity") or initial_cash)
        if eq > peak:
            peak = eq
        if peak > 0:
            dd = (peak - eq) / peak * 100.0
            if dd > max_dd:
                max_dd = dd

    sells = [t for t in trades if t.get("action") == "SELL" and t.get("pnl") is not None]
    wins = [t for t in sells if float(t["pnl"]) > 0]
    losses = [t for t in sells if float(t["pnl"]) <= 0]
    win_rate = round(100.0 * len(wins) / len(sells), 1) if sells else None
    avg_win = sum(float(t["pnl"]) for t in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(float(t["pnl"]) for t in losses) / len(losses)) if losses else 0.0
    profit_factor = round(avg_win / avg_loss, 2) if wins and avg_loss > 0 else None
    realized_pnl = round(sum(float(t["pnl"]) for t in sells), 2)
    total_fees = round(sum(float(t.get("fee") or 0.0) for t in trades), 2)

    # 分策略拆解
    by_strat = {}
    for t in sells:
        sk = t.get("strategy") or "其他策略"
        b = by_strat.setdefault(sk, {"strategy": sk, "trades": 0, "wins": 0, "pnl": 0.0})
        b["trades"] += 1
        if float(t["pnl"]) > 0:
            b["wins"] += 1
        b["pnl"] += float(t["pnl"])
    strat_rows = []
    for b in sorted(by_strat.values(), key=lambda x: x["pnl"], reverse=True):
        strat_rows.append({
            "strategy": b["strategy"],
            "trades": b["trades"],
            "win_rate": round(100.0 * b["wins"] / b["trades"], 1),
            "pnl": round(b["pnl"], 2),
        })

    return {
        "initial_cash": round(initial_cash, 2),
        "total_equity": round(total_equity, 2),
        "total_return_pct": round(total_ret, 2),
        "realized_pnl": realized_pnl,
        "total_fees": total_fees,
        "max_drawdown_pct": round(max_dd, 2),
        "closed_trades": len(sells),
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "by_strategy": strat_rows,
    }


def _count_trade_days_between(buy_date, cur_date):
    try:
        d1 = pd.Timestamp(buy_date)
        d2 = pd.Timestamp(cur_date)
        if d2 <= d1:
            return 0
        return int(len(pd.bdate_range(d1, d2)) - 1)
    except Exception:
        return 0


# ==================== 全自动模拟测试盘管理器 ====================

class PaperTradingManager:
    """管理实时模拟账户、持仓盯盘止盈止损、自动精选建仓与微信推送。"""

    def __init__(self):
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._last_picks = None
        self._last_run_at = ""
        self._last_run_msg = "就绪"
        self._last_buy_day = ""
        self._picks_lock = threading.Lock()
        self._picks_key = None
        self._picks_at = 0.0

    def ensure_background(self):
        cfg = get_config()
        if cfg.get("enabled") and (self._thread is None or not self._thread.is_alive()):
            self._stop.clear()
            self._thread = threading.Thread(target=self._loop, name="paper-trader", daemon=True)
            self._thread.start()

    def wake(self):
        self.ensure_background()
        self._wake.set()

    def _loop(self):
        while not self._stop.is_set():
            cfg = get_config()
            if not cfg.get("enabled"):
                self._wake.wait(timeout=30.0)
                self._wake.clear()
                continue
            now_dt = _now_cn()
            hm = now_dt.strftime("%H:%M")
            is_weekday = now_dt.weekday() < 5
            in_session = is_weekday and (("09:35" <= hm <= "11:30") or ("13:00" <= hm <= "14:58"))
            if in_session:
                try:
                    allow_buy = hm >= "14:35" or (hm >= "09:40" and self._last_buy_day != now_dt.strftime("%Y-%m-%d"))
                    self.run_cycle(manual=False, allow_buy=allow_buy)
                except Exception as exc:
                    with self._lock:
                        self._last_run_msg = f"自动轮询异常：{exc}"
                self._wake.wait(timeout=60.0)
            else:
                self._wake.wait(timeout=60.0)
            self._wake.clear()

    def _latest_prices_for(self, codes, live=True):
        """获取一组标的的最新价/涨跌幅/涨跌停价：优先实时快照，断网自动回退本地最新日线。"""
        out = {}
        if not codes:
            return out
        if live:
            try:
                snaps = sync._fetch_tencent_snapshots(codes, progress=None) or {}
                for c, sp in snaps.items():
                    if sp.get("close", 0) > 0:
                        out[c] = {
                            "price": float(sp["close"]),
                            "pctChg": float(sp.get("pctChg") or 0.0),
                            "date": sp.get("date") or _now_cn().strftime("%Y-%m-%d"),
                            "limit_up": sp.get("limit_up"),
                            "limit_down": None,
                        }
            except Exception:
                pass
        missing = [c for c in codes if c not in out]
        if missing:
            with db.connect(timeout=15) as conn:
                for c in missing:
                    row = conn.execute(
                        "SELECT date, close, pctChg FROM daily WHERE code=? ORDER BY date DESC LIMIT 1", (c,)
                    ).fetchone()
                    if row and row[1] is not None and float(row[1]) > 0:
                        out[c] = {
                            "price": float(row[1]),
                            "pctChg": float(row[2] or 0.0),
                            "date": str(row[0]),
                            "limit_up": None,
                            "limit_down": None,
                        }
        return out

    def _dispatch_notify_async(self, title, body, cfg):
        if not cfg.get("notify_enabled") or not cfg.get("notify_token"):
            return
        threading.Thread(
            target=send_wechat_notify, args=(title, body, dict(cfg)), name="paper-notify", daemon=True
        ).start()

    @staticmethod
    def _format_buy_item_md(name, code, exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, score=None, index=None):
        """格式化单只买入标的的券商条件单照抄卡片（支持单发与多只合并发）。"""
        limit_px = round(exec_px * 1.005, 2)
        act_pct = float(cfg.get("trailing_activate_pct", 8.0))
        drop_pct = float(cfg.get("trailing_drop_pct", 2.5))
        trail_trig = round(exec_px * (1.0 + act_pct / 100.0), 2)
        sl_pct = ((sl / exec_px) - 1.0) * 100.0 if exec_px > 0 else -float(cfg.get("stop_loss_pct", 5.0))
        prefix = f"{index}. " if index is not None else ""
        sc_txt = f" · 评分 {int(score)}" if score is not None else ""
        tp_txt = f" ｜ 阻力止盈 **`{tp:.2f}`**" if tp else ""
        return (
            f"#### {prefix}{name}（`{code}`）{sc_txt}\n"
            f"- 买入参考：`{exec_px:.2f}`（限价 `≤ {limit_px:.2f}`）｜ `{shares}` 股（{amt:,.2f} 元 / 约 {pos_pct:.1f}% 仓）\n"
            f"- 策略依据：{strategy} · {reason}\n"
            f"- 止损条件单：跌破 **`{sl:.2f}`**（{sl_pct:.1f}%）卖出\n"
            f"- 回落止盈单：涨超 **`{trail_trig:.2f}`**（+{act_pct:.0f}%）回落 **`{drop_pct:.1f}%`** 卖出{tp_txt}"
        )

    @staticmethod
    def _format_buy_wechat_md(exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, name="", code="", score=None):
        """单笔手动买入微信通知正文。"""
        body = PaperTradingManager._format_buy_item_md(
            name or "标的", code or "", exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, score=score
        )
        return (
            f"{body}\n\n"
            f"> 券商条件单提示：止损委托价选**买三/买五价或市价最优五档**，监控时段 `09:30-14:57`，有效期 20~30 天。"
        )

    @staticmethod
    def _format_cycle_wechat_md(bought_items, sold_items, total_eq, ret_pct, cash, pos_pct, cfg, now_str):
        """将本轮全部买入/卖出合并为一条结构清晰、不刷屏的微信交易指令卡。"""
        parts = []
        sign_r = "+" if ret_pct >= 0 else ""
        parts.append(
            f"**时间**：{now_str} ｜ **总资产**：`{total_eq:,.2f}` 元（**{sign_r}{ret_pct:.2f}%**）\n"
            f"**仓位**：{pos_pct:.1f}% ｜ **可用现金**：`{cash:,.2f}` 元"
        )
        if sold_items:
            lines = ["### 📤 本轮卖出明细"]
            for idx, s in enumerate(sold_items, 1):
                sg = "+" if s["pnl"] >= 0 else ""
                lines.append(
                    f"{idx}. **{s['name']}（`{s['code']}`）** 卖出 `{s['price']:.2f}`（成本 `{s['cost']:.2f}`）｜ "
                    f"净盈亏 **{sg}{s['pnl']:,.2f} 元（{sg}{s['pnl_pct']:.2f}%）**\n"
                    f"   - 原因：{s['reason']}"
                )
            parts.append("\n".join(lines))
        if bought_items:
            lines = ["### 📥 本轮精选买入 · 券商条件单照抄"]
            for idx, b in enumerate(bought_items, 1):
                lines.append(PaperTradingManager._format_buy_item_md(
                    b["name"], b["code"], b["price"], b["shares"], b["amount"], b["fee"],
                    b["pos_pct"], b["strategy"], b["sl"], b["tp"], cfg, b["reason"],
                    score=b.get("score"), index=idx,
                ))
            lines.append("> 券商条件单提示：止损委托价选**买三/买五价或市价最优五档**，监控时段 `09:30-14:57`，有效期 20~30 天。")
            parts.append("\n\n".join(lines))
        return "\n\n---\n\n".join(parts)

    def refresh_picks(self, live=True):
        with self._picks_lock:
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            key = (str(db.CACHE_DB.resolve()), live, _now_cn().date().isoformat(), db._cache_version(), json.dumps(cfg, sort_keys=True), acct["cash"],
                   tuple((p["code"], p["shares"], p["cost_price"]) for p in db.paper_positions_load()))
            with self._lock:
                if self._last_picks is not None and self._picks_key == key and time.monotonic() - self._picks_at < 30:
                    return self._last_picks
            res = select_good_stocks(cfg=cfg, live=live, top_n=12)
            with self._lock:
                self._last_picks = res
                self._picks_key = key
                self._picks_at = time.monotonic()
            return res

    def _record_equity_snapshot(self, cash, pos_px_pairs, initial_cash, eq_day):
        mv = round(sum(p["shares"] * px for p, px in pos_px_pairs), 2)
        total_eq = round(cash + mv, 2)
        ret_pct = ((total_eq / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
        bench_px = None
        try:
            idx_q = sync.fetch_index_quote("sh.000001")
            if idx_q and idx_q.get("price"):
                bench_px = float(idx_q["price"])
        except Exception:
            bench_px = None
        db.paper_equity_upsert(eq_day, cash, mv, total_eq, ret_pct, len(pos_px_pairs), bench_px)

    def manual_buy(self, code, name="", strategy="精选好票", reason="", stop_loss=None, take_profit=None, score=None, draw_note=""):
        """手动一键模拟买入指定标的（严格遵循 100 股整数手、涨停拦截、现金校验、真实佣金滑点）。"""
        with self._lock:
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            if any(p["code"] == code for p in positions):
                return False, f"{name or code} 已在持仓中"
            if len(positions) >= int(cfg["max_positions"]):
                return False, f"已达最大持仓数上限（{cfg['max_positions']} 只）"

            need_codes = list(dict.fromkeys([code] + [p["code"] for p in positions]))
            quotes = self._latest_prices_for(need_codes, live=True)
            q = quotes.get(code)
            if not q or q["price"] <= 0:
                return False, f"未获取到 {code} 有效行情价"
            if is_limit_up(code, name, q["pctChg"], price=q["price"], limit_up_px=q.get("limit_up")):
                return False, f"{name or code} 已封涨停，按实盘规则无法买入"

            mv = sum(p["shares"] * (quotes.get(p["code"], {}).get("price") or p["cost_price"]) for p in positions)
            total_eq = acct["cash"] + mv
            budget = min(acct["cash"], total_eq * (float(cfg["max_pos_pct"]) / 100.0))
            exec_px = round(q["price"] * (1.0 + float(cfg["slippage_bps"]) / 10000.0), 3)
            shares = int(budget // (exec_px * 100.0)) * 100
            while shares >= 100:
                amt = round(shares * exec_px, 2)
                fee = calc_buy_fee(amt, cfg)
                if amt + fee <= acct["cash"] + 1e-6:
                    break
                shares -= 100
            if shares < 100:
                return False, "可用现金不足以买入 1 手（100 股）"

            amt = round(shares * exec_px, 2)
            fee = calc_buy_fee(amt, cfg)
            new_cash = round(acct["cash"] - amt - fee, 2)
            now_dt = _now_cn()
            trade_day = q["date"] or now_dt.strftime("%Y-%m-%d")
            raw_sl = float(stop_loss) if stop_loss is not None else 0.0
            if raw_sl <= 0 or raw_sl >= exec_px * 0.99:
                sl = round(exec_px * (1.0 - float(cfg["stop_loss_pct"]) / 100.0), 2)
            else:
                sl = round(raw_sl, 2)
            tp = round(float(take_profit), 2) if take_profit and float(take_profit) > exec_px * 1.01 else None
            pos_name = name or code

            pos = {
                "code": code, "name": pos_name, "shares": shares, "cost_price": exec_px,
                "buy_fee": fee, "buy_date": trade_day, "buy_strategy": strategy or "精选好票",
                "buy_reason": reason or "手动一键模拟买入", "stop_loss": sl, "take_profit": tp,
                "high_water": exec_px, "score": score, "draw_note": draw_note or "",
            }
            trade = {
                "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                "code": code, "name": pos_name, "price": exec_px, "shares": shares,
                "amount": amt, "fee": fee, "strategy": pos["buy_strategy"], "reason": pos["buy_reason"],
            }
            db.paper_execute_buy(pos, trade, new_cash)
            pairs = [(p, quotes.get(p["code"], {}).get("price") or p["cost_price"]) for p in positions] + [(pos, q["price"])]
            self._record_equity_snapshot(new_cash, pairs, acct["initial_cash"], trade_day)
            pos_pct = (amt / total_eq * 100.0) if total_eq > 0 else 0.0
            self._dispatch_notify_async(
                f"【模拟买入】{pos_name} ({code})",
                self._format_buy_wechat_md(
                    exec_px, shares, amt, fee, pos_pct, pos["buy_strategy"], sl, tp, cfg,
                    pos["draw_note"] or pos["buy_reason"], name=pos_name, code=code, score=score,
                ),
                cfg,
            )
            return True, f"已模拟买入 {pos_name} {shares} 股 @ {exec_px:.2f}"

    def manual_sell(self, code, reason="手动一键模拟卖出"):
        """手动一键模拟卖出（严格遵守 A 股 T+1 与跌停卖不出规则）。"""
        with self._lock:
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            pos = next((p for p in positions if p["code"] == code), None)
            if not pos:
                return False, "未找到该持仓"

            quotes = self._latest_prices_for([p["code"] for p in positions], live=True)
            q = quotes.get(code)
            now_dt = _now_cn()
            trade_day = (q["date"] if q else None) or now_dt.strftime("%Y-%m-%d")
            if pos["buy_date"] >= trade_day:
                return False, f"A 股 T+1 规则限制：{pos['name']} 为 {pos['buy_date']} 买入，需次一交易日方可卖出"

            price = q["price"] if q and q["price"] > 0 else pos["cost_price"]
            if q and is_limit_down(code, pos["name"], q["pctChg"], price=price, limit_down_px=q.get("limit_down")):
                return False, f"{pos['name']} 已封跌停，按实盘规则暂无法卖出"

            exec_px = round(price * (1.0 - float(cfg["slippage_bps"]) / 10000.0), 3)
            amt = round(pos["shares"] * exec_px, 2)
            fee = calc_sell_fee(amt, cfg)
            buy_total = round(pos["shares"] * pos["cost_price"] + pos["buy_fee"], 2)
            pnl = round(amt - fee - buy_total, 2)
            pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
            new_cash = round(acct["cash"] + amt - fee, 2)

            trade = {
                "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                "code": code, "name": pos["name"], "price": exec_px, "shares": pos["shares"],
                "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                "strategy": pos["buy_strategy"], "reason": reason,
            }
            db.paper_execute_sell(code, trade, new_cash)
            rem_pairs = [(p, quotes.get(p["code"], {}).get("price") or p["cost_price"]) for p in positions if p["code"] != code]
            self._record_equity_snapshot(new_cash, rem_pairs, acct["initial_cash"], trade_day)
            sign = "+" if pnl >= 0 else ""
            self._dispatch_notify_async(
                f"【模拟卖出】{pos['name']} ({code}) {sign}{pnl_pct:.2f}%",
                f"- **卖出价**：`{exec_px:.2f}`（成本 `{pos['cost_price']:.2f}`）\n"
                f"- **净盈亏**：**{sign}{pnl:,.2f} 元（{sign}{pnl_pct:.2f}%）**（扣佣金印花税 {fee:.2f} 元）\n"
                f"- **卖出原因**：{reason}\n"
                f"- **原策略**：{pos['buy_strategy']}",
                cfg,
            )
            return True, f"已模拟卖出 {pos['name']} @ {exec_px:.2f}（净盈亏 {sign}{pnl:.2f} 元）"

    def run_cycle(self, manual=False, allow_buy=True):
        """执行一轮完整自动模拟盘：盯持仓止盈止损 -> 精选好票自动建仓 -> 落盘当日净值。"""
        with self._lock:
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            now_dt = _now_cn()
            today_s = now_dt.strftime("%Y-%m-%d")
            actions = []
            sold_events = []
            bought_events = []

            # 1. 更新持仓现价并检查卖出条件（严格 T+1）
            pos_codes = [p["code"] for p in positions]
            quotes = self._latest_prices_for(pos_codes, live=True)
            hw_updates = []
            remaining = []
            cash = acct["cash"]
            for p in positions:
                q = quotes.get(p["code"])
                cur_px = q["price"] if q and q["price"] > 0 else p["cost_price"]
                trade_day = (q["date"] if q else None) or today_s
                new_hw = max(p["high_water"], cur_px)
                if new_hw > p["high_water"]:
                    hw_updates.append((new_hw, p["code"]))
                    p["high_water"] = new_hw

                # T+1 校验：当日买入不可卖
                if p["buy_date"] >= trade_day:
                    remaining.append((p, cur_px))
                    continue

                sell_reason = ""
                if p["stop_loss"] and cur_px <= p["stop_loss"]:
                    sell_reason = f"触发止损位 {p['stop_loss']:.2f}"
                else:
                    act_px = p["cost_price"] * (1.0 + float(cfg["trailing_activate_pct"]) / 100.0)
                    trail_px = p["high_water"] * (1.0 - float(cfg["trailing_drop_pct"]) / 100.0)
                    if p["high_water"] >= act_px and cur_px <= trail_px:
                        sell_reason = f"触发移动止盈（最高 {p['high_water']:.2f} 回撤 {cfg['trailing_drop_pct']:.1f}%）"
                    elif p["take_profit"] and cur_px >= p["take_profit"] and cur_px >= p["cost_price"] * 1.05:
                        sell_reason = f"触及画线目标阻力位 {p['take_profit']:.2f} 止盈"
                    elif int(cfg["max_hold_days"]) > 0 and _count_trade_days_between(p["buy_date"], trade_day) >= int(cfg["max_hold_days"]):
                        sell_reason = f"持仓满 {cfg['max_hold_days']} 个交易日轮动离场"

                if sell_reason and q and is_limit_down(p["code"], p["name"], q["pctChg"], price=cur_px, limit_down_px=q.get("limit_down")):
                    sell_reason = ""  # 跌停封死卖不出，次日再处理

                if sell_reason:
                    exec_px = round(cur_px * (1.0 - float(cfg["slippage_bps"]) / 10000.0), 3)
                    amt = round(p["shares"] * exec_px, 2)
                    fee = calc_sell_fee(amt, cfg)
                    buy_total = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
                    pnl = round(amt - fee - buy_total, 2)
                    pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
                    cash = round(cash + amt - fee, 2)
                    trade = {
                        "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                        "code": p["code"], "name": p["name"], "price": exec_px, "shares": p["shares"],
                        "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                        "strategy": p["buy_strategy"], "reason": sell_reason,
                    }
                    db.paper_execute_sell(p["code"], trade, cash)
                    actions.append(f"卖出 {p['name']} @ {exec_px:.2f}（{sell_reason}）")
                    sold_events.append({
                        "code": p["code"], "name": p["name"], "price": exec_px,
                        "cost": p["cost_price"], "pnl": pnl, "pnl_pct": pnl_pct, "reason": sell_reason,
                    })
                else:
                    remaining.append((p, cur_px))

            if hw_updates:
                db.paper_update_high_waters(hw_updates)

            # 2. 若有空仓位，运行精选好票并自动建仓
            slots_free = int(cfg["max_positions"]) - len(remaining)
            held_codes = {p["code"] for p, _ in remaining}
            if allow_buy and slots_free > 0:
                picks_res = select_good_stocks(cfg=cfg, live=True, top_n=12)
                self._last_picks = picks_res
                self._last_buy_day = today_s
                mv_now = sum(p["shares"] * px for p, px in remaining)
                total_eq = cash + mv_now
                per_cap = total_eq * (float(cfg["max_pos_pct"]) / 100.0)
                min_sc = int(cfg.get("min_score", 55))

                for item in picks_res.get("items") or []:
                    if slots_free <= 0:
                        break
                    if item["code"] in held_codes or item["score"] < min_sc:
                        continue
                    budget = min(cash, per_cap)
                    exec_px = round(item["price"] * (1.0 + float(cfg["slippage_bps"]) / 10000.0), 3)
                    if exec_px <= 0 or budget < exec_px * 100.0 + 5.0:
                        continue
                    shares = int(budget // (exec_px * 100.0)) * 100
                    while shares >= 100:
                        amt = round(shares * exec_px, 2)
                        fee = calc_buy_fee(amt, cfg)
                        if amt + fee <= cash + 1e-6:
                            break
                        shares -= 100
                    if shares < 100:
                        continue

                    amt = round(shares * exec_px, 2)
                    fee = calc_buy_fee(amt, cfg)
                    cash = round(cash - amt - fee, 2)
                    # 使用实盘行情日期记 buy_date，确保盘中买入严格执行 T+1（不误用昨日缓存日期）
                    trade_day = item.get("quote_date") or picks_res.get("date") or today_s
                    raw_sl = float(item["stop_loss"]) if item.get("stop_loss") else 0.0
                    sl = round(raw_sl, 2) if 0 < raw_sl < exec_px * 0.99 else round(exec_px * (1.0 - float(cfg["stop_loss_pct"]) / 100.0), 2)
                    tp = round(float(item["take_profit"]), 2) if item.get("take_profit") and float(item["take_profit"]) > exec_px * 1.01 else None
                    pos = {
                        "code": item["code"], "name": item["name"], "shares": shares,
                        "cost_price": exec_px, "buy_fee": fee, "buy_date": trade_day,
                        "buy_strategy": item["strategy_main"],
                        "buy_reason": f"评分{item['score']} · {item['reason']}",
                        "stop_loss": sl, "take_profit": tp,
                        "high_water": exec_px, "score": item["score"], "draw_note": item["draw_note"],
                    }
                    trade = {
                        "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                        "code": item["code"], "name": item["name"], "price": exec_px,
                        "shares": shares, "amount": amt, "fee": fee,
                        "strategy": item["strategy_main"], "reason": pos["buy_reason"],
                    }
                    db.paper_execute_buy(pos, trade, cash)
                    remaining.append((pos, item["price"]))
                    held_codes.add(item["code"])
                    slots_free -= 1
                    actions.append(f"买入 {item['name']} {shares}股 @ {exec_px:.2f}（评分{item['score']}）")
                    pos_pct = (amt / total_eq * 100.0) if total_eq > 0 else 0.0
                    bought_events.append({
                        "code": item["code"], "name": item["name"], "price": exec_px,
                        "shares": shares, "amount": amt, "fee": fee, "pos_pct": pos_pct,
                        "strategy": "、".join(item["strategies"][:3]), "sl": sl, "tp": tp,
                        "score": item["score"], "reason": item["draw_note"] or item["reason"],
                    })

            # 3. 记录当日真实交易日净值（优先用实盘行情日期，避免周末写入假日期或盘中覆盖昨日）
            quote_dates = [q["date"] for q in quotes.values() if q.get("date")]
            if remaining:
                quote_dates.extend(p["buy_date"] for p, _ in remaining if p.get("buy_date"))
            eq_day = max(quote_dates) if quote_dates else (db.cache_status().get("newest") or today_s)
            self._record_equity_snapshot(cash, remaining, acct["initial_cash"], eq_day)

            # 4. 本轮所有买卖合并为一条微信通知发送（不刷屏、省配额）
            if sold_events or bought_events:
                mv_end = round(sum(p["shares"] * px for p, px in remaining), 2)
                tot_end = round(cash + mv_end, 2)
                ret_end = ((tot_end / acct["initial_cash"]) - 1.0) * 100.0 if acct["initial_cash"] > 0 else 0.0
                pos_ratio_end = (mv_end / tot_end * 100.0) if tot_end > 0 else 0.0
                title_bits = []
                if bought_events:
                    names_b = "、".join(x["name"] for x in bought_events[:3]) + ("等" if len(bought_events) > 3 else "")
                    title_bits.append(f"买{len(bought_events)}只({names_b})")
                if sold_events:
                    title_bits.append(f"卖{len(sold_events)}只")
                title = f"【KLineRadar 模拟盘】{' · '.join(title_bits)}"
                body = self._format_cycle_wechat_md(
                    bought_events, sold_events, tot_end, ret_end, cash, pos_ratio_end, cfg,
                    now_dt.strftime("%Y-%m-%d %H:%M"),
                )
                self._dispatch_notify_async(title, body, cfg)

            self._last_run_at = now_dt.strftime("%H:%M:%S")
            self._last_run_msg = "；".join(actions) if actions else "已完成巡检，当前无新触发买卖信号"
            return {"actions": actions, "message": self._last_run_msg, "updated_at": self._last_run_at}

    def get_state(self, with_live_quotes=True):
        cfg = get_config()
        acct = db.paper_account_get(cfg["initial_cash"])
        positions = db.paper_positions_load()
        trades = db.paper_trades_load(limit=200)
        equity = db.paper_equity_load(limit=365)

        quotes = self._latest_prices_for([p["code"] for p in positions], live=with_live_quotes)
        today_s = _now_cn().strftime("%Y-%m-%d")
        enriched_pos = []
        mv_total = 0.0
        unrealized_total = 0.0
        for p in positions:
            q = quotes.get(p["code"])
            cur_px = q["price"] if q and q["price"] > 0 else p["cost_price"]
            cur_day = (q["date"] if q else None) or today_s
            mv = round(p["shares"] * cur_px, 2)
            cost_val = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
            u_pnl = round(mv - cost_val, 2)
            u_pct = round((u_pnl / cost_val) * 100.0, 2) if cost_val > 0 else 0.0
            mv_total += mv
            unrealized_total += u_pnl
            stop_dist = round(((cur_px / p["stop_loss"]) - 1.0) * 100.0, 2) if p["stop_loss"] and p["stop_loss"] > 0 else None
            enriched_pos.append({
                **p,
                "current_price": round(cur_px, 2),
                "day_pct": round(q["pctChg"], 2) if q else 0.0,
                "market_value": mv,
                "unrealized_pnl": u_pnl,
                "unrealized_pct": u_pct,
                "stop_dist_pct": stop_dist,
                "sellable": p["buy_date"] < cur_day,
                "hold_days": _count_trade_days_between(p["buy_date"], cur_day),
            })

        total_eq = round(acct["cash"] + mv_total, 2)
        pos_ratio = round((mv_total / total_eq) * 100.0, 1) if total_eq > 0 else 0.0
        metrics = _compute_metrics(acct["initial_cash"], total_eq, equity, trades)
        metrics["cash"] = round(acct["cash"], 2)
        metrics["market_value"] = round(mv_total, 2)
        metrics["unrealized_pnl"] = round(unrealized_total, 2)
        metrics["position_pct"] = pos_ratio
        metrics["positions_count"] = len(enriched_pos)

        with self._lock:
            picks = self._last_picks
            last_run_at = self._last_run_at
            last_run_msg = self._last_run_msg

        return {
            "config": public_config(cfg),
            "metrics": metrics,
            "positions": enriched_pos,
            "trades": trades,
            "equity": equity,
            "picks": picks,
            "runtime": {
                "running": bool(cfg.get("enabled")),
                "last_run_at": last_run_at,
                "last_run_msg": last_run_msg,
            },
        }


# ==================== 零未来函数历史一键回放引擎 ====================

def run_backtest(days=60, cfg=None):
    """严格零未来函数历史回放：T 日收盘出信号 -> T+1 日开盘含滑点买入（拦截一字涨停），T+1 后按真实止盈止损卖出。"""
    c = _normalize_config(cfg) if isinstance(cfg, dict) else get_config()
    days = _clamp_int(days, 60, 10, 250)
    # ponytail: serialize backtests to avoid duplicate cold work; per-key locks if distinct runs need concurrency.
    with _BACKTEST_LOCK:
        version = db._cache_version()
        result = _run_backtest_cached(days, json.dumps(c, sort_keys=True), str(db.CACHE_DB.resolve()), version)
        if db._cache_version() != version:
            raise ValueError("回放期间行情或股票池已更新，请重新运行以使用一致的数据版本")
        return result


@lru_cache(maxsize=2)
def _run_backtest_cached(days, config_json, db_path, version):
    c = json.loads(config_json)
    newest = version[1]
    if not newest:
        raise ValueError("本地暂无日线数据，请先同步行情后再运行历史回放")

    # 往前多取 240 个日历日作为指标预热窗口
    warmup_start = (pd.Timestamp(newest) - pd.Timedelta(days=int(days * 1.7 + 220))).strftime("%Y-%m-%d")
    strategies = [s for s in (c.get("strategies") or DEFAULT_STRATEGIES) if s in engine.STRATEGIES]
    if not strategies:
        strategies = list(DEFAULT_STRATEGIES)
    need_rps = "RPS强势突破" in strategies
    eval_strats = [s for s in strategies if s != "RPS强势突破"]

    exclude_st = bool(c.get("exclude_st", True))
    exclude_gem = bool(c.get("exclude_gem_star", False))
    min_amt_yuan = float(c.get("min_amount_yi", 1.0)) * 1e8

    with db.connect(timeout=30) as conn:
        name_map = dict(conn.execute("SELECT code, name FROM stock_names").fetchall())
        trade_days = [
            r[0] for r in conn.execute(
                "SELECT DISTINCT date FROM daily WHERE date >= ? AND date <= ? ORDER BY date ASC",
                (warmup_start, newest),
            ).fetchall()
        ]
        if len(trade_days) < 15:
            raise ValueError("本地交易日数量不足，至少需要 15 个交易日")
        sim_days = trade_days[-days:]
        sim_start = sim_days[0]

        st_days = set(conn.execute(
            "SELECT code,date FROM daily WHERE +date BETWEEN ? AND ? AND isST='1'",
            (sim_start, newest),
        ))
    frames = engine.load_market_arrays(warmup_start, newest, *version)
    if not frames:
        raise ValueError("所选回放区间无行情数据")

    # 预计算每只股票的因果指标（所有指标均严格依赖历史，无未来函数）
    stock_data = {}
    day_index_by_code = {}
    for code, item in frames.items():
        if exclude_gem and (code.startswith("sz.30") or code.startswith("sh.68")):
            continue
        name = name_map.get(code, code)
        if len(item[0]) < 65:
            continue
        dates, o, h, l, cl, v, amt, turn, pct = item
        feat = engine._cached_indicators(code, item, trim=False)
        if feat is None:
            continue
        lim = engine._limit_pct_threshold(code)
        dmap = {str(d): i for i, d in enumerate(dates)}
        stock_data[code] = (name, dates, o, h, l, cl, v, amt, turn, pct, feat, lim)
        day_index_by_code[code] = dmap

    initial_cash = float(c["initial_cash"])
    cash = initial_cash
    positions = {}  # code -> dict
    pending_buys = []  # 前一日收盘选出的次日开盘待买列表
    trades = []
    equity_rows = []
    max_pos = int(c["max_positions"])
    max_pos_pct = float(c["max_pos_pct"]) / 100.0
    stop_loss_pct = float(c["stop_loss_pct"])
    trail_act = float(c["trailing_activate_pct"]) / 100.0
    trail_drop = float(c["trailing_drop_pct"]) / 100.0
    max_hold = int(c["max_hold_days"])
    slip = float(c["slippage_bps"]) / 10000.0
    use_draw = bool(c.get("use_drawing_filter", True))

    for day_i, day_s in enumerate(sim_days):
        # 1. T+1 开盘执行昨日收盘选出的买入信号
        if pending_buys and len(positions) < max_pos:
            mv_open = 0.0
            for p_code, p in positions.items():
                idx_p = day_index_by_code.get(p_code, {}).get(day_s)
                px_p = float(stock_data[p_code][2][idx_p]) if idx_p is not None else p["last_close"]
                mv_open += p["shares"] * px_p
            eq_open = cash + mv_open
            per_cap = eq_open * max_pos_pct

            for cand in pending_buys:
                if len(positions) >= max_pos:
                    break
                code = cand["code"]
                if code in positions:
                    continue
                if exclude_st and (code, day_s) in st_days:
                    continue
                idx = day_index_by_code.get(code, {}).get(day_s)
                if idx is None or idx < 1:
                    continue
                name, _, o, h, l, cl, v, _, _, pct, _, lim = stock_data[code]
                lim = engine._limit_pct_threshold(code, "ST") if (code, day_s) in st_days else lim
                op_px = float(o[idx])
                prev_cl = float(cl[idx - 1])
                if not (math.isfinite(op_px) and op_px > 0 and float(v[idx]) > 0):
                    continue
                # 一字涨停开盘买不进
                op_pct = (op_px / prev_cl - 1.0) * 100.0 if prev_cl > 0 else 0.0
                if op_pct >= lim - 0.15 and abs(float(h[idx]) - float(l[idx])) <= 1e-6:
                    continue
                exec_px = round(op_px * (1.0 + slip), 3)
                budget = min(cash, per_cap)
                shares = int(budget // (exec_px * 100.0)) * 100
                while shares >= 100:
                    amt = round(shares * exec_px, 2)
                    fee = calc_buy_fee(amt, c)
                    if amt + fee <= cash + 1e-6:
                        break
                    shares -= 100
                if shares < 100:
                    continue
                amt = round(shares * exec_px, 2)
                fee = calc_buy_fee(amt, c)
                cash = round(cash - amt - fee, 2)
                sl = cand["stop_loss"]
                if sl is None or sl >= exec_px * 0.985 or sl < exec_px * (1.0 - stop_loss_pct / 100.0):
                    sl = round(exec_px * (1.0 - stop_loss_pct / 100.0), 2)
                positions[code] = {
                    "code": code, "name": name, "shares": shares, "cost_price": exec_px,
                    "buy_fee": fee, "buy_date": day_s, "buy_day_i": day_i,
                    "strategy": cand["strategy"], "stop_loss": sl,
                    "take_profit": cand["take_profit"], "high_water": exec_px, "last_close": exec_px,
                }
                trades.append({
                    "trade_date": day_s, "trade_time": "09:30:00", "action": "BUY",
                    "code": code, "name": name, "price": exec_px, "shares": shares,
                    "amount": amt, "fee": fee, "pnl": None, "pnl_pct": None,
                    "strategy": cand["strategy"], "reason": cand["reason"],
                })
        pending_buys = []

        # 2. 持仓日内/收盘检查止盈止损（严格 T+1：buy_day_i < day_i）
        to_sell = []
        for code, p in positions.items():
            idx = day_index_by_code.get(code, {}).get(day_s)
            if idx is None:
                continue
            name, _, o, h, l, cl, v, _, _, pct, _, lim = stock_data[code]
            lim = engine._limit_pct_threshold(code, "ST") if (code, day_s) in st_days else lim
            op_px, hi_px, lo_px, cl_px = float(o[idx]), float(h[idx]), float(l[idx]), float(cl[idx])
            p["last_close"] = cl_px
            if p["buy_day_i"] >= day_i:
                p["high_water"] = max(p["high_water"], hi_px)
                continue
            if float(v[idx]) <= 0:
                continue
            # 一字跌停卖不出
            if float(pct[idx]) <= -(lim - 0.15) and abs(hi_px - lo_px) <= 1e-6:
                continue

            sell_px = None
            sell_reason = ""
            # 跳空跌破止损以开盘价成交，盘中触及止损以止损价成交
            if op_px <= p["stop_loss"]:
                sell_px, sell_reason = op_px, f"开盘跌破止损位 {p['stop_loss']:.2f}"
            elif lo_px <= p["stop_loss"]:
                sell_px, sell_reason = p["stop_loss"], f"触及止损位 {p['stop_loss']:.2f}"
            else:
                # 严格因果：仅用截至昨日与今日开盘的已确认最高价判断移动止盈，避免日线高低点先后顺序偷价
                confirmed_hw = max(p["high_water"], op_px)
                act_px = p["cost_price"] * (1.0 + trail_act)
                trail_px = confirmed_hw * (1.0 - trail_drop)
                if confirmed_hw >= act_px and lo_px <= trail_px:
                    sell_px = min(op_px, trail_px) if op_px <= trail_px else trail_px
                    sell_reason = f"移动止盈（最高 {confirmed_hw:.2f} 回撤 {c['trailing_drop_pct']:.1f}%）"
                elif p["take_profit"] and hi_px >= p["take_profit"] and p["take_profit"] >= p["cost_price"] * 1.05:
                    sell_px = p["take_profit"]
                    sell_reason = f"触及画线目标阻力位 {p['take_profit']:.2f}"
                elif max_hold > 0 and (day_i - p["buy_day_i"]) >= max_hold:
                    sell_px = cl_px
                    sell_reason = f"持仓满 {max_hold} 个交易日轮动"
                p["high_water"] = max(p["high_water"], hi_px)

            if sell_px is not None:
                # 若当日收盘跌停且以收盘价卖则卖不出
                if sell_px == cl_px and float(pct[idx]) <= -(lim - 0.15):
                    continue
                to_sell.append((code, max(lo_px, min(hi_px, sell_px)), sell_reason))

        for code, raw_px, s_reason in to_sell:
            p = positions.pop(code)
            exec_px = round(raw_px * (1.0 - slip), 3)
            amt = round(p["shares"] * exec_px, 2)
            fee = calc_sell_fee(amt, c)
            buy_total = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
            pnl = round(amt - fee - buy_total, 2)
            pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
            cash = round(cash + amt - fee, 2)
            trades.append({
                "trade_date": day_s, "trade_time": "14:55:00", "action": "SELL",
                "code": code, "name": p["name"], "price": exec_px, "shares": p["shares"],
                "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                "strategy": p["strategy"], "reason": s_reason,
            })

        # 3. 当日收盘记净值
        mv_close = round(sum(p["shares"] * p["last_close"] for p in positions.values()), 2)
        tot_eq = round(cash + mv_close, 2)
        ret_pct = ((tot_eq / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
        equity_rows.append({
            "day": day_s, "cash": round(cash, 2), "market_value": mv_close,
            "total_equity": tot_eq, "return_pct": round(ret_pct, 2), "positions_cnt": len(positions),
        })

        # 4. 收盘后选出明日开盘待买好票（仅当有空仓且非最后一天）
        if day_i >= len(sim_days) - 1 or len(positions) >= max_pos:
            continue

        day_hits = []
        rps_vals = {}
        for code, tup in stock_data.items():
            if code in positions or (exclude_st and (code, day_s) in st_days):
                continue
            idx = day_index_by_code[code].get(day_s)
            if idx is None or idx < 60:
                continue
            name, dates, o, h, l, cl, v, amt, turn, pct, feat, lim = tup
            lim = engine._limit_pct_threshold(code, "ST") if (code, day_s) in st_days else lim
            if not (math.isfinite(amt[idx]) and amt[idx] >= min_amt_yuan):
                continue
            if not (math.isfinite(pct[idx]) and pct[idx] >= 0.0 and pct[idx] < lim - 0.15):
                continue
            if need_rps and idx >= 120 and cl[idx - 120] > 0:
                rps_vals[code] = cl[idx] / cl[idx - 120] - 1.0
            if not eval_strats:
                continue
            sliced = tuple(arr[: idx + 1] for arr in feat)
            hits = engine._eval_strategies_np(sliced, eval_strats, limit_pct=lim)
            if hits:
                score = 42.0 + min(26.0, (len(hits) - 1) * 11.0) + (6.0 if 1.5 <= pct[idx] <= 7.0 else 0.0)
                day_hits.append({
                    "code": code, "name": name, "price": float(cl[idx]), "idx": idx,
                    "score": score, "strategy": hits[0][0], "hit_cnt": len(hits),
                    "reason": f"{hits[0][0]}：{hits[0][1]}", "stop_loss": None, "take_profit": None,
                })

        if need_rps and rps_vals:
            ser = pd.Series(rps_vals)
            ranks = ser.rank(pct=True) * 100.0
            hit_map = {x["code"]: x for x in day_hits}
            for code, rk in ranks.items():
                if rk < 90.0:
                    continue
                idx = day_index_by_code[code][day_s]
                name, _, _, h, _, cl, _, _, _, _, _, _ = stock_data[code]
                if cl[idx] >= float(np.nanmax(h[max(0, idx - 119): idx + 1])) * 0.9:
                    if code in hit_map:
                        hit_map[code]["score"] += 11.0
                        hit_map[code]["hit_cnt"] += 1
                    else:
                        day_hits.append({
                            "code": code, "name": name, "price": float(cl[idx]), "idx": idx,
                            "score": 48.0, "strategy": "RPS强势突破", "hit_cnt": 1,
                            "reason": f"RPS强势突破（{rk:.1f}）", "stop_loss": None, "take_profit": None,
                        })

        day_hits.sort(key=lambda x: (x["hit_cnt"], x["score"]), reverse=True)
        # 仅对前 8 只初筛候选做严格截断至 day_s 的画线把关（零未来函数 + 极速）
        filtered = []
        for cand in day_hits[:8]:
            if use_draw:
                tup = stock_data[cand["code"]]
                idx = cand["idx"]
                lo_i = max(0, idx - 179)
                df_cut = pd.DataFrame({
                    "date": pd.to_datetime(tup[1][lo_i: idx + 1]),
                    "open": tup[2][lo_i: idx + 1], "high": tup[3][lo_i: idx + 1],
                    "low": tup[4][lo_i: idx + 1], "close": tup[5][lo_i: idx + 1],
                    "volume": tup[6][lo_i: idx + 1],
                })
                di = _evaluate_drawing_context(df_cut, cand["price"], stop_loss_pct)
                if di["reject"]:
                    continue
                cand["score"] += di["score_delta"]
                cand["stop_loss"] = di["stop_loss"]
                cand["take_profit"] = di["take_profit"]
                if di["note"]:
                    cand["reason"] = f"{cand['reason']}（{di['note']}）"
            filtered.append(cand)
        min_sc = int(c.get("min_score", 55))
        filtered = [x for x in filtered if x["score"] >= min_sc] if use_draw else filtered
        filtered.sort(key=lambda x: x["score"], reverse=True)
        pending_buys = filtered[: max(1, max_pos - len(positions))]

    final_eq = equity_rows[-1]["total_equity"] if equity_rows else initial_cash
    metrics = _compute_metrics(initial_cash, final_eq, equity_rows, trades)
    metrics["days"] = len(sim_days)
    metrics["start_date"] = sim_start
    metrics["end_date"] = sim_days[-1]
    metrics["open_positions"] = len(positions)
    return {
        "metrics": metrics,
        "equity": equity_rows,
        "trades": list(reversed(trades))[:200],
        "data_revision": version[2],
        "data_warnings": ["回放使用本地历史行情和当前股票名称，未提供完整历史退市股票池及当时公布的财报；日线撮合为模拟结果"],
    }


_MANAGER_LOCK = threading.Lock()
_MANAGER = None


def get_manager():
    global _MANAGER
    if _MANAGER is None:
        with _MANAGER_LOCK:
            if _MANAGER is None:
                _MANAGER = PaperTradingManager()
    return _MANAGER
