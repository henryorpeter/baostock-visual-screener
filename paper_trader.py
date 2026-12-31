"""精选好票 + 全自动模拟测试盘 + 历史零未来函数回放 + 画线风控 + 微信买卖推送引擎。"""
from concurrent.futures import ThreadPoolExecutor
from collections import Counter
import copy
from datetime import datetime, timedelta, timezone
from decimal import Decimal, ROUND_HALF_UP
from functools import lru_cache
from html import escape
import json
import logging
import math
import re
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
import paper_model
import resident
import sync


_CHINA_TZ = timezone(timedelta(hours=8))
_PICK_IO_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="paper-io")
_PROFILE_IO_POOL = ThreadPoolExecutor(max_workers=4, thread_name_prefix="paper-profile")
_BACKTEST_LOCK = threading.Lock()
VALID_NOTIFY_CHANNELS = ("pushplus", "serverchan", "wecom", "feishu")
_ORIG_ANALYZE_KLINE = patterns.analyze_kline
_ORIG_RESAMPLE_KLINE = charts._resample_kline
PICK_RANKING_RULE = "规则积分降序 → 命中策略数降序 → 分析时点成交额降序 → 股票代码升序（完全同条件时固定顺序）"
PICK_LOOKBACK_DAYS = 240
EXECUTION_VERSION = "strategy-score-v1"
TAIL_EXIT_MODE = "tail-nextday-v1"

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
    "tail_nextday_enabled": False,
    "tail_strategies": list(DEFAULT_STRATEGIES),
    "tail_buy_start": "14:45",
    "tail_buy_end": "14:55",
    "tail_profit_activate_pct": 2.0,
    "tail_profit_drawdown_pct": 1.0,
    "tail_exit_time": "14:50",
    "tail_reserve_slots": 1,
    "tail_reserve_cash_pct": 30.0,
    "initial_cash": 100000.0,
    "max_positions": 5,
    "max_pos_pct": 20.0,
    "stop_loss_pct": 5.0,
    "trailing_activate_pct": 8.0,
    "trailing_drop_pct": 2.5,
    "max_hold_days": 15,
    "min_score": 55,
    "use_drawing_filter": True,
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
    "notify_secret": "",
    # 进阶风控与实战增强（默认关闭/不限，兼容既有回测，前端支持一键开启推荐风控）
    "market_guard_enabled": False,
    "market_min_up_ratio": 30.0,
    "market_max_idx_drop": 1.2,
    "buy_start_time": "",
    "max_chase_pct": 0.0,
    "max_per_industry": 0,
    "max_per_concept": 0,
    "strict_sector_guard": False,
    "block_limit_up_buy": False,
    "apply_guards_to_tail": False,
    "loss_streak_limit": 0,
    "week_drawdown_limit": 0.0,
    "cooldown_days": 1,
    "vwap_guard_enabled": False,
    "max_intraday_pullback_pct": 0.0,
    "hot_sector_only": False,
    "hot_sector_top_n": 15,
    "confirm_rounds": 1,
    "min_vol_ratio": 0.0,
    "atr_sizing_enabled": False,
    "atr_stop_mult": 1.8,
    "risk_per_trade_pct": 1.5,
    "partial_tp_enabled": False,
    "partial_tp_pct": 6.0,
    "partial_tp_ratio": 50.0,
    "max_5d_gain_pct": 0.0,
}

_VALID_CHANNELS = set(VALID_NOTIFY_CHANNELS)


def _now_cn():
    return sync._quote_now()


def _pick_sort_key(item):
    return (-item.get("score", item.get("base_score", 0)),
            -item.get("hit_cnt", len(item.get("strategies", []))), -item.get("amount_yi", 0), item["code"])


def _signal_components(hit_cnt, pct, turn, amount_yi):
    components = [{"label": "策略基础", "value": 42.0},
                  {"label": f"{hit_cnt}项策略共振", "value": min(26.0, (hit_cnt - 1) * 11.0)}]
    if 1.5 <= pct <= 7.0:
        components.append({"label": "信号日涨幅1.5%～7%", "value": 6.0})
    elif pct > 8.5:
        components.append({"label": "信号日涨幅超过8.5%", "value": -5.0})
    if turn is not None and 2.0 <= turn <= 15.0:
        components.append({"label": "信号日换手2%～15%", "value": 5.0})
    if amount_yi >= 3.0:
        components.append({"label": "信号日成交额≥3亿", "value": 4.0})
    return components


def _replay_score(hit_cnt, pct, turn, amount):
    return sum(part["value"] for part in _signal_components(hit_cnt, pct, turn, amount / 1e8))


def _finite(value):
    return isinstance(value, (int, float, np.number)) and not isinstance(value, (bool, np.bool_)) and math.isfinite(value)


def _board_entry_error(price, upper, lower, *, no_price_limit=False):
    if no_price_limit:
        return "当日无涨跌幅限制，当前撮合模型仅支持有明确涨跌停价的模拟成交"
    if not all(_finite(v) for v in (price, upper, lower)) or not 0 < lower < upper or not lower <= price <= upper:
        return "缺少有效涨跌停价格或价格越界，无法确认模拟成交价格"
    return ""


def _pct_price(price, pct):
    # Do not round to a cent before comparing an inclusive threshold.
    return float(Decimal(str(price)) * (1 + Decimal(str(pct)) / 100))


def _slippage_price(price, bps):
    """Round simulated A-share fills to the exchange's one-cent price tick."""
    return float((Decimal(str(price)) * (1 + Decimal(str(bps)) / 10000)).quantize(Decimal(".01"), rounding=ROUND_HALF_UP))


def _size_buy(price, cfg, cash, remaining, stop_loss=None, take_profit=None, limit_up=None, limit_down=None, *, code="", atr14=None):
    """Use a conservative 100-share increment; STAR entries require at least 200."""
    denied = {"allowed": False, "reasons": [], "shares": 0}
    error = _board_entry_error(price, limit_up, limit_down)
    if error:
        return dict(denied, reasons=[error])
    if (not _finite(cash) or cash < 0
            or any(not _finite(px) or px <= 0 or not _finite(p["shares"]) or p["shares"] <= 0 for p, px in remaining)):
        return dict(denied, reasons=["账户现金或持仓估值无效"])
    equity = cash + sum(p["shares"] * px for p, px in remaining)
    if not _finite(equity) or equity <= 0:
        return dict(denied, reasons=["账户可用资金不足"])
    spendable = cfg.get("_spendable_cash")
    avail_cash = cash if spendable is None else max(0.0, min(cash, float(spendable)))
    entry = min(_slippage_price(price, cfg["slippage_bps"]), limit_up)
    hard_stop = entry * (1 - float(cfg["stop_loss_pct"]) / 100)
    sized = bool(cfg.get("atr_sizing_enabled"))
    if sized:
        base_stop = hard_stop
        if _finite(atr14) and atr14 > 0:
            atr_stop = entry - float(cfg.get("atr_stop_mult", 1.8)) * float(atr14)
            base_stop = max(hard_stop, min(entry * 0.985, atr_stop))
        stop = max(stop_loss, base_stop) if _finite(stop_loss) and 0 < stop_loss < entry * .99 else base_stop
    else:
        stop = stop_loss if _finite(stop_loss) and 0 < stop_loss < entry * .99 else hard_stop
    stop = round(stop, 2)
    budget = min(avail_cash, equity * float(cfg["max_pos_pct"]) / 100)
    risk_budget = None
    if sized:
        risk_budget = equity * float(cfg["risk_per_trade_pct"]) / 100
        # Use the planned exit, not today's lower band: the stop may execute in a later session.
        exit_px = _slippage_price(stop, -float(cfg["slippage_bps"]))
        if not 0 < exit_px < entry or not 0 < risk_budget < math.inf:
            return dict(denied, reasons=["无法核验止损价或单笔风险预算"])
    star = code.startswith(("sh.688", "sh.689"))
    minimum = 200 if star else 100
    shares = min(int(budget // (entry * 100)) * 100, 100000)  # Conservative per-order ceiling for every supported board.
    if risk_budget is not None:
        shares = min(shares, int((risk_budget + 1e-6) // (100 * (entry - exit_px))) * 100)
    while shares >= minimum:
        amount = round(shares * entry, 2)
        fee = calc_buy_fee(amount, cfg)
        if amount + fee <= budget + 1e-6:
            if risk_budget is None:
                break
            proceeds = round(shares * exit_px, 2)
            planned_loss = round(amount + fee - proceeds + calc_sell_fee(proceeds, cfg), 2)
            if planned_loss <= risk_budget + 1e-6:
                break
        shares -= 100
    if shares < minimum:
        if risk_budget is not None and minimum * entry + calc_buy_fee(minimum * entry, cfg) <= budget + 1e-6:
            return dict(denied, insufficient_budget=True, reasons=[f"买入{minimum}股的预计止损及费用超过单笔风险预算 {risk_budget:.2f} 元"])
        if spendable is not None and avail_cash + 1e-6 < cash:
            if cfg.get("_budget_mode") == "tail":
                return dict(denied, insufficient_budget=True, reasons=[f"爱坤战法专属资金预算（¥{avail_cash:,.2f}）不足以买入{minimum}股并支付费用"])
            return dict(denied, insufficient_budget=True, reasons=[f"扣除爱坤战法预留资金后，普通可用现金（¥{avail_cash:,.2f}）不足以买入{minimum}股并支付费用"])
        return dict(denied, insufficient_budget=True, reasons=[f"可用现金或单股仓位预算不足以买入{minimum}股并支付费用"])
    target = take_profit if _finite(take_profit) and take_profit > entry * 1.01 else None
    return {"allowed": True, "reasons": [], "entry_price": entry, "shares": shares, "amount": amount, "fee": fee,
            "stop_loss": stop, "take_profit": round(target, 2) if target else None}


def _completed_market_day(now=None):
    now = now or _now_cn()
    cutoff = now.date().isoformat() if now.strftime("%H:%M") >= "15:15" else (now.date() - timedelta(days=1)).isoformat()
    with db.connect() as conn:
        row = conn.execute("SELECT MAX(date) FROM daily WHERE date<=?", (cutoff,)).fetchone()
    return row[0] if row else None


def _account_risk(cfg, cash, remaining, *, account=None, equity_rows=None):
    """Informational account metrics and paper execution metadata; no algorithm gate."""
    equity = cash + sum(p["shares"] * px for p, px in remaining)
    acct = account if account is not None else db.paper_account_get(cfg["initial_cash"])
    rows = equity_rows if equity_rows is not None else db.paper_equity_load(limit=10000)
    today = _now_cn().date().isoformat()
    previous = [row for row in rows if row["day"] < today]
    day_base = float(previous[-1]["total_equity"]) if previous else float(acct["initial_cash"])
    peak = max([float(acct["initial_cash"]), equity] + [float(row["total_equity"]) for row in rows])
    valid = (_finite(cash) and cash >= 0 and _finite(equity) and equity > 0
             and all(_finite(px) and px > 0 and p["shares"] > 0 for p, px in remaining)
             and all(_finite(v) and v > 0 for v in [day_base, peak] + [r["total_equity"] for r in rows]))
    daily_loss = max(0, (1 - equity / day_base) * 100) if valid else None
    drawdown = max(0, (1 - equity / peak) * 100) if valid else None
    exposure = sum(p["shares"] * px for p, px in remaining) / equity * 100 if valid else None
    return {"locked": False, "reasons": [], "latched": False, "account_lock_enabled": False, "market_filter_enabled": bool(cfg.get("market_guard_enabled")),
            "fundamental_filter_enabled": False,
            "daily_loss_pct": round(daily_loss, 4) if valid else None, "drawdown_pct": round(drawdown, 4) if valid else None,
            "exposure_pct": round(exposure, 4) if valid else None,
            "version": EXECUTION_VERSION, "algorithm_enabled": False,
            "analysis_version": engine.LIVE_ANALYSIS_VERSION,
            "execution_mode": "paper", "broker_connected": False, "real_trading_locked": True,
            "near_limit_filter_enabled": False, "limit_up_mode": "paper_simulation",
            "limit_up_note": "按有效报价模拟撮合，滑点后价格不超过涨停价；模拟记录不代表实盘成交或排队结果"}


def _quote_conflicts(quote, last_ts, last_price):
    """Compare already validated provider timestamps, never request completion times."""
    stamp = quote["quote_ts"]
    return stamp < last_ts or (stamp == last_ts and quote["price"] != last_price)


def _buy_approval(item, quote, cfg, cash, remaining):
    """Verify server candidate, fresh quote and account budget for both order paths."""
    def denied(reason):
        return {"allowed": False, "reasons": [reason], "shares": 0}
    if not item:
        return denied("缺少服务端筛选的候选，请重新精选")
    error = _execution_quote_error(quote, _now_cn())
    if error:
        return denied(error)
    error = _board_entry_error(quote["price"], quote.get("limit_up"), quote.get("limit_down"), no_price_limit=quote.get("no_price_limit"))
    if error:
        return denied(error)
    if cfg.get("block_limit_up_buy"):
        ask_vol = quote.get("ask_vol")
        if is_limit_up(item["code"], str(quote.get("name") or item["name"]), quote.get("pctChg"),
                       price=quote["price"], limit_up_px=quote.get("limit_up"), trade_date=quote.get("date"),
                       no_price_limit=quote.get("no_price_limit"), prev_close=quote.get("prev_close")):
            return denied("已开启封板拒买：当前处于涨停价，实盘可能无法排单成交")
        if _finite(ask_vol) and float(ask_vol) <= 0:
            return denied("已开启封板拒买：盘口卖盘挂单量为 0，暂不模拟成交")
    if cfg.get("_budget_mode") != "tail":
        error = _check_vwap_pullback(quote, cfg)
        if error:
            return denied(error)
    quote_name = str(quote.get("name") or item["name"])
    if cfg.get("exclude_st", True) and (quote.get("is_st") is not False or "ST" in item["name"].upper()
                                        or "退" in quote_name or "ST" in quote_name.upper()):
        return denied("当前设置排除ST及退市整理标的")
    day = _completed_market_day()
    signal_day = item.get("signal_date")
    if signal_day == quote["date"] and item.get("analysis_mode") in ("intraday", "latest_close"):
        # Analysis covers a market scan; fills still require their own 15-second quote.
        error = _execution_quote_error({**quote, "quote_ts": item.get("signal_ts")}, _now_cn(), max_age_seconds=120)
        if error:
            return denied("候选分析已过期，请按最新行情重新精选")
        if _quote_conflicts(quote, item["signal_ts"], item.get("price")):
            return denied("成交报价早于信号或同一时刻价格冲突，请重新精选")
        if item.get("history_date") != day:
            return denied("盘中信号使用的历史日线尚未更新，请重新同步")
    elif signal_day != day:
        return denied("候选不是最新完整交易日信号")
    version = db._cache_version()
    if item.get("data_revision", version[2]) != version[2]:
        return denied("精选后行情或股票池已更新，请重新精选")
    with db.connect() as conn:
        if conn.execute("SELECT 1 FROM paper_trades WHERE code=? AND trade_date=? AND action='SELL' LIMIT 1",
                        (item["code"], quote["date"])).fetchone():
            return denied("该股今日已卖出，下一交易日再评估买入")
        row = conn.execute("SELECT close FROM daily WHERE code=? AND date=?", (item["code"], day)).fetchone()
    if not row or not _finite(row[0]) or row[0] <= 0:
        return denied("候选历史日线不完整")
    prev_close = quote.get("prev_close")
    if not _finite(prev_close) or abs(prev_close - row[0]) > .00501:
        return denied("实时昨收与信号收盘不一致，可能除权或数据未更新")
    sized = _size_buy(quote["price"], cfg, cash, remaining, item.get("stop_loss"), item.get("take_profit"),
                      quote["limit_up"], quote["limit_down"], code=item["code"], atr14=item.get("atr14"))
    sized["signal_date"] = signal_day
    if version != db._cache_version():
        return denied("买入核查期间行情版本改变，请重新精选")
    return sized


def _paper_session_error(now):
    hm = now.strftime("%H:%M")
    if now.weekday() >= 5 or not ("09:30" <= hm < "11:30" or "13:00" <= hm < "14:57"):
        return "当前不在连续竞价时段，模拟盘不记成交；可查看选股与持仓"
    return ""


def _execution_quote_error(quote, now, *, max_age_seconds=15):
    error = _paper_session_error(now)
    if error:
        return error
    if not quote or quote.get("source") != "腾讯行情":
        return "缺少实时行情，本地日线仅供估值，不用于模拟成交"
    if any(isinstance(quote.get(k), bool) or not isinstance(quote.get(k), (int, float))
           or not math.isfinite(quote[k]) for k in ("price", "pctChg")) or quote["price"] <= 0:
        return "实时行情价格或涨跌幅无效"
    try:
        raw_stamp = quote.get("quote_ts", "")
        if not isinstance(raw_stamp, str) or len(raw_stamp) != 14 or not raw_stamp.isascii() or not raw_stamp.isdigit():
            raise ValueError("Incomplete quote timestamp")
        stamp = datetime.strptime(raw_stamp, "%Y%m%d%H%M%S").replace(tzinfo=_CHINA_TZ)
    except (TypeError, ValueError):
        return "实时行情缺少有效时间戳"
    age = (now - stamp).total_seconds()
    if quote.get("date") != now.date().isoformat() or stamp.date() != now.date() or not 0 <= age <= max_age_seconds:
        return "实时行情过期或时间不匹配，暂停模拟成交"
    if _paper_session_error(stamp):
        return "报价不在连续竞价时段，暂停模拟成交"
    if not quote.get("tradable"):
        return "实时行情未确认当日有效交易，暂停模拟成交"
    return ""


def _partial_sell_shares(code, shares, ratio):
    """分批卖出股数，0 表示不能拆分：主板/创业板按 100 股；科创板每笔至少 200 股、可逐股递增，余股同样保留可单独卖出的数量。"""
    star = code.startswith(("sh.688", "sh.689"))
    minimum, step = (200, 1) if star else (100, 100)
    if shares < minimum * 2:
        return 0
    return max(minimum, min((shares - minimum) // step * step, int(shares * float(ratio) / 100 // step) * step))


_CORPORATE_ACTIONS = {}  # code -> (查询日期, 事件列表或 None, 失败后重试时刻)


def _load_corporate_actions(codes, today):
    """每只持仓每日查询一次分红送转；失败 5 分钟后重试。须在交易锁外调用。"""
    due = []
    for code in codes:
        day, events, retry_at = _CORPORATE_ACTIONS.get(code, ("", None, 0.))
        if day != today or events is None and time.monotonic() >= retry_at:
            due.append(code)

    def load(code):
        try:
            return code, sync.fetch_ex_dividends(code)
        except Exception:
            return code, None
    for code, events in (_PROFILE_IO_POOL.map(load, due) if len(due) > 1 else map(load, due)):
        _CORPORATE_ACTIONS[code] = (today, events, time.monotonic() + 300)


def _apply_corporate_actions(positions, today, *, desk_id=None):
    """返回说明列表；有变动时调用方需重新读取账户与持仓。"""
    notes = []
    for p in positions:
        day, events, _ = _CORPORATE_ACTIONS.get(p["code"], ("", None, 0.))
        for ex_date, cash, ratio in (events or []) if day == today else []:
            if p["buy_date"] < ex_date <= today:
                try:
                    note = db.apply_dividend(p["code"], ex_date, cash, ratio, desk_id=desk_id)
                except ValueError as exc:
                    note = f"{p['name']} 除权调整未完成：{exc}"
                if note:
                    notes.append(note)
    return notes


def _suspected_ex_gap(code, quote):
    """昨收与本地前收不一致且没有查到分红时，返回暂缓卖出的说明。"""
    reference, today = quote.get("prev_close"), quote["date"]
    if not _finite(reference) or reference <= 0:
        return ""
    day, events, _ = _CORPORATE_ACTIONS.get(code, ("", None, 0.))
    known = day == today and events is not None
    if known and any(event[0] == today for event in events):
        return ""  # 当日除权已查明，成本与止损位已同步换算。
    with db.connect() as conn:
        row = conn.execute("SELECT date,close FROM daily WHERE code=? AND date<? AND volume>0 ORDER BY date DESC LIMIT 1",
                           (code, today)).fetchone()
    if not row or not _finite(row[1]) or row[1] <= 0 or abs(reference - row[1]) / row[1] <= 0.015:
        return ""
    # 本地日线没有更新到前一交易日时，价差只说明数据陈旧，不能据此压住真实止损。
    if known and len(pd.bdate_range(row[0], today)) != 2:
        return ""
    return f"疑似除权除息（昨收 {reference:.2f} ≠ 前日收盘 {row[1]:.2f}），请核实复权"


def _held_quote_error(quote, now, check=None):
    """持仓估值可用性：盘中须为有效实时价，收盘后须为当日收盘价；停牌股按交易所确认的前收估值。"""
    if quote and quote.get("suspended") and quote.get("date") == now.date().isoformat() and _finite(quote.get("price")) and quote["price"] > 0:
        return ""
    if not _paper_session_error(now):
        return (check or _execution_quote_error)(quote, now)
    if now.strftime("%H:%M") >= "15:00" and quote and _finite(quote.get("price")) and quote["price"] > 0 \
            and _valuation_quote_status(quote, now)["quote_status"] == "closed":
        return ""
    return "缺少当日收盘报价"


def _valuation_quote_status(quote, now):
    """Describe the actual quote time; market breaks do not make an old tick live."""
    meta = {"quote_source": (quote or {}).get("source") or "持仓成本",
            "quote_ts": (quote or {}).get("quote_ts"), "quote_time": (quote or {}).get("date"),
            "quote_status": "cost", "quote_label": "成本估值", "quote_age_seconds": None}
    if not quote:
        return meta
    if quote.get("source") == "本地日线":
        try:
            day = datetime.strptime(quote.get("date"), "%Y-%m-%d").date()
            if day > now.date():
                raise ValueError("Future daily quote")
        except (TypeError, ValueError):
            return dict(meta, quote_status="invalid", quote_label="报价异常 · 成本估值")
        return dict(meta, quote_status="daily", quote_label="日线估值")
    try:
        raw = quote.get("quote_ts")
        if not isinstance(raw, str) or len(raw) != 14 or not raw.isascii() or not raw.isdigit():
            raise ValueError("Invalid quote timestamp")
        stamp = datetime.strptime(raw, "%Y%m%d%H%M%S").replace(tzinfo=_CHINA_TZ)
        age = (now - stamp).total_seconds()
        if quote.get("source") != "腾讯行情" or quote.get("date") != stamp.date().isoformat() or age < 0:
            raise ValueError("Inconsistent quote timestamp")
    except (TypeError, ValueError):
        return dict(meta, quote_status="invalid", quote_label="报价异常 · 成本估值")
    meta.update(quote_time=stamp.strftime("%Y-%m-%d %H:%M:%S"), quote_age_seconds=int(age))
    if quote.get("unavailable"):
        return dict(meta, quote_status="delayed", quote_label="更新中断 · 最近报价")
    hm, tick_hm = now.strftime("%H:%M"), stamp.strftime("%H:%M")
    same_day = stamp.date() == now.date()
    active = now.weekday() < 5 and ("09:15" <= hm < "11:30" or "13:00" <= hm < "15:00")
    if same_day and "11:30" <= hm < "13:00" and "11:29" <= tick_hm <= "11:30":
        status, label = "paused", "午间报价"
    elif same_day and hm >= "15:00" and tick_hm >= "15:00":
        status, label = "closed", "收盘报价"
    elif same_day and ("11:30" < tick_hm < "13:00" or hm >= "15:00" > tick_hm):
        status, label = "delayed", "报价待更新"
    elif same_day and 0 <= age <= 15:
        status, label = ("live", "实时") if active else ("snapshot", "时段外报价")
    else:
        status, label = "delayed", "报价待更新"
    return dict(meta, quote_status=status, quote_label=label)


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


def _tail_config_error(cfg):
    if type(cfg.get("tail_nextday_enabled", False)) is not bool:
        return "尾盘隔日策略开关必须为布尔值"
    strategies = cfg.get("tail_strategies", DEFAULT_CONFIG["tail_strategies"])
    if (not isinstance(strategies, list) or not strategies
            or any(not isinstance(s, str) or s not in engine.STRATEGIES for s in strategies)
            or len(set(strategies)) != len(strategies)):
        return "爱坤战法需至少选择一项有效选股策略"
    times = {key: cfg.get(key, DEFAULT_CONFIG[key]) for key in ("tail_buy_start", "tail_buy_end", "tail_exit_time")}
    if any(not isinstance(value, str) or not re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", value) for value in times.values()):
        return "策略时间必须是有效的 HH:MM 北京时间"
    if not "14:30" <= times["tail_buy_start"] < times["tail_buy_end"] <= "14:56":
        return "尾盘买入时间需满足 14:30 ≤ 开始 < 截止 ≤ 14:56，截止时刻不再买入"
    if not ("09:30" <= times["tail_exit_time"] < "11:30" or "13:00" <= times["tail_exit_time"] <= "14:56"):
        return "次日退出时间需在连续竞价时段内，最晚 14:56"
    for key, lo, hi, label in (("tail_profit_activate_pct", .1, 30., "冲高启动幅度"),
                               ("tail_profit_drawdown_pct", .1, 10., "峰值回落幅度")):
        value = cfg.get(key, DEFAULT_CONFIG[key])
        if not _finite(value) or not lo <= value <= hi:
            return f"{label}需为 {lo:g}%–{hi:g}% 之间的有效数值"
    slots = cfg.get("tail_reserve_slots", DEFAULT_CONFIG["tail_reserve_slots"])
    if isinstance(slots, bool) or not isinstance(slots, int) or not 0 <= slots <= 20:
        return "爱坤战法预留持仓名额需为 0–20 之间的整数"
    max_pos = cfg.get("max_positions")
    if isinstance(max_pos, int) and not isinstance(max_pos, bool) and slots > max_pos:
        return f"爱坤战法预留持仓名额不能超过账户最大持仓数（{max_pos} 只）"
    cash_pct = cfg.get("tail_reserve_cash_pct", DEFAULT_CONFIG["tail_reserve_cash_pct"])
    if not _finite(cash_pct) or not 0.0 <= float(cash_pct) <= 100.0:
        return "爱坤战法预留资金比例需为 0%–100% 之间的有效数值"
    return ""


def _mode_quota(cfg, cash, remaining, *, mode="ordinary", tail_enabled=None):
    """Compute mode-specific available slots and spendable cash under single-account reservation."""
    max_positions = max(1, int(cfg.get("max_positions", DEFAULT_CONFIG["max_positions"])))
    active = bool(cfg.get("tail_nextday_enabled")) if tail_enabled is None else bool(tail_enabled)
    raw_slots = cfg.get("tail_reserve_slots", DEFAULT_CONFIG["tail_reserve_slots"])
    raw_pct = cfg.get("tail_reserve_cash_pct", DEFAULT_CONFIG["tail_reserve_cash_pct"])
    reserve_slots = min(max(0, int(raw_slots)), max_positions) if active and isinstance(raw_slots, int) and not isinstance(raw_slots, bool) else 0
    reserve_pct = min(100.0, max(0.0, float(raw_pct))) if active and _finite(raw_pct) else 0.0

    tail_count = sum(1 for p, _ in remaining if p.get("exit_plan"))
    ord_count = len(remaining) - tail_count
    tail_mv = sum(p["shares"] * px for p, px in remaining if p.get("exit_plan"))
    ord_mv = sum(p["shares"] * px for p, px in remaining if not p.get("exit_plan"))
    equity = max(0.0, cash + tail_mv + ord_mv)

    total_free_slots = max(0, max_positions - len(remaining))
    unfilled_tail_slots = max(0, reserve_slots - tail_count) if reserve_slots > 0 else 0
    tail_target_cash = (equity * reserve_pct / 100.0) if reserve_pct > 0 and equity > 0 else 0.0
    locked_tail_cash_target = max(0.0, tail_target_cash - tail_mv) if reserve_pct > 0 else 0.0

    ord_slots_free = max(0, total_free_slots - unfilled_tail_slots)
    ord_cash = max(0.0, round(cash - locked_tail_cash_target, 2))

    # When a tail quota (>0) is active, Tail also respects its own slot/cash cap so neither side starves the other.
    tail_slots_free = min(total_free_slots, unfilled_tail_slots) if reserve_slots > 0 else total_free_slots
    tail_cash = min(cash, round(locked_tail_cash_target, 2)) if reserve_pct > 0 else round(cash, 2)

    slots_free, spendable_cash = (tail_slots_free, tail_cash) if mode == "tail" else (ord_slots_free, ord_cash)
    return {
        "active": active and (reserve_slots > 0 or reserve_pct > 0),
        "reserve_slots": reserve_slots,
        "reserve_cash_pct": round(reserve_pct, 2),
        "tail_target_cash": round(tail_target_cash, 2),
        "locked_tail_cash": round(min(cash, locked_tail_cash_target), 2),
        "locked_tail_cash_target": round(locked_tail_cash_target, 2),
        "ord_cash": ord_cash,
        "tail_cash": round(tail_cash, 2),
        "ord_slots_max": max(0, max_positions - reserve_slots),
        "tail_slots_max": reserve_slots if reserve_slots > 0 else max_positions,
        "ord_count": ord_count,
        "tail_count": tail_count,
        "ord_slots_free": ord_slots_free,
        "tail_slots_free": tail_slots_free,
        "slots_free": slots_free,
        "spendable_cash": spendable_cash,
        "equity": round(equity, 2),
    }


def _tail_buy_error(cfg, now, quote=None):
    if not cfg.get("tail_nextday_enabled"):
        return ""
    if _paper_session_error(now) or not cfg["tail_buy_start"] <= now.strftime("%H:%M") < cfg["tail_buy_end"]:
        return f"尾盘策略仅在 {cfg['tail_buy_start']}–{cfg['tail_buy_end']} 前新建仓"
    if quote is not None:
        error = _execution_quote_error(quote, now)
        if error:
            return error
        stamp = quote["quote_ts"][8:10] + ":" + quote["quote_ts"][10:12]
        if not cfg["tail_buy_start"] <= stamp < cfg["tail_buy_end"]:
            return "报价时间不在尾盘买入窗口内，不补记窗口外成交"
    return ""


def _new_tail_exit_plan(cfg):
    return json.dumps({"mode": TAIL_EXIT_MODE, "activate_pct": cfg["tail_profit_activate_pct"],
        "drawdown_pct": cfg["tail_profit_drawdown_pct"], "exit_time": cfg["tail_exit_time"],
        "first_exit_day": "", "peak": 0., "last_quote_ts": "", "last_price": 0.}, ensure_ascii=False, sort_keys=True)


def _tail_exit_signal(pos, quote, now):
    """Only observed, monotonic next-session quotes can form a peak; never use daily high."""
    error = _execution_quote_error(quote, now)
    if error:
        raise ValueError(error)
    try:
        plan = json.loads(pos["exit_plan"])
        if not isinstance(plan, dict) or plan.get("mode") != TAIL_EXIT_MODE:
            raise ValueError("unknown exit mode")
        error = _tail_config_error({"tail_profit_activate_pct": plan["activate_pct"],
            "tail_profit_drawdown_pct": plan["drawdown_pct"], "tail_exit_time": plan["exit_time"]})
        if error or not _finite(plan["peak"]) or plan["peak"] < 0 or not _finite(pos["cost_price"]) or pos["cost_price"] <= 0:
            raise ValueError(error or "invalid observed peak or entry")
        first = plan["first_exit_day"]
        if first:
            datetime.strptime(first, "%Y-%m-%d")
            if not pos["buy_date"] < first <= quote["date"]:
                raise ValueError("invalid exit day")
        last = plan["last_quote_ts"]
        if not isinstance(last, str) or not _finite(plan["last_price"]) or plan["last_price"] < 0:
            raise ValueError("invalid prior quote")
        if last:
            if len(last) != 14 or not last.isascii() or not last.isdigit() or plan["last_price"] <= 0:
                raise ValueError("invalid prior quote")
            datetime.strptime(last, "%Y%m%d%H%M%S")
    except (TypeError, KeyError, ValueError) as exc:
        raise ValueError("持仓退出计划无效，未执行自动卖出，请检查持仓") from exc
    if last and _quote_conflicts(quote, last, plan["last_price"]):
        raise ValueError("报价时间倒退或同时间戳价格冲突，本轮不更新峰值或成交")
    if quote["date"] <= pos["buy_date"]:
        return pos["exit_plan"], ""
    plan["first_exit_day"] = first or quote["date"]
    plan["peak"] = max(plan["peak"], quote["price"])
    plan["last_quote_ts"], plan["last_price"] = quote["quote_ts"], quote["price"]
    reason = ""
    if quote["date"] > plan["first_exit_day"] or (not first and _count_trade_days_between(pos["buy_date"], quote["date"], current_session=True) > 1):
        reason = "尾盘隔日：错过退出交易日，按恢复后的有效报价补执行退出"
    else:
        active = _pct_price(pos["cost_price"], plan["activate_pct"])
        pullback = _pct_price(plan["peak"], -plan["drawdown_pct"])
        if plan["peak"] >= active and quote["price"] <= pullback:
            reason = f"尾盘隔日：已观察峰值 {plan['peak']:.2f} 回落 {plan['drawdown_pct']:g}%"
        elif min(now.strftime("%H:%M"), quote["quote_ts"][8:10] + ":" + quote["quote_ts"][10:12]) >= plan["exit_time"]:
            reason = f"尾盘隔日：到达 {plan['exit_time']} 退出时间，按当前有效报价离场"
    return json.dumps(plan, ensure_ascii=False, sort_keys=True), reason


def _parse_buy_start_time(raw_val):
    """校验并规范化最早建仓时段（支持 9:45 自动补零为 09:45，空串表示不限）。"""
    s = str(raw_val if raw_val is not None else "").strip()
    if s == "":
        return "", ""
    m = re.fullmatch(r"(\d{1,2}):(\d{2})", s)
    if not m:
        return "", "最早建仓时段格式无效，请填写 09:30 至 14:50（如 09:45）或留空"
    hh, mm = int(m.group(1)), int(m.group(2))
    if not (0 <= hh <= 23 and 0 <= mm <= 59):
        return "", "最早建仓时段格式无效，请填写 09:30 至 14:50（如 09:45）或留空"
    hhmm = f"{hh:02d}:{mm:02d}"
    if not ("09:30" <= hhmm <= "14:50"):
        return "", "最早建仓时段需在 09:30 至 14:50 之间（或留空不限）"
    return hhmm, ""


def _intraday_elapsed_minutes(now_dt):
    """返回当日连续竞价已开盘分钟数（5..240），用于盘中量比按时段折算，避免上午拿半天量除以全天均量。"""
    mins = now_dt.hour * 60 + now_dt.minute
    if 9 * 60 + 30 <= mins <= 11 * 60 + 30:
        return max(5, mins - (9 * 60 + 30))
    if 11 * 60 + 30 < mins < 13 * 60:
        return 120
    if 13 * 60 <= mins < 15 * 60:
        return min(240, 120 + (mins - 13 * 60))
    return 240


def _normalize_config(raw):
    cfg = dict(DEFAULT_CONFIG)
    if not isinstance(raw, dict):
        return cfg
    if isinstance(raw.get("enabled"), bool):
        cfg["enabled"] = raw["enabled"]
    if isinstance(raw.get("tail_nextday_enabled"), bool):
        cfg["tail_nextday_enabled"] = raw["tail_nextday_enabled"]
    # Keep invalid persisted values visible to execution validation; never silently change a strategy.
    for key in cfg:
        if key.startswith("tail_") and key in raw:
            cfg[key] = raw[key]
    cfg["initial_cash"] = _clamp_float(raw.get("initial_cash"), cfg["initial_cash"], 10000.0, 1e8)
    cfg["max_positions"] = _clamp_int(raw.get("max_positions"), cfg["max_positions"], 1, 20)
    cfg["max_pos_pct"] = _clamp_float(raw.get("max_pos_pct"), cfg["max_pos_pct"], 5.0, 100.0)
    cfg["stop_loss_pct"] = _clamp_float(raw.get("stop_loss_pct"), cfg["stop_loss_pct"], 1.0, 30.0)
    cfg["trailing_activate_pct"] = _clamp_float(raw.get("trailing_activate_pct"), cfg["trailing_activate_pct"], 2.0, 100.0)
    cfg["trailing_drop_pct"] = _clamp_float(raw.get("trailing_drop_pct"), cfg["trailing_drop_pct"], 0.5, 20.0)
    cfg["max_hold_days"] = _clamp_int(raw.get("max_hold_days"), cfg["max_hold_days"], 0, 120)
    cfg["min_score"] = _clamp_int(raw.get("min_score"), cfg["min_score"], 0, 300)
    for bkey in (
        "use_drawing_filter", "exclude_st", "exclude_gem_star", "notify_enabled",
        "market_guard_enabled", "vwap_guard_enabled", "hot_sector_only",
        "atr_sizing_enabled", "partial_tp_enabled",
        "block_limit_up_buy", "strict_sector_guard", "apply_guards_to_tail",
    ):
        if isinstance(raw.get(bkey), bool):
            cfg[bkey] = raw[bkey]
    cfg["market_min_up_ratio"] = _clamp_float(raw.get("market_min_up_ratio"), cfg["market_min_up_ratio"], 0.0, 90.0)
    cfg["market_max_idx_drop"] = _clamp_float(raw.get("market_max_idx_drop"), cfg["market_max_idx_drop"], 0.0, 10.0)
    bst_norm, _ = _parse_buy_start_time(raw.get("buy_start_time") if "buy_start_time" in raw else cfg["buy_start_time"])
    cfg["buy_start_time"] = bst_norm
    cfg["max_chase_pct"] = _clamp_float(raw.get("max_chase_pct"), cfg["max_chase_pct"], 0.0, 20.0)
    cfg["max_per_industry"] = _clamp_int(raw.get("max_per_industry"), cfg["max_per_industry"], 0, 10)
    cfg["max_per_concept"] = _clamp_int(raw.get("max_per_concept"), cfg["max_per_concept"], 0, 10)
    cfg["loss_streak_limit"] = _clamp_int(raw.get("loss_streak_limit"), cfg["loss_streak_limit"], 0, 10)
    cfg["week_drawdown_limit"] = _clamp_float(raw.get("week_drawdown_limit"), cfg["week_drawdown_limit"], 0.0, 30.0)
    cfg["cooldown_days"] = _clamp_int(raw.get("cooldown_days"), cfg["cooldown_days"], 1, 5)
    cfg["max_intraday_pullback_pct"] = _clamp_float(raw.get("max_intraday_pullback_pct"), cfg["max_intraday_pullback_pct"], 0.0, 15.0)
    cfg["hot_sector_top_n"] = _clamp_int(raw.get("hot_sector_top_n"), cfg["hot_sector_top_n"], 5, 30)
    cfg["confirm_rounds"] = _clamp_int(raw.get("confirm_rounds"), cfg["confirm_rounds"], 1, 3)
    cfg["min_vol_ratio"] = _clamp_float(raw.get("min_vol_ratio"), cfg["min_vol_ratio"], 0.0, 5.0)
    cfg["atr_stop_mult"] = _clamp_float(raw.get("atr_stop_mult"), cfg["atr_stop_mult"], 0.5, 4.0)
    cfg["risk_per_trade_pct"] = _clamp_float(raw.get("risk_per_trade_pct"), cfg["risk_per_trade_pct"], 0.3, 5.0)
    cfg["partial_tp_pct"] = _clamp_float(raw.get("partial_tp_pct"), cfg["partial_tp_pct"], 1.0, 30.0)
    cfg["partial_tp_ratio"] = _clamp_float(raw.get("partial_tp_ratio"), cfg["partial_tp_ratio"], 20.0, 80.0)
    cfg["max_5d_gain_pct"] = _clamp_float(raw.get("max_5d_gain_pct"), cfg["max_5d_gain_pct"], 0.0, 80.0)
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
    if "notify_secret" in raw and isinstance(raw["notify_secret"], str):
        cfg["notify_secret"] = raw["notify_secret"].strip()[:128]
    return cfg


def get_config():
    raw = db._setting_get("paper_config", "")
    if not raw:
        return dict(DEFAULT_CONFIG)
    try:
        return _normalize_config(json.loads(raw))
    except Exception:
        logging.warning("paper_config 解析失败，已回退默认配置", exc_info=True)
        return dict(DEFAULT_CONFIG)


def save_config(patch):
    cur = get_config()
    if isinstance(patch, dict):
        merged = dict(cur)
        for k, v in patch.items():
            # 前端提交脱敏占位或空串时不覆盖已存 Token/Secret，显式传 clear_token/clear_secret=True 才清空
            if k in ("notify_token", "notify_secret") and isinstance(v, str) and (v == "" or v.startswith("••••")):
                continue
            merged[k] = v
        if patch.get("clear_token") is True:
            merged["notify_token"] = ""
        if patch.get("clear_secret") is True:
            merged["notify_secret"] = ""
        if ("max_positions" in patch and "tail_reserve_slots" not in patch
                and isinstance(merged.get("tail_reserve_slots"), int)
                and not isinstance(merged.get("tail_reserve_slots"), bool)):
            norm_max = _clamp_int(merged.get("max_positions"), cur["max_positions"], 1, 20)
            if merged["tail_reserve_slots"] > norm_max:
                merged["tail_reserve_slots"] = norm_max
        if "buy_start_time" in patch:
            _, bst_err = _parse_buy_start_time(patch.get("buy_start_time"))
            if bst_err:
                raise ValueError(bst_err)
        error = _tail_config_error(merged)
        if error:
            raise ValueError(error)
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
    sec = c.get("notify_secret") or ""
    c["has_notify_secret"] = bool(sec)
    c.pop("notify_secret", None)
    return c


# ==================== A 股撮合费用与涨跌停规则 ====================

def calc_buy_fee(amount, cfg):
    return db.trade_fee(amount, cfg, sell=False)


def calc_sell_fee(amount, cfg):
    return db.trade_fee(amount, cfg, sell=True)


def _at_limit(code, name, pct_chg, price, quoted_limit, trade_date, side, no_price_limit, prev_close):
    # A strategy's near-limit percentage is not evidence that a price limit was reached.
    if no_price_limit:
        return False
    if quoted_limit is not None:
        return bool(_finite(quoted_limit) and quoted_limit > 0 and _finite(price)
                    and abs(price - quoted_limit) <= .00501)
    if _finite(price) and price > 0 and _finite(prev_close) and prev_close > 0:
        # 最小涨跌停幅度为 ST 5%，远未触及 4.5% 时直接短路避免高频 Decimal 构造。
        if side > 0 and price < prev_close * 1.045:
            return False
        if side < 0 and price > prev_close * 0.955:
            return False
        ratio = side * sync._board_limit_ratio(code, name, trade_date)
        if abs(price - prev_close * (1 + ratio)) > .01001:
            return False
        return bool(abs(price - sync._price_limit(prev_close, ratio)) <= .00501)
    ratio = side * sync._board_limit_ratio(code, name, trade_date)
    return bool(_finite(pct_chg) and abs(float(pct_chg) - ratio * 100) <= .00501)


def is_limit_up(code, name, pct_chg, price=None, limit_up_px=None, trade_date=None, *, no_price_limit=False, prev_close=None):
    return _at_limit(code, name, pct_chg, price, limit_up_px, trade_date, 1, no_price_limit, prev_close)


def is_limit_down(code, name, pct_chg, price=None, limit_down_px=None, trade_date=None, *, no_price_limit=False, prev_close=None):
    return _at_limit(code, name, pct_chg, price, limit_down_px, trade_date, -1, no_price_limit, prev_close)


# ==================== 微信推送通道（PushPlus / Server酱 / 企微） ====================

def _notify_html(cfg):
    return str(cfg.get("notify_channel") or "pushplus").lower() == "pushplus"


def _notify_wrap(body):
    return ('<section data-klr-notice="1" style="font-family:-apple-system,BlinkMacSystemFont,Segoe UI,sans-serif;'
            'font-size:16px;line-height:1.65;color:#172033;background:#fff;padding:16px;'
            'border:1px solid #dce3ee;border-radius:14px;overflow-wrap:anywhere">' + body + '</section>')


def _notify_text(value, cfg):
    text = escape(str(value))
    return text if _notify_html(cfg) else re.sub(r"([\\`*_{}\[\]()#!|])", r"\\\1", text)


# Inline handlers travel with PushPlus HTML; other channels have a long-press fallback.
_NOTIFY_COPY = """var b=this,t=b.getAttribute('data-copy'),s=b.parentNode.nextElementSibling;
function ok(){s.textContent='已复制：'+t;}
function legacy(){var a=document.createElement('textarea'),f=document.activeElement;
a.value=t;a.readOnly=true;a.style.cssText='position:fixed;left:0;top:0;width:1px;height:1px;opacity:0;font-size:16px';
document.body.appendChild(a);try{a.focus();a.select();a.setSelectionRange(0,t.length);
if(document.execCommand('copy'))ok();else s.textContent='复制未成功，请长按名称或代码复制';}
catch(e){s.textContent='复制未成功，请长按名称或代码复制';}
finally{a.remove();if(f)f.focus({preventScroll:true});}}
if(navigator.clipboard&&window.isSecureContext){try{navigator.clipboard.writeText(t).then(ok,legacy);}
catch(e){legacy();}}else legacy();""".replace("\n", "")


def _notify_stock(name, code, cfg):
    """Keep names separate from copyable six-digit codes; never guess an invalid code."""
    match = re.fullmatch(r"(?:sh|sz|bj)\.([0-9]{6})", str(code))
    digits = match[1] if match else ""
    url = f"https://m.10jqka.com.cn/stockpage/hs_{digits}/" if digits else ""
    if not _notify_html(cfg):
        link = f" · [同花顺行情]({url})" if url else ""
        return f"**{_notify_text(name, cfg)}**（`{digits or _notify_text(code, cfg)}`）{link}\n\n> 长按名称或代码复制"
    buttons = []
    for label, value in (("名称", str(name)), ("代码", digits)):
        if not value:
            continue
        buttons.append(
            f'<button type="button" data-copy="{escape(value, quote=True)}" '
            f'aria-label="复制股票{label}：{escape(value, quote=True)}" onclick="{escape(_NOTIFY_COPY, quote=True)}" '
            'style="display:inline-block;min-height:44px;padding:8px;margin:0 8px 0 0;'
            'border:1px solid #cad5e5;border-radius:8px;background:#f3f6fb;color:#172033;'
            'max-width:100%;white-space:normal;overflow-wrap:anywhere;'
            f'font:inherit;font-size:20px;font-weight:700;cursor:pointer;touch-action:manipulation">{escape(value)}</button>'
        )
    link = (f'<a href="{url}" style="display:inline-block;min-height:44px;line-height:44px;'
            'color:#174ea6;font-weight:600">查看同花顺行情 →</a>') if url else ""
    return ('<div>' + ''.join(buttons) + '</div>'
            '<p role="status" aria-live="polite" style="margin:8px 0;color:#526078;font-size:14px">'
            '点击名称复制名称，点击代码复制代码；若不支持，请长按下方文字</p>'
            '<p style="margin:8px 0;font-size:14px;user-select:text;-webkit-user-select:text">'
            f'长按备用：{escape(str(name))} <code>{digits or escape(str(code))}</code></p>' + link)


def _notify_price(label, value, cfg):
    if not _notify_html(cfg):
        return f"## {label}：**{value:.2f} 元**"
    return (f'<p style="margin:12px 0 0;color:#526078">{escape(label)}</p>'
            '<h2 style="margin:0 0 12px;font-size:32px;line-height:1.35;font-weight:800;color:#b42318;'
            f'font-variant-numeric:tabular-nums"><strong>{value:.2f}</strong> <span style="font-size:16px">元</span></h2>')


def format_notify_test(cfg, now_str):
    """Exercise the actual copy/link card without inventing a live price or placing a trade."""
    stock = _notify_stock("平安银行", "sz.000001", cfg)
    if _notify_html(cfg):
        return _notify_wrap(f'<p><strong>连接正常</strong><br>时间：{escape(now_str)}</p>{stock}'
                            '<p>此卡片仅测试复制和行情链接，不含实时价格，不产生交易。</p>')
    return f'**连接正常**\n\n时间：{_notify_text(now_str, cfg)}\n\n{stock}\n\n此卡片仅测试复制和行情链接，不含实时价格，不产生交易。'


def _validate_wecom_url(url):
    try:
        parsed = urlparse(url)
    except ValueError:
        return False
    return (
        parsed.scheme == "https"
        and (parsed.hostname or "").lower() == "qyapi.weixin.qq.com"
        and parsed.port in (None, 443)
        and parsed.username is None
        and parsed.password is None
        and not parsed.fragment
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
    direct_proxies = {"http": None, "https": None, "all": None}
    try:
        if channel == "pushplus":
            resp = requests.post(
                "https://www.pushplus.plus/send",
                json={"token": token, "title": title[:80], "content": content,
                      "template": "html" if content.startswith('<section data-klr-notice="1"') else "markdown"},
                proxies=direct_proxies,
                timeout=10,
                allow_redirects=False,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("code") == 200:
                return True, "PushPlus 推送成功"
            return False, str(data.get("msg") or "PushPlus 返回失败")
        if channel == "serverchan":
            if not re.fullmatch(r"[A-Za-z0-9_-]{8,128}", token):
                return False, "Server酱 SendKey 格式无效"
            resp = requests.post(
                f"https://sctapi.ftqq.com/{token}.send",
                data={"title": title[:80], "desp": content},
                proxies=direct_proxies,
                timeout=10,
                allow_redirects=False,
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
                proxies=direct_proxies,
                timeout=10,
                allow_redirects=False,
            )
            resp.raise_for_status()
            data = resp.json()
            if data.get("errcode") == 0:
                return True, "企业微信推送成功"
            return False, str(data.get("errmsg") or "企业微信返回失败")
        if channel == "feishu":
            m = re.search(r"`([0-9]{6})`", str(content or ""))
            action_url = sync._stock_10jqka_url(m.group(1)) if m else ""
            return sync.send_feishu_webhook(
                title,
                content,
                {"webhook": token, "secret": str(c.get("notify_secret") or "").strip()},
                action_url=action_url,
            )
        return False, f"不支持的推送通道: {channel}"
    except Exception as exc:
        # Never echo exception strings that may contain the webhook URL or secret token.
        logging.warning("微信推送失败（channel=%s, error=%s）", channel, type(exc).__name__)
        return False, f"微信推送异常（{type(exc).__name__}），请检查网络与密钥配置"


# ==================== 画线结构评估（严格截断至 as_of_date，零未来函数） ====================

def _score_drawing_analysis(ana, n_bars, price, stop_loss_pct, out):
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
        divergences.append({"kind": volume_div, "i2": n_bars - 1})
    for div in divergences:
        kind = str(div.get("kind") or "").lower()
        idx_end = div.get("i2")
        if "bear" in kind or "顶" in str(div.get("label") or ""):
            if idx_end is None or idx_end >= n_bars - 6:
                out["reject"] = True
                out["reject_reason"] = "近期出现顶背离"
                return out
        elif "bull" in kind or "底" in str(div.get("label") or ""):
            if idx_end is None or idx_end >= n_bars - 8:
                out["score_delta"] += 9.0
                out["tags"].append("底背离共振")

    # 3. 通道检查：处于下降通道上轨压制 -> 避坑；上升通道 -> 加分
    ch = ana.get("channel")
    if isinstance(ch, dict):
        if ch.get("kind") == "down":
            upper_now = ch.get("high_end")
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
        if st == "向上突破":
            out["score_delta"] += 12.0
            out["tags"].append("箱体突破")
        elif st == "突破达标":
            out["score_delta"] += 3.0
            out["tags"].append("箱体达标")
        elif "破位" in st:
            out["score_delta"] -= 8.0
            out["tags"].append("箱体破位")
        bx_lo = bx.get("bot")
        if bx_lo and float(bx_lo) < price:
            nearest_sup = max(nearest_sup or 0.0, float(bx_lo))
            out["support"] = round(nearest_sup, 2)
        target_up = bx.get("target") if st == "向上突破" and not bx.get("reached") else None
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

    # 6. 缠论买卖点（signals 按 idx 升序，必须倒序优先评估最新信号）
    chan = ana.get("chan") or {}
    sigs = chan.get("signals") or []
    for sig in reversed(sigs[-3:]):
        s_idx = sig.get("idx")
        if s_idx is not None and s_idx < n_bars - 6:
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


def _evaluate_drawing_arrays(open_arr, high_arr, low_arr, close_arr, vol_arr, price, stop_loss_pct):
    """纯 NumPy 画线风控快路径（日期已升序，跳过 DataFrame 构建，与 _evaluate_drawing_context 等价）。"""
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
    if close_arr is None or len(close_arr) < 35 or price <= 0:
        out.update(reject=True, reject_reason="画线所需行情不足，未通过风控")
        return out
    try:
        ana = patterns.analyze_kline_arrays(open_arr, high_arr, low_arr, close_arr, vol_arr, interval="日线")
    except Exception:
        out.update(reject=True, reject_reason="画线计算失败，未通过风控")
        return out
    return _score_drawing_analysis(ana, ana.get("_n_bars", len(close_arr)), price, stop_loss_pct, out)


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
    return _score_drawing_analysis(ana, len(kdf), price, stop_loss_pct, out)


_ORIG_EVAL_DRAWING = _evaluate_drawing_context


def _can_use_fast_drawing():
    return (
        _evaluate_drawing_context is _ORIG_EVAL_DRAWING
        and patterns.analyze_kline is _ORIG_ANALYZE_KLINE
        and charts._resample_kline is _ORIG_RESAMPLE_KLINE
    )


# ==================== 3 层漏斗精选好票 ====================

def _calc_atr14(hi, lo, cl):
    """计算近 14 日平均真实波幅 ATR(14)，供动态止损与以损定仓使用。"""
    n = len(cl)
    if n < 2:
        return None
    start = max(1, n - 14)
    trs = []
    for i in range(start, n):
        h_v, l_v, pc = float(hi[i]), float(lo[i]), float(cl[i - 1])
        if _finite(h_v) and _finite(l_v) and _finite(pc) and h_v >= l_v > 0 and pc > 0:
            trs.append(max(h_v - l_v, abs(h_v - pc), abs(l_v - pc)))
    return round(sum(trs) / len(trs), 4) if trs else None


def _primary_industry(code):
    try:
        prof = db.stock_profile_get(code, max_age_days=30) or {}
        inds = [str(x).strip() for x in (prof.get("industries") or []) if str(x).strip()]
        return inds[0] if inds else ""
    except Exception:
        return ""


def _check_market_guard(cfg, market_context=None, idx_pct=None):
    """大盘/情绪弱势择时熔断：触发时暂停开新仓，仅执行止盈止损。"""
    if not cfg.get("market_guard_enabled"):
        return ""
    min_up = float(cfg.get("market_min_up_ratio", 30.0))
    max_drop = float(cfg.get("market_max_idx_drop", 1.2))
    reasons = []
    if isinstance(market_context, dict):
        up_c, dn_c = market_context.get("up_cnt"), market_context.get("down_cnt")
        if isinstance(up_c, int) and isinstance(dn_c, int) and (up_c + dn_c) > 0:
            up_pct = 100.0 * up_c / (up_c + dn_c)
            if min_up > 0 and up_pct < min_up:
                reasons.append(f"两市上涨占比 {up_pct:.1f}% < {min_up:g}%")
    if _finite(idx_pct) and max_drop > 0 and float(idx_pct) <= -max_drop:
        reasons.append(f"上证跌幅 {float(idx_pct):.2f}% 超过 -{max_drop:g}%")
    return f"大盘弱势停买（{'，'.join(reasons)}）" if reasons else ""


def _live_market_guard(cfg, context):
    if not cfg.get("market_guard_enabled"):
        return ""
    if cfg.get("market_min_up_ratio", 0) > 0:
        counts = [(context or {}).get(k) for k in ("up_cnt", "down_cnt")]
        if not all(type(n) is int and n >= 0 for n in counts) or not sum(counts):
            return "无法核验当日涨跌家数，暂停普通策略开仓"
    idx_pct = None
    if cfg.get("market_max_idx_drop", 0) > 0:
        try:
            iq = sync.fetch_index_quote("sh.000001") or {}
        except Exception:
            iq = {}
        now = _now_cn()
        stamp = sync._quote_stamp(iq.get("quote_ts"), now=now)
        if (iq.get("code") != "sh.000001" or iq.get("is_live") is not True
                or iq.get("date") != now.date().isoformat() or not _finite(iq.get("pctChg"))
                or sync._quote_time_status(stamp, iq.get("date"), now=now) != "live"):
            return "无法核验当日上证指数，暂停普通策略开仓"
        idx_pct = iq["pctChg"]
    return _check_market_guard(cfg, context, idx_pct)


def _check_account_cooldown(cfg, trades, equity_rows, today_s, *, known_days=None):
    """连亏/近5日回撤账户级冷静期：触发时暂停普通策略开新仓。"""
    streak_lim = int(cfg.get("loss_streak_limit", 0))
    dd_lim = float(cfg.get("week_drawdown_limit", 0.0))
    cd_days = max(1, int(cfg.get("cooldown_days", 1)))
    if streak_lim <= 0 and dd_lim <= 0:
        return ""
    if streak_lim > 0:
        sells = [t for t in trades if t.get("action") == "SELL" and t.get("pnl") is not None]
        sells.sort(key=lambda t: (t.get("trade_date") or "", t.get("trade_time") or "14:59:59", t.get("id") or 0))
        if len(sells) >= streak_lim:
            recent = sells[-streak_lim:]
            if all(float(t["pnl"]) < 0 for t in recent):
                last_loss_day = str(recent[-1].get("trade_date") or "")
                if last_loss_day:
                    elapsed = _count_trade_days_between(last_loss_day, today_s, known_days=known_days, current_session=True)
                    # Pause full subsequent trading days (cd_days=1 pauses the next trading day).
                    if elapsed <= cd_days:
                        return f"账户冷静期：连续 {streak_lim} 笔亏损（最近 {last_loss_day}），暂停开新仓 {cd_days} 个交易日"
    if dd_lim > 0 and equity_rows:
        recent_eq = [float(r["total_equity"]) for r in equity_rows[-5:] if _finite(r.get("total_equity")) and float(r["total_equity"]) > 0]
        if len(recent_eq) >= 2:
            peak5 = max(recent_eq)
            cur_eq = recent_eq[-1]
            dd5 = (peak5 - cur_eq) / peak5 * 100.0 if peak5 > 0 else 0.0
            if dd5 >= dd_lim:
                return f"账户冷静期：近5日回撤 {dd5:.2f}% ≥ {dd_lim:g}%，暂停开新仓"
    return ""


def _live_cooldown(cfg, today, cash, remaining, initial_cash, quotes=None):
    if not (cfg["loss_streak_limit"] or cfg["week_drawdown_limit"]):
        return ""
    trades = db.paper_trades_load(limit=60) if cfg["loss_streak_limit"] else []
    reason = _check_account_cooldown(cfg, trades, [], today)
    if reason or not cfg["week_drawdown_limit"]:
        return reason
    if quotes is not None and any(_execution_quote_error(quotes.get(p["code"]), _now_cn()) for p, _ in remaining):
        return "持仓报价待核验，无法计算账户回撤，暂停开新仓"
    # A sale can free the only slot before this cycle has written the new equity snapshot.
    rows = [r for r in db.paper_equity_load(limit=5) if r["day"] < today]
    if len(rows) < 4:
        rows.insert(0, {"total_equity": initial_cash})
    current = round(cash + sum(p["shares"] * px for p, px in remaining), 2)
    rows.append({"day": today, "total_equity": current})
    return _check_account_cooldown(cfg, [], rows, today)


def _check_vwap_pullback(quote, cfg):
    """Use the execution snapshot's cumulative yuan and shares, never another minute or day."""
    price, high = quote["price"], quote.get("high")
    if cfg.get("vwap_guard_enabled"):
        amount, volume, low = quote.get("amount"), quote.get("volume"), quote.get("low")
        if not all(_finite(x) and x > 0 for x in (amount, volume, low, high)):
            return "缺少有效成交量额或高低价，无法核验分时均价"
        avg = amount / volume
        tolerance = max(.02, price * .0005)
        if not low - tolerance <= avg <= high + tolerance:
            return "分时均价与当日价格范围不符，请核对成交量额"
        if price < avg:
            return f"现价 {price:.2f} 低于分时均价 {avg:.2f}"
    max_pb = float(cfg.get("max_intraday_pullback_pct", 0.0))
    if max_pb > 0:
        if not _finite(high) or high < price:
            return "缺少有效日内最高价，无法核验冲高回落"
        pb = (high - price) / high * 100.0
        if pb > max_pb:
            return f"日内冲高回落 {pb:.2f}% > {max_pb:g}%"
    return ""


def select_good_stocks(cfg=None, as_of_date=None, live=True, top_n=12):
    """3 层漏斗精选好票：多策略共振 -> 画线结构把关 -> 实时资金/主线加权。"""
    version = db._cache_version()
    result = _select_same_session(cfg, as_of_date, live, top_n, version)
    if version != db._cache_version():
        return {"date": result.get("date", ""), "items": [], "rejected": [], "stale": True,
                "summary": "精选期间行情或股票池已更新，请重新精选"}
    result["data_revision"] = version[2]
    for item in result["items"]:
        item["data_revision"] = version[2]
    return result


def _select_same_session(cfg, as_of_date, live, top_n, version):
    c = cfg or get_config()
    today = _now_cn().date().isoformat()
    if as_of_date and as_of_date > today:
        raise ValueError("精选日期不能晚于今天")
    if as_of_date and as_of_date < today:
        live = False
    db_rows, db_newest, db_rev = version
    newest = as_of_date if as_of_date and (live or as_of_date < today) else _completed_market_day()
    if not newest:
        return {"date": "", "items": [], "rejected": [], "summary": "本地暂无日线缓存，请先同步行情"}

    start_dt = (pd.Timestamp(newest) - pd.Timedelta(days=PICK_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
    strategies = [s for s in (c.get("strategies") or DEFAULT_STRATEGIES) if s in engine.STRATEGIES]
    if not strategies:
        strategies = list(DEFAULT_STRATEGIES)

    universe = db.cache_universe_load()
    if not universe:
        return {"date": newest, "items": [], "rejected": [], "summary": "本地暂无股票池缓存，请先同步行情"}

    # 实时精选时与本地缓存加载并发启动腾讯全市场快照与四项外部行情请求，彻底隐藏网络等待。
    live_futures = None
    f_snaps = None
    io_deadline = 0.0
    if live:
        io_deadline = time.monotonic() + 8.0
        f_snaps = _PICK_IO_POOL.submit(sync._fetch_tencent_snapshots, universe, timeout=3, attempts=1)
        live_futures = (
            _PICK_IO_POOL.submit(sync.fetch_hot_ranks, False),
            _PICK_IO_POOL.submit(sync.fetch_market_leaders, False, 5),
            _PICK_IO_POOL.submit(sync.fetch_market_flow, "industry", "net", False),
            _PICK_IO_POOL.submit(sync.fetch_market_flow, "stock", "net", False),
        )

    def _cancel_live_futures():
        for fut in (f_snaps, *(live_futures or ())):
            if fut is not None:
                fut.cancel()

    frames = engine.load_market_arrays(start_dt, _now_cn().date().isoformat() if live else newest, db_rows, db_newest, db_rev)
    if not frames:
        _cancel_live_futures()
        return {"date": newest, "items": [], "rejected": [], "summary": f"{newest} 区间暂无日线缓存"}

    live_snaps = {}
    if not live:
        # Use the actual latest session at/before the requested cutoff, also on weekends.
        newest = max(str(f[0][-1]) for f in frames.values() if len(f[0]))
    data_warnings = []
    analysis = {"mode": "historical", "date": newest, "history_date": newest, "source": "本地日线",
                "available": True, "generated_at": _now_cn().strftime("%Y-%m-%d %H:%M:%S"), "skipped": {},
                "notice": "已收盘日线分析"}
    if live:
        try:
            raw_snapshots = f_snaps.result(timeout=max(0., io_deadline - time.monotonic()))
        except Exception:
            f_snaps.cancel()
            raw_snapshots = {}
        history_day = sync._live_history_day(raw_snapshots, _now_cn())
        frames, live_snaps, analysis = engine.merge_live_market(
            {code: frames[code] for code, _ in universe if code in frames}, raw_snapshots, _now_cn(), history_day)
        newest = analysis["date"]
        universe = [(code, live_snaps.get(code, {}).get("name") or name) for code, name in universe]
        if analysis["skipped"]:
            data_warnings.append("已跳过：" + "；".join(f"{reason}{count}只" for reason, count in analysis["skipped"].items()))
        if not frames:
            _cancel_live_futures()
            return {"date": newest, "items": [], "rejected": [], "analysis": analysis, "data_warnings": data_warnings,
                    "summary": "未取得可用于最新分析的有效行情，已停止本次精选；可查看原因或同步历史数据后重试"}

    if live:
        st_by_code = {code: str(snap["isST"]) == "1" for code, snap in live_snaps.items()
                      if str(snap.get("isST")) in ("0", "1")}
    else:
        st_by_code = db.daily_st_flags(newest)
        used = sum(code in frames and str(frames[code][0][-1]) == newest for code, _ in universe)
        analysis.update(used=used, requested=len(universe))
        if used < len(universe):
            analysis["skipped"] = {"当日缺少日线": len(universe) - used}
    raw_df, _ = engine.screen(
        universe,
        frames,
        strategies,
        min_change=0.0,
        min_turn=0.5,
        max_turn=30.0,
        # Exclude old sessions before ranking RPS and before truncating the shortlist.
        window_start=newest, st_by_code=st_by_code,
        exclude_st=bool(c.get("exclude_st", True)),
        exclude_gem_star=bool(c.get("exclude_gem_star", False)),
        min_amount=float(c.get("min_amount_yi", 1.0)),
        last_bar_complete=analysis.get("mode") != "intraday",
        volume_fraction=analysis.get("volume_fraction", 1.0), cache_features=not live,
    )
    if raw_df is None or raw_df.empty:
        _cancel_live_futures()
        return {"date": newest, "items": [], "rejected": [], "analysis": analysis, "data_warnings": data_warnings,
                "summary": f"{newest} 最新分析暂无满足初筛条件的标的"}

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
            "amount_yi": (live_snaps[code]["amount"] / 1e8 if code in live_snaps else
                          float(frames[code][6][-1]) / 1e8 if _finite(frames[code][6][-1]) else 0.0),
            "strategies": [],
            "reasons": [],
        })
        ent["strategies"].append(str(r["策略"]))
        ent["reasons"].append(str(r["信号说明"]))

    cands = []
    for ent in grouped.values():
        hit_cnt = len(ent["strategies"])
        code = ent["code"]
        snap = live_snaps.get(code, {})
        rule_name = "ST" if st_by_code.get(code, "ST" in ent["name"].upper()) else ""
        closes = frames[code][4]
        prev = snap.get("prev_close") if snap else (float(closes[-2]) if len(closes) > 1 else None)
        if is_limit_up(code, rule_name, ent["pctChg"], price=snap.get("close", ent["close"]),
                       limit_up_px=snap.get("limit_up"), trade_date=newest,
                       no_price_limit=snap.get("no_price_limit"), prev_close=prev):
            continue
        components = _signal_components(hit_cnt, ent["pctChg"], ent["turn"], ent["amount_yi"])
        ent["score_components"] = components
        ent["base_score"] = sum(part["value"] for part in components)
        cands.append(ent)

    cands.sort(key=_pick_sort_key)
    shortlist = cands[:28]
    if not shortlist:
        _cancel_live_futures()
        return {"date": newest, "items": [], "rejected": [], "analysis": analysis, "data_warnings": data_warnings,
                "summary": f"{newest} 初筛标的均已涨停或不可买"}

    # 第三层：收取此前并发拉取的全站五大模块实时上下文（盘面监控 + 主线龙头 + 竞价选股 + 人气热榜）
    hot_dual = set()
    hot_single_top = set()
    leader_map = {}
    leader_sectors = []
    leader_hot_sectors = []
    inflow_sectors = []
    hot_sector_set = set()
    outflow_sectors = set()
    stock_inflow_map = {}
    stock_outflow_set = set()
    auction_map = {}
    market_context = None

    if live:
        # One shared deadline includes all providers. Executor context exit used to wait for timed-out jobs.
        def _result(future, label, require_current=False):
            try:
                result = future.result(timeout=max(0.0, io_deadline - time.monotonic()))
                if not result or isinstance(result, dict) and result.get("available") is False:
                    data_warnings.append(f"{label}数据暂不可用")
                    return {}
                if require_current and (not isinstance(result, dict) or result.get("available") is not True
                        or result.get("stale") is not False or result.get("trade_date") != newest):
                    data_warnings.append(f"{label}日期或数据状态未经核验，未计入积分")
                    return {}
                if isinstance(result, dict) and (result.get("stale") or
                        result.get("trade_date") and result["trade_date"] != newest):
                    data_warnings.append(f"{label}不是本次分析日的有效数据，未计入积分")
                    return {}
                return copy.deepcopy(result) or {}
            except Exception:
                future.cancel()
                data_warnings.append(f"{label}数据缺失或超时")
                return {}

        f_hot, f_ldr, f_mflow_ind, f_mflow_stk = live_futures

        try:
            hot = _result(f_hot, "人气热榜")
            current_hot = (hot.get("available") is True and hot.get("stale") is False
                           and hot.get("trade_date") == newest)
            if hot and not current_hot:
                data_warnings.append("人气热榜日期或报价未经核验，本轮不计入人气加分")
            if current_hot:
                def verified_hot(row):
                    return (isinstance(row, dict) and row.get("code")
                            and row.get("quote_date") == newest
                            and row.get("quote_status") in ("live", "snapshot"))

                hot_dual = {x["code"] for x in (hot.get("dual") or []) if verified_hot(x)}
                for k in ("ths", "em"):
                    for x in (hot.get(k) or [])[:30]:
                        if verified_hot(x):
                            hot_single_top.add(x["code"])
        except Exception:
            pass
        try:
            ldr = _result(f_ldr, "主线龙头")
            current_leaders = (ldr.get("complete") is True and ldr.get("trade_date") == _now_cn().date().isoformat())
            if ldr and not current_leaders:
                data_warnings.append("主线样本日期未对齐或不完整，本轮不计入主线加分")
            for lcode, info in ((ldr.get("leader_map") or {}) if current_leaders else {}).items():
                if isinstance(info, dict):
                    leader_map[lcode] = info.get("role") or "龙头"
            leader_sectors = [
                str(s.get("name") or s.get("sector") or "").strip()
                for s in (ldr.get("sectors") or [])
                if current_leaders and s.get("is_mainline") is True and s.get("quote_verified") is True and (s.get("name") or s.get("sector"))
            ][:6]
            leader_hot_sectors = [
                str(s.get("name") or s.get("sector") or "").strip()
                for s in (ldr.get("sectors") or [])
                if current_leaders and s.get("quote_verified") is True and (s.get("name") or s.get("sector"))
            ]
        except Exception:
            leader_hot_sectors = []
        try:
            mf_ind = _result(f_mflow_ind, "行业资金", require_current=True)
            if mf_ind:
                inflow_all = [str(x.get("name") or "").strip() for x in (mf_ind.get("inflow") or []) if x.get("name")]
                inflow_sectors = inflow_all[:10]
                hot_sec_top_n = int(c.get("hot_sector_top_n", 15))
                hot_sector_set = set(inflow_all[:hot_sec_top_n]) | set(
                    str(x.get("name") or "").strip()
                    for x in sorted((mf_ind.get("inflow") or []) + (mf_ind.get("outflow") or []),
                                    key=lambda r: float(r["pct_chg"]) if _finite(r.get("pct_chg")) else -math.inf, reverse=True)[:hot_sec_top_n]
                    if x.get("name") and _finite(x.get("pct_chg"))
                )
                outflow_sectors = {str(x.get("name") or "").strip() for x in (mf_ind.get("outflow") or [])[:5] if x.get("name")}
            if not hot_sector_set and leader_hot_sectors:
                hot_sector_set = set(leader_hot_sectors[:int(c.get("hot_sector_top_n", 15))])
            # 板块、涨跌家数、两市资金分别缓存；板块日期不能证明另外两项也有效。
            br = (mf_ind or {}).get("breadth")
            up_cnt = down_cnt = up_ratio = None
            if (isinstance(br, dict) and br.get("trade_date") == newest
                    and br.get("quote_status") in ("live", "snapshot")
                    and all(type(br.get(k)) is int and br[k] >= 0 for k in ("up", "down"))
                    and br["up"] + br["down"] > 0):
                up_cnt, down_cnt = br["up"], br["down"]
                up_ratio = up_cnt / (up_cnt + down_cnt)
            elif len(live_snaps) >= 2000:
                # 东财涨跌家数接口被拦截时，用已通过 merge_live_market 核验的全市场腾讯实时快照统计当日涨跌家数。
                snap_up = sum(1 for q in live_snaps.values() if q["close"] > q["prev_close"])
                snap_dn = sum(1 for q in live_snaps.values() if q["close"] < q["prev_close"])
                if snap_up + snap_dn > 0:
                    up_cnt, down_cnt = snap_up, snap_dn
                    up_ratio = up_cnt / (up_cnt + down_cnt)
                elif mf_ind:
                    data_warnings.append("两市涨跌家数未通过当日核验，未计入盘面情绪")
            elif mf_ind:
                data_warnings.append("两市涨跌家数未通过当日核验，未计入盘面情绪")
            flow = (mf_ind or {}).get("market_flow")
            latest = flow.get("latest") if isinstance(flow, dict) else None
            main_flow_yi = None
            if (isinstance(latest, dict) and latest.get("date") == newest
                    and flow.get("status") in ("available", "daily") and _finite(latest.get("main"))):
                main_flow_yi = latest["main"]
            elif mf_ind:
                data_warnings.append("两市主力资金未通过当日核验，未计入盘面情绪")
            if up_ratio is None and main_flow_yi is None:
                raise ValueError("缺少盘面数据，不生成情绪判断")
            if (up_ratio is not None and up_ratio >= 0.55) or (main_flow_yi is not None and main_flow_yi >= 50.0):
                regime, regime_tone, regime_delta = "偏强进攻", "up", 2.0
            elif up_ratio is not None and up_ratio < 0.35 and (main_flow_yi is None or main_flow_yi <= -120.0):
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
        except Exception as exc:
            logging.warning("获取大盘环境上下文失败：%s", exc)
            data_warnings.append("大盘环境上下文读取失败，相关择时判断暂不可用")
            market_context = None
        try:
            mf_stk = _result(f_mflow_stk, "个股资金", require_current=True)
            for x in (mf_stk.get("inflow") or [])[:80]:
                if x.get("code") and _finite(x.get("net_yi")) and x["net_yi"] > 0:
                    stock_inflow_map[x["code"]] = float(x["net_yi"])
            for x in (mf_stk.get("outflow") or [])[:50]:
                if x.get("code") and _finite(x.get("net_yi")) and x["net_yi"] < 0:
                    stock_outflow_set.add(x["code"])
        except Exception:
            pass
        try:
            # An arbitrary cached filter result or legacy row cannot establish auction evidence.
            if newest == today:
                auction_map = db.auction_verified_patterns(today, live_snaps)
            if market_context is not None:
                market_context["auction_cnt"] = len(auction_map)
        except Exception:
            data_warnings.append("竞价记录读取失败，未计入竞价加分")

    leader_sec_set = set(leader_sectors)
    inflow_sec_set = set(inflow_sectors)
    regime_delta = float((market_context or {}).get("regime_delta") or 0.0)

    picked = []
    rejected = []
    stop_loss_pct = float(c.get("stop_loss_pct", 5.0))
    use_draw = bool(c.get("use_drawing_filter", True))
    max_chase_pct = float(c.get("max_chase_pct", 0.0))
    max_5d_gain = float(c.get("max_5d_gain_pct", 0.0))
    min_vol_ratio = float(c.get("min_vol_ratio", 0.0))
    hot_sector_only = bool(c.get("hot_sector_only", False))
    try:
        profiles = db.stock_profiles_get([ent["code"] for ent in shortlist], max_age_days=30)
    except Exception:
        profiles = {}
    need_ind_prefetch = live and (hot_sector_only or int(c.get("max_per_industry", 0)) > 0)
    profile_futures = {}
    if need_ind_prefetch and shortlist:
        miss_ind_codes = []
        for ent_p in shortlist:
            p_c = profiles.get(ent_p["code"]) or {}
            if not (p_c.get("industries") or []):
                miss_ind_codes.append(ent_p["code"])
        if miss_ind_codes:
            profile_futures = {mc: _PROFILE_IO_POOL.submit(sync.fetch_stock_profile, mc) for mc in miss_ind_codes[:28]}
            p_dead = time.monotonic() + 2.0
            for code, pf in profile_futures.items():
                try:
                    profile = pf.result(timeout=max(0., p_dead - time.monotonic()))
                    if profile and profile.get("available") and profile.get("code") == code:
                        profiles[code] = profile
                except Exception:
                    pf.cancel()

    now_sel = _now_cn()
    sel_today = now_sel.date().isoformat()
    sel_hm = now_sel.strftime("%H:%M")
    intraday_vol_scale = (_intraday_elapsed_minutes(now_sel) / 240.0) if (live and "09:30" <= sel_hm < "15:00") else 1.0

    for ent in shortlist:
        code = ent["code"]
        signal_date = frames[code][0][-1]
        if signal_date != newest:
            rejected.append({"code": code, "name": ent["name"], "reason": f"行情仅更新至 {signal_date}，未通过时效检查"})
            continue
        price = ent["close"]
        pct = ent["pctChg"]
        snap = live_snaps.get(code)
        if live and snap and snap.get("close", 0) > 0:
            if snap.get("is_delisted"):
                continue
            price = float(snap["close"])
            pct = float(snap["pctChg"])

        # 当日追高上限 / 高位连涨 / 盘中时段折算量比 / 强势板块硬过滤
        dates_f, op_f, hi_f, lo_f, cl_f, vol_f, *_ = frames[code]
        atr14 = _calc_atr14(hi_f, lo_f, cl_f)
        vol_ratio = None
        if len(vol_f) >= 6:
            v5_win = vol_f[-6:-1]
            ma5_v = float(np.nanmean(v5_win)) if np.any(np.isfinite(v5_win)) else float("nan")
            cur_v = float(vol_f[-1])
            scale_v = intraday_vol_scale if signal_date == sel_today else 1.0
            expected_v = ma5_v * scale_v
            if _finite(expected_v) and expected_v > 0 and _finite(cur_v) and cur_v > 0:
                vol_ratio = cur_v / expected_v
        if max_chase_pct > 0 and _finite(pct) and pct > max_chase_pct:
            rejected.append({"code": code, "name": ent["name"], "reason": f"当日涨幅 {pct:.2f}% 超过追高上限 {max_chase_pct:g}%"})
            continue
        if max_5d_gain > 0 and len(cl_f) >= 6:
            base5 = float(cl_f[-6])
            if _finite(base5) and base5 > 0:
                g5 = (price / base5 - 1.0) * 100.0
                if g5 > max_5d_gain:
                    rejected.append({"code": code, "name": ent["name"], "reason": f"近5日累涨 {g5:.1f}% 超过高位上限 {max_5d_gain:g}%"})
                    continue
        if min_vol_ratio > 0 and vol_ratio is None:
            rejected.append({"code": code, "name": ent["name"], "reason": "缺少有效成交量，无法核验量比"})
            continue
        if min_vol_ratio > 0 and vol_ratio < min_vol_ratio:
            rejected.append({"code": code, "name": ent["name"], "reason": f"量比 {vol_ratio:.2f} 低于放量门槛 {min_vol_ratio:g}"})
            continue
        if live and hot_sector_only:
            if not hot_sector_set:
                rejected.append({"code": code, "name": ent["name"], "reason": "强势板块数据不可用，无法核验所属板块"})
                continue
            prof_chk = profiles.get(code) or {}
            inds_chk = [str(x).strip() for x in (prof_chk.get("industries") or []) if str(x).strip()]
            if not inds_chk or not any(ind in hot_sector_set for ind in inds_chk):
                sec_lbl = inds_chk[0] if inds_chk else "未知板块"
                rejected.append({"code": code, "name": ent["name"], "reason": f"所属板块（{sec_lbl}）未进入强势前{c.get('hot_sector_top_n', 15)}"})
                continue

        components = list(ent["score_components"])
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
            if _can_use_fast_drawing():
                di = _evaluate_drawing_arrays(op[-220:], hi[-220:], lo[-220:], cl[-220:], vol[-220:], price, stop_loss_pct)
            else:
                df_cut = pd.DataFrame({"date": dates[-220:], "open": op[-220:], "high": hi[-220:],
                                       "low": lo[-220:], "close": cl[-220:], "volume": vol[-220:]})
                di = _evaluate_drawing_context(df_cut, price, stop_loss_pct)
            if di["reject"]:
                rejected.append({"code": code, "name": ent["name"], "reason": di["reject_reason"]})
                continue
            components.append({"label": "画线结构", "value": di["score_delta"]})
            tags.extend(di["tags"])
            draw_info = di

        if live:
            components.append({"label": "盘面环境", "value": regime_delta})
            # 1. 竞价选股共振
            if code in auction_map:
                components.append({"label": "竞价共振", "value": 8.0})
                tags.append(f"竞价·{auction_map[code]}")
            # 2. 主线龙头 & 主线板块共振
            if code in leader_map:
                components.append({"label": "主线龙头", "value": 8.0})
                tags.append(f"主线{leader_map[code]}")
            # 3. 盘面监控：个股主力资金 + 行业板块资金流向 + 主线板块匹配
            if code in stock_inflow_map:
                net_yi = stock_inflow_map[code]
                components.append({"label": "个股资金流入前排", "value": 7.0})
                tags.append(f"主力+{net_yi:.1f}亿")
            elif code in stock_outflow_set:
                components.append({"label": "个股资金流出前排", "value": -8.0})
            try:
                prof = profiles.get(code) or {}
                inds = prof.get("industries") or []
                matched_in = next((ind for ind in inds if ind in inflow_sec_set), None)
                matched_ldr = next((ind for ind in inds if ind in leader_sec_set), None)
                matched_out = next((ind for ind in inds if ind in outflow_sectors), None)
                if matched_in:
                    components.append({"label": f"资金板块·{matched_in}", "value": 6.0})
                    tags.append(f"资金板块·{matched_in}")
                elif matched_out:
                    components.append({"label": f"流出板块·{matched_out}", "value": -5.0})
                if matched_ldr and code not in leader_map:
                    components.append({"label": f"主线板块·{matched_ldr}", "value": 5.0})
                    tags.append(f"主线板块·{matched_ldr}")
            except Exception:
                pass
            # 4. 人气热榜共振（双榜 + 单榜 Top30）
            if code in hot_dual:
                components.append({"label": "双榜人气", "value": 6.0})
                tags.append("双榜人气")
            elif code in hot_single_top:
                components.append({"label": "单榜人气Top30", "value": 3.0})
                tags.append("热榜Top30")
            # 5. 实时盘口主动买比
            if snap:
                ov, iv = snap.get("outer_vol"), snap.get("inner_vol")
                if _finite(ov) and _finite(iv) and ov >= 0 and iv >= 0 and ov + iv > 0:
                    abr = ov / (ov + iv)
                    if abr >= 0.58:
                        components.append({"label": "快照外盘占比≥58%", "value": 5.0})
                        tags.append(f"主买{abr * 100:.0f}%")

        final_score = round(sum(part["value"] for part in components), 4)
        q_date = (snap.get("date") if live and snap and snap.get("date") else None) or newest
        picked.append({
            "code": code,
            "name": ent["name"],
            "price": round(price, 2),
            "pctChg": round(pct, 2),
            "quote_date": q_date,
            "no_price_limit": snap.get("no_price_limit") if snap else None,
            "signal_date": signal_date,
            "signal_ts": snap.get("quote_ts") if snap else None,
            "history_date": analysis["history_date"],
            "analysis_mode": analysis["mode"],
            "quote_source": "腾讯行情" if snap and snap.get("date") == q_date else "本地日线",
            "quote_ts": snap.get("quote_ts") if snap else None,
            "turn": round(ent["turn"], 2) if ent["turn"] is not None else None,
            "amount_yi": ent["amount_yi"],
            "score": final_score,
            "score_components": components,
            "strategies": ent["strategies"],
            "strategy_main": ent["strategies"][0],
            "tags": tags[:5],
            "support": draw_info["support"],
            "resistance": draw_info["resistance"],
            "stop_loss": draw_info["stop_loss"],
            "take_profit": draw_info["take_profit"],
            "atr14": atr14,
            "vol_ratio": round(vol_ratio, 2) if vol_ratio is not None else None,
            "draw_note": draw_info["note"],
            "suggest_shares": 0,  # Determined from fresh account and quote data when an order is requested.
            "reason": "；".join(ent["reasons"][:2]),
        })

    picked.sort(key=_pick_sort_key)
    picked = picked[:top_n]
    missing_prof = []
    for rank, item in enumerate(picked, 1):
        item["rank"] = rank
        prof = profiles.get(item["code"])
        inds = [str(x).strip() for x in (prof or {}).get("industries") or [] if str(x).strip()]
        cons = [str(x).strip() for x in (prof or {}).get("concepts") or [] if str(x).strip()]
        item["industries"] = inds[:2]
        item["concepts"] = cons[:4]
        if live and not inds and not cons:
            missing_prof.append(item)
    if missing_prof:
        futs = {profile_futures.get(it["code"]) or _PROFILE_IO_POOL.submit(sync.fetch_stock_profile, it["code"]): it
                for it in missing_prof}
        deadline = time.monotonic() + 2.0
        for fut, it in futs.items():
            try:
                prof = fut.result(timeout=max(0., deadline - time.monotonic())) or {}
                if prof.get("available") and prof.get("code") == it["code"]:
                    it["industries"] = [str(x).strip() for x in prof.get("industries") or [] if str(x).strip()][:2]
                    it["concepts"] = [str(x).strip() for x in prof.get("concepts") or [] if str(x).strip()][:4]
            except Exception:
                fut.cancel()
    analysis["generated_at"] = _now_cn().strftime("%Y-%m-%d %H:%M:%S")
    return {
        "date": newest,
        "analysis": analysis,
        "updated_at": _now_cn().strftime("%H:%M:%S"),
        "market_context": market_context,
        "data_warnings": list(dict.fromkeys(data_warnings)),
        "score_version": "paper-rules-v2",
        "ranking_rule": PICK_RANKING_RULE,
        "items": picked,
        "rejected": rejected[:10],
        "summary": f"精选 {len(picked)} 只（技术形态剔除 {len(rejected)} 只）" + ("；部分外部数据未获取" if data_warnings else ""),
    }


# ==================== 绩效统计工具 ====================

def _trade_metrics(trades):
    sells = [t for t in trades if t.get("action") == "SELL" and t.get("pnl") is not None]
    wins = [t for t in sells if float(t["pnl"]) > 0]
    losses = [t for t in sells if float(t["pnl"]) < 0]
    win_rate = round(100.0 * len(wins) / len(sells), 1) if sells else None
    avg_win = sum(float(t["pnl"]) for t in wins) / len(wins) if wins else 0.0
    avg_loss = abs(sum(float(t["pnl"]) for t in losses) / len(losses)) if losses else 0.0
    profit_factor = round(avg_win / avg_loss, 2) if wins and avg_loss > 0 else None
    realized_pnl = round(sum(float(t["pnl"]) for t in sells), 2)
    total_fees = round(sum(float(t.get("fee") or 0.0) for t in trades), 2)

    # 分策略拆解（含胜率、均盈、均亏、盈亏比、均收益率）与模式分账（普通策略 vs 爱坤战法）
    by_strat = {}
    by_mode_map = {}
    for t in sells:
        sk = t.get("strategy") or "其他策略"
        mk = "爱坤战法" if "爱坤战法" in sk else "普通策略"
        pv = float(t["pnl"])
        pct_v = float(t.get("pnl_pct") or 0.0)
        for bucket_map, key_field, key_val in ((by_strat, "strategy", sk), (by_mode_map, "mode", mk)):
            b = bucket_map.setdefault(key_val, {key_field: key_val, "trades": 0, "wins": 0, "win_pnl": 0.0, "loss_pnl": 0.0, "losses": 0, "pnl": 0.0, "pct_sum": 0.0})
            b["trades"] += 1
            b["pnl"] += pv
            b["pct_sum"] += pct_v
            if pv > 0:
                b["wins"] += 1
                b["win_pnl"] += pv
            elif pv < 0:
                b["losses"] += 1
                b["loss_pnl"] += abs(pv)

    def _finish_buckets(bucket_map, key_field):
        rows = []
        for b in sorted(bucket_map.values(), key=lambda x: x["pnl"], reverse=True):
            s_avg_w = (b["win_pnl"] / b["wins"]) if b["wins"] else 0.0
            s_avg_l = (b["loss_pnl"] / b["losses"]) if b["losses"] else 0.0
            s_pf = round(s_avg_w / s_avg_l, 2) if b["wins"] and s_avg_l > 0 else None
            rows.append({
                key_field: b[key_field],
                "trades": b["trades"],
                "wins": b["wins"],
                "win_rate": round(100.0 * b["wins"] / b["trades"], 1),
                "avg_pnl_pct": round(b["pct_sum"] / b["trades"], 2),
                "avg_win": round(s_avg_w, 2),
                "avg_loss": round(s_avg_l, 2),
                "profit_factor": s_pf,
                "pnl": round(b["pnl"], 2),
            })
        return rows

    strat_rows = _finish_buckets(by_strat, "strategy")
    mode_rows = _finish_buckets(by_mode_map, "mode")

    return {
        "realized_pnl": realized_pnl,
        "total_fees": total_fees,
        "closed_trades": len(sells),
        "win_rate": win_rate,
        "profit_factor": profit_factor,
        "by_strategy": strat_rows,
        "by_mode": mode_rows,
    }


def _compute_metrics(initial_cash, total_equity, equity_rows, trades=None):
    total_ret = ((total_equity / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
    max_dd = 0.0
    peak = initial_cash
    for row in equity_rows:
        eq = float(row["total_equity"]) if row.get("total_equity") is not None else initial_cash
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)
    return {"initial_cash": round(initial_cash, 2), "total_equity": round(total_equity, 2),
            "total_return_pct": round(total_ret, 2), "max_drawdown_pct": round(max_dd, 2),
            **(_trade_metrics(trades) if trades is not None else {})}


def _known_trade_days(conn, start, end):
    # Jump between dates using idx_daily_date; DISTINCT would scan every stock row.
    return [row[0] for row in conn.execute(
        "WITH RECURSIVE sessions(day) AS ("
        " SELECT MIN(date) FROM daily WHERE date>? AND date<=?"
        " UNION ALL SELECT (SELECT MIN(date) FROM daily WHERE date>sessions.day AND date<=?)"
        " FROM sessions WHERE day IS NOT NULL"
        ") SELECT day FROM sessions WHERE day IS NOT NULL", (start, end, end))]


def _count_trade_days_between(buy_date, cur_date, *, known_days=None, current_session=False):
    if cur_date <= buy_date:
        return 0
    if known_days is None:
        with db.connect() as conn:
            known_days = _known_trade_days(conn, buy_date, cur_date)
    count = sum(buy_date < day <= cur_date for day in known_days)
    return count + int(current_session and cur_date not in known_days)


# ==================== 全自动模拟测试盘管理器 ====================

class PaperTradingManager:
    """管理实时模拟账户、持仓盯盘止盈止损、自动精选建仓与微信推送。"""

    def __init__(self):
        # ponytail: serialize the shared account; separate locks only with separate cash ledgers.
        self._closing_equity_day = ""
        self._bench_base = ("", None)
        self._bench_retry_at = 0.0
        self._buy_cycles = {}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._background_lock = threading.Lock()
        self._last_picks = None
        self._last_run_at = ""
        self._last_run_msg = "就绪"
        self._last_buy_day = ""
        self._last_tail_scan_at = -math.inf
        self._last_ordinary_cycle_at = -math.inf
        self._tail_runtime = {"last_run_at": "", "last_run_msg": "就绪"}
        self._confirm_streaks = {}
        self._last_tail_picks = None
        self._picks_lock = threading.Lock()
        self._picks_key = None
        self._picks_at = 0.0
        self._configuration_revision = 0
        self._valuation_lock = threading.Lock()
        self._valuation_cache = ((), 0.0, {})
        self._trade_metrics_cache = (None, {})
        self._last_equity_persist_at = 0.0
        self._last_equity_persist_day = ""

    def ensure_background(self):
        with self._background_lock:
            cfg = get_config()
            if (cfg.get("enabled") or cfg.get("tail_nextday_enabled")) and (self._thread is None or not self._thread.is_alive()):
                self._stop.clear()
                self._thread = threading.Thread(target=self._loop, name="paper-trader", daemon=True)
                self._thread.start()

    def wake(self):
        self.ensure_background()
        self._wake.set()

    def configure(self, patch):
        with self._lock:
            previous = get_config()
            switches = ("enabled", "tail_nextday_enabled")
            enabling = isinstance(patch, dict) and any(patch.get(key) is True for key in switches)
            merged = {**previous, **patch} if isinstance(patch, dict) else previous
            if (isinstance(patch, dict) and "max_positions" in patch and "tail_reserve_slots" not in patch
                    and isinstance(merged.get("tail_reserve_slots"), int)
                    and not isinstance(merged.get("tail_reserve_slots"), bool)):
                norm_max = _clamp_int(merged.get("max_positions"), previous["max_positions"], 1, 20)
                if merged["tail_reserve_slots"] > norm_max:
                    merged["tail_reserve_slots"] = norm_max
            if isinstance(patch, dict) and "buy_start_time" in patch:
                _, bst_err = _parse_buy_start_time(patch.get("buy_start_time"))
                if bst_err:
                    raise ValueError(bst_err)
            error = _tail_config_error(merged) if isinstance(patch, dict) else ""
            if error:
                raise ValueError(error)
            if enabling:
                # Do not report automatic persistence until the OS has accepted it.
                resident.set_enabled(True)
            try:
                cfg = save_config(patch)
            except Exception:
                if enabling:
                    try:
                        resident.set_enabled(any(previous.get(key) for key in switches))
                    except RuntimeError:
                        logging.exception("恢复后台常驻设置失败")
                raise
            db._setting_set("paper_picks_display", "")
            self._last_picks = self._picks_key = None
            self._last_tail_picks = None
            self._configuration_revision += 1
            self._confirm_streaks.clear()
            self._last_equity_persist_at = 0.0
            self._last_equity_persist_day = ""
            db._setting_set("paper_confirm_streaks", "")
            if (isinstance(patch, dict) and any(patch.get(key) is False for key in switches)
                    and not any(cfg.get(key) for key in switches)):
                # Pause trading before attempting OS changes, even if the OS is unavailable.
                import board_trader as _bt
                if not _bt.any_enabled():
                    resident.set_enabled(False)
            return cfg

    def reset_account(self, initial_cash=None):
        with self._lock:
            capital = get_config()["initial_cash"] if initial_cash is None else initial_cash
            capital = save_config({"initial_cash": capital})["initial_cash"]
            db.paper_account_reset(capital)
            self._closing_equity_day = ""
            db._setting_set("paper_picks_display", "")
            db._setting_set("paper_confirm_streaks", "")
            self._last_picks = self._picks_key = None
            self._last_tail_picks = None
            self._configuration_revision += 1
            self._confirm_streaks.clear()
            self._last_equity_persist_at = 0.0
            self._last_equity_persist_day = ""

    @staticmethod
    def _load_confirm_streaks(today_s):
        raw = db._setting_get("paper_confirm_streaks", "")
        if not raw:
            return {}
        try:
            data = json.loads(raw)
        except Exception:
            return {}
        if not isinstance(data, dict) or data.get("day") != today_s or not isinstance(data.get("items"), dict):
            return {}
        out = {}
        for code, pair in data["items"].items():
            if isinstance(code, str) and isinstance(pair, list) and len(pair) == 2 and isinstance(pair[0], str) and isinstance(pair[1], int):
                out[(today_s, code)] = (pair[0], pair[1])
        return out

    @staticmethod
    def _save_confirm_streaks(today_s, streaks):
        items = {code: [stamp, cnt] for (day, code), (stamp, cnt) in streaks.items() if day == today_s and cnt > 0}
        try:
            db._setting_set("paper_confirm_streaks", json.dumps({"day": today_s, "items": items}, ensure_ascii=False) if items else "")
        except Exception:
            pass

    def _buy_cycle(self, mode):
        try:
            self.run_cycle(manual=False, allow_buy=True, mode=mode)
        except Exception as exc:
            with self._lock:
                if mode == "tail":
                    self._tail_runtime = {"last_run_at": _now_cn().strftime("%H:%M:%S"), "last_run_msg": f"爱坤巡检异常：{exc}"}
                else:
                    self._last_run_msg = f"普通巡检异常：{exc}"
            logging.exception("%s 选股建仓失败，将在下一轮重试", mode)

    def _loop(self):
        while not self._stop.is_set():
            interval = 60.
            t_start = time.monotonic()
            try:
                cfg = get_config()
                if not (cfg.get("enabled") or cfg.get("tail_nextday_enabled")):
                    interval = 30.
                else:
                    now_dt = _now_cn()
                    hm = now_dt.strftime("%H:%M")
                    in_session = not _paper_session_error(now_dt)
                    if not in_session:
                        self.record_closing_equity()
                    else:
                        held = db.paper_positions_load()
                        has_ord_pos = any(not p.get("exit_plan") for p in held)
                        # 有持仓时 2 秒极速盯盘止盈止损（仅拉持仓股轻量报价），空仓维持原节奏省资源
                        if held:
                            interval = 2.0
                        elif cfg.get("tail_nextday_enabled"):
                            interval = 5.0
                        else:
                            interval = 60.0
                        for mode in ("tail", "ordinary"):
                            now_m = time.monotonic()
                            if mode == "tail":
                                if not cfg.get("tail_nextday_enabled"):
                                    continue
                                tail_cfg_err = _tail_config_error(cfg)
                                if tail_cfg_err:
                                    with self._lock:
                                        self._tail_runtime = {
                                            "last_run_at": now_dt.strftime("%H:%M:%S"),
                                            "last_run_msg": f"爱坤配置无效：{tail_cfg_err}",
                                        }
                                    continue
                                allow_buy = not _tail_buy_error(cfg, now_dt) and now_m - self._last_tail_scan_at >= 60
                                if allow_buy:
                                    # A failed/empty scan also consumes this minute's attempt.
                                    self._last_tail_scan_at = now_m
                            else:
                                if not cfg.get("enabled"):
                                    continue
                                buy_due = (now_m - self._last_ordinary_cycle_at) >= 60.0
                                if buy_due:
                                    self._last_ordinary_cycle_at = now_m
                                    allow_buy = hm >= "14:35" or (hm >= "09:40" and self._last_buy_day != now_dt.strftime("%Y-%m-%d"))
                                elif has_ord_pos:
                                    # 有持仓时每 2 秒仅执行轻量止盈止损盯盘，不触发全市场选股
                                    allow_buy = False
                                else:
                                    continue
                            try:
                                scanning = self._buy_cycles.get(mode)
                                if allow_buy and held and not (scanning and scanning.is_alive()):
                                    # 有持仓时选股在独立线程进行，本线程继续按 2 秒节奏盯止盈止损。
                                    self._buy_cycles[mode] = threading.Thread(
                                        target=self._buy_cycle, args=(mode,), name=f"paper-buy-{mode}", daemon=True)
                                    self._buy_cycles[mode].start()
                                else:
                                    self.run_cycle(manual=False, allow_buy=allow_buy and not held, mode=mode)
                            except Exception as exc:
                                with self._lock:
                                    if mode == "tail":
                                        self._tail_runtime = {"last_run_at": _now_cn().strftime("%H:%M:%S"), "last_run_msg": f"爱坤巡检异常：{exc}"}
                                    else:
                                        self._last_run_msg = f"普通巡检异常：{exc}"
                                logging.exception("%s 自动轮询失败，将在下一轮重试", mode)
            except Exception as exc:
                with self._lock:
                    self._last_run_msg = f"自动轮询异常：{exc}"
                logging.exception("自动轮询失败，将在下一轮重试")
            wait_sec = max(0.2, interval - (time.monotonic() - t_start))
            self._wake.wait(timeout=wait_sec)
            self._wake.clear()

    def _latest_prices_for(self, codes, live=True):
        """行情保留来源和时间戳；日线回退仅供估值，成交另行校验。"""
        out = {}
        if not codes:
            return out
        if live:
            try:
                snaps = sync._fetch_tencent_snapshots(codes, progress=None, timeout=3, attempts=1) or {}
                now = _now_cn()
                for c, sp in snaps.items():
                    if (isinstance(sp, dict) and c in codes and sp.get("code") == c
                            and all(_finite(sp.get(k)) for k in ("open", "high", "low", "close", "prev_close", "volume", "pctChg"))
                            and 0 < sp["low"] <= min(sp["open"], sp["close"]) <= max(sp["open"], sp["close"]) <= sp["high"]
                            and round(sp["close"], 2) == sp["close"]
                            and sync._snapshot_quote_metadata(sp, sp.get("date"), now)["quote_status"] in ("live", "snapshot", "stale")):
                        out[c] = {
                            "price": float(sp["close"]),
                            "low": sp["low"], "high": sp["high"],
                            "amount": sp.get("amount"), "volume": sp["volume"],
                            "pctChg": float(sp["pctChg"]),
                            "date": sp.get("date"),
                            "no_price_limit": sp.get("no_price_limit") is True,
                            "limit_up": None if sp.get("no_price_limit") else sp.get("limit_up"),
                            "limit_down": None if sp.get("no_price_limit") else sp.get("limit_down"),
                            "source": "腾讯行情",
                            "quote_ts": sp.get("quote_ts"),
                            "tradable": sp.get("status") not in ("D", "S", "U") and sp["volume"] > 0,
                            "suspended": sp.get("status") == "S",
                            "ask_vol": float(sp["ask_vol"]) if _finite(sp.get("ask_vol")) else None,
                            "best_ask": float(sp["best_ask"]) if _finite(sp.get("best_ask")) and float(sp["best_ask"]) > 0 else None,
                            "best_bid": sp.get("best_bid"),
                            "best_ask_shares": sp.get("best_ask_shares"),
                            "best_bid_shares": sp.get("best_bid_shares"),
                            "prev_close": sp.get("prev_close"),
                            "name": sp.get("name"),
                            "is_st": sp.get("isST") != "0",
                        }
                    elif (isinstance(sp, dict) and c in codes and sp.get("code") == c
                          and sp.get("status") == "S" and _finite(sp.get("prev_close")) and float(sp["prev_close"]) > 0):
                        px_s = round(float(sp["prev_close"]), 2)
                        out[c] = {
                            "price": px_s, "low": px_s, "high": px_s,
                            "amount": 0.0, "volume": 0.0, "pctChg": 0.0,
                            "date": sp.get("date"),
                            "no_price_limit": sp.get("no_price_limit") is True,
                            "limit_up": None if sp.get("no_price_limit") else sp.get("limit_up"),
                            "limit_down": None if sp.get("no_price_limit") else sp.get("limit_down"),
                            "source": "腾讯行情",
                            "quote_ts": sp.get("quote_ts"),
                            "tradable": False,
                            "suspended": True,
                            "ask_vol": 0.0,
                            "prev_close": px_s,
                            "name": sp.get("name"),
                            "is_st": sp.get("isST") != "0",
                        }
            except Exception as exc:
                logging.warning("批量获取模拟盘实时行情失败，回退本地日线：%s", exc)
        missing = [c for c in codes if c not in out]
        if missing:
            with db.connect(timeout=15) as conn:
                for c in missing:
                    row = conn.execute(
                        "SELECT date, close, pctChg FROM daily WHERE code=? ORDER BY date DESC LIMIT 1", (c,)
                    ).fetchone()
                    if row and _finite(row[1]) and row[1] > 0:
                        out[c] = {
                            "price": float(row[1]),
                            "pctChg": float(row[2]) if _finite(row[2]) else None,
                            "date": str(row[0]),
                            "limit_up": None,
                            "limit_down": None,
                            "no_price_limit": None,  # Not recorded in the local daily schema.
                            "source": "本地日线",
                            "quote_ts": None,
                            "tradable": False,
                        }
        return out

    def _dispatch_notify_async(self, title, body, cfg):
        if not cfg.get("notify_enabled") or not cfg.get("notify_token"):
            return
        threading.Thread(
            target=send_wechat_notify, args=(title, body, dict(cfg)), name="paper-notify", daemon=True
        ).start()

    @staticmethod
    def _format_buy_item_md(name, code, exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, score=None, index=None, exit_plan=""):
        """格式化单只买入标的的券商条件单照抄卡片（支持单发与多只合并发）。"""
        limit_px = round(exec_px * 1.005, 2)
        tail = json.loads(exit_plan) if exit_plan else None
        act_pct = float(tail["activate_pct"] if tail else cfg.get("trailing_activate_pct", 8.0))
        drop_pct = float(tail["drawdown_pct"] if tail else cfg.get("trailing_drop_pct", 2.5))
        trail_trig = round(exec_px * (1.0 + act_pct / 100.0), 2)
        sl_pct = ((sl / exec_px) - 1.0) * 100.0 if exec_px > 0 else -float(cfg.get("stop_loss_pct", 5.0))
        prefix = f"{index}. " if index is not None else ""
        sc_txt = f" · 评分 {int(score)}" if score is not None else ""
        tp_txt = (f" ｜ 下一可卖交易日 {tail['exit_time']} 未触发也按有效报价退出；不保证卖在最高点" if tail
                  else f" ｜ 阻力止盈 **`{tp:.2f}`**" if tp else "")
        stock = _notify_stock(name, code, cfg)
        price = _notify_price("买入参考", exec_px, cfg)
        strategy, reason = _notify_text(strategy, cfg), _notify_text(reason, cfg)
        if _notify_html(cfg):
            tp_html = (f" ｜ 下一可卖交易日 <strong>{tail['exit_time']}</strong> 未触发也按有效报价退出；不保证卖在最高点" if tail
                       else f" ｜ 阻力止盈 <strong>{tp:.2f}</strong>" if tp else "")
            return _notify_wrap(
                f'<p style="margin:0 0 8px;font-weight:700">{prefix}买入参考{sc_txt}</p>{stock}{price}'
                f'<p>限价 ≤ <strong>{limit_px:.2f}</strong> 元 ｜ <strong>{shares}</strong> 股<br>'
                f'{amt:,.2f} 元 / 约 {pos_pct:.1f}% 仓</p>'
                f'<p>策略依据：{strategy} · {reason}</p>'
                f'<p>止损条件单：跌破 <strong>{sl:.2f}</strong>（{sl_pct:.1f}%）卖出</p>'
                f'<p>回落止盈单：涨超 <strong>{trail_trig:.2f}</strong>（+{act_pct:g}%）'
                f'回落 <strong>{drop_pct:.1f}%</strong> 卖出{tp_html}</p>'
            )
        return (
            f"{prefix}{stock}{sc_txt}\n\n{price}\n\n"
            f"- 限价：`≤ {limit_px:.2f}` ｜ `{shares}` 股（{amt:,.2f} 元 / 约 {pos_pct:.1f}% 仓）\n"
            f"- 策略依据：{strategy} · {reason}\n"
            f"- 止损条件单：跌破 **`{sl:.2f}`**（{sl_pct:.1f}%）卖出\n"
            f"- 回落止盈单：涨超 **`{trail_trig:.2f}`**（+{act_pct:g}%）回落 **`{drop_pct:.1f}%`** 卖出{tp_txt}"
        )

    @staticmethod
    def _format_buy_wechat_md(exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, name="", code="", score=None):
        """单笔手动买入微信通知正文。"""
        body = PaperTradingManager._format_buy_item_md(
            name or "标的", code or "", exec_px, shares, amt, fee, pos_pct, strategy, sl, tp, cfg, reason, score=score
        )
        if _notify_html(cfg):
            return _notify_wrap(body + '<p>券商条件单提示：止损委托价选<strong>买三/买五价或市价最优五档</strong>，'
                                '监控时段 09:30–14:57，有效期 20~30 天。</p>')
        return (
            f"{body}\n\n"
            f"> 券商条件单提示：止损委托价选**买三/买五价或市价最优五档**，监控时段 `09:30-14:57`，有效期 20~30 天。"
        )

    @staticmethod
    def _format_sell_wechat_md(item, cfg):
        stock = _notify_stock(item["name"], item["code"], cfg)
        price = _notify_price("卖出参考", item["price"], cfg)
        reason = _notify_text(item["reason"], cfg)
        pnl = f'{item["pnl"]:+,.2f} 元（{item["pnl_pct"]:+.2f}%）'
        strategy = _notify_text(item.get("strategy", ""), cfg)
        qty_txt = ""
        if item.get("shares"):
            if item.get("remain_shares"):
                sl_part = f'，新保本止损 {float(item["new_stop_loss"]):.2f} 元' if item.get("new_stop_loss") else ""
                qty_txt = f'{item["shares"]} 股（分批减仓，余 {item["remain_shares"]} 股{sl_part}）'
            else:
                qty_txt = f'{item["shares"]} 股（全仓清仓）'
        if _notify_html(cfg):
            extra = f'<p>卖出数量：<strong>{qty_txt}</strong></p>' if qty_txt else ""
            extra += f'<p>佣金印花税：{item["fee"]:.2f} 元</p>' if "fee" in item else ""
            extra += f'<p>原策略：{strategy}</p>' if strategy else ""
            return _notify_wrap(f'{stock}{price}<p>成本：<strong>{item["cost"]:.2f}</strong> 元</p>'
                                f'<p>净盈亏：<strong>{pnl}</strong></p>{extra}<p>卖出原因：{reason}</p>')
        extra = f'\n- 卖出数量：**{qty_txt}**' if qty_txt else ""
        extra += f'\n- 佣金印花税：{item["fee"]:.2f} 元' if "fee" in item else ""
        extra += f'\n- 原策略：{strategy}' if strategy else ""
        return (f'{stock}\n\n{price}\n\n- 成本：`{item["cost"]:.2f}` 元\n'
                f'- 净盈亏：**{pnl}**{extra}\n- 卖出原因：{reason}')

    @staticmethod
    def _format_cycle_wechat_md(bought_items, sold_items, total_eq, ret_pct, cash, pos_pct, cfg, now_str):
        """将本轮全部买入/卖出合并为一条结构清晰、不刷屏的微信交易指令卡。"""
        parts = []
        if _notify_html(cfg):
            summary = (f'总资产：<strong>{total_eq:,.2f}</strong> 元（{ret_pct:+.2f}%）<br>仓位：{pos_pct:.1f}%'
                       if total_eq is not None else "持仓估值待核验")
            parts.append(f'<p>时间：{escape(now_str)}<br>{summary} ｜ 可用现金：{cash:,.2f} 元</p>')
            if sold_items:
                parts.append('<h2 style="font-size:20px">本轮卖出明细</h2>')
                parts.extend(PaperTradingManager._format_sell_wechat_md(s, cfg) for s in sold_items)
            if bought_items:
                parts.append('<h2 style="font-size:20px">本轮精选买入 · 券商条件单照抄</h2>')
                parts.extend(PaperTradingManager._format_buy_item_md(
                    b["name"], b["code"], b["price"], b["shares"], b["amount"], b["fee"],
                    b["pos_pct"], b["strategy"], b["sl"], b["tp"], cfg, b["reason"],
                    score=b.get("score"), index=idx, exit_plan=b.get("exit_plan", ""),
                ) for idx, b in enumerate(bought_items, 1))
                parts.append('<p>券商条件单提示：止损委托价选<strong>买三/买五价或市价最优五档</strong>，'
                             '监控时段 09:30–14:57，有效期 20~30 天。</p>')
            return _notify_wrap(''.join(parts))
        summary = (f"**总资产**：`{total_eq:,.2f}` 元（**{ret_pct:+.2f}%**）\n**仓位**：{pos_pct:.1f}%"
                   if total_eq is not None else "持仓估值待核验")
        parts.append(f"**时间**：{now_str} ｜ {summary} ｜ **可用现金**：`{cash:,.2f}` 元")
        if sold_items:
            lines = ["### 📤 本轮卖出明细"]
            for idx, s in enumerate(sold_items, 1):
                lines.append(f'{idx}. ' + PaperTradingManager._format_sell_wechat_md(s, cfg))
            parts.append("\n".join(lines))
        if bought_items:
            lines = ["### 📥 本轮精选买入 · 券商条件单照抄"]
            for idx, b in enumerate(bought_items, 1):
                lines.append(PaperTradingManager._format_buy_item_md(
                    b["name"], b["code"], b["price"], b["shares"], b["amount"], b["fee"],
                    b["pos_pct"], b["strategy"], b["sl"], b["tp"], cfg, b["reason"],
                    score=b.get("score"), index=idx, exit_plan=b.get("exit_plan", ""),
                ))
            lines.append("> 券商条件单提示：止损委托价选**买三/买五价或市价最优五档**，监控时段 `09:30-14:57`，有效期 20~30 天。")
            parts.append("\n\n".join(lines))
        return "\n\n---\n\n".join(parts)

    def _publish_picks(self, result, cfg):
        self._last_picks = result
        if not result.get("stale") and (result.get("analysis") or {}).get("available") is True:
            db._setting_set("paper_picks_display", json.dumps(result, ensure_ascii=False, allow_nan=False))
            paper_model.observe(result, cfg)

    def get_display_picks(self):
        """Saved candidates are for display only; execution still requires refresh_picks."""
        current = self._last_picks
        if current and not current.get("stale") and (current.get("analysis") or {}).get("available") is True:
            return current
        try:
            saved = json.loads(db._setting_get("paper_picks_display", "") or "null")
        except (ValueError, TypeError):
            saved = None
        if isinstance(saved, dict) and isinstance(saved.get("items"), list) and (saved.get("analysis") or {}).get("available") is True:
            return dict(saved, display_only=True, refresh_error=(current or {}).get("summary", ""))
        return current

    def refresh_picks(self, live=True, force=False):
        with self._picks_lock:
            with self._lock:
                configuration_revision = self._configuration_revision
                cfg = get_config()
                acct = db.paper_account_get(cfg["initial_cash"])
                key = (str(db.CACHE_DB.resolve()), live, _now_cn().date().isoformat(), db._cache_version(), json.dumps(cfg, sort_keys=True), acct["cash"],
                       tuple((p["code"], p["shares"], p["cost_price"]) for p in db.paper_positions_load()))
                if not force and self._last_picks is not None and self._picks_key == key and time.monotonic() - self._picks_at < 30:
                    return self._last_picks
            res = select_good_stocks(cfg=cfg, live=live, top_n=12)
            with self._lock:
                if configuration_revision != self._configuration_revision:
                    return dict(res, items=[], rejected=[], stale=True,
                                summary="精选期间交易设置或账户已改变，请重新精选")
                if res.get("stale") or key[3] != db._cache_version():
                    self._last_picks = self._picks_key = None
                    return dict(res, items=[], rejected=[], stale=True, summary="精选期间行情或股票池已更新，请重新精选")
                self._publish_picks(res, cfg)
                self._picks_key = key
                self._picks_at = time.monotonic()
            return res

    def record_closing_equity(self):
        """收盘后用当日收盘价覆盖盘中净值，每日成功一次。"""
        now = _now_cn()
        today = now.date().isoformat()
        if self._closing_equity_day == today or now.weekday() >= 5 or now.strftime("%H:%M") < "15:01":
            return False
        index = sync.fetch_index_quote("sh.000001") or {}
        if index.get("date") != today:
            return False  # 工作日休市不新增净值。
        codes = [p["code"] for p in db.paper_positions_load()]
        _load_corporate_actions(codes, today)
        with self._lock:
            initial = get_config()["initial_cash"]
            _apply_corporate_actions(db.paper_positions_load(), today)
            acct, positions = db.paper_account_get(initial), db.paper_positions_load()
            quotes = self._latest_prices_for([p["code"] for p in positions], live=True)
            pairs = [(p, (quotes.get(p["code"]) or {}).get("price")) for p in positions]
            if self._record_equity_snapshot(acct["cash"], pairs, acct["initial_cash"], today, quotes):
                self._closing_equity_day = today
                return True
        return False

    def _record_equity_snapshot(self, cash, pos_px_pairs, initial_cash, eq_day, quotes):
        now = _now_cn()
        if eq_day != now.date().isoformat() or any(
                _held_quote_error(quotes.get(p["code"]), now)
                or not _finite(px) or px != quotes[p["code"]]["price"] for p, px in pos_px_pairs):
            return False
        mv = round(sum(p["shares"] * px for p, px in pos_px_pairs), 2)
        total_eq = round(cash + mv, 2)
        ret_pct = ((total_eq / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
        bench_px = None
        try:
            idx_q = sync.fetch_index_quote("sh.000001")
            if idx_q and idx_q.get("date") == eq_day and _finite(idx_q.get("price")) and idx_q["price"] > 0:
                bench_px = float(idx_q["price"])
        except Exception:
            bench_px = None
        db.paper_equity_upsert(eq_day, cash, mv, total_eq, ret_pct, len(pos_px_pairs), bench_px)
        return True

    def manual_buy(self, code, name="", strategy="精选好票", reason="", stop_loss=None, take_profit=None, score=None, draw_note=""):
        """Resolve client code to a server candidate and verify quote/cash before paper execution."""
        error = _paper_session_error(_now_cn())
        if error:
            return False, error
        with self._lock:
            configuration_revision = self._configuration_revision
        picks = self.refresh_picks(live=True)
        if picks.get("stale"):
            return False, picks["summary"]
        item = next((it for it in picks.get("items", []) if it["code"] == code), None)
        with self._lock:
            if configuration_revision != self._configuration_revision:
                return False, "精选期间交易设置或账户已改变，请重新精选后买入"
            error = _paper_session_error(_now_cn())
            if error:
                return False, error
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            if any(p["code"] == code for p in positions):
                return False, f"{name or code} 已在持仓中"
            if len(positions) >= int(cfg["max_positions"]):
                return False, f"已达最大持仓数上限（{cfg['max_positions']} 只）"

            error = _live_market_guard(cfg, picks.get("market_context"))
            if error:
                return False, error
            need_codes = list(dict.fromkeys([code] + [p["code"] for p in positions]))
            quotes = self._latest_prices_for(need_codes, live=True)
            q = quotes.get(code)
            error = _execution_quote_error(q, _now_cn())
            if error:
                return False, error
            for p in positions:
                error = _execution_quote_error(quotes.get(p["code"]), _now_cn())
                if error:
                    return False, f"持仓{p['name']}估值未通过：{error}"
            pairs = [(p, quotes[p["code"]]["price"]) for p in positions]
            error = _live_cooldown(cfg, q["date"], acct["cash"], pairs, acct["initial_cash"])
            if error:
                return False, error
            quota = _mode_quota(cfg, acct["cash"], pairs, mode="ordinary")
            if quota["slots_free"] <= 0:
                return False, f"已为爱坤战法预留 {quota['reserve_slots']} 个仓位名额（当前普通持仓上限 {quota['ord_slots_max']} 只），可在爱坤战法中调整预留"
            buy_cfg = {**cfg, "_spendable_cash": quota["spendable_cash"], "_budget_mode": "ordinary"}
            plan = _buy_approval(item, q, buy_cfg, acct["cash"], pairs)
            if not plan["allowed"]:
                return False, "；".join(plan["reasons"])
            name, strategy, score = item["name"], item["strategy_main"], item["score"]
            exec_px, shares, amt, fee = plan["entry_price"], plan["shares"], plan["amount"], plan["fee"]
            total_eq = acct["cash"] + sum(p["shares"] * px for p, px in pairs)
            new_cash = round(acct["cash"] - amt - fee, 2)
            now_dt = _now_cn()
            error = _execution_quote_error(q, now_dt)
            if error:
                return False, error
            trade_day = q["date"] or now_dt.strftime("%Y-%m-%d")
            sl, tp = plan["stop_loss"], plan["take_profit"]
            pos_name = name or code

            pos = {
                "code": code, "name": pos_name, "shares": shares, "cost_price": exec_px,
                "buy_fee": fee, "buy_date": trade_day, "buy_strategy": strategy or "精选好票",
                "buy_reason": (f"手动买入 · 候选#{item.get('rank', '未记录')} · 规则积分{score:g} · "
                               f"信号日{item.get('signal_date', '')} · 分析时间{item.get('signal_ts') or item.get('signal_date', '')} · 排序：{PICK_RANKING_RULE} · "
                               f"报价{q['source']} {q['quote_ts']} · "
                               "积分明细：" + "；".join(f"{part['label']}{part['value']:+g}" for part in item.get("score_components", []))
                               + f" · {item['reason']}"), "stop_loss": sl, "take_profit": tp,
                "high_water": exec_px, "score": score, "draw_note": item.get("draw_note", ""),
            }
            trade = {
                "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                "code": code, "name": pos_name, "price": exec_px, "shares": shares,
                "amount": amt, "fee": fee, "strategy": pos["buy_strategy"], "reason": pos["buy_reason"],
            }
            try:
                db.paper_execute_buy(pos, trade, new_cash)
            except ValueError as exc:
                return False, str(exc)
            pairs = [(p, quotes.get(p["code"], {}).get("price") or p["cost_price"]) for p in positions] + [(pos, q["price"])]
            self._record_equity_snapshot(new_cash, pairs, acct["initial_cash"], trade_day, quotes)
            pos_pct = (amt / total_eq * 100.0) if total_eq > 0 else 0.0
            self._dispatch_notify_async(
                f"【买入参考】{pos_name} ({code})",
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
            error = _paper_session_error(_now_cn())
            if error:
                return False, error
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            pos = next((p for p in positions if p["code"] == code), None)
            if not pos:
                return False, "未找到该持仓"

            quotes = self._latest_prices_for([p["code"] for p in positions], live=True)
            q = quotes.get(code)
            now_dt = _now_cn()
            error = _execution_quote_error(q, now_dt)
            if error:
                return False, error
            error = _board_entry_error(q["price"], q.get("limit_up"), q.get("limit_down"), no_price_limit=q.get("no_price_limit"))
            if error:
                return False, error
            trade_day = (q["date"] if q else None) or now_dt.strftime("%Y-%m-%d")
            if pos["buy_date"] >= trade_day:
                return False, f"A 股 T+1 规则限制：{pos['name']} 为 {pos['buy_date']} 买入，需次一交易日方可卖出"

            price = q["price"] if q and q["price"] > 0 else pos["cost_price"]
            if q and is_limit_down(code, pos["name"], q["pctChg"], price=price, limit_down_px=q.get("limit_down"),
                                   trade_date=q.get("date"), no_price_limit=q.get("no_price_limit")):
                return False, f"{pos['name']} 报价触及跌停，无法核实可卖成交，暂不模拟卖出"

            exec_px = max(_slippage_price(price, -float(cfg["slippage_bps"])), q["limit_down"])
            amt = round(pos["shares"] * exec_px, 2)
            fee = calc_sell_fee(amt, cfg)
            buy_total = round(pos["shares"] * pos["cost_price"] + pos["buy_fee"], 2)
            pnl = round(amt - fee - buy_total, 2)
            pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
            new_cash = round(acct["cash"] + amt - fee, 2)
            now_dt = _now_cn()
            error = _execution_quote_error(q, now_dt)
            if error:
                return False, error

            trade = {
                "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                "code": code, "name": pos["name"], "price": exec_px, "shares": pos["shares"],
                "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                "strategy": pos["buy_strategy"], "reason": reason,
            }
            try:
                db.paper_execute_sell(code, trade, new_cash)
            except ValueError as exc:
                return False, str(exc)
            rem_pairs = [(p, quotes.get(p["code"], {}).get("price") or p["cost_price"]) for p in positions if p["code"] != code]
            self._record_equity_snapshot(new_cash, rem_pairs, acct["initial_cash"], trade_day, quotes)
            sign = "+" if pnl >= 0 else ""
            self._dispatch_notify_async(
                f"【卖出参考】{pos['name']} ({code}) {sign}{pnl_pct:.2f}%",
                self._format_sell_wechat_md({"name": pos["name"], "code": code, "price": exec_px,
                                            "cost": pos["cost_price"], "shares": pos["shares"],
                                            "pnl": pnl, "pnl_pct": pnl_pct,
                                            "fee": fee, "reason": reason, "strategy": pos["buy_strategy"]}, cfg),
                cfg,
            )
            return True, f"已模拟卖出 {pos['name']} @ {exec_px:.2f}（净盈亏 {sign}{pnl:.2f} 元）"

    def adjust_position_price(self, code, real_price, real_shares=None):
        """实盘成交价校准：按券商真实成交价/股数修正持仓成本、可用现金与止盈止损线。"""
        with self._lock:
            if isinstance(real_price, bool):
                return False, "请输入有效的实盘成交价"
            try:
                rp = float(real_price)
            except (TypeError, ValueError, OverflowError):
                return False, "请输入有效的实盘成交价"
            if not _finite(rp) or rp <= 0 or rp > 100000:
                return False, "实盘成交价超出有效范围"
            if rp != round(rp, 4):
                return False, "实盘成交价最多保留四位小数"
            cfg = get_config()
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            pos = next((p for p in positions if p["code"] == code), None)
            if not pos:
                return False, "未找到该持仓"
            old_shares = int(pos["shares"])
            if real_shares is None or real_shares == "":
                new_shares = old_shares
            else:
                if isinstance(real_shares, bool) or (isinstance(real_shares, float) and not real_shares.is_integer()):
                    return False, "实盘股数必须为整数"
                try:
                    new_shares = int(real_shares)
                except (TypeError, ValueError, OverflowError):
                    return False, "实盘股数必须为整数"
            if code.startswith(("sh.688", "sh.689")):
                if new_shares < 200 and new_shares != old_shares:
                    return False, "科创板实盘股数至少 200 股"
            elif new_shares != old_shares and (new_shares < 100 or new_shares % 100 != 0):
                return False, "实盘股数需为 100 股整数倍"
            old_cost = float(pos["cost_price"])
            old_total, new_total, old_fee = round(old_shares * old_cost, 2), round(new_shares * rp, 2), float(pos["buy_fee"])
            # 减仓后的买入费用已按股数分摊，只随股数缩放；完整持仓按校准后的成交额重新计费。
            new_fee = round(old_fee * new_shares / old_shares, 2) if pos.get("partial_sold") else calc_buy_fee(new_total, cfg)
            delta = round(new_total + new_fee - old_total - old_fee, 2)
            new_cash = round(float(acct["cash"]) - delta, 2)
            if new_cash < 0:
                return False, f"校准后所需资金增加 ¥{delta:,.2f}，超过当前可用现金 ¥{acct['cash']:,.2f}"
            if pos.get("partial_sold"):
                be_sl = round(rp * 1.003, 2)
                new_sl = be_sl if rp < old_cost else max(float(pos["stop_loss"] or 0.0), be_sl)
            elif pos.get("stop_loss") and old_cost > 0:
                sl_ratio = float(pos["stop_loss"]) / old_cost
                new_sl = round(rp * min(0.99, max(0.7, sl_ratio)), 2)
            else:
                new_sl = round(rp * (1.0 - float(cfg["stop_loss_pct"]) / 100.0), 2)
            if pos.get("take_profit") and old_cost > 0:
                tp_ratio = float(pos["take_profit"]) / old_cost
                new_tp = round(rp * max(1.01, tp_ratio), 2)
            else:
                new_tp = pos.get("take_profit")
            note = f"实盘校准 {old_cost:.4f}→{rp:.4f}" + (f" ({old_shares}→{new_shares}股)" if new_shares != old_shares else "")
            try:
                db.paper_adjust_position(code, rp, new_shares, new_sl, new_tp, new_cash, note=note, expected_cash=float(acct["cash"]), new_buy_fee=new_fee)
            except ValueError as exc:
                return False, str(exc)
            with self._valuation_lock:
                self._valuation_cache = ((), 0.0, {})
            try:
                updated_pos = db.paper_positions_load()
                if updated_pos:
                    q_map = self._latest_prices_for([p["code"] for p in updated_pos], live=True)
                    pairs = [(p, (q_map.get(p["code"]) or {}).get("price") or p["cost_price"]) for p in updated_pos]
                    self._record_equity_snapshot(new_cash, pairs, acct["initial_cash"], _now_cn().date().isoformat(), q_map)
            except Exception:
                pass
            return True, f"已校准 {pos['name']} 实盘成本为 {rp:.4f}（{new_shares}股），止损 {new_sl:.2f}"

    def run_cycle(self, manual=False, allow_buy=True, *, mode="ordinary"):
        """Each mode manages its own holdings, with one lock and a shared cash/position budget."""
        if mode not in ("ordinary", "tail"):
            raise ValueError("无效执行模式")
        if not _paper_session_error(_now_cn()):
            _load_corporate_actions([p["code"] for p in db.paper_positions_load()], _now_cn().date().isoformat())
        with self._lock:
            cfg = get_config()
            tail_enabled = bool(cfg.get("tail_nextday_enabled"))
            tail = mode == "tail"
            label = "爱坤战法" if tail else "普通策略"
            runtime = self._tail_runtime if tail else {"last_run_at": self._last_run_at, "last_run_msg": self._last_run_msg}
            if not manual and not cfg.get("tail_nextday_enabled" if tail else "enabled"):
                return {"actions": [], "message": f"{label}自动运行已暂停", "updated_at": runtime["last_run_at"]}
            if tail:
                error = _tail_config_error(cfg)
                if error:
                    raise ValueError(error)
            cfg = {**cfg, "tail_nextday_enabled": tail,
                   "strategies": list(cfg["tail_strategies"] if tail else cfg["strategies"])}
            now_dt = _now_cn()
            error = _paper_session_error(now_dt)
            if error:
                now_ts = now_dt.strftime("%H:%M:%S")
                if tail:
                    self._tail_runtime = {"last_run_at": now_ts, "last_run_msg": error}
                else:
                    self._last_run_at, self._last_run_msg = now_ts, error
                return {"actions": [], "message": error, "updated_at": now_ts}
            acct = db.paper_account_get(cfg["initial_cash"])
            positions = db.paper_positions_load()
            now_dt = _now_cn()
            today_s = now_dt.strftime("%Y-%m-%d")
            actions = _apply_corporate_actions(positions, today_s)
            if actions:
                acct, positions = db.paper_account_get(cfg["initial_cash"]), db.paper_positions_load()
            sold_events = []
            bought_events = []

            # 1. 更新持仓现价并检查卖出条件（严格 T+1）
            pos_codes = [p["code"] for p in positions]
            quotes = self._latest_prices_for(pos_codes, live=True)
            valuation_quotes = quotes
            hw_updates = []
            remaining = []
            cash = acct["cash"]
            for p in positions:
                q = quotes.get(p["code"])
                cur_px = q["price"] if q and q["price"] > 0 else p["cost_price"]
                if bool(p.get("exit_plan")) != tail:
                    # Other mode holdings still consume shared cash and account position limits.
                    remaining.append((p, cur_px))
                    continue
                trade_day = (q["date"] if q else None) or today_s
                error = _execution_quote_error(q, _now_cn())
                if not error:
                    error = _board_entry_error(cur_px, q.get("limit_up"), q.get("limit_down"), no_price_limit=q.get("no_price_limit"))
                if error:
                    remaining.append((p, cur_px))
                    actions.append(f"跳过{p['name']}：{error}")
                    continue
                tail_reason = ""
                if p.get("exit_plan"):
                    try:
                        updated, tail_reason = _tail_exit_signal(p, q, _now_cn())
                        if updated != p["exit_plan"]:
                            db.paper_update_exit_plan(p, updated)
                            p["exit_plan"] = updated
                    except ValueError as exc:
                        remaining.append((p, cur_px))
                        actions.append(f"跳过{p['name']}：{exc}")
                        continue
                new_hw = max(p["high_water"], cur_px)
                if new_hw > p["high_water"]:
                    hw_updates.append((new_hw, p["code"]))
                    p["high_water"] = new_hw

                # T+1 校验：当日买入不可卖
                if p["buy_date"] >= trade_day:
                    remaining.append((p, cur_px))
                    continue

                sell_reason = ""
                partial_sell = False
                if p["stop_loss"] and cur_px <= p["stop_loss"]:
                    sell_reason = f"触发止损位 {p['stop_loss']:.2f}"
                elif p.get("exit_plan"):
                    sell_reason = tail_reason
                else:
                    act_px = _pct_price(p["cost_price"], cfg["trailing_activate_pct"])
                    trail_px = _pct_price(p["high_water"], -cfg["trailing_drop_pct"])
                    if p["high_water"] >= act_px and cur_px <= trail_px:
                        sell_reason = f"触发移动止盈（最高 {p['high_water']:.2f} 回撤 {cfg['trailing_drop_pct']:.1f}%）"
                    elif (cfg.get("partial_tp_enabled") and not p.get("partial_sold")
                          and _partial_sell_shares(p["code"], p["shares"], cfg["partial_tp_ratio"])
                          and cur_px >= _pct_price(p["cost_price"], cfg["partial_tp_pct"])):
                        partial_sell = True
                        sell_reason = f"分批止盈（浮盈达 {cfg['partial_tp_pct']:g}%，减仓 {cfg['partial_tp_ratio']:g}% 并上移保本损）"
                    elif p["take_profit"] and cur_px >= p["take_profit"]:
                        sell_reason = f"触及画线目标阻力位 {p['take_profit']:.2f} 止盈"
                    elif int(cfg["max_hold_days"]) > 0 and _count_trade_days_between(p["buy_date"], trade_day, current_session=True) >= int(cfg["max_hold_days"]):
                        sell_reason = f"持仓满 {cfg['max_hold_days']} 个交易日轮动离场"

                # 除权未查明时，下跌类退出可能只是价格口径变化；到点、到期退出不受影响。
                gap = _suspected_ex_gap(p["code"], q) if sell_reason.startswith(("触发止损位", "触发移动止盈", "尾盘隔日：已观察峰值")) else ""
                if gap:
                    actions.append(f"跳过{p['name']}止损：{gap}")
                    sell_reason = ""

                if sell_reason and q and is_limit_down(p["code"], p["name"], q["pctChg"], price=cur_px,
                                                       limit_down_px=q.get("limit_down"), trade_date=q.get("date"),
                                                       no_price_limit=q.get("no_price_limit")):
                    sell_reason = ""  # 跌停封死卖不出，次日再处理
                    partial_sell = False

                if sell_reason:
                    now_dt = _now_cn()
                    error = _execution_quote_error(q, now_dt)
                    if error:
                        remaining.append((p, cur_px))
                        actions.append(f"跳过{p['name']}：{error}")
                        continue
                    exec_px = max(_slippage_price(cur_px, -float(cfg["slippage_bps"])), q["limit_down"])
                    if partial_sell:
                        sell_sh = _partial_sell_shares(p["code"], p["shares"], cfg["partial_tp_ratio"])
                        rem_sh = p["shares"] - sell_sh
                        amt = round(sell_sh * exec_px, 2)
                        fee = calc_sell_fee(amt, cfg)
                        part_buy_fee = db.allocated_buy_fee(p["buy_fee"], sell_sh, p["shares"])
                        rem_buy_fee = round(max(0.0, p["buy_fee"] - part_buy_fee), 2)
                        buy_total = round(sell_sh * p["cost_price"] + part_buy_fee, 2)
                        pnl = round(amt - fee - buy_total, 2)
                        pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
                        new_cash = round(cash + amt - fee, 2)
                        new_sl = max(float(p["stop_loss"] or 0.0), round(p["cost_price"] * 1.003, 2))
                        trade = {
                            "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                            "code": p["code"], "name": p["name"], "price": exec_px, "shares": sell_sh,
                            "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                            "strategy": p["buy_strategy"], "reason": sell_reason,
                        }
                        try:
                            db.paper_execute_partial_sell(p["code"], rem_sh, rem_buy_fee, new_sl, trade, new_cash)
                        except ValueError as exc:
                            remaining.append((p, cur_px))
                            actions.append(f"跳过{p['name']}：{exc}")
                            continue
                        cash = new_cash
                        p = {**p, "shares": rem_sh, "buy_fee": rem_buy_fee, "stop_loss": new_sl, "partial_sold": True}
                        remaining.append((p, cur_px))
                        actions.append(f"分批止盈 {p['name']} {sell_sh}股 @ {exec_px:.2f}，余 {rem_sh}股保本损 {new_sl:.2f}")
                        sold_events.append({
                            "code": p["code"], "name": p["name"], "price": exec_px,
                            "cost": p["cost_price"], "shares": sell_sh, "remain_shares": rem_sh,
                            "new_stop_loss": new_sl, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct, "reason": sell_reason,
                        })
                        continue
                    amt = round(p["shares"] * exec_px, 2)
                    fee = calc_sell_fee(amt, cfg)
                    buy_total = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
                    pnl = round(amt - fee - buy_total, 2)
                    pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
                    new_cash = round(cash + amt - fee, 2)
                    trade = {
                        "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                        "code": p["code"], "name": p["name"], "price": exec_px, "shares": p["shares"],
                        "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                        "strategy": p["buy_strategy"], "reason": sell_reason,
                    }
                    try:
                        db.paper_execute_sell(p["code"], trade, new_cash)
                    except ValueError as exc:
                        remaining.append((p, cur_px))
                        actions.append(f"跳过{p['name']}：{exc}")
                        continue
                    cash = new_cash
                    actions.append(f"卖出 {p['name']} @ {exec_px:.2f}（{sell_reason}）")
                    sold_events.append({
                        "code": p["code"], "name": p["name"], "price": exec_px,
                        "cost": p["cost_price"], "shares": p["shares"], "fee": fee,
                        "pnl": pnl, "pnl_pct": pnl_pct, "reason": sell_reason,
                    })
                else:
                    remaining.append((p, cur_px))

            if hw_updates:
                db.paper_update_high_waters(hw_updates)

            # 2. 若有空仓位，运行精选好票并自动建仓
            quota = _mode_quota(cfg, cash, remaining, mode=mode, tail_enabled=tail_enabled)
            slots_free = quota["slots_free"]
            held_codes = {p["code"] for p, _ in remaining}
            if allow_buy and slots_free <= 0 and len(remaining) < int(cfg["max_positions"]) and quota["active"]:
                if tail:
                    actions.append(f"爱坤战法已达专属名额上限（{quota['tail_count']}/{quota['tail_slots_max']} 只）")
                else:
                    actions.append(f"已为爱坤战法预留 {quota['reserve_slots']} 个名额（普通持仓上限 {quota['ord_slots_max']} 只）")
            tail_error = _tail_buy_error(cfg, _now_cn())
            if allow_buy and slots_free > 0 and tail_error:
                actions.append(tail_error)
                allow_buy = False
            # 普通策略：买入时段 / 账户冷静期前置拦截
            if allow_buy and slots_free > 0 and not tail:
                bst = str(cfg.get("buy_start_time") or "").strip()
                if bst and not manual and _now_cn().strftime("%H:%M") < bst:
                    actions.append(f"未到允许建仓时段（{bst} 后开新仓，当前仅执行止盈止损）")
                    allow_buy = False
            guard_active = (not tail) or bool(cfg.get("apply_guards_to_tail"))
            # 账户冷静期前置拦截（默认约束普通策略；开启 apply_guards_to_tail 后同步约束爱坤战法）
            if (allow_buy and slots_free > 0 and guard_active
                    and (cfg["loss_streak_limit"] > 0 or cfg["week_drawdown_limit"] > 0)):
                cd_msg = _live_cooldown(cfg, today_s, cash, remaining, acct["initial_cash"], quotes)
                if cd_msg:
                    actions.append(cd_msg)
                    allow_buy = False
            confirm_need = int(cfg.get("confirm_rounds", 1)) if not tail and not manual else 1
            ran_ord_buy_scan = allow_buy and slots_free > 0 and not tail and not manual
            if ran_ord_buy_scan:
                if not self._confirm_streaks:
                    self._confirm_streaks = self._load_confirm_streaks(today_s)
                previous_streaks, self._confirm_streaks = self._confirm_streaks, {}
            if allow_buy and slots_free > 0:
                # 全市场扫描需数秒：期间释放交易锁，让止盈止损巡检与手动卖出照常执行。
                revision = self._configuration_revision
                self._lock.release()
                try:
                    picks_res = select_good_stocks(cfg=cfg, live=True, top_n=12)
                finally:
                    self._lock.acquire()
                if revision != self._configuration_revision:
                    picks_res = {**picks_res, "stale": True, "summary": "精选期间交易设置或账户已改变，本轮不建仓"}
                # 扫描期间可能已有卖出或校准，预算与名额一律按最新账本计算。
                marks = {p["code"]: px for p, px in remaining}
                acct = db.paper_account_get(cfg["initial_cash"])
                cash = acct["cash"]
                remaining = [(p, marks.get(p["code"], p["cost_price"])) for p in db.paper_positions_load()]
                held_codes = {p["code"] for p, _ in remaining}
                slots_free = _mode_quota(cfg, cash, remaining, mode=mode, tail_enabled=tail_enabled)["slots_free"]
                valuation_quotes = {}
                if picks_res.get("stale"):
                    actions.append(picks_res["summary"])
                elif tail:
                    self._last_tail_picks = picks_res
                else:
                    self._publish_picks(picks_res, cfg)
                    self._picks_key = None
                mg_msg = _live_market_guard(cfg, picks_res.get("market_context")) if guard_active else ""
                if mg_msg:
                    actions.append(mg_msg)
                items = [] if mg_msg or picks_res.get("stale") else sorted(picks_res.get("items") or [], key=_pick_sort_key)
                buy_quotes = self._latest_prices_for(list(held_codes) + [item["code"] for item in items], live=True)
                valuation_quotes = buy_quotes
                bad_held = False
                suspended_names = []
                updated_remaining = []
                for p, prev_px in remaining:
                    bq = buy_quotes.get(p["code"])
                    if _execution_quote_error(bq, _now_cn()):
                        if bq and bq.get("suspended") and _finite(bq.get("price")) and float(bq["price"]) > 0:
                            updated_remaining.append((p, float(bq["price"])))
                            suspended_names.append(p["name"])
                        else:
                            bad_held = True
                            break
                    else:
                        updated_remaining.append((p, bq["price"]))
                if bad_held:
                    actions.append("持仓估值缺少当日有效报价，无法核验买入预算")
                    items = []
                else:
                    remaining = updated_remaining
                    if suspended_names:
                        actions.append(f"停牌持仓（{'、'.join(suspended_names[:3])}）按前收估值，其余仓位照常评估")

                # 同行业 / 同概念持仓计数 & 突破多轮确认计数（缺失档案时按需补齐）
                max_per_ind = int(cfg.get("max_per_industry", 0)) if guard_active else 0
                max_per_con = int(cfg.get("max_per_concept", 0)) if guard_active else 0
                strict_sec = bool(cfg.get("strict_sector_guard"))
                ind_counts = Counter()
                con_counts = Counter()
                profile_memo = {}

                def _resolve_profile(code_k, cached_inds=None, cached_cons=None):
                    if code_k in profile_memo:
                        return profile_memo[code_k]
                    inds = [str(x).strip() for x in (cached_inds or []) if str(x).strip()]
                    cons = [str(x).strip() for x in (cached_cons or []) if str(x).strip()]
                    if (max_per_ind > 0 and not inds) or (max_per_con > 0 and not cons):
                        pr = None
                        try:
                            pr = db.stock_profile_get(code_k, max_age_days=30)
                        except Exception:
                            pr = None
                        if not pr or (max_per_ind > 0 and not pr.get("industries")) or (max_per_con > 0 and not pr.get("concepts")):
                            try:
                                pr = sync.fetch_stock_profile(code_k) or pr or {}
                            except Exception:
                                pr = pr or {}
                        if not inds:
                            inds = [str(x).strip() for x in (pr.get("industries") or []) if str(x).strip()]
                        if not cons:
                            cons = [str(x).strip() for x in (pr.get("concepts") or []) if str(x).strip()]
                    res_p = (inds[0] if inds else "", cons)
                    profile_memo[code_k] = res_p
                    return res_p

                if max_per_ind > 0 or max_per_con > 0:
                    for p, _ in remaining:
                        ind_p, cons_p = _resolve_profile(p["code"])
                        if ind_p:
                            ind_counts[ind_p] += 1
                        for cn in cons_p:
                            con_counts[cn] += 1
                for rank, item in enumerate(items, 1):
                    if slots_free <= 0:
                        break
                    if item["code"] in held_codes:
                        continue
                    if item["score"] < float(cfg["min_score"]):
                        continue
                    cand_ind, cand_cons = "", []
                    if max_per_ind > 0 or max_per_con > 0:
                        cand_ind, cand_cons = _resolve_profile(item["code"], item.get("industries"), item.get("concepts"))
                        if max_per_ind > 0:
                            if not cand_ind and strict_sec:
                                actions.append(f"跳过{item['name']}：行业档案缺失（严格板块风控）")
                                continue
                            if cand_ind and ind_counts[cand_ind] >= max_per_ind:
                                actions.append(f"跳过{item['name']}：同行业「{cand_ind}」已持仓 {ind_counts[cand_ind]} 只")
                                continue
                        if max_per_con > 0:
                            if not cand_cons and strict_sec:
                                actions.append(f"跳过{item['name']}：概念档案缺失（严格板块风控）")
                                continue
                            hit_con = next((cn for cn in cand_cons if con_counts[cn] >= max_per_con), "")
                            if hit_con:
                                actions.append(f"跳过{item['name']}：同概念「{hit_con}」已持仓 {con_counts[hit_con]} 只")
                                continue
                    q = buy_quotes.get(item["code"])
                    error = _execution_quote_error(q, _now_cn())
                    if not error:
                        error = _tail_buy_error(cfg, _now_cn(), q)
                    if error:
                        actions.append(f"跳过{item['name']}：{error}")
                        continue
                    buy_quota = _mode_quota(cfg, cash, remaining, mode=mode, tail_enabled=tail_enabled)
                    buy_cfg = {**cfg, "_spendable_cash": buy_quota["spendable_cash"], "_budget_mode": mode}
                    plan = _buy_approval(item, q, buy_cfg, cash, remaining)
                    if not plan["allowed"]:
                        actions.append(f"跳过{item['name']}：" + "；".join(plan["reasons"]))
                        continue
                    if confirm_need > 1:
                        key = (today_s, item["code"])
                        stamp = item.get("signal_ts") or q["quote_ts"]
                        last, count = previous_streaks.get(key, ("", 0))
                        if stamp < last:
                            actions.append(f"跳过{item['name']}：行情时间倒退，请重新确认")
                            continue
                        count += int(stamp > last)
                        if count < confirm_need:
                            self._confirm_streaks[key] = (stamp, count)
                            actions.append(f"观察{item['name']}：突破确认 {count}/{confirm_need} 轮")
                            continue
                    exec_px, shares, amt, fee = plan["entry_price"], plan["shares"], plan["amount"], plan["fee"]
                    # 使用实盘行情日期记 buy_date，确保盘中买入严格执行 T+1（不误用昨日缓存日期）
                    now_dt = _now_cn()
                    error = _execution_quote_error(q, now_dt)
                    if not error:
                        error = _tail_buy_error(cfg, now_dt, q)
                    if error:
                        actions.append(f"跳过{item['name']}：{error}")
                        continue
                    new_cash = round(cash - amt - fee, 2)
                    total_eq = cash + sum(p["shares"] * px for p, px in remaining)
                    trade_day = q["date"]
                    parts = "；".join(f"{part['label']}{part['value']:+g}" for part in item.get("score_components", []))
                    audit = (f"{'手动运行' if manual else '自动巡检'} · 候选#{rank} · 规则积分{item['score']:g} · "
                             f"{len(item['strategies'])}项策略 · 分析时点成交额{item['amount_yi']:.6g}亿 · "
                             f"排序：{PICK_RANKING_RULE} · 报价{q['source']} {q['quote_ts']} · "
                             f"信号日{item.get('signal_date') or picks_res.get('date')} · "
                             f"分析时间{item.get('signal_ts') or item.get('signal_date', '')} · "
                             f"积分明细：{parts} · {item['reason']}")
                    sl, tp = plan["stop_loss"], plan["take_profit"]
                    pos = {
                        "code": item["code"], "name": item["name"], "shares": shares,
                        "cost_price": exec_px, "buy_fee": fee, "buy_date": trade_day,
                        "buy_strategy": item["strategy_main"],
                        "buy_reason": audit,
                        "stop_loss": sl, "take_profit": tp,
                        "high_water": exec_px, "score": item["score"], "draw_note": item["draw_note"],
                        "exit_plan": _new_tail_exit_plan(cfg) if cfg.get("tail_nextday_enabled") else "",
                    }
                    if pos["exit_plan"]:
                        pos["buy_strategy"] += " · 爱坤战法"
                        pos["buy_reason"] += (f" · 尾盘隔日计划：{cfg['tail_buy_start']}–{cfg['tail_buy_end']}前买入；"
                            f"下一可卖交易日观察浮盈{cfg['tail_profit_activate_pct']:g}%后峰值回落"
                            f"{cfg['tail_profit_drawdown_pct']:g}%退出，最晚{cfg['tail_exit_time']}按有效报价退出；"
                            "阈值未扣费，不预知最高点，异常报价或跌停无法卖出则顺延")
                    trade = {
                        "trade_date": trade_day, "trade_time": now_dt.strftime("%H:%M:%S"),
                        "code": item["code"], "name": item["name"], "price": exec_px,
                        "shares": shares, "amount": amt, "fee": fee,
                        "strategy": pos["buy_strategy"], "reason": pos["buy_reason"],
                    }
                    try:
                        db.paper_execute_buy(pos, trade, new_cash)
                    except ValueError as exc:
                        actions.append(str(exc))
                        break
                    cash = new_cash
                    remaining.append((pos, q["price"]))
                    held_codes.add(item["code"])
                    if max_per_ind > 0 and cand_ind:
                        ind_counts[cand_ind] += 1
                    if max_per_con > 0 and cand_cons:
                        for cn in cand_cons:
                            con_counts[cn] += 1
                    slots_free -= 1
                    actions.append(f"模拟买入 {item['name']} {shares}股 @ {exec_px:.2f}")
                    pos_pct = (amt / total_eq * 100.0) if total_eq > 0 else 0.0
                    bought_events.append({
                        "code": item["code"], "name": item["name"], "price": exec_px,
                        "shares": shares, "amount": amt, "fee": fee, "pos_pct": pos_pct,
                        "strategy": "、".join(item["strategies"][:3]), "sl": sl, "tp": tp,
                        "score": item["score"], "reason": item["draw_note"] or item["reason"],
                        "exit_plan": pos["exit_plan"],
                    })
                if bought_events and not tail:
                    self._last_buy_day = today_s
            if ran_ord_buy_scan:
                self._save_confirm_streaks(today_s, self._confirm_streaks)

            # 3. Only persist today's fresh valuation; throttle fast 2s exit-only polls to 60s unless a trade occurred.
            valuation_now = _now_cn()
            val_day = valuation_now.date().isoformat()
            now_mono_eq = time.monotonic()
            should_persist_eq = (
                manual or allow_buy or bool(sold_events) or bool(bought_events) or not remaining
                or self._last_equity_persist_day != val_day
                or (now_mono_eq - self._last_equity_persist_at >= 60.0)
            )
            if should_persist_eq:
                valued = self._record_equity_snapshot(cash, remaining, acct["initial_cash"], val_day, valuation_quotes)
                if valued:
                    self._last_equity_persist_at = now_mono_eq
                    self._last_equity_persist_day = val_day
                else:
                    actions.append("持仓报价未通过当日时效核验，本轮不保存净值；历史净值保持原值")
            else:
                valued = True

            # 4. 本轮所有买卖合并为一条微信通知发送（不刷屏、省配额）
            if sold_events or bought_events:
                tot_end = ret_end = pos_ratio_end = None
                if valued:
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
                title = f"【KLineRadar · {label}】{' · '.join(title_bits)}"
                body = self._format_cycle_wechat_md(
                    bought_events, sold_events, tot_end, ret_end, cash, pos_ratio_end, cfg,
                    now_dt.strftime("%Y-%m-%d %H:%M"),
                )
                self._dispatch_notify_async(title, body, cfg)

            done_at = _now_cn().strftime("%H:%M:%S")
            done_msg = "；".join(actions) if actions else "已完成巡检，当前无新触发买卖信号"
            if tail:
                self._tail_runtime = {"last_run_at": done_at, "last_run_msg": done_msg}
            else:
                self._last_run_at, self._last_run_msg = done_at, done_msg
            return {"actions": actions, "message": done_msg, "updated_at": done_at}

    def _benchmark_base(self, first_day):
        """账户首日前一交易日的上证收盘；后台取得后永久保存，未就绪时沿用首日收盘。"""
        if self._bench_base[0] == first_day:
            return self._bench_base[1]
        try:
            saved = json.loads(db._setting_get("paper_benchmark_base", "") or "{}")
        except ValueError:
            saved = {}
        if saved.get("day") == first_day and _finite(saved.get("close")) and saved["close"] > 0:
            self._bench_base = (first_day, float(saved["close"]))
            return self._bench_base[1]
        if time.monotonic() >= self._bench_retry_at:
            self._bench_retry_at = time.monotonic() + 600

            def load():
                try:
                    frame = sync.fetch_kline_history("sh.000001")
                    prior = frame.loc[pd.to_datetime(frame["date"]) < pd.Timestamp(first_day), "close"]
                    db._setting_set("paper_benchmark_base", json.dumps({"day": first_day, "close": float(prior.iloc[-1])}))
                except Exception:
                    logging.warning("上证基准起点暂不可用，稍后重试", exc_info=True)
            _PROFILE_IO_POOL.submit(load)
        return None

    def get_state(self, with_live_quotes=True):
        cfg = get_config()
        db.paper_account_get(cfg["initial_cash"])
        # One read transaction keeps cash, holdings and fills on the same ledger version.
        # Release it before network I/O so quotes cannot hold up background trades.
        with db.connect() as conn:
            conn.execute("BEGIN")
            acct = db.paper_account_get(cfg["initial_cash"], connection=conn)
            positions = db.paper_positions_load(connection=conn)
            trades = db.paper_trades_load(limit=200, connection=conn)
            # Fills are append-only until account reset; the latest id identifies their ledger.
            trade_key = (str(db.CACHE_DB.resolve()), trades[0]["id"] if trades else 0)
            cached_key, trade_metrics = self._trade_metrics_cache
            if cached_key != trade_key:
                trade_metrics = _trade_metrics(db.paper_trades_load(limit=None, connection=conn))
                self._trade_metrics_cache = (trade_key, trade_metrics)
            equity = db.paper_equity_load(limit=None, connection=conn)
            known_days = _known_trade_days(conn, min(p["buy_date"] for p in positions), _now_cn().date().isoformat()) if positions else []

        codes = tuple(p["code"] for p in positions)
        if with_live_quotes:
            # Coalesce concurrent viewers only; order execution always requests its own quote.
            with self._valuation_lock:
                cached_codes, fetched_at, quotes = self._valuation_cache
                if codes != cached_codes or time.monotonic() - fetched_at >= .25:
                    previous_quotes = quotes
                    quotes = self._latest_prices_for(codes, live=True)
                    checked_at = _now_cn()
                    for code in codes:
                        previous, current = previous_quotes.get(code), quotes.get(code)
                        previous_valid = previous and previous.get("source") == "腾讯行情" and _valuation_quote_status(previous, checked_at)["quote_status"] != "invalid"
                        if previous_valid and (
                                not current or current.get("source") != "腾讯行情" or _valuation_quote_status(current, checked_at)["quote_status"] == "invalid" or
                                _quote_conflicts(current, previous["quote_ts"], previous["price"])):
                            quotes[code] = dict(previous, unavailable=True)
                    self._valuation_cache = (codes, time.monotonic(), quotes)
        else:
            quotes = self._latest_prices_for(codes, live=False)
        now = _now_cn()
        today_s = now.date().isoformat()
        enriched_pos = []
        mv_total = 0.0
        unrealized_total = 0.0
        for p in positions:
            q = quotes.get(p["code"])
            if q and (not _finite(q.get("price")) or q["price"] <= 0 or (q.get("date") or "") < p["buy_date"]):
                q = None
            quote_meta = _valuation_quote_status(q, now)
            if quote_meta["quote_status"] == "invalid":
                q = None
            cur_px = q["price"] if q else p["cost_price"]
            mv = round(p["shares"] * cur_px, 2)
            cost_val = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
            u_pnl = round(mv - cost_val, 2)
            u_pct = round((u_pnl / cost_val) * 100.0, 2) if cost_val > 0 else 0.0
            mv_total += mv
            unrealized_total += u_pnl
            stop_dist = round(((cur_px / p["stop_loss"]) - 1.0) * 100.0, 2) if p["stop_loss"] and p["stop_loss"] > 0 else None
            hold_days = _count_trade_days_between(
                p["buy_date"], today_s, known_days=known_days,
                current_session=bool(q and q.get("source") == "腾讯行情" and q.get("tradable") and q.get("date") == today_s),
            )
            enriched_pos.append({
                **p,
                **quote_meta,
                "current_price": round(cur_px, 2) if q else cur_px,
                "no_price_limit": q.get("no_price_limit") if q else None,
                "day_pct": round(q["pctChg"], 2) if q and _finite(q.get("pctChg")) else None,
                "market_value": mv,
                "unrealized_pnl": u_pnl,
                "unrealized_pct": u_pct,
                "stop_dist_pct": stop_dist,
                "sellable": hold_days > 0,
                "hold_days": hold_days,
                "hold_days_basis": "已留存交易日及当日有效报价；缺失历史日期不推算为交易日",
            })

        total_eq = round(acct["cash"] + mv_total, 2)
        pos_ratio = round((mv_total / total_eq) * 100.0, 1) if total_eq > 0 else 0.0
        # Only overlay today's valuation in the response; polling never writes the ledger.
        today_row = next((row for row in equity if row["day"] == today_s), {})
        equity = [row for row in equity if row["day"] < today_s] + [{
            **today_row, "day": today_s, "cash": round(acct["cash"], 2), "market_value": round(mv_total, 2),
            "total_equity": total_eq, "return_pct": round((total_eq / acct["initial_cash"] - 1) * 100, 2)
            if acct["initial_cash"] > 0 else 0.0, "positions_cnt": len(enriched_pos),
        }]
        metrics = _compute_metrics(acct["initial_cash"], total_eq, equity)
        metrics.update(trade_metrics)
        # 为实时净值曲线叠加同期上证指数基准收益率（优先日线收盘 + 已有 benchmark_close）
        if len(equity) >= 2:
            days = [r["day"] for r in equity if r.get("day")]
            idx_map = {}
            try:
                with db.connect() as conn:
                    for d_i, c_i in conn.execute(
                        "SELECT date, close FROM daily WHERE code='sh.000001' AND date>=? AND date<=? ORDER BY date",
                        (days[0], days[-1]),
                    ):
                        if _finite(c_i) and float(c_i) > 0:
                            idx_map[str(d_i)] = float(c_i)
            except Exception:
                pass
            for row in equity:
                bc = row.get("benchmark_close")
                if row["day"] not in idx_map and _finite(bc) and float(bc) > 0:
                    idx_map[row["day"]] = float(bc)
            # 首日收益从期初资金算起，基准也须从首日前一交易日收盘算起。
            base_idx = last_idx = self._benchmark_base(days[0])
            for row in equity:
                v = idx_map.get(row["day"])
                if v is not None:
                    if base_idx is None:
                        base_idx = v
                    last_idx = v
                    row["bench_pct"] = round((v / base_idx - 1.0) * 100.0, 2)
                elif base_idx is not None and last_idx is not None:
                    row["bench_pct"] = round((last_idx / base_idx - 1.0) * 100.0, 2)
            if base_idx is not None and last_idx is not None:
                bench_ret = round((last_idx / base_idx - 1.0) * 100.0, 2)
                metrics["benchmark_name"] = "上证指数"
                metrics["benchmark_return_pct"] = bench_ret
                metrics["excess_return_pct"] = round(metrics["total_return_pct"] - bench_ret, 2)
        metrics["cash"] = round(acct["cash"], 2)
        metrics["market_value"] = round(mv_total, 2)
        metrics["unrealized_pnl"] = round(unrealized_total, 2)
        metrics["position_pct"] = pos_ratio
        metrics["positions_count"] = len(enriched_pos)
        metrics["quota"] = _mode_quota(cfg, acct["cash"], [(p, p["current_price"]) for p in enriched_pos], mode="ordinary")

        return {
            "config": public_config(cfg),
            "risk": _account_risk(cfg, acct["cash"], [(p, p["current_price"]) for p in enriched_pos],
                                  account=acct, equity_rows=equity),
            "metrics": metrics,
            "positions": enriched_pos,
            "trades": trades[:200],
            "equity": equity[-365:],
            "picks": self.get_display_picks(),
            "quotes": {"updated_at": now.strftime("%Y-%m-%d %H:%M:%S"),
                       "estimated_count": sum(p["quote_status"] in ("cost", "daily", "invalid") for p in enriched_pos),
                       "delayed_count": sum(p["quote_status"] == "delayed" for p in enriched_pos),
                       "live_count": sum(p["quote_status"] == "live" for p in enriched_pos)},
            "runtime": {
                "running": bool(cfg.get("enabled") and self._thread and self._thread.is_alive()),
                "service": resident.status(background=True),
                "last_run_at": self._last_run_at,
                "last_run_msg": self._last_run_msg,
                "tail": {**self._tail_runtime,
                         "running": bool(cfg.get("tail_nextday_enabled") and self._thread and self._thread.is_alive())},
            },
        }


# ==================== 零未来函数历史一键回放引擎 ====================

def _replay_price_details(trigger, simulated, shares, side, trade_time):
    """Show the model's price impact separately; cash already uses the simulated price."""
    reference = _slippage_price(trigger, 0)  # Same tick rounding without slippage.
    impact = simulated - reference if side == "BUY" else reference - simulated
    source = {"09:30:00": "open", "15:00:00": "close"}.get(trade_time, "intraday_trigger")
    return {"trigger_price": trigger, "reference_price": reference, "reference_source": source,
            "slippage_cost": max(0.0, round(impact * shares, 2))}


def _replay_exit_signal(p, c, op_px, hi_px, lo_px, cl_px, held_days, *, opening=True):
    """Opening events precede daily extremes; ambiguous intraday paths use the protective exit first."""
    confirmed_hw = max(p["high_water"], op_px)
    trail_px = _pct_price(confirmed_hw, -c["trailing_drop_pct"])
    trail_active = confirmed_hw >= _pct_price(p["cost_price"], c["trailing_activate_pct"])
    trail_reason = f"移动止盈（最高 {confirmed_hw:.2f} 回撤 {c['trailing_drop_pct']:.1f}%）"
    part_px = _pct_price(p["cost_price"], c.get("partial_tp_pct", 6.0))
    can_partial = (c.get("partial_tp_enabled") and not p.get("partial_sold")
                   and _partial_sell_shares(p.get("code", ""), p["shares"], c["partial_tp_ratio"]) > 0)
    part_reason = f"分批止盈（浮盈达 {c['partial_tp_pct']:g}%，减仓 {c['partial_tp_ratio']:g}% 并上移保本损）"
    target_px = p["take_profit"] if p["take_profit"] else None
    target_reason = f"触及画线目标阻力位 {p['take_profit']:.2f}" if target_px else ""

    if opening:
        if op_px <= p["stop_loss"]:
            return op_px, f"开盘跌破止损位 {p['stop_loss']:.2f}", "09:30:00", False
        if trail_active and op_px <= trail_px:
            return op_px, trail_reason, "09:30:00", False
        if can_partial and op_px >= part_px:
            return op_px, part_reason, "09:30:00", True
        if target_px and op_px >= target_px:
            return op_px, target_reason, "09:30:00", False

    # Both are downward crossings from the opening price: the higher protection is reached first.
    protective_px = max(p["stop_loss"], trail_px) if trail_active else p["stop_loss"]
    if lo_px <= protective_px:
        reason = trail_reason if trail_active and trail_px > p["stop_loss"] else f"触及止损位 {p['stop_loss']:.2f}"
        return min(op_px, protective_px), reason, None, False
    if can_partial and hi_px >= part_px and (not target_px or part_px <= target_px):
        return max(op_px, part_px), part_reason, None, True
    if target_px and hi_px >= target_px:
        return max(op_px, target_px), target_reason, None, False
    if c["max_hold_days"] > 0 and held_days >= c["max_hold_days"]:
        return cl_px, f"持仓满 {c['max_hold_days']} 个交易日轮动", "15:00:00", False
    return None


def run_backtest(days=60, cfg=None):
    """Causal paper replay: close signals, next-session opening fills and configured exits."""
    c = _normalize_config(cfg) if isinstance(cfg, dict) else get_config()
    # The existing daily replay validates ordinary strategies only.
    c["tail_nextday_enabled"] = False
    days = _clamp_int(days, 60, 10, 250)
    # ponytail: serialize backtests to avoid duplicate cold work; per-key locks if distinct runs need concurrency.
    with _BACKTEST_LOCK:
        version = db._cache_version()
        result = _run_backtest_cached(days, json.dumps(c, sort_keys=True), str(db.CACHE_DB.resolve()), version, _completed_market_day())
        if db._cache_version() != version:
            raise ValueError("回放期间行情或股票池已更新，请重新运行以使用一致的数据版本")
        if result.get("metrics", {}).get("missing_index_days"):
            _run_backtest_cached.cache_clear()  # Allow a failed index request to recover on the next replay.
        return copy.deepcopy(result)


def _replay_turnover_coverage(frames, sim_days):
    """Measure the whole replay window before strategy, board and history filters."""
    by_day = {day: [0, 0] for day in sim_days}
    # Each code has at most one bar per market day. Reuse the loader's source-masked
    # turnover values without querying the database or counting warmup bars.
    n = len(sim_days)
    for dates, _, _, _, _, volume, _, turn, _ in frames.values():
        for day, vol, rate in zip(dates[-n:], volume[-n:], turn[-n:]):
            counts = by_day.get(day)
            if counts is None or not 0 < vol < math.inf:
                continue
            counts[0] += 1
            if 0 <= rate <= 100:
                counts[1] += 1
    traded = sum(total for total, _ in by_day.values())
    verified = sum(valid for _, valid in by_day.values())
    return {"traded_rows": traded, "verified_rows": verified,
            "percent": round(100 * verified / traded, 2) if traded else None,
            "low_days": sum(2 * valid < total for total, valid in by_day.values())}


@lru_cache(maxsize=4)
def _backtest_st_days(warmup_start, newest, db_path, version):
    with db.connect(timeout=30) as conn:
        return frozenset(conn.execute(
            "SELECT code,date FROM daily WHERE +date BETWEEN ? AND ? AND isST='1'",
            (warmup_start, newest),
        ))


@lru_cache(maxsize=2)
def _run_backtest_cached(days, config_json, db_path, version, newest):
    c = json.loads(config_json)
    if not newest:
        raise ValueError("本地暂无日线数据，请先同步行情后再运行历史回放")

    # Find the actual replay sessions first, then give the first signal the full selection history.
    probe_start = (pd.Timestamp(newest) - pd.Timedelta(days=int(days * 1.7 + PICK_LOOKBACK_DAYS))).strftime("%Y-%m-%d")
    strategies = [s for s in (c.get("strategies") or DEFAULT_STRATEGIES) if s in engine.STRATEGIES]
    if not strategies:
        strategies = list(DEFAULT_STRATEGIES)
    need_rps = "RPS强势突破" in strategies
    eval_strats = [s for s in strategies if s != "RPS强势突破"]
    pullbacks = [s for s in eval_strats if s in engine._PULLBACK_STRATEGIES]

    exclude_st = bool(c.get("exclude_st", True))
    exclude_gem = bool(c.get("exclude_gem_star", False))
    min_amt_yuan = float(c.get("min_amount_yi", 1.0)) * 1e8

    with db.connect(timeout=30) as conn:
        name_map = dict(conn.execute("SELECT code, name FROM stock_names").fetchall())
        trade_days = _known_trade_days(conn, probe_start, newest)
        if len(trade_days) < 15:
            raise ValueError("本地交易日数量不足，至少需要 15 个交易日")
        sim_days = trade_days[-days:]
        sim_start = sim_days[0]
        warmup_ts = pd.Timestamp(sim_start) - pd.Timedelta(days=PICK_LOOKBACK_DAYS)
        warmup_start = warmup_ts.strftime("%Y-%m-%d")
        warmup_prev = (warmup_ts - pd.Timedelta(days=1)).strftime("%Y-%m-%d")
        # 读取上证指数基准日线（sh.000001），用于超额收益对比、大盘择时与行情阶段拆解
        bench_rows = conn.execute(
            "SELECT date, close, pctChg FROM daily WHERE code='sh.000001' AND date>=? AND date<=? ORDER BY date",
            (warmup_prev, newest),
        ).fetchall()
    index_close = {d: float(px) for d, px, _ in bench_rows if _finite(px) and px > 0}
    index_changes = {d: float(pct) for d, _, pct in bench_rows if d in index_close and _finite(pct)}
    if (any(d not in index_close for d in sim_days)
            or c.get("market_guard_enabled") and c.get("market_max_idx_drop", 0) > 0
            and any(d not in index_changes for d in sim_days[:-1])):
        # Reuse the chart's bounded, cached history request; never add an index to the stock universe.
        index_frame = sync.fetch_kline_history("sh.000001", end_str=newest)
        if index_frame is not None and not index_frame.empty:
            remote_close = {pd.Timestamp(d).strftime("%Y-%m-%d"): float(px)
                            for d, px in zip(index_frame["date"], index_frame["close"])
                            if _finite(px) and px > 0 and pd.Timestamp(d) <= pd.Timestamp(newest)}
            remote_days = sorted(remote_close)
            previous_day = dict(zip(trade_days[1:], trade_days))
            remote_changes = {d: (remote_close[d] / remote_close[prev] - 1) * 100
                              for prev, d in zip(remote_days, remote_days[1:]) if previous_day.get(d) == prev}
            # Replace only with a complete, coherent series; never splice different index price scales.
            if all(d in remote_close for d in sim_days) and all(d in remote_changes for d in sim_days[:-1]):
                index_close, index_changes = remote_close, remote_changes

    st_days = _backtest_st_days(warmup_start, newest, db_path, version)
    st_codes = {code for code, _ in st_days}
    frames = engine.load_market_arrays(warmup_start, newest, *version)
    if not frames:
        raise ValueError("所选回放区间无行情数据")

    # Compare one complete series over exactly the same window. Never pass a proxy to the index guard.
    if "sh.000001" in frames:
        frames = {code: item for code, item in frames.items() if code != "sh.000001"}
    use_index = all(day in index_close for day in sim_days)
    breadth = {}
    needs_breadth = c.get("market_guard_enabled") and c.get("market_min_up_ratio", 0) > 0
    if not use_index or needs_breadth:
        # Only scan the replay window; no lists of millions of per-stock floats.
        width = len(sim_days)
        totals = {d: [0., 0, 0, 0] for d in sim_days}
        for dates, _, _, _, _, volume, _, _, changes in frames.values():
            for day, vol, pct in zip(dates[-width:], volume[-width:], changes[-width:]):
                row = totals.get(day)
                if row is None or not (0 < vol < math.inf and math.isfinite(pct)):
                    continue
                row[0] += float(pct)
                row[1] += 1
                if pct > 0:
                    row[2] += 1
                elif pct < 0:
                    row[3] += 1
        breadth = {d: {"up_cnt": up, "down_cnt": down} for d, (_, _, up, down) in totals.items()}
    if use_index:
        bench_close = index_close
        benchmark_name = "上证指数"
    else:
        bench_close = {}
        nav = 100.
        for d, (total, count, _, _) in totals.items():
            if not count:
                bench_close.clear()
                break
            nav *= 1. + total / count / 100
            bench_close[d] = nav
        benchmark_name = "本地股票等权" if bench_close else ""
    bench_base = bench_close.get(sim_start)
    missing_index_days = sum(d not in index_changes for d in sim_days[:-1]) if (
        c.get("market_guard_enabled") and c.get("market_max_idx_drop", 0) > 0) else 0

    # 预计算每只股票的因果指标（所有指标均严格依赖历史，无未来函数）
    stock_data = {}
    day_index_by_code = {}
    for code, item in frames.items():
        if exclude_gem and (code.startswith("sz.30") or code.startswith("sh.68")):
            continue
        name = name_map.get(code, code)
        if len(item[0]) < engine.MIN_SCREEN_BARS:
            continue
        dates, o, h, l, cl, v, amt, turn, pct = item
        feat = engine._cached_indicators(code, item, trim=False)
        if feat is None:
            continue
        dmap = {d if type(d) is str else str(d): i for i, d in enumerate(dates) if 0 < v[i] < math.inf}
        stock_data[code] = (name, dates, o, h, l, cl, v, amt, turn, pct, feat)
        day_index_by_code[code] = dmap

    initial_cash = float(c["initial_cash"])
    cash = initial_cash
    positions = {}  # code -> dict
    pending_buys = []  # 前一日收盘选出的次日开盘待买列表
    trades = []
    equity_rows = []
    max_pos = int(c["max_positions"])
    stop_loss_pct = float(c["stop_loss_pct"])
    use_draw = bool(c.get("use_drawing_filter", True))
    max_chase_pct = float(c.get("max_chase_pct", 0.0))
    max_5d_gain = float(c.get("max_5d_gain_pct", 0.0))
    min_vol_ratio = float(c.get("min_vol_ratio", 0.0))
    max_per_ind = int(c.get("max_per_industry", 0))
    ind_cache = {}
    rejections = Counter()

    def _bt_ind(code_k):
        if code_k not in ind_cache:
            ind_cache[code_k] = _primary_industry(code_k)
        return ind_cache[code_k]

    for day_i, day_s in enumerate(sim_days):
        # 1. T+1 开盘执行昨日收盘选出的买入信号
        if pending_buys and len(positions) < max_pos:
            cd_msg = _check_account_cooldown(c, trades, equity_rows, day_s, known_days=sim_days)
            if cd_msg:
                rejections["账户冷静期暂停开新仓"] += 1
                pending_buys = []
        if pending_buys and len(positions) < max_pos:
            for cand in pending_buys:
                if len(positions) >= max_pos:
                    break
                code = cand["code"]
                if code in positions:
                    continue
                if max_per_ind > 0:
                    c_ind = _bt_ind(code)
                    if c_ind and sum(1 for pc in positions if _bt_ind(pc) == c_ind) >= max_per_ind:
                        rejections["同行业持仓已达上限"] += 1
                        continue
                if exclude_st and (code, day_s) in st_days:
                    continue
                idx = day_index_by_code.get(code, {}).get(day_s)
                if idx is None or idx < 1:
                    continue
                name, _, o, h, l, cl, v, _, _, pct, _ = stock_data[code]
                op_px = float(o[idx])
                prev_cl = float(cl[idx - 1])
                if not 0 < op_px < math.inf:
                    continue
                # Paper fills use the opening quote; no future high/low is used to infer a queue result.
                ratio = sync._board_limit_ratio(code, "ST" if (code, day_s) in st_days else "", day_s)
                upper = sync._price_limit(prev_cl, ratio)
                lower = sync._price_limit(prev_cl, -ratio)
                if _board_entry_error(op_px, upper, lower):
                    rejections["涨跌停价格缺失或越界"] += 1
                    continue
                if c.get("block_limit_up_buy") and op_px >= upper - .00501:
                    rejections["开盘涨停，按设置不买入"] += 1
                    continue
                frame = frames[code]
                if str(frame[0][idx-1]) != cand["signal_date"]:
                    continue
                remaining = [(p, float(stock_data[pc][2][day_index_by_code[pc][day_s]])
                              if day_s in day_index_by_code[pc] else p["last_close"]) for pc, p in positions.items()]
                plan = _size_buy(op_px, c, cash, remaining, cand["stop_loss"], cand["take_profit"], upper, lower, code=code, atr14=cand.get("atr14"))
                if not plan["allowed"]:
                    rejections.update(plan["reasons"])
                    continue
                exec_px, shares, amt, fee = plan["entry_price"], plan["shares"], plan["amount"], plan["fee"]
                cash = round(cash - amt - fee, 2)
                sl = plan["stop_loss"]
                positions[code] = {
                    "code": code, "name": name, "shares": shares, "cost_price": exec_px,
                    "buy_fee": fee, "buy_date": day_s, "buy_day_i": day_i,
                    "strategy": cand["strategy"], "stop_loss": sl,
                    "take_profit": plan["take_profit"], "high_water": exec_px, "last_close": exec_px,
                    "partial_sold": False,
                }
                trades.append({
                    "trade_date": day_s, "trade_time": "09:30:00", "action": "BUY",
                    "code": code, "name": name, "price": exec_px, "shares": shares,
                    **_replay_price_details(op_px, exec_px, shares, "BUY", "09:30:00"),
                    "amount": amt, "fee": fee, "pnl": None, "pnl_pct": None,
                    "strategy": cand["strategy"], "reason": cand["reason"],
                })
        pending_buys = []

        # 2. 持仓日内/收盘检查止盈止损（严格 T+1：buy_day_i < day_i）
        for code, p in list(positions.items()):
            idx = day_index_by_code.get(code, {}).get(day_s)
            if idx is None:
                continue
            name, _, o, h, l, cl, v, _, _, pct, _ = stock_data[code]
            op_px, hi_px, lo_px, cl_px = float(o[idx]), float(h[idx]), float(l[idx]), float(cl[idx])
            if math.isfinite(cl_px) and cl_px > 0:
                p["last_close"], p["last_close_date"] = cl_px, day_s
            if p["buy_day_i"] >= day_i:
                p["high_water"] = max(p["high_water"], hi_px)
                continue

            # At most one reduction and one final exit. Do not expose today's high to the trailing rule early.
            day_high = hi_px
            for attempt in range(2):
                signal = _replay_exit_signal(p, c, op_px, hi_px, lo_px, cl_px,
                                             day_i - p["buy_day_i"], opening=attempt == 0)
                if signal is None:
                    break
                sell_px, sell_reason, sell_time, is_partial = signal
                # A later close cannot block an opening fill. Do not clamp an out-of-band
                # trigger up to a price that never traded on a nonstandard session.
                raw_px = op_px if sell_time == "09:30:00" else max(lo_px, min(hi_px, sell_px))
                rule_name = "ST" if (code, day_s) in st_days else ""
                ratio = sync._board_limit_ratio(code, rule_name, day_s)
                previous = float(cl[idx - 1])
                upper, lower = sync._price_limit(previous, ratio), sync._price_limit(previous, -ratio)
                if _board_entry_error(raw_px, upper, lower):
                    rejections["卖出参考价超出可核验范围"] += 1
                    break
                if is_limit_down(code, rule_name, None, price=raw_px, limit_down_px=lower, trade_date=day_s):
                    break
                sell_sh = _partial_sell_shares(code, p["shares"], c["partial_tp_ratio"]) if is_partial else p["shares"]
                exec_px = max(_slippage_price(raw_px, -float(c["slippage_bps"])), lower)
                amt = round(sell_sh * exec_px, 2)
                fee = calc_sell_fee(amt, c)
                buy_fee = db.allocated_buy_fee(p["buy_fee"], sell_sh, p["shares"])
                buy_total = round(sell_sh * p["cost_price"] + buy_fee, 2)
                pnl = round(amt - fee - buy_total, 2)
                pnl_pct = round((pnl / buy_total) * 100.0, 2) if buy_total > 0 else 0.0
                cash = round(cash + amt - fee, 2)
                trades.append({
                    "trade_date": day_s, "trade_time": sell_time, "action": "SELL",
                    "code": code, "name": p["name"], "price": exec_px, "shares": sell_sh,
                    **_replay_price_details(raw_px, exec_px, sell_sh, "SELL", sell_time),
                    "amount": amt, "fee": fee, "pnl": pnl, "pnl_pct": pnl_pct,
                    "strategy": p["strategy"], "reason": sell_reason,
                })
                if not is_partial:
                    positions.pop(code)
                    break
                p["buy_fee"] = round(max(0.0, p["buy_fee"] - buy_fee), 2)
                p["shares"] -= sell_sh
                p["partial_sold"] = True
                p["stop_loss"] = max(p["stop_loss"], round(p["cost_price"] * 1.003, 2))
                if sell_time != "09:30:00":
                    # The day's low may precede a reduction. Only the close is certainly subsequent;
                    # a higher target must also have been crossed after this upward trigger.
                    op_px, lo_px = raw_px, min(raw_px, cl_px)
            p["high_water"] = max(p["high_water"], day_high)

        # 3. 当日收盘记净值
        carried = [
            {"code": p["code"], "name": p["name"], "shares": p["shares"],
             "source": "last_available_close" if p.get("last_close_date") else "simulated_entry",
             "price_date": p.get("last_close_date", p["buy_date"]), "price": p["last_close"],
             "market_value": round(p["shares"] * p["last_close"], 2)}
            for p in positions.values() if p.get("last_close_date") != day_s
        ]
        mv_close = round(sum(p["shares"] * p["last_close"] for p in positions.values()), 2)
        tot_eq = round(cash + mv_close, 2)
        ret_pct = ((tot_eq / initial_cash) - 1.0) * 100.0 if initial_cash > 0 else 0.0
        bench_ret = round(((bench_close[day_s] / bench_base) - 1.0) * 100.0, 2) if (bench_base and day_s in bench_close) else None
        equity_rows.append({
            "day": day_s, "cash": round(cash, 2), "market_value": mv_close,
            "total_equity": tot_eq, "return_pct": round(ret_pct, 2), "bench_pct": bench_ret,
            "positions_cnt": len(positions), "carried_positions": carried,
        })

        # 4. 收盘后选出明日开盘待买好票（仅当有空仓且非最后一天）
        if day_i >= len(sim_days) - 1 or len(positions) >= max_pos:
            continue
        if c.get("market_guard_enabled"):
            if _check_market_guard(c, breadth.get(day_s), idx_pct=index_changes.get(day_s)):
                rejections["大盘弱势停买"] += 1
                continue

        day_hits = []
        rps_vals = {}
        rps_eligible = set()
        signal_start = (pd.Timestamp(day_s) - pd.Timedelta(days=PICK_LOOKBACK_DAYS)).strftime("%Y-%m-%d")
        for code, tup in stock_data.items():
            if (exclude_st and (code, day_s) in st_days) or (not need_rps and code in positions):
                continue
            idx = day_index_by_code[code].get(day_s)
            if idx is None or idx + 1 < engine.MIN_SCREEN_BARS:
                continue
            name, dates, o, h, l, cl, v, amt, turn, pct, feat = tup
            if not (0 < l[idx] <= cl[idx] <= h[idx] < math.inf
                    and l[idx] <= o[idx] <= h[idx]):
                continue
            # Rank the same-session universe first. Holdings and liquidity thresholds
            # affect eligibility, never the cross-sectional denominator.
            if need_rps and idx >= 120 and 0 < cl[idx - 120] < math.inf:
                rps_vals[code] = cl[idx] / cl[idx - 120] - 1.0
            if code in positions or not (math.isfinite(amt[idx]) and amt[idx] >= min_amt_yuan):
                continue
            if not (math.isfinite(turn[idx]) and .5 <= turn[idx] <= 30):
                continue
            if not math.isfinite(pct[idx]) or (pct[idx] < 0 and not pullbacks):
                continue
            rule_name = "ST" if (code, day_s) in st_days else ""
            if is_limit_up(code, rule_name, pct[idx], price=float(cl[idx]), trade_date=day_s, prev_close=float(cl[idx - 1])):
                continue
            if need_rps and pct[idx] >= 0:
                rps_eligible.add(code)
            active_strats = eval_strats if pct[idx] >= 0 else pullbacks
            if not active_strats:
                continue
            lim = engine._limit_pct_threshold(code, rule_name, day_s)
            end_i = idx + 1
            sliced = (
                feat[0][:end_i], feat[1][:end_i], feat[2][:end_i], feat[3][:end_i],
                feat[4][:end_i], feat[5][:end_i], feat[6][:end_i], feat[7][:end_i],
                feat[8][:end_i], feat[9][:end_i], feat[10][:end_i], feat[11][:end_i],
                feat[12][:end_i], feat[13][:end_i], feat[14][:end_i], feat[15][:end_i],
                feat[16][:end_i], feat[17][:end_i], feat[18][:end_i],
            )
            pattern_bars = None
            if "下降楔形策略" in active_strats:
                lo_i = int(np.searchsorted(dates, signal_start))
                pattern_bars = (h[lo_i:end_i], l[lo_i:end_i], cl[lo_i:end_i], v[lo_i:end_i])
            if code in st_codes:
                previous_day = str(dates[idx - 1])
                previous_limit = engine._limit_pct_threshold(code, "ST" if (code, previous_day) in st_days else "", previous_day)
                recent_limit = any(
                    pct[j] >= engine._limit_pct_threshold(code, "ST" if (code, str(dates[j])) in st_days else "", str(dates[j]))
                    for j in range(max(0, idx - 10), idx))
                hits = engine._eval_strategies_np(sliced, active_strats, limit_pct=lim,
                                                 previous_limit_pct=previous_limit, recent_limit=recent_limit,
                                                 pattern_bars=pattern_bars)
            else:
                hits = engine._eval_strategies_np(sliced, active_strats, limit_pct=lim, pattern_bars=pattern_bars)
            if hits:
                score = _replay_score(len(hits), pct[idx], turn[idx], amt[idx])
                day_hits.append({
                    "code": code, "name": name, "price": float(cl[idx]), "idx": idx,
                    "score": score, "strategy": hits[0][0], "hit_cnt": len(hits),
                    "amount_yi": float(amt[idx]) / 1e8,
                    "reason": f"{hits[0][0]}：{hits[0][1]}", "stop_loss": None, "take_profit": None,
                })

        if need_rps and rps_vals:
            ser = pd.Series(rps_vals)
            ranks = ser.rank(pct=True) * 100.0
            hit_map = {x["code"]: x for x in day_hits}
            for code, rk in ranks.items():
                if rk < 90.0 or code not in rps_eligible:
                    continue
                idx = day_index_by_code[code][day_s]
                name, _, _, h, _, cl, _, amt, turn, pct, _ = stock_data[code]
                if cl[idx] >= float(np.nanmax(h[max(0, idx - 119): idx + 1])) * 0.9:
                    if code in hit_map:
                        hit_map[code]["hit_cnt"] += 1
                        hit_map[code]["score"] = _replay_score(hit_map[code]["hit_cnt"], pct[idx], turn[idx], amt[idx])
                        if "RPS强势突破" not in hit_map[code]["reason"]:
                            hit_map[code]["reason"] += f" · RPS强势突破（{rk:.1f}）"
                    else:
                        day_hits.append({
                            "code": code, "name": name, "price": float(cl[idx]), "idx": idx,
                            "score": _replay_score(1, pct[idx], turn[idx], amt[idx]),
                            "strategy": "RPS强势突破", "hit_cnt": 1,
                            "amount_yi": float(amt[idx]) / 1e8,
                            "reason": f"RPS强势突破（{rk:.1f}）", "stop_loss": None, "take_profit": None,
                        })

        day_hits.sort(key=_pick_sort_key)
        # Same 28-candidate limit as selection; drawings only see data through day_s.
        fast_draw = _can_use_fast_drawing()
        filtered = []
        for cand in day_hits[:28]:
            tup = stock_data[cand["code"]]
            idx = cand["idx"]
            _, dates, o, h, l, cl, v, amt, turn, pct, _ = tup
            # Match select_good_stocks: apply these checks after the initial shortlist.
            if max_chase_pct > 0 and pct[idx] > max_chase_pct:
                continue
            if max_5d_gain > 0 and cl[idx - 5] > 0 and (cl[idx] / cl[idx - 5] - 1.0) * 100 > max_5d_gain:
                continue
            if min_vol_ratio > 0:
                v_win = v[idx - 5:idx]
                ma5v = float(np.nanmean(v_win)) if np.any(np.isfinite(v_win)) else float("nan")
                if not (_finite(ma5v) and ma5v > 0 and v[idx] / ma5v >= min_vol_ratio):
                    continue
            if use_draw:
                lo_i = max(0, idx - 219, int(np.searchsorted(dates, signal_start)))
                if fast_draw:
                    di = _evaluate_drawing_arrays(
                        tup[2][lo_i: idx + 1], tup[3][lo_i: idx + 1],
                        tup[4][lo_i: idx + 1], tup[5][lo_i: idx + 1],
                        tup[6][lo_i: idx + 1], cand["price"], stop_loss_pct,
                    )
                else:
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
            if cand["score"] >= float(c["min_score"]):
                filtered.append(cand)
        pending_buys = []
        for cand in sorted(filtered, key=_pick_sort_key):
            tup_c = stock_data[cand["code"]]
            idx_c = cand["idx"]
            if c["atr_sizing_enabled"]:
                cand["atr14"] = _calc_atr14(tup_c[3][: idx_c + 1], tup_c[4][: idx_c + 1], tup_c[5][: idx_c + 1])
            cand["signal_date"] = day_s
            pending_buys.append(cand)

    final_eq = equity_rows[-1]["total_equity"] if equity_rows else initial_cash
    metrics = _compute_metrics(initial_cash, final_eq, equity_rows, trades)
    metrics["days"] = len(sim_days)
    metrics["start_date"] = sim_start
    metrics["end_date"] = sim_days[-1]
    metrics["open_positions"] = len(positions)
    metrics["total_slippage_cost"] = round(sum(t["slippage_cost"] for t in trades), 2)
    metrics["benchmark_name"] = benchmark_name
    metrics["missing_index_days"] = missing_index_days
    bench_final = equity_rows[-1]["bench_pct"]
    metrics["benchmark_return_pct"] = bench_final
    metrics["excess_return_pct"] = round(metrics["total_return_pct"] - bench_final, 2) if bench_final is not None else None

    # 按月度基准走势拆解为 上涨市 / 震荡市 / 下跌市 三类行情表现
    regimes = []
    if bench_base and equity_rows:
        by_month = {}
        for idx_r, row in enumerate(equity_rows):
            ym = row["day"][:7]
            by_month.setdefault(ym, []).append((idx_r, row))
        buckets = {k: {"regime": k, "days": 0, "strat_comp": 1.0, "bench_comp": 1.0, "trades": 0, "wins": 0}
                   for k in ("上涨市", "震荡市", "下跌市")}
        sells_by_day = {}
        for t in trades:
            if t.get("action") == "SELL" and t.get("pnl") is not None:
                sells_by_day.setdefault(t["trade_date"], []).append(float(t["pnl"]))
        for ym, grp in by_month.items():
            first_i, last_i = grp[0][0], grp[-1][0]
            prev_eq = equity_rows[first_i - 1]["total_equity"] if first_i > 0 else initial_cash
            end_eq = equity_rows[last_i]["total_equity"]
            m_strat = (end_eq / prev_eq - 1.0) if prev_eq > 0 else 0.0
            prev_b = bench_close[equity_rows[first_i - 1]["day"]] if first_i else bench_base
            m_bench = bench_close[equity_rows[last_i]["day"]] / prev_b - 1.0
            label = "上涨市" if m_bench > 0.02 else ("下跌市" if m_bench < -0.02 else "震荡市")
            bk = buckets[label]
            bk["days"] += len(grp)
            bk["strat_comp"] *= (1.0 + m_strat)
            bk["bench_comp"] *= (1.0 + m_bench)
            for _, r in grp:
                for pv in sells_by_day.get(r["day"], ()):
                    bk["trades"] += 1
                    if pv > 0:
                        bk["wins"] += 1
        for bk in buckets.values():
            if bk["days"] > 0:
                sp = round((bk["strat_comp"] - 1.0) * 100.0, 2)
                bp = round((bk["bench_comp"] - 1.0) * 100.0, 2)
                regimes.append({
                    "regime": bk["regime"],
                    "days": bk["days"],
                    "strategy_pct": sp,
                    "bench_pct": bp,
                    "excess_pct": round(sp - bp, 2),
                    "trades": bk["trades"],
                    "win_rate": round(100.0 * bk["wins"] / bk["trades"], 1) if bk["trades"] else None,
                })
    metrics["regimes"] = regimes
    affected = [r["carried_positions"] for r in equity_rows if r["carried_positions"]]
    ending = equity_rows[-1]["carried_positions"]
    valuation_summary = {
        "affected_days": len(affected),
        "affected_codes": len({p["code"] for group in affected for p in group}),
        "ending_count": len(ending),
        "ending_market_value": round(sum(p["market_value"] for p in ending), 2),
    }
    return {
        "metrics": metrics,
        "valuation_summary": valuation_summary,
        "turnover_coverage": _replay_turnover_coverage(frames, sim_days),
        "equity": equity_rows,
        "trades": list(reversed(trades)),
        "data_revision": version[2],
        "execution_version": EXECUTION_VERSION,
        "algorithm_enabled": False,
        "ranking_rule": PICK_RANKING_RULE,
        "risk_locked": False,
        "account_lock_enabled": False,
        "market_filter_enabled": bool(c.get("market_guard_enabled")),
        "fundamental_filter_enabled": False,
        "near_limit_filter_enabled": False,
        "rejections": dict(rejections),
        "data_warnings": ["日线近似回放：收盘选股，次日09:30模拟买入；未还原自动交易的盘中买入时段。",
                          "按当前可用股票范围回放，未包含完整历史退市股票；使用前复权日线模拟成交。",
                          "按所选策略积分排序，使用配置的单股仓位、费用与整手预算；盘中人气、资金、强势板块、同概念持仓上限、分时均价、冲高回落和多轮确认未参与回放。",
                          "日线无法确认高低价出现的先后，盘中同时满足止盈止损时优先保护退出；盘中减仓后，仅按可确认的后续价格检查余仓，可能遗漏当日回撤。",
                          "胜率按每笔卖出统计，包含分批减仓；盈亏比为平均盈利金额除以平均亏损金额，不代表买入赚钱的概率。",
                          "参考价为触发价按分取整；模拟价已计入滑点，可能超出当日价格范围。滑点成本不重复扣款，日线无法确认排队成交或盘中触发时刻。"]
                         + ([f"{missing_index_days} 个信号日缺少上证涨跌幅，未模拟对应日期的指数熔断，等权基准仅供对比。"] if missing_index_days else [])
                         + ([f"{len(affected)} 个交易日部分持仓缺少当日收盘价，按最近可用价格估值，期末涉及 {len(ending)} 只。"] if affected else []),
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
