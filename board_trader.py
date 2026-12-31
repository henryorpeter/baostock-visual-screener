"""KLineRadar 独立资金子交易台引擎：支持打板、爱坤战法与龙头主线，资金与主模拟盘完全隔离。"""

from datetime import datetime
import json
import logging
import re
import threading
import time

import arbitrage
import db
import engine
import paper_trader as pt
import resident
import sync

VALID_DESKS = ("board", "tail", "leader")

DEFAULT_DESK_CONFIGS = {
    "board": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 2,
        "max_pos_pct": 45.0,
        "min_rush_score": 70,
        "max_dist_limit_pct": 2.0,
        "min_amount_yi": 1.5,
        "require_sector_assist": False,
        "prewarn_enabled": True,
        "prewarn_dist_pct": 4.0,
        "prewarn_min_score": 65,
        "buy_start_time": "09:35",
        "buy_end_time": "14:30",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 3.0,
        "profit_drawdown_pct": 2.0,
        "exit_time": "14:45",
        "skip_one_word": True,
        "exclude_st": True,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 10.0,
    },
    "tail": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 2,
        "max_pos_pct": 45.0,
        "tail_mode": "standard",
        "min_score": 75,
        "min_amount_yi": 1.2,
        "buy_start_time": "14:30",
        "buy_end_time": "14:55",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 2.0,
        "profit_drawdown_pct": 1.0,
        "exit_time": "14:50",
        "exclude_st": True,
        "exclude_kcb": False,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 5.0,
    },
    "leader": {
        "enabled": False,
        "initial_cash": 50000.0,
        "max_positions": 3,
        "max_pos_pct": 33.0,
        "buy_start_time": "09:40",
        "buy_end_time": "14:45",
        "stop_loss_pct": 5.0,
        "profit_activate_pct": 8.0,
        "profit_drawdown_pct": 3.0,
        "max_hold_days": 5,
        "max_open_times": 2,
        "ma5_exit_enabled": True,
        "min_buy_pct": -3.0,
        "max_buy_pct": 7.5,
        "use_core_leaders": True,
        "use_capacity_leaders": True,
        "use_trend_midcaps": True,
        "use_memory_leaders": True,
        "only_mainline_trend": False,
        "pause_on_ice_phase": True,
        "trend_only_on_divergence": True,
        "require_vwap_above": True,
        "loss_streak_limit": 2,
        "week_drawdown_limit": 3.0,
        "cooldown_days": 2,
        "confirm_rounds": 2,
        "max_vwap_gap_pct": 3.0,
        "max_intraday_pullback_pct": 3.0,
        "exclude_st": True,
        "exclude_gem_star": False,
        "commission_rate": 0.00025,
        "stamp_duty_rate": 0.0005,
        "slippage_bps": 5.0,
    },
}

_DESK_LABEL = {"board": "打板专用仓", "tail": "IKUN战法独立仓", "leader": "龙头主线独立仓"}
_TIME_RE = re.compile(r"^(?:[01][0-9]|2[0-3]):[0-5][0-9]$")


def _now_cn():
    return sync._quote_now()


def _finite(v):
    return pt._finite(v)


def _normalize_time(val, default, lo, hi):
    s = str(val or "").strip()
    if not _TIME_RE.fullmatch(s):
        return default
    return s if lo <= s <= hi else default


def _normalize_config(desk_id, raw):
    base = DEFAULT_DESK_CONFIGS[desk_id]
    cfg = dict(base)
    if isinstance(cfg.get("strategies"), list):
        cfg["strategies"] = list(cfg["strategies"])
    if not isinstance(raw, dict):
        return cfg
    for bk in (
        "enabled", "skip_one_word", "exclude_st", "exclude_kcb", "exclude_gem_star",
        "require_sector_assist", "prewarn_enabled",
        "ma5_exit_enabled", "use_core_leaders", "use_capacity_leaders",
        "use_trend_midcaps", "use_memory_leaders", "only_mainline_trend", "pause_on_ice_phase",
        "trend_only_on_divergence", "require_vwap_above",
    ):
        if bk in cfg and isinstance(raw.get(bk), bool):
            cfg[bk] = raw[bk]
    cfg["initial_cash"] = pt._clamp_float(raw.get("initial_cash"), cfg["initial_cash"], 10000.0, 1e8)
    cfg["max_positions"] = pt._clamp_int(raw.get("max_positions"), cfg["max_positions"], 1, 10)
    cfg["max_pos_pct"] = pt._clamp_float(raw.get("max_pos_pct"), cfg["max_pos_pct"], 10.0, 100.0)
    cfg["stop_loss_pct"] = pt._clamp_float(raw.get("stop_loss_pct"), cfg["stop_loss_pct"], 1.0, 20.0)
    cfg["profit_activate_pct"] = pt._clamp_float(raw.get("profit_activate_pct"), cfg["profit_activate_pct"], 0.1, 30.0)
    cfg["profit_drawdown_pct"] = pt._clamp_float(raw.get("profit_drawdown_pct"), cfg["profit_drawdown_pct"], 0.1, 15.0)
    cfg["commission_rate"] = pt._clamp_float(raw.get("commission_rate"), cfg["commission_rate"], 0.0, 0.005)
    cfg["stamp_duty_rate"] = pt._clamp_float(raw.get("stamp_duty_rate"), cfg["stamp_duty_rate"], 0.0, 0.005)
    cfg["slippage_bps"] = pt._clamp_float(raw.get("slippage_bps"), cfg["slippage_bps"], 0.0, 100.0)
    if desk_id == "board":
        cfg["min_rush_score"] = pt._clamp_int(raw.get("min_rush_score"), cfg["min_rush_score"], 1, 99)
        cfg["max_dist_limit_pct"] = pt._clamp_float(raw.get("max_dist_limit_pct"), cfg["max_dist_limit_pct"], 0.0, 10.0)
        cfg["min_amount_yi"] = pt._clamp_float(raw.get("min_amount_yi"), cfg["min_amount_yi"], 0.0, 200.0)
        cfg["prewarn_dist_pct"] = pt._clamp_float(raw.get("prewarn_dist_pct"), cfg["prewarn_dist_pct"], 0.5, 8.0)
        cfg["prewarn_min_score"] = pt._clamp_int(raw.get("prewarn_min_score"), cfg["prewarn_min_score"], 1, 99)
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "09:30", "14:50")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "09:35", "14:55")
        cfg["exit_time"] = _normalize_time(raw.get("exit_time"), cfg["exit_time"], "09:35", "14:56")
    elif desk_id == "leader":
        for key, lo, hi in (("week_drawdown_limit", 0.5, 10.0),
                            ("max_vwap_gap_pct", 0.5, 8.0), ("max_intraday_pullback_pct", 0.5, 8.0)):
            cfg[key] = pt._clamp_float(raw.get(key), cfg[key], lo, hi)
        for key, lo, hi in (("confirm_rounds", 2, 3), ("loss_streak_limit", 1, 5), ("cooldown_days", 1, 5)):
            cfg[key] = pt._clamp_int(raw.get(key), cfg[key], lo, hi)
        cfg["max_hold_days"] = pt._clamp_int(raw.get("max_hold_days"), cfg["max_hold_days"], 1, 30)
        cfg["max_open_times"] = pt._clamp_int(raw.get("max_open_times"), cfg["max_open_times"], 0, 20)
        cfg["min_buy_pct"] = pt._clamp_float(raw.get("min_buy_pct"), cfg["min_buy_pct"], -9.5, 5.0)
        cfg["max_buy_pct"] = pt._clamp_float(raw.get("max_buy_pct"), cfg["max_buy_pct"], 1.0, 19.0)
        if cfg["min_buy_pct"] >= cfg["max_buy_pct"]:
            cfg["min_buy_pct"], cfg["max_buy_pct"] = base["min_buy_pct"], base["max_buy_pct"]
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "09:30", "14:50")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "09:35", "14:55")
    else:
        cfg["tail_mode"] = "relaxed" if str(raw.get("tail_mode") or "").strip().lower() == "relaxed" else "standard"
        cfg["min_score"] = pt._clamp_int(raw.get("min_score"), cfg["min_score"], 0, 100)
        cfg["min_amount_yi"] = pt._clamp_float(raw.get("min_amount_yi"), cfg["min_amount_yi"], 0.0, 200.0)
        cfg["buy_start_time"] = _normalize_time(raw.get("buy_start_time"), cfg["buy_start_time"], "14:25", "14:55")
        cfg["buy_end_time"] = _normalize_time(raw.get("buy_end_time"), cfg["buy_end_time"], "14:26", "14:56")
        cfg["exit_time"] = _normalize_time(raw.get("exit_time"), cfg["exit_time"], "09:30", "14:56")
    if cfg["buy_start_time"] >= cfg["buy_end_time"]:
        cfg["buy_start_time"], cfg["buy_end_time"] = base["buy_start_time"], base["buy_end_time"]
    return cfg


def get_config(desk_id):
    raw = db._setting_get(f"desk_config_{desk_id}", "")
    if not raw:
        return _normalize_config(desk_id, {})
    try:
        return _normalize_config(desk_id, json.loads(raw))
    except Exception:
        return _normalize_config(desk_id, {})


def any_enabled():
    return any(get_config(d).get("enabled") for d in VALID_DESKS)


def save_config(desk_id, patch):
    cur = get_config(desk_id)
    if isinstance(patch, dict):
        cur.update(patch)
    cfg = _normalize_config(desk_id, cur)
    db._setting_set(f"desk_config_{desk_id}", json.dumps(cfg, ensure_ascii=False))
    with db.connect(timeout=15) as conn:
        has_activity = (
            conn.execute("SELECT 1 FROM desk_positions WHERE desk_id=? LIMIT 1", (desk_id,)).fetchone()
            or conn.execute("SELECT 1 FROM desk_trades WHERE desk_id=? LIMIT 1", (desk_id,)).fetchone()
        )
        if not has_activity:
            acct = db.desk_account_get(desk_id, cfg["initial_cash"], connection=conn)
            if abs(acct["initial_cash"] - cfg["initial_cash"]) > 1e-6:
                now_str = _now_cn().strftime("%Y-%m-%d %H:%M:%S")
                conn.execute(
                    "UPDATE desk_account SET initial_cash=?, cash=?, updated_at=? WHERE desk_id=?",
                    (cfg["initial_cash"], cfg["initial_cash"], now_str, desk_id),
                )
    return cfg


def is_one_word_board(quote):
    """识别开盘一字板（最低价=最高价=涨停价）或已封死无卖盘（ask_vol==0）。"""
    if not isinstance(quote, dict):
        return False
    lu = quote.get("limit_up")
    lo, hi, px = quote.get("low"), quote.get("high"), quote.get("price")
    if _finite(lu) and _finite(lo) and _finite(hi) and float(lu) > 0:
        if abs(float(lo) - float(lu)) <= 0.011 and abs(float(hi) - float(lu)) <= 0.011:
            return True
    ask_vol = quote.get("ask_vol")
    if _finite(lu) and _finite(px) and abs(float(px) - float(lu)) <= 0.011 and _finite(ask_vol) and float(ask_vol) <= 0:
        return True
    return False


def _is_gem_star(code):
    return str(code or "").startswith(("sz.300", "sz.301", "sz.302", "sh.688", "sh.689"))


def _fresh_leader_time(stamp, now, *, display=False):
    if stamp is None or stamp > now or sync._market_phase(stamp) != sync._market_phase(now):
        return False
    # 收盘快照可供当天查看；买入与连续确认始终执行 45 秒时限。
    return (display and now.hour >= 15) or (now - stamp).total_seconds() <= 45


def _leader_quote_error(q, now, side=None, shares=0):
    error = pt._execution_quote_error(q, now)
    if error:
        return error
    price = q["price"]
    error = pt._board_entry_error(price, q.get("limit_up"), q.get("limit_down"), no_price_limit=q.get("no_price_limit"))
    if error:
        return error
    if (not all(_finite(q.get(k)) and q[k] > 0 for k in ("prev_close", "low", "high", "amount", "volume"))
            or not q["limit_down"] <= q["low"] <= price <= q["high"] <= q["limit_up"]
            or abs((price / q["prev_close"] - 1) * 100 - q["pctChg"]) > .06):
        return "报价或成交量额异常，暂停模拟成交"
    if not side:
        return ""
    px, qty = q.get("best_" + side), q.get("best_" + side + "_shares")
    label = "卖一" if side == "ask" else "买一"
    if (not _finite(px) or round(px, 2) != px or not q["limit_down"] <= px <= q["limit_up"]
            or not _finite(qty) or qty < max(1, shares) or int(qty) != qty):
        return f"{label}报价缺失或挂单不足，暂不成交"
    if _finite(q.get("best_bid")) and _finite(q.get("best_ask")) and 0 < q["best_ask"] <= q["best_bid"]:
        return "买卖盘口交叉，暂不成交"
    return ""


def _leader_risk(cfg, acct, remaining, quotes, now, phase):
    today = now.date().isoformat()
    if any(_leader_quote_error(quotes.get(p["code"]), now) for p, _ in remaining):
        return "持仓报价待核验，暂停开新仓", cfg
    sells = [t for t in db.desk_trades_load("leader", limit=60) if t["action"] == "SELL"]
    history = [r for r in db.desk_equity_load("leader", limit=5) if r["day"] < today]
    if len(history) < 4:
        history.insert(0, {"total_equity": acct["initial_cash"]})
    equity = round(acct["cash"] + sum(p["shares"] * px for p, px in remaining), 2)
    history.append({"total_equity": equity})
    error = pt._check_account_cooldown(cfg, sells, history, today)
    return error, cfg


def _size_desk_buy(code, price, cfg, cash, remaining, limit_up, limit_down, *, best_ask=None):
    denied = {"allowed": False, "reason": "", "shares": 0}
    err = pt._board_entry_error(price, limit_up, limit_down)
    if err:
        return dict(denied, reason=err)
    equity = cash + sum(p["shares"] * px for p, px in remaining)
    if not _finite(equity) or equity <= 0 or not _finite(cash) or cash <= 0:
        return dict(denied, reason="当前独立账户可用资金不足")
    # 按盘口实时价格浮动买入：优先用有效卖一价，否则用实时现价，加滑点且封顶不超涨停价（板上未封死时亦可买）
    base_px = float(price)
    if (_finite(best_ask) and float(best_ask) > 0
            and float(limit_down) - 1e-6 <= float(best_ask) <= float(limit_up) + 1e-6):
        base_px = float(best_ask)
    entry = min(pt._slippage_price(base_px, cfg["slippage_bps"]), float(limit_up))
    spendable = min(cash, float(cfg["_spendable_cash"])) if _finite(cfg.get("_spendable_cash")) else cash
    budget = min(spendable, equity * float(cfg["max_pos_pct"]) / 100.0)
    minimum = 200 if str(code).startswith(("sh.688", "sh.689")) else 100
    shares = min(int(budget // (entry * 100)) * 100, 100000)
    while shares >= minimum:
        amt = round(shares * entry, 2)
        fee = pt.calc_buy_fee(amt, cfg)
        if amt + fee <= budget + 1e-6:
            stop = round(entry * (1.0 - float(cfg["stop_loss_pct"]) / 100.0), 2)
            return {
                "allowed": True, "reason": "", "entry_price": entry, "shares": shares,
                "amount": amt, "fee": fee, "stop_loss": stop,
            }
        shares -= 100
    return dict(denied, reason=f"单票预算（¥{budget:,.2f}）不足以买入 {minimum} 股")


def _classify_exit_reason(reason):
    r = str(reason or "")
    if "冲高回落" in r or "止盈" in r:
        return "冲高回落止盈"
    if "MA5" in r or "5日线" in r or "破位" in r:
        return "跌破MA5退出"
    if "止损" in r:
        return "兜底止损"
    if "轮动" in r or "持仓满" in r:
        return "持股到期轮动"
    if "尾盘" in r or "到点" in r or "未连板" in r:
        return "尾盘/到点退出"
    if "手动" in r:
        return "手动卖出"
    return "其他退出"


def _ma5_map(codes, before_day):
    """纯本地 SQLite 查询各股截至前一日的 5 日均线，用于龙头主线仓 MA5 破位趋势保护。"""
    clean = list(dict.fromkeys(c for c in codes if c))
    if not clean:
        return {}
    try:
        with db.connect(timeout=15) as conn:
            return sync._prior_ma5(conn, clean, before_day)
    except Exception:
        logging.exception("龙头仓无法核验前五日均价")
        return {}


def _finish_trade_buckets(bucket_map, key_field, extra_keys=()):
    rows = []
    for b in sorted(bucket_map.values(), key=lambda x: (-x["pnl"], -x["trades"], str(x[key_field]))):
        s_avg_w = (b["win_pnl"] / b["wins"]) if b["wins"] else 0.0
        s_avg_l = (b["loss_pnl"] / b["losses"]) if b["losses"] else 0.0
        s_pf = round(s_avg_w / s_avg_l, 2) if b["wins"] and s_avg_l > 0 else None
        row = {
            key_field: b[key_field],
            "trades": b["trades"],
            "wins": b["wins"],
            "win_rate": round(100.0 * b["wins"] / b["trades"], 1),
            "avg_pnl_pct": round(b["pct_sum"] / b["trades"], 2),
            "avg_win": round(s_avg_w, 2),
            "avg_loss": round(s_avg_l, 2),
            "profit_factor": s_pf,
            "pnl": round(b["pnl"], 2),
        }
        for ek in extra_keys:
            row[ek] = b.get(ek, "")
        rows.append(row)
    return rows


def _desk_trade_metrics(trades, equity=None, initial_cash=0.0):
    sells = [t for t in trades if t.get("action") == "SELL" and t.get("pnl") is not None]
    buys = [t for t in trades if t.get("action") == "BUY"]
    wins = [t for t in sells if float(t["pnl"]) > 0]
    losses = [t for t in sells if float(t["pnl"]) < 0]
    flat_cnt = len(sells) - len(wins) - len(losses)
    win_rate = round(100.0 * len(wins) / len(sells), 1) if sells else None
    avg_win = round(sum(float(t["pnl"]) for t in wins) / len(wins), 2) if wins else 0.0
    avg_loss = round(abs(sum(float(t["pnl"]) for t in losses) / len(losses)), 2) if losses else 0.0
    pf = round(avg_win / avg_loss, 2) if wins and avg_loss > 0 else None
    realized = round(sum(float(t["pnl"]) for t in sells), 2)
    fees = round(sum(float(t.get("fee") or 0.0) for t in trades), 2)
    turnover = round(sum(float(t.get("amount") or 0.0) for t in trades if t.get("action") in ("BUY", "SELL")), 2)
    avg_pnl_pct = round(sum(float(t.get("pnl_pct") or 0.0) for t in sells) / len(sells), 2) if sells else None
    expectancy = round(realized / len(sells), 2) if sells else None
    fee_to_init = round(100.0 * fees / float(initial_cash), 2) if initial_cash and float(initial_cash) > 0 else 0.0

    # 最大回撤（按交易日升序计算）
    max_dd = 0.0
    peak = float(initial_cash) if initial_cash and float(initial_cash) > 0 else 0.0
    for row in sorted(equity or [], key=lambda x: str(x.get("day") or "")):
        eq = float(row["total_equity"]) if row.get("total_equity") is not None else peak
        peak = max(peak, eq)
        if peak > 0:
            max_dd = max(max_dd, (peak - eq) / peak * 100.0)
    max_dd = round(max_dd, 2)

    # 按时间升序计算连胜/连亏，并同步做四维归因拆解
    ordered_sells = sorted(
        sells,
        key=lambda t: (str(t.get("trade_date") or ""), str(t.get("trade_time") or ""), int(t.get("id") or 0)),
    )
    max_w_streak = cur_w = 0
    max_l_streak = cur_l = 0
    by_exit = {}
    by_strat = {}
    by_stock = {}
    by_day = {}
    for t in ordered_sells:
        pv = float(t["pnl"])
        pct_v = float(t.get("pnl_pct") or 0.0)
        if pv > 0:
            cur_w += 1
            cur_l = 0
            max_w_streak = max(max_w_streak, cur_w)
        elif pv < 0:
            cur_l += 1
            cur_w = 0
            max_l_streak = max(max_l_streak, cur_l)
        else:
            cur_w = cur_l = 0

        ek = _classify_exit_reason(t.get("reason"))
        sk = str(t.get("strategy") or "未标注策略")
        ck = str(t.get("code") or "")
        dk = str(t.get("trade_date") or "")
        for bmap, kf, kv, extra in (
            (by_exit, "exit_type", ek, {}),
            (by_strat, "strategy", sk, {}),
            (by_stock, "code", ck, {"name": str(t.get("name") or ck)}),
        ):
            b = bmap.setdefault(kv, {
                kf: kv, "trades": 0, "wins": 0, "losses": 0,
                "win_pnl": 0.0, "loss_pnl": 0.0, "pnl": 0.0, "pct_sum": 0.0, **extra,
            })
            b["trades"] += 1
            b["pnl"] += pv
            b["pct_sum"] += pct_v
            if pv > 0:
                b["wins"] += 1
                b["win_pnl"] += pv
            elif pv < 0:
                b["losses"] += 1
                b["loss_pnl"] += abs(pv)
        dbucket = by_day.setdefault(dk, {"date": dk, "trades": 0, "wins": 0, "pnl": 0.0})
        dbucket["trades"] += 1
        dbucket["pnl"] += pv
        if pv > 0:
            dbucket["wins"] += 1

    day_rows = [
        {
            "date": d["date"],
            "trades": d["trades"],
            "wins": d["wins"],
            "win_rate": round(100.0 * d["wins"] / d["trades"], 1),
            "pnl": round(d["pnl"], 2),
        }
        for d in sorted(by_day.values(), key=lambda x: x["date"])[-30:]
    ]

    def _brief_trade(t):
        return {
            "code": str(t.get("code") or ""),
            "name": str(t.get("name") or ""),
            "trade_date": str(t.get("trade_date") or ""),
            "pnl": round(float(t["pnl"]), 2),
            "pnl_pct": round(float(t.get("pnl_pct") or 0.0), 2),
            "reason": str(t.get("reason") or ""),
        }

    best_t = _brief_trade(max(sells, key=lambda x: float(x["pnl"]))) if sells else None
    worst_t = _brief_trade(min(sells, key=lambda x: float(x["pnl"]))) if sells else None

    return {
        "realized_pnl": realized,
        "total_fees": fees,
        "closed_trades": len(sells),
        "total_trades": len(trades),
        "win_rate": win_rate,
        "profit_factor": pf,
        "max_drawdown_pct": max_dd,
        "analysis": {
            "total_trades": len(trades),
            "buy_count": len(buys),
            "closed_trades": len(sells),
            "wins": len(wins),
            "losses": len(losses),
            "flat": flat_cnt,
            "win_rate": win_rate,
            "profit_factor": pf,
            "avg_win": avg_win,
            "avg_loss": avg_loss,
            "avg_pnl_pct": avg_pnl_pct,
            "expectancy": expectancy,
            "realized_pnl": realized,
            "total_fees": fees,
            "total_turnover": turnover,
            "fee_to_init_pct": fee_to_init,
            "max_drawdown_pct": max_dd,
            "max_win_streak": max_w_streak,
            "max_loss_streak": max_l_streak,
            "best_trade": best_t,
            "worst_trade": worst_t,
            "by_exit": _finish_trade_buckets(by_exit, "exit_type"),
            "by_strategy": _finish_trade_buckets(by_strat, "strategy"),
            "by_stock": _finish_trade_buckets(by_stock, "code", extra_keys=("name",)),
            "by_day": day_rows,
        },
    }


def _estimate_cond_order(code, price, limit_up, cfg, equity, cash):
    """估算手动券商条件单参数：涨停价、触发价（涨停前1~2档）、按独立仓位折算的建议股数与金额。"""
    if not _finite(price) or float(price) <= 0:
        return None, None, 0, 0.0
    px = float(price)
    lu = round(float(limit_up), 2) if (_finite(limit_up) and float(limit_up) > 0) else None
    if lu is None:
        return None, None, 0, 0.0
    tick_buf = 0.05 if lu >= 50.0 else 0.02
    trigger_px = round(min(lu, max(px, lu - tick_buf)), 2)
    if not _finite(equity) or equity <= 0:
        return lu, trigger_px, 0, 0.0
    eq = float(equity)
    ca = float(cash) if _finite(cash) and float(cash) >= 0 else eq
    budget = min(ca, eq * float(cfg.get("max_pos_pct") or 45.0) / 100.0)
    minimum = 200 if str(code).startswith(("sh.688", "sh.689")) else 100
    shares = min(int(budget // (lu * 100)) * 100, 100000)
    if shares >= minimum and shares * lu + pt.calc_buy_fee(round(shares * lu, 2), cfg) > budget + 1e-6:
        shares -= 100
    if shares < minimum:
        shares = 0
    return lu, trigger_px, shares, round(shares * lu, 2)


def _format_desk_notify(code, name, lines, pcfg):
    """复用主模拟盘卡片格式：飞书带 `6位代码` 自动生成一键唤起同花顺按钮，PushPlus 生成点击复制按钮。"""
    stock_block = pt._notify_stock(name, code, pcfg)
    if pt._notify_html(pcfg):
        body_html = "".join(f'<p style="margin:6px 0;line-height:1.55">{pt.escape(str(ln))}</p>' for ln in lines if ln)
        return pt._notify_wrap(stock_block + body_html)
    md_lines = "\n".join(f"- {pt._notify_text(ln, pcfg)}" for ln in lines if ln)
    return f"{stock_block}\n\n{md_lines}"


class IndependentDeskTrader:
    def __init__(self, desk_id):
        assert desk_id in VALID_DESKS
        self.desk_id = desk_id
        self.label = _DESK_LABEL[desk_id]
        self._lock = threading.Lock()
        self._bg_lock = threading.Lock()
        self._stop = threading.Event()
        self._wake = threading.Event()
        self._thread = None
        self._last_run_at = ""
        self._last_run_msg = f"就绪（{self.label}）"
        self._cached_tail_candidates = []
        self._cached_leader_candidates = []
        self._cached_leader_watch = []
        self._last_leader_sentiment = {}
        self._leader_asof = None
        self._leader_issue = ""
        self._leader_confirmations = {}
        self._leader_snapshot_lock = threading.Lock()
        self._leader_refresh_lock = threading.Lock()
        self._leader_refreshing = False
        self._prewarn_sent = {}  # code -> trade_date（同股同日仅推一次提前预警，防刷屏）
        self._last_tail_scan_at = float("-inf")
        self._last_leader_scan_at = 0.0
        self._last_eq_persist_at = 0.0
        self._closing_equity_day = ""
        self._metrics_cache = (None, {})

    def ensure_background(self):
        with self._bg_lock:
            cfg = get_config(self.desk_id)
            if cfg.get("enabled"):
                if self.desk_id == "board":
                    try:
                        radar = sync.get_radar_singleton()
                        if not getattr(radar, "_enabled", False):
                            radar.configure(enabled=True, scope="all")
                    except Exception as exc:
                        logging.warning("启动联动开启异动雷达失败：%s", exc)
                if self._thread is None or not self._thread.is_alive():
                    self._stop.clear()
                    self._thread = threading.Thread(target=self._loop, name=f"desk-{self.desk_id}", daemon=True)
                    self._thread.start()

    def wake(self):
        self.ensure_background()
        self._wake.set()

    def configure(self, patch):
        with self._lock:
            enabling = isinstance(patch, dict) and patch.get("enabled") is True
            disabling = isinstance(patch, dict) and patch.get("enabled") is False
            if enabling:
                resident.set_enabled(True)
            cfg = save_config(self.desk_id, patch)
            if self.desk_id == "leader":
                self._clear_leaders()
            if self.desk_id == "tail":
                self._cached_tail_candidates = []
                self._last_tail_scan_at = float("-inf")
            if self.desk_id == "board" and cfg.get("enabled"):
                try:
                    sync.get_radar_singleton().configure(enabled=True, scope="all")
                except Exception as exc:
                    logging.warning("联动开启异动雷达失败：%s", exc)
            if disabling and not any_enabled():
                pcfg = pt.get_config()
                if not pcfg.get("enabled") and not pcfg.get("tail_nextday_enabled"):
                    resident.set_enabled(False)
            return cfg

    def reset_account(self, initial_cash=None):
        with self._lock:
            cap = get_config(self.desk_id)["initial_cash"] if initial_cash is None else initial_cash
            cap = save_config(self.desk_id, {"initial_cash": cap})["initial_cash"]
            db.desk_account_reset(self.desk_id, cap)
            self._closing_equity_day = ""
            if self.desk_id == "leader":
                self._clear_leaders()
            self._cached_tail_candidates = []
            self._last_run_msg = f"{self.label}已重置（独立本金 ¥{cap:,.2f}）"

    def _latest_prices_for(self, codes, live=True):
        return pt.get_manager()._latest_prices_for(list(codes), live=live)

    def _dispatch_notify(self, title, body, *, code="", name="", lines=None):
        try:
            pcfg = pt.get_config()
            if pcfg.get("notify_enabled") and pcfg.get("notify_token"):
                content = _format_desk_notify(code, name, lines or [body], pcfg) if code else body
                pt.get_manager()._dispatch_notify_async(title, content, pcfg)
        except Exception:
            pass

    def _board_candidates(self, cfg, *, acct=None, remaining=None):
        try:
            snap = sync.get_radar_singleton().snapshot()
        except Exception:
            return []
        alerts = snap.get("alerts") or []
        latest_q = snap.get("latest_quotes") or {}
        limit_up_codes = set(snap.get("limit_up_codes") or [])
        min_amt = float(cfg.get("min_amount_yi") or 0.0)
        pre_on = bool(cfg.get("prewarn_enabled", True))
        pre_dist = float(cfg.get("prewarn_dist_pct") or 4.0)
        pre_score = int(cfg.get("prewarn_min_score") or 65)
        max_dist = float(cfg["max_dist_limit_pct"])
        min_score = int(cfg["min_rush_score"])

        cash_val = acct["cash"] if isinstance(acct, dict) else float(cfg.get("initial_cash") or 50000.0)
        eq_val = (cash_val + sum(p["shares"] * px for p, px in (remaining or []))
                  if all(_finite(px) and px > 0 for _, px in (remaining or [])) else None)

        by_code = {}
        for a in alerts:
            if a.get("live_stream"):
                continue
            tag = a.get("tag")
            if tag not in ("冲板扫货", "急速拉升"):
                continue
            code = str(a.get("code") or "")
            if not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
                continue
            name = str(a.get("name") or code)
            if cfg.get("exclude_st", True) and ("ST" in name.upper() or "退" in name):
                continue
            if cfg.get("exclude_gem_star", False) and _is_gem_star(code):
                continue
            score = a.get("rush_score")
            dist = a.get("dist_limit")
            if not _finite(score) or not _finite(dist):
                continue
            lq = latest_q.get(code) or {}
            amt_raw = lq.get("amount_yi") if _finite(lq.get("amount_yi")) else a.get("amount_yi")
            amt_yi = round(float(amt_raw), 2) if _finite(amt_raw) else None
            if min_amt > 0 and (amt_yi is None or amt_yi < min_amt):
                continue

            px = lq.get("price") if _finite(lq.get("price")) else a.get("price")
            pct = lq.get("pctChg") if _finite(lq.get("pctChg")) else a.get("pctChg")
            if not _finite(px) or px <= 0 or not _finite(pct):
                continue
            lu_raw = a.get("limit_up")
            score_f, dist_f = float(score), float(dist)
            if _finite(lu_raw) and float(lu_raw) > 0 and _finite(px) and float(px) > 0:
                # 按当前实时价格重算距涨停空间，避免用过期告警误判
                dist_f = max(0.0, (float(lu_raw) / float(px) - 1.0) * 100.0)
            elif not _finite(lu_raw) and _finite(px) and float(px) > 0:
                lu_raw = round(float(px) * (1.0 + dist_f / 100.0), 2)

            if score_f >= min_score and dist_f <= max_dist:
                stage = "strike"
            elif pre_on and score_f >= pre_score and max_dist < dist_f <= pre_dist:
                stage = "prewarn"
            else:
                continue

            lu_px, trig_px, sug_shares, est_amt = _estimate_cond_order(code, px, lu_raw, cfg, eq_val, cash_val)
            re_seal = bool(a.get("re_seal"))

            prev = by_code.get(code)
            rank_cur = (1 if stage == "strike" else 0, score_f, str(a.get("quote_asof") or ""))
            rank_prev = (1 if prev["stage"] == "strike" else 0, float(prev["score"]), str(prev.get("quote_asof") or "")) if prev else None
            if prev is None or rank_cur > rank_prev:
                by_code[code] = {
                    "code": code,
                    "name": name,
                    "tag": tag,
                    "stage": stage,
                    "score": round(score_f, 1),
                    "dist_limit": round(dist_f, 2),
                    "price": px,
                    "pctChg": pct,
                    "amount_yi": amt_yi,
                    "re_seal": re_seal,
                    "limit_up": lu_px,
                    "trigger_price": trig_px,
                    "suggested_shares": sug_shares,
                    "est_amount": est_amt,
                    "abr": a.get("abr"),
                    "sector": "",
                    "sector_limit_ups": 0,
                    "summary": "",
                    "time": a.get("time") or "",
                    "quote_asof": a.get("quote_asof") or "",
                }

        if not by_code:
            return []

        # 本地匹配同行业当日已封板数量（零网络请求），辅助识别主线板块助攻与孤狼拉升
        try:
            ind_map = db.stock_profile_industries_map(list(by_code.keys()) + list(limit_up_codes))
        except Exception:
            ind_map = {}
        lu_by_sector = {}
        for luc in limit_up_codes:
            for sec in (ind_map.get(luc) or [])[:2]:
                lu_by_sector.setdefault(sec, set()).add(luc)

        req_assist = bool(cfg.get("require_sector_assist", False))
        out = []
        now = _now_cn()
        for item in by_code.values():
            inds = ind_map.get(item["code"]) or []
            sector = inds[0] if inds else ""
            assist_cnt = 0
            if inds:
                assist_peers = set()
                for sec in inds[:2]:
                    assist_peers |= (lu_by_sector.get(sec, set()) - {item["code"]})
                assist_cnt = len(assist_peers)
            item["sector"] = sector
            item["sector_limit_ups"] = assist_cnt
            if req_assist and assist_cnt < 1:
                continue
            parts = [f"距涨停 {item['dist_limit']:.1f}%"]
            if item["amount_yi"] is not None:
                parts.append(f"额 {item['amount_yi']:.2f}亿")
            if item["abr"] is not None:
                parts.append(f"主买 {item['abr']}%")
            if assist_cnt > 0:
                parts.append(f"板块助攻×{assist_cnt}" + (f"({sector})" if sector else ""))
            elif sector:
                parts.append(f"{sector}·独狼")
            if item["re_seal"]:
                parts.append("炸板回封")
            item["summary"] = " · ".join(parts)
            item["buy_block"] = self._board_gate(cfg, item, now) or ("提前预警，尚未进入扫板区间" if item["stage"] == "prewarn" else "")
            out.append(item)

        out.sort(key=lambda x: (0 if x["stage"] == "strike" else 1, 0 if x["re_seal"] else 1, -x["score"], x["dist_limit"], x["code"]))
        return out[:24]

    @staticmethod
    def _board_gate(cfg, item, now, quote=None):
        if pt._paper_session_error(now) or not cfg["buy_start_time"] <= now.strftime("%H:%M") < cfg["buy_end_time"]:
            return "不在打板建仓时间"
        stamp = sync._quote_stamp(re.sub(r"[-: ]", "", item.get("quote_asof") or ""), now)
        if not _fresh_leader_time(stamp, now) or stamp.strftime("%H:%M") < cfg["buy_start_time"]:
            return "冲板信号已过期，请刷新候选"
        if quote is not None:
            if item.get("stage") != "strike":
                return "尚未进入扫板区间"
            tick = sync._quote_stamp(quote.get("quote_ts"), now)
            px, limit = quote.get("price"), quote.get("limit_up")
            if not tick or tick < stamp or not _finite(px) or px <= 0 or not _finite(limit) or limit <= 0:
                return "冲板报价待核验"
            if (limit / px - 1) * 100 > cfg["max_dist_limit_pct"]:
                return "实时价格已超出扫板区间"
        return ""

    @staticmethod
    def _tail_gate(cfg, item, now, quote=None):
        if not cfg["buy_start_time"] <= now.strftime("%H:%M") < cfg["buy_end_time"]:
            return "不在尾盘建仓时间"
        stamp = sync._quote_stamp(item["quote_ts"], now)
        if not _fresh_leader_time(stamp, now) or stamp.strftime("%H:%M") < cfg["buy_start_time"]:
            return "尾盘信号已过期，请刷新候选"
        if quote is not None:
            tick = sync._quote_stamp(quote.get("quote_ts"), now)
            if (not tick or stamp > tick or not _finite(quote.get("price"))
                    or (tick == stamp and abs(item["price"] - quote["price"]) > .005)):
                return "尾盘信号与报价不符，暂停买入"
        return ""

    def _tail_candidates(self, cfg):
        # 展示缓存不能用作本轮下单依据，失败时撤回旧名单。
        self._cached_tail_candidates = []
        tail_mode = "relaxed" if cfg.get("tail_mode") == "relaxed" else "standard"
        exclude_gem_star = bool(cfg.get("exclude_gem_star", False))
        exclude_kcb = bool(cfg.get("exclude_kcb", False)) or exclude_gem_star
        min_score = float(cfg.get("min_score", 75))
        min_amt = float(cfg.get("min_amount_yi", 1.2))
        try:
            res = arbitrage.fetch_tail_buy_radar(mode=tail_mode, exclude_kcb=exclude_kcb, force=True)
        except Exception:
            logging.warning("尾盘套利候选扫描失败", exc_info=True)
            return []
        if not isinstance(res, dict) or res.get("available") is not True:
            return []
        mode_lbl = "尾盘套利·放宽" if tail_mode == "relaxed" else "尾盘套利·标准"
        items = []
        for it in (res.get("items") or []):
            code = it.get("code")
            if not code or not _finite(it.get("price")) or it["price"] <= 0:
                continue
            if exclude_gem_star and _is_gem_star(code):
                continue
            sc, amt_yi = it.get("score"), it.get("amt_yi")
            if (not _finite(sc) or not _finite(amt_yi) or not min_score <= sc <= 100 or amt_yi < min_amt
                    or it.get("quote_date") != res.get("trade_date")):
                continue
            parts = []
            if it.get("vwap_bias_pct") is not None:
                vbp = float(it["vwap_bias_pct"])
                parts.append(f"距均价 {'+' if vbp > 0 else ''}{vbp:.2f}%")
            if it.get("close_pos_pct") is not None:
                parts.append(f"收位 {float(it['close_pos_pct']):.0f}%")
            if it.get("turn") is not None:
                parts.append(f"换手 {float(it['turn']):.1f}%")
            if it.get("vol_ratio") is not None:
                parts.append(f"量比 {float(it['vol_ratio']):.2f}x")
            parts.append(f"额 {amt_yi:.2f}亿")
            if it.get("outer_ratio") is not None:
                parts.append(f"外盘 {float(it['outer_ratio']):.0f}%")
            qtime = str(it.get("quote_time") or "")
            if len(qtime) == 6 and qtime.isdigit():
                qtime = f"{qtime[:2]}:{qtime[2:4]}:{qtime[4:]}"
            qdate = str(it.get("quote_date") or res.get("trade_date") or "")
            items.append({
                "code": code,
                "name": it.get("name") or code,
                "tag": mode_lbl,
                "board": it.get("board") or "主板",
                "tags": list(it.get("tags") or [])[:3],
                "score": round(sc, 1),
                "price": it.get("price"),
                "pctChg": it.get("pctChg"),
                "summary": " · ".join(parts),
                "time": qtime,
                "quote_ts": qdate.replace("-", "") + qtime.replace(":", ""),
                "quote_asof": f"{qdate} {qtime}".strip(),
            })
            if len(items) >= 16:
                break
        self._cached_tail_candidates = items
        return list(items)

    def _clear_leaders(self, issue=""):
        with self._leader_snapshot_lock:
            self._cached_leader_candidates = []
            self._cached_leader_watch = []
            self._last_leader_sentiment = {}
            self._leader_asof = None
            self._last_leader_scan_at = 0.0
            self._leader_issue = issue
            self._leader_confirmations.clear()
        return []

    def _trigger_leader_refresh_async(self):
        with self._leader_refresh_lock:
            if self._leader_refreshing:
                return
            self._leader_refreshing = True

        def _worker():
            previous = self._leader_asof
            try:
                data = sync.fetch_market_leaders(days=5, force=False) or {}
                now = _now_cn()
                if data.get("trade_date") == now.date().isoformat() and data.get("updated_at"):
                    try:
                        stamp = datetime.strptime(data["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
                        if not _fresh_leader_time(stamp, now, display=True):
                            data = sync.fetch_market_leaders(days=5, force=True) or {}
                    except Exception:
                        pass
                with self._lock:
                    if self._leader_asof is previous:
                        self._leader_candidates(get_config(self.desk_id), prefetched=data)
            except Exception:
                logging.exception("后台异步刷新龙头候选失败")
                with self._lock:
                    if self._leader_asof is previous:
                        self._clear_leaders("龙头刷新失败，暂停买入")
            finally:
                with self._leader_refresh_lock:
                    self._leader_refreshing = False

        threading.Thread(target=_worker, name="desk-leader-refresh", daemon=True).start()

    def _leader_candidates(self, cfg, *, refresh=False, prefetched=None):
        # 只有行情层的短缓存可复用。交易台的展示列表不作为下一次巡检的输入。
        try:
            data = prefetched if isinstance(prefetched, dict) else (sync.fetch_market_leaders(days=5, force=refresh) or {})
            now = _now_cn()
            if data.get("trade_date") != now.date().isoformat():
                return self._clear_leaders("今日龙头数据待更新，暂停买入")
            stamp = datetime.strptime(data["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
            if prefetched is not None and self._leader_asof and stamp < self._leader_asof:
                return list(self._cached_leader_candidates)
            if prefetched is None and not refresh and not _fresh_leader_time(stamp, now, display=True):
                data = sync.fetch_market_leaders(days=5, force=True) or {}
                now = _now_cn()
                if data.get("trade_date") != now.date().isoformat():
                    return self._clear_leaders("今日龙头数据待更新，暂停买入")
                stamp = datetime.strptime(data["updated_at"], "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
            if (data.get("complete") is not True or data.get("available") is not True
                    or data.get("data_status") not in ("ok", "degraded")
                    or not _fresh_leader_time(stamp, now, display=True)):
                return self._clear_leaders("龙头数据不完整或已过期，暂停买入")
            sent = data.get("sentiment") or {}
            if (sent.get("phase") not in ("冰点防御", "分歧加剧", "高潮防分化", "活跃发酵", "结构修复")
                    or not all(type(sent.get(k)) is int and sent[k] >= 0 for k in ("zt_count", "dt_count", "zb_count", "max_lbc"))
                    or not _finite(sent.get("zb_rate")) or not 0 <= sent["zb_rate"] <= 100):
                return self._clear_leaders("市场情绪待核验，暂停买入")
            items = self._rank_leaders(data, cfg, now)
            watch_items = self._build_leader_watch(data, cfg, {c["code"] for c in items})
        except Exception:
            logging.exception("龙头候选刷新失败")
            return self._clear_leaders("龙头刷新失败，暂停买入")
        with self._leader_snapshot_lock:
            if (not self._leader_asof or not _fresh_leader_time(self._leader_asof, now)
                    or stamp < self._leader_asof or self._last_leader_sentiment.get("phase") != sent["phase"]):
                self._leader_confirmations.clear()
            current = {c["code"]: c["tag"] for c in items}
            self._leader_confirmations = {code: v for code, v in self._leader_confirmations.items()
                                          if current.get(code) == v["tag"]}
            if stamp == self._leader_asof:
                decisions = {c["code"]: c["decision"] for c in self._cached_leader_candidates if "decision" in c}
                for item in items:
                    if item["code"] in decisions:
                        item["decision"] = decisions[item["code"]]
            self._leader_asof = stamp
            self._last_leader_sentiment = dict(sent)
            self._cached_leader_candidates = items
            self._cached_leader_watch = watch_items
            self._leader_issue = ""
        return list(items)

    @staticmethod
    def _rank_leaders(data, cfg, now):
        phase = data["sentiment"]["phase"]
        use_core = bool(cfg.get("use_core_leaders", True))
        use_cap = bool(cfg.get("use_capacity_leaders", True))
        use_trend = bool(cfg.get("use_trend_midcaps", True))
        use_memory = bool(cfg.get("use_memory_leaders", True))
        only_main = bool(cfg.get("only_mainline_trend", False))
        ex_st = bool(cfg.get("exclude_st", True))
        ex_gs = bool(cfg.get("exclude_gem_star", False))
        items_by_code = {str(r.get("code") or ""): r for r in (data.get("items") or []) if r.get("code")}

        mainlines = {s["sector"]: s for s in data.get("sectors", []) if s.get("is_mainline") and s.get('quote_verified')}
        mainlines.update({t["theme"]: t for t in data.get("themes", []) if t.get("is_mainline")})
        followers = {t["code"]: t for t in reversed(data.get("theme_leaders", [])) if t.get('qualified') is True}
        by_code = {}

        def _put(item):
            code = str(item.get("code") or "")
            if not re.fullmatch(r"(?:sh|sz)\.\d{6}", code):
                return
            name = str(item.get("name") or code)
            if ex_st and ("ST" in name.upper() or "退" in name):
                return
            if ex_gs and _is_gem_star(code):
                return
            row = items_by_code.get(code)
            if row:
                if not _finite(item.get("price")) and _finite(row.get("live_price")):
                    item["price"] = round(float(row["live_price"]), 2)
                if not _finite(item.get("pctChg")) and _finite(row.get("live_pct")):
                    item["pctChg"] = round(float(row["live_pct"]), 2)
                if row.get('latest_zt') and item.get("amt_yi") is None and _finite(row.get("amt_yi")):
                    item["amt_yi"] = round(float(row["amt_yi"]), 2)
            stamp = item.get("quote_asof") or (row or {}).get("quote_asof")
            if not stamp or not all(_finite(item.get(k)) for k in ("price", "pctChg", "amt_yi")):
                return
            dt = datetime.strptime(stamp, "%Y-%m-%d %H:%M:%S").replace(tzinfo=now.tzinfo)
            if (not _fresh_leader_time(dt, now) and not pt._paper_session_error(now)) or dt.date() != now.date() or dt > now:
                return
            item["quote_asof"] = stamp
            item["quote_ts"] = dt.strftime("%Y%m%d%H%M%S")
            # 只给已核验的主线和后续封板加分，行业名称本身不代表主线。
            evidence = followers.get(code, {})
            theme = evidence.get("theme") or item["mainline_match"]
            group = mainlines.get(theme, {})
            item["mainline_match"] = theme if group else ""
            if item["bucket"] == "trend" and only_main and not group:
                return
            # 历史涨停行也携带实时价格，但换手和开板次数属于封板那天。
            board = row if row and row.get('latest_zt') else {}
            turn = item.get("turn") or board.get("turn")
            factors = {
                "角色": {"空间龙": 57, "换手龙": 56, "题材领涨": 55, "二波龙": 55, "容量中军": 54, "龙头反包": 54, "人气龙": 53}.get(item["tag"], 53),
                "连板": min(8, item["lbc"] * 2),
                "成交": round(min(8, item["amt_yi"] / 8), 1),
                "主线": min(8, int(group.get("active_days", 0)) * 2),
                "板块": min(6, int(group.get("latest_day_zt", group.get("count", 0)))),
                "后续封板": min(6, int(evidence.get("later_sealed_count") or 0) * 2),
                "换手": 4 if _finite(turn) and 5 <= turn <= 30 else 0,
                "开板": -min(8, int(board.get("open_times") or 0) * 2),
            }
            item["score"] = round(sum(factors.values()), 1)
            item["score_detail"] = " · ".join(f"{k}{v:+g}" for k, v in factors.items() if v)
            prev = by_code.get(code)
            if prev is None or item["score"] > prev["score"]:
                by_code[code] = item

        # 1. 核心龙头（空间龙 / 换手龙 / 主线题材领涨）
        max_opens = int(cfg.get("max_open_times", 2))

        def _core_ok(cand_obj):
            row_c = items_by_code.get(str(cand_obj.get("code") or ""))
            opens_c = row_c.get("open_times") if row_c else None
            if cand_obj.get("qualified") is True:
                return opens_c is None or int(opens_c) <= max_opens
            return (cand_obj.get("opens_only") is True and type(opens_c) is int
                    and 2 < opens_c <= max_opens)

        if use_core:
            for grp in (data.get("role_groups") or []):
                gkey = grp.get("key")
                if gkey not in ("height", "exchange"):
                    continue
                gtitle = "空间龙" if gkey == "height" else "换手龙"
                for c in (grp.get("candidates") or []):
                    if not _core_ok(c):
                        continue
                    lbc = int(c.get("current_lbc") or c.get("lbc") or 0)
                    sec = str(c.get("theme") or c.get("sector") or "")
                    amt = c.get("amt_yi")
                    turn = c.get("turn")
                    parts = [f"{lbc}连板" if lbc >= 2 else "龙头观察"]
                    if sec:
                        parts.append(sec)
                    if _finite(amt):
                        parts.append(f"额 {float(amt):.2f}亿")
                    if _finite(turn):
                        parts.append(f"换手 {float(turn):.1f}%")
                    _put({
                        "code": c.get("code"), "name": c.get("name") or c.get("code"),
                        "tag": gtitle, "bucket": "core",
                        "price": c.get("live_price") if _finite(c.get("live_price")) else c.get("price"),
                        "pctChg": c.get("live_pct") if _finite(c.get("live_pct")) else c.get("pctChg"),
                        "turn": turn, "lbc": lbc, "amt_yi": round(float(amt), 2) if _finite(amt) else None,
                        "sector": sec, "mainline_match": sec, "phase": phase,
                        "summary": " · ".join(parts),
                        "quote_asof": str(c.get("quote_asof") or ""),
                    })
            for tl in (data.get("theme_leaders") or []):
                lbc = int(tl.get("current_lbc") or 0)
                if lbc < 2 or not _core_ok(tl):
                    continue
                sec = str(tl.get("theme") or tl.get("sector") or "")
                _put({
                    "code": tl.get("code"), "name": tl.get("name") or tl.get("code"),
                    "tag": "题材领涨", "bucket": "core",
                    "price": tl.get("price"), "pctChg": tl.get("pctChg"),
                    "lbc": lbc, "amt_yi": None, "sector": sec, "mainline_match": sec, "phase": phase,
                    "summary": f"{lbc}连板 · {sec} · 同题材封板{tl.get('same_theme_sealed') or '--'}只",
                    "quote_asof": str(tl.get("quote_asof") or ""),
                })

        # 2. 主线成分成交额第一，局部观察不能入仓。
        if use_cap:
            for grp in (data.get("role_groups") or []):
                if grp.get("key") != "capacity":
                    continue
                for c in (grp.get("candidates") or []):
                    if c.get('qualified') is not True or c.get('theme') not in mainlines:
                        continue
                    amt = float(c.get("amt_yi") or 0.0)
                    sec = str(c.get("theme") or c.get("sector") or "")
                    _put({
                        "code": c.get("code"), "name": c.get("name") or c.get("code"),
                        "tag": "容量中军", "bucket": "capacity", "turn": c.get('turn'),
                        "price": c.get("live_price") if _finite(c.get("live_price")) else c.get("price"),
                        "pctChg": c.get("live_pct") if _finite(c.get("live_pct")) else c.get("pctChg"),
                        "lbc": int(c.get("current_lbc") or 0),
                        "amt_yi": round(amt, 2) if amt > 0 else None,
                        "sector": sec, "mainline_match": sec, "phase": phase,
                        "summary": f"容量核心 · {sec or '主线'} · 额 {amt:.1f}亿",
                        "quote_asof": str(c.get("quote_asof") or ""),
                    })

        # 3. 只有通过放量、突破与相对强度核验的趋势股才能入仓。
        if use_trend:
            for m in (data.get("trend_midcaps") or []):
                if (m.get('qualified') is not True or not _finite(m.get('prior_high'))
                        or not _finite(m.get('price')) or not 0 < m['prior_high'] < m['price']):
                    continue
                mm = str(m.get("mainline_match") or "")
                if mm not in mainlines:
                    mm = ""
                if only_main and not mm:
                    continue
                amt = float(m.get("amt_yi") or 0.0)
                cap = float(m.get("cap_yi") or 0.0)
                if (not _finite(m.get("ma5")) or not _finite(m.get("price")) or not 0 < m["ma5"] <= m["price"]
                        or not _finite(m.get("pctChg")) or m["pctChg"] < 3 or cap < 100 or amt < 20):
                    continue
                turn = m.get("turn")
                sec = str(m.get("sector") or "")
                parts = [f"主线共振·{mm}" if mm else (sec or "全市场趋势")]
                if amt > 0:
                    parts.append(f"额 {amt:.1f}亿")
                if cap > 0:
                    parts.append(f"市值 {cap:.0f}亿")
                if _finite(turn):
                    parts.append(f"换手 {float(turn):.1f}%")
                _put({
                    "code": m.get("code"), "name": m.get("name") or m.get("code"),
                    "tag": "主线趋势" if mm else "趋势大票", "prior_high": m["prior_high"],
                    "bucket": "trend",
                    "price": m.get("price"), "pctChg": m.get("pctChg"),
                    "lbc": 0, "amt_yi": round(amt, 2) if amt > 0 else None,
                    "cap_yi": round(cap, 1), "ma5": m["ma5"], "turn": turn,
                    "sector": sec, "mainline_match": mm, "phase": phase,
                    "summary": " · ".join(parts),
                    "quote_asof": str(m.get("quote_asof") or ""),
                })

        # 4. 龙头跟踪（二波龙 / 龙头反包 / 强势人气龙，仅纳活口阶段，过滤退潮与调整）
        if use_memory:
            for m in (data.get("leader_memory") or []):
                roles = set(m.get("roles") or [])
                stage = str(m.get("stage") or "")
                is_second_or_rev = ("二波龙" in roles or "龙头反包" in roles) and stage in ("二波", "主升", "启动", "分歧", "整理")
                is_hot_launch = ("人气龙" in roles) and stage in ("二波", "主升", "启动")
                if not (is_second_or_rev or is_hot_launch) or not _finite(m.get("trigger")) or m["trigger"] <= 0:
                    continue
                tag = "二波龙" if "二波龙" in roles else ("龙头反包" if "龙头反包" in roles else "人气龙")
                amt = m.get("amt_yi")
                sec = str(m.get("sector") or "")
                parts = [stage, "/".join(r for r in ("二波龙", "龙头反包", "人气龙") if r in roles)]
                if sec:
                    parts.append(sec)
                if _finite(amt):
                    parts.append(f"额 {float(amt):.1f}亿")
                if m.get("rank"):
                    parts.append(f"成交第{m['rank']}名")
                _put({
                    "code": m.get("code"), "name": m.get("name") or m.get("code"),
                    "tag": tag, "bucket": "memory", "trigger": m["trigger"],
                    "price": m.get("price"), "pctChg": m.get("pctChg"),
                    "lbc": 0, "amt_yi": round(float(amt), 2) if _finite(amt) else None,
                    "sector": sec, "mainline_match": sec, "phase": phase,
                    "summary": " · ".join(p for p in parts if p),
                    "quote_asof": str(m.get("quote_asof") or ""),
                })

        out = list(by_code.values())
        out.sort(key=lambda x: (-x["score"], 0 if x["mainline_match"] else 1, -(x.get("amt_yi") or 0.0), x["code"]))
        return out[:20]

    @staticmethod
    def _build_leader_watch(data, cfg, tradeable_codes):
        """汇总「主线龙头」中未通过严审的观察标的，供交易台透明展示拦截原因，绝不参与自动/手动下单。"""
        ex_st = bool(cfg.get("exclude_st", True))
        ex_gs = bool(cfg.get("exclude_gem_star", False))
        items_by_code = {str(r.get("code") or ""): r for r in (data.get("items") or []) if r.get("code")}
        watch = {}

        def _add(code, name, tag, bucket, price, pct, summary, reason, *, lbc=0, quote_asof="", prio=0, amt_yi=0.0):
            code = str(code or "")
            if not re.fullmatch(r"(?:sh|sz)\.\d{6}", code) or code in tradeable_codes or code in watch:
                return
            name = str(name or code)
            if ex_st and ("ST" in name.upper() or "退" in name):
                return
            row = items_by_code.get(code) or {}
            if not _finite(price) and _finite(row.get("live_price")):
                price = round(float(row["live_price"]), 2)
            if not _finite(pct) and _finite(row.get("live_pct")):
                pct = round(float(row["live_pct"]), 2)
            watch[code] = {
                "code": code, "name": name, "tag": tag, "bucket": bucket, "lbc": int(lbc or 0),
                "price": round(float(price), 2) if _finite(price) else None,
                "pctChg": round(float(pct), 2) if _finite(pct) else None,
                "summary": summary, "watch_only": True, "buy_block": reason,
                "quote_asof": str(quote_asof or row.get("quote_asof") or ""),
                "_prio": prio, "_amt": float(amt_yi or 0.0),
            }

        for grp in (data.get("role_groups") or []):
            gkey = grp.get("key")
            if gkey not in ("height", "exchange", "capacity"):
                continue
            gtitle = {"height": "空间龙", "exchange": "换手龙", "capacity": "容量中军"}[gkey]
            for c in (grp.get("candidates") or []):
                code = str(c.get("code") or "")
                row = items_by_code.get(code) or {}
                opens = row.get("open_times")
                btype = row.get("board_type")
                turn = c.get("turn") if _finite(c.get("turn")) else row.get("turn")
                if ex_gs and _is_gem_star(code):
                    reason = "已排除双创(300/688) · 仅观察"
                elif opens is not None and int(opens) > int(cfg.get("max_open_times", 2)):
                    reason = f"开板 {int(opens)} 次超限(上限{int(cfg.get('max_open_times', 2))}次) · 仅观察"
                elif btype == "一字板":
                    reason = "一字板难承接 · 仅观察"
                elif _finite(turn) and not (5 <= float(turn) <= 30):
                    reason = f"换手 {float(turn):.1f}% 不在5%–30% · 仅观察"
                else:
                    reason = "封单/晋级条件未满 · 仅观察"
                lbc = int(c.get("current_lbc") or 0)
                sec = str(c.get("theme") or c.get("sector") or "")
                amt = c.get("amt_yi")
                parts = [f"{lbc}连板" if lbc >= 2 else gtitle]
                if sec:
                    parts.append(sec)
                if _finite(amt):
                    parts.append(f"额 {float(amt):.2f}亿")
                _add(code, c.get("name"), gtitle, "core" if gkey != "capacity" else "capacity",
                     c.get("live_price") or c.get("price"), c.get("live_pct") or c.get("pctChg"),
                     " · ".join(parts), reason, lbc=lbc, quote_asof=c.get("quote_asof"), prio=3, amt_yi=amt or 0.0)

        for m in (data.get("trend_midcaps") or []):
            code = str(m.get("code") or "")
            if ex_gs and _is_gem_star(code):
                reason = "已排除双创(300/688) · 仅观察"
            elif m.get("qualified") is True:
                reason = "非主线趋势(已勾选仅买主线) · 仅观察"
            elif m.get("rising") is False:
                reason = "MA5 未上穿 MA10 · 仅观察"
            elif m.get("breakout") is False:
                reason = "未突破前5日高点 · 仅观察"
            elif m.get("amount_ratio") is not None and float(m["amount_ratio"]) < 1.0:
                reason = f"量比 {float(m['amount_ratio']):.2f} < 1 · 仅观察"
            elif m.get("relative_pct") is not None and float(m["relative_pct"]) <= 0:
                reason = "弱于同板块中位数 · 仅观察"
            else:
                reason = "趋势突破条件未满 · 仅观察"
            amt = float(m.get("amt_yi") or 0.0)
            cap = float(m.get("cap_yi") or 0.0)
            parts = [str(m.get("mainline_match") or m.get("sector") or "趋势大票"), f"额 {amt:.1f}亿", f"市值 {cap:.0f}亿"]
            _add(code, m.get("name"), "趋势大票", "trend", m.get("price"), m.get("pctChg"),
                 " · ".join(parts), reason, quote_asof=m.get("quote_asof"), prio=2, amt_yi=amt)

        for m in (data.get("leader_memory") or []):
            roles = set(m.get("roles") or [])
            stage = str(m.get("stage") or "")
            if "人气龙" not in roles and "二波龙" not in roles and "龙头反包" not in roles:
                continue
            if stage not in ("二波", "主升", "启动", "分歧", "整理"):
                continue
            code = str(m.get("code") or "")
            tag = "二波龙" if "二波龙" in roles else ("龙头反包" if "龙头反包" in roles else "人气龙")
            if ex_gs and _is_gem_star(code):
                reason = "已排除双创(300/688) · 仅观察"
            elif not cfg.get("use_memory_leaders", True):
                reason = "未勾选龙头跟踪策略 · 仅观察"
            else:
                reason = f"{tag}{stage}阶段 · 仅观察"
            amt = float(m.get("amt_yi") or 0.0)
            parts = [stage, str(m.get("sector") or ""), f"额 {amt:.1f}亿"]
            _add(code, m.get("name"), tag, "memory", m.get("price"), m.get("pctChg"),
                 " · ".join(p for p in parts if p), reason, quote_asof=m.get("quote_asof"), prio=1, amt_yi=amt)

        out = sorted(watch.values(), key=lambda x: (-x["_prio"], -x["_amt"], x["code"]))[:8]
        for x in out:
            x.pop("_prio", None)
            x.pop("_amt", None)
        return out

    def refresh_candidates(self):
        cfg = get_config(self.desk_id)
        if self.desk_id == "board":
            return self.get_state()["candidates"]
        if self.desk_id == "leader":
            with self._lock:
                cfg = get_config(self.desk_id)
                self._leader_candidates(cfg, refresh=True)
                return self._leader_view(cfg)
        with self._lock:
            cfg = get_config(self.desk_id)
            items = self._tail_candidates(cfg)
            now = _now_cn()
            return [dict(c, buy_block=self._tail_gate(cfg, c, now)) for c in items]

    def _observe_leaders(self, candidates):
        if not candidates or not self._leader_asof:
            return
        # 仅保存巡检时可见的信号；未买入的候选也保留，绝不写成交表。
        try:
            with db.connect(timeout=1) as conn:
                conn.executemany(
                    "INSERT OR IGNORE INTO leader_observations(scan_at,code,quote_asof,price,tag,score,phase,decision,detail) "
                    "VALUES (?,?,?,?,?,?,?,?,?)",
                    [(self._leader_asof.strftime("%Y-%m-%d %H:%M:%S"), c["code"], c["quote_asof"], c["price"],
                      c["tag"], c["score"], c["phase"], c.get("decision", "未开仓"), c["score_detail"]) for c in candidates])
        except Exception:
            logging.exception("龙头观察记录未保存")

    def _leader_gate(self, cfg, now, cand=None):
        if pt._paper_session_error(now) or not cfg["buy_start_time"] <= now.strftime("%H:%M") < cfg["buy_end_time"]:
            return f"不在建仓时间（{cfg['buy_start_time']}–{cfg['buy_end_time']}），暂停买入"
        if not _fresh_leader_time(self._leader_asof, now):
            return self._leader_issue or "龙头信号过期，暂停买入"
        phase = self._last_leader_sentiment.get("phase")
        if cfg["pause_on_ice_phase"] and phase == "冰点防御":
            return "冰点防御，暂停买入"
        if cand and not _fresh_leader_time(sync._quote_stamp(cand["quote_ts"], now), now):
            return "个股信号过期，暂停买入"
        if cand and cfg["trend_only_on_divergence"] and phase == "分歧加剧" and cand["bucket"] != "trend":
            return "分歧加剧，仅观察趋势大票"
        return ""

    def _leader_view(self, cfg):
        now = _now_cn()
        rows = []
        for c in self._cached_leader_candidates:
            block = self._leader_gate(cfg, now, c)
            if not block and not cfg["min_buy_pct"] <= c["pctChg"] <= cfg["max_buy_pct"]:
                block = "涨跌幅超出建仓范围"
            pending = self._leader_confirmations.get(c["code"])
            rows.append(dict(c, buy_block=block, confirmed=pending["count"] if pending else 0))
        return rows

    def _leader_entry(self, cfg, now, cand, q):
        issue = self._leader_gate(cfg, now, cand)
        if issue:
            return issue
        pct = q["pctChg"]
        if not cfg["min_buy_pct"] <= pct <= cfg["max_buy_pct"]:
            return f"当日涨跌 {pct:+.2f}% 不在安全承接区间（{cfg['min_buy_pct']:g}% ~ {cfg['max_buy_pct']:g}%）"
        issue = _leader_quote_error(q, now, "ask", 100)
        if issue:
            return issue
        tick = sync._quote_stamp(q["quote_ts"], now)
        signal = sync._quote_stamp(cand["quote_ts"], now)
        if (tick < signal
                or (tick == signal and abs(q["price"] - cand["price"]) > .005)):
            return "候选与成交报价时间或价格不符"
        if cand["bucket"] == "trend" and (q["price"] < cand["ma5"] or q['price'] <= cand['prior_high']
                                          or pct < 3 or q["amount"] < 20e8):
            return "已不满足趋势突破条件"
        if cand['bucket'] == 'memory' and (q['price'] <= cand['trigger'] or pct < (5 if cand['tag'] == '二波龙' else 3)):
            return '已回落，不再满足龙头突破条件'
        if cand['bucket'] == 'capacity' and (pct <= 0 or q['amount'] < 15e8 or q['price'] < q['high'] * .97
                                              or q['price'] < q['amount'] / q['volume']):
            return '已不满足中军承接条件'
        issue = pt._check_vwap_pullback(q, dict(cfg, vwap_guard_enabled=cfg["require_vwap_above"]))
        if issue:
            return issue
        avg = q["amount"] / q["volume"]
        entry = pt._slippage_price(q["best_ask"], cfg["slippage_bps"])
        if entry >= q["limit_up"] or entry > pt._pct_price(q["prev_close"], cfg["max_buy_pct"]):
            return "预计成交价过高，暂停追涨"
        if max(entry, q["price"]) > pt._pct_price(avg, cfg["max_vwap_gap_pct"]):
            return "偏离分时均价过大，等待回踩"
        return ""

    def _confirm_leader(self, cfg, cand, q, now):
        code = cand["code"]
        prev = self._leader_confirmations.get(code)
        tick = sync._quote_stamp(q["quote_ts"], now)
        count = 1
        if prev and _fresh_leader_time(prev["tick"], now):
            if (tick < prev["tick"] or q["volume"] < prev["volume"] or q["amount"] < prev["amount"]
                    or (tick == prev["tick"] and q["price"] != prev["price"])):
                self._leader_confirmations.pop(code, None)
                return "报价倒退或冲突，重新核验"
            if ((tick - prev["tick"]).total_seconds() < 5 or self._leader_asof <= prev["scan"]
                    or q["volume"] == prev["volume"] or q["amount"] == prev["amount"]):
                return f"等待新报价确认 {prev['count']}/{cfg['confirm_rounds']}"
            count = prev["count"] + 1
        if count >= cfg["confirm_rounds"]:
            self._leader_confirmations.pop(code, None)
            return ""
        self._leader_confirmations[code] = {
            "tag": cand["tag"], "count": count, "tick": tick, "scan": self._leader_asof,
            "price": q["price"], "volume": q["volume"], "amount": q["amount"],
        }
        return f"等待新报价确认 {count}/{cfg['confirm_rounds']}"

    def _buy_one(self, code, name, score, strategy, reason, cfg, acct, remaining, quotes, *, signal=None):
        if signal and self.desk_id in ("board", "tail"):
            gate = self._board_gate if self.desk_id == "board" else self._tail_gate
            issue = gate(cfg, signal, _now_cn(), quotes.get(code) or {})
            if issue:
                return False, issue, None
        cand = None
        if self.desk_id == "leader":
            cand = next((c for c in self._cached_leader_candidates if c["code"] == code), None)
            if not cand:
                self._leader_confirmations.pop(code, None)
                return False, self._leader_issue or "已不在最新龙头名单内", None
            name, score, strategy = cand["name"], cand["score"], cand["tag"]
            reason = f"{strategy} · {cand['summary']} · {cand['phase']} · {cfg['confirm_rounds']}轮确认"
        ok, msg, pos = self._execute_buy(code, name, score, strategy, reason, cfg, acct, remaining, quotes, cand)
        if cand:
            cand["decision"] = "已买入" if ok else msg
            if not msg.startswith("等待新报价确认"):
                self._leader_confirmations.pop(code, None)
        return ok, msg, pos

    def _execute_buy(self, code, name, score, strategy, reason, cfg, acct, remaining, quotes, cand):
        now_dt = _now_cn()
        q = quotes.get(code)
        err = pt._execution_quote_error(q, now_dt)
        if err:
            return False, err, None
        qname = str(q.get("name") or name or code)
        if cfg.get("exclude_st", True) and (q.get("is_st") is not False or "ST" in qname.upper() or "退" in qname):
            return False, "当前设置排除 ST / 退市整理标的", None
        if cfg.get("exclude_gem_star", False) and _is_gem_star(code):
            return False, "当前设置排除创业板/科创板", None
        if self.desk_id == "tail" and cfg.get("exclude_kcb") and code.startswith("sh.68"):
            return False, "当前设置排除科创板", None
        if self.desk_id == "board" and cfg.get("skip_one_word", True) and is_one_word_board(q):
            return False, "开盘一字板或卖盘为 0 封死，实盘难以排入，已跳过", None
        if self.desk_id in ("tail", "leader") and pt.is_limit_up(
            code, qname, q.get("pctChg"), price=q.get("price"),
            limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
            no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
        ):
            return False, "标的已封死涨停，实盘难以买入，已跳过", None
        if cand:
            err = self._leader_entry(cfg, now_dt, cand, q)
            if err:
                return False, err, None
            err, cfg = _leader_risk(cfg, acct, remaining, quotes, now_dt, cand["phase"])
            if err:
                return False, err, None
            # 单次最多按实时卖一可见数量撮合，不把深度不足的订单记成全额成交。
            qty = int(q["best_ask_shares"] // 100) * 100
            visible = round(qty * pt._slippage_price(q["best_ask"], cfg["slippage_bps"]), 2)
            cfg = dict(cfg, _spendable_cash=round(visible + pt.calc_buy_fee(visible, cfg), 2))
        elif any(pt._execution_quote_error(quotes.get(p["code"]), now_dt) for p, _ in remaining):
            return False, "持仓报价待核验，暂停开新仓", None
        with db.connect(timeout=15) as conn:
            if conn.execute(
                "SELECT 1 FROM desk_trades WHERE desk_id=? AND code=? AND trade_date=? AND action='SELL' LIMIT 1",
                (self.desk_id, code, q["date"]),
            ).fetchone():
                return False, "该股今日在当前独立账户已卖出，次日再评估", None
        sized = _size_desk_buy(
            code, q["price"], cfg, acct["cash"], remaining, q.get("limit_up"), q.get("limit_down"),
            best_ask=q.get("best_ask"),
        )
        if not sized["allowed"]:
            return False, sized["reason"], None
        exec_px, shares, amt, fee = sized["entry_price"], sized["shares"], sized["amount"], sized["fee"]
        if cand:
            now_dt = _now_cn()
            err = self._leader_entry(cfg, now_dt, cand, q) or self._confirm_leader(cfg, cand, q, now_dt)
            if err:
                return False, err, None
        new_cash = round(acct["cash"] - amt - fee, 2)
        pos = {
            "code": code, "name": qname, "shares": shares, "cost_price": exec_px,
            "buy_fee": fee, "buy_date": q["date"], "buy_strategy": strategy, "buy_reason": reason,
            "stop_loss": sized["stop_loss"], "high_water": exec_px, "score": score,
        }
        trade = {
            "trade_date": q["date"], "trade_time": now_dt.strftime("%H:%M:%S"),
            "code": code, "name": qname, "price": exec_px, "shares": shares,
            "amount": amt, "fee": fee, "strategy": strategy, "reason": reason,
        }
        try:
            db.desk_execute_buy(self.desk_id, pos, trade, new_cash)
        except ValueError as exc:
            return False, str(exc), None
        acct["cash"] = new_cash
        remaining.append((pos, q["price"]))
        return True, f"买入 {qname} {shares}股 @ {exec_px:.2f}（{reason}）", pos

    def manual_buy(self, code, name="", score=None, strategy="", reason="", *, candidate_only=False):
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            if len(positions) >= int(cfg["max_positions"]):
                return False, f"{self.label}已达最大持仓上限（{cfg['max_positions']} 只）"
            if any(p["code"] == code for p in positions):
                return False, f"{self.label}已持有 {code}"
            if self.desk_id == "leader":
                now = _now_cn()
                if pt._paper_session_error(now) or not cfg["buy_start_time"] <= now.strftime("%H:%M") < cfg["buy_end_time"]:
                    self._leader_confirmations.clear()
                    return False, self._leader_gate(cfg, now)
                self._leader_candidates(cfg, refresh=True)
                gate = self._leader_gate(cfg, _now_cn())
                if gate:
                    return False, gate
            signal = None
            if candidate_only and self.desk_id in ("board", "tail"):
                candidates = self._board_candidates(cfg) if self.desk_id == "board" else self._tail_candidates(cfg)
                signal = next((c for c in candidates if c["code"] == code), None)
                if not signal:
                    return False, "已不在最新候选名单内"
                if signal.get("buy_block"):
                    return False, signal["buy_block"]
                name, score, strategy = signal["name"], signal["score"], signal["tag"]
            all_codes = [p["code"] for p in positions] + [code]
            quotes = self._latest_prices_for(all_codes, live=True)
            remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or p["cost_price"]) for p in positions]
            strat = strategy or (
                "冲板扫货" if self.desk_id == "board"
                else ("龙头主线" if self.desk_id == "leader" else "尾盘套利")
            )
            rsn = reason or (f"手动模拟{self.label}买入")
            ok, msg, pos = self._buy_one(code, name, score, strat, rsn, cfg, acct, remaining, quotes, signal=signal)
            if self.desk_id == "leader":
                self._observe_leaders([c for c in self._cached_leader_candidates if c["code"] == code])
            if ok:
                self._record_equity(acct, remaining, quotes)
                self._dispatch_notify(
                    f"【KLineRadar · {self.label}】买入 {pos['name']}",
                    msg,
                    code=pos["code"],
                    name=pos["name"],
                    lines=[
                        f"买入价：{pos['cost_price']:.2f} 元 × {pos['shares']} 股（约 ¥{pos['shares'] * pos['cost_price']:,.0f}）",
                        f"止损参考：{pos['stop_loss']:.2f} 元 · 依据：{pos['buy_reason']}",
                    ],
                )
            return ok, msg

    def _settle_sell(self, pos, q, cfg, acct, reason, now):
        base = q["price"]
        if self.desk_id == "leader":
            now = _now_cn()
            err = _leader_quote_error(q, now, "bid", pos["shares"])
            if err:
                raise ValueError(err)
            base = q["best_bid"]
        else:
            now = _now_cn()
            err = pt._execution_quote_error(q, now) or pt._board_entry_error(
                base, q.get("limit_up"), q.get("limit_down"), no_price_limit=q.get("no_price_limit"))
            if err:
                raise ValueError(err)
        px = max(pt._slippage_price(base, -float(cfg["slippage_bps"])), q["limit_down"])
        amount = round(pos["shares"] * px, 2)
        fee = pt.calc_sell_fee(amount, cfg)
        cost = round(pos["shares"] * pos["cost_price"] + pos["buy_fee"], 2)
        pnl = round(amount - fee - cost, 2)
        cash = round(acct["cash"] + amount - fee, 2)
        trade = {
            "trade_date": q["date"], "trade_time": now.strftime("%H:%M:%S"),
            "code": pos["code"], "name": pos["name"], "price": px, "shares": pos["shares"],
            "amount": amount, "fee": fee, "pnl": pnl, "pnl_pct": round(pnl / cost * 100, 2),
            "strategy": pos.get("buy_strategy") or self.label, "reason": reason,
        }
        db.desk_execute_sell(self.desk_id, pos["code"], trade, cash)
        acct["cash"] = cash
        return px, pnl, trade["pnl_pct"]

    def manual_sell(self, code, reason="手动一键卖出"):
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            pos = next((p for p in positions if p["code"] == code), None)
            if not pos:
                return False, f"{self.label}未持有 {code}"
            quotes = self._latest_prices_for([p["code"] for p in positions], live=True)
            q = quotes.get(code)
            now_dt = _now_cn()
            err = pt._execution_quote_error(q, now_dt)
            if err:
                return False, err
            if pos["buy_date"] >= q["date"]:
                return False, f"T+1 限制：{pos['name']} 为今日买入，下一交易日方可卖出"
            if pt.is_limit_down(code, pos["name"], q["pctChg"], price=q["price"],
                                limit_down_px=q.get("limit_down"), trade_date=q.get("date"),
                                no_price_limit=q.get("no_price_limit")):
                return False, f"{pos['name']} 跌停封死，无法卖出"
            try:
                exec_px, pnl, pnl_pct = self._settle_sell(pos, q, cfg, acct, reason, now_dt)
            except ValueError as exc:
                return False, str(exc)
            remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or p["cost_price"]) for p in positions if p["code"] != code]
            self._record_equity(acct, remaining, quotes)
            msg = f"卖出 {pos['name']} {pos['shares']}股 @ {exec_px:.2f}（净盈亏 {pnl:+.2f}元 / {pnl_pct:+.2f}%）"
            self._dispatch_notify(
                f"【KLineRadar · {self.label}】卖出 {pos['name']}",
                msg,
                code=code,
                name=pos["name"],
                lines=[
                    f"卖出价：{exec_px:.2f} 元 × {pos['shares']} 股",
                    f"净盈亏：{pnl:+.2f} 元（{pnl_pct:+.2f}%）· 原因：{reason}",
                ],
            )
            return True, msg

    def _record_equity(self, acct, remaining, quotes):
        now_dt = _now_cn()
        today_s = now_dt.date().isoformat()
        check = _leader_quote_error if self.desk_id == "leader" else None
        if any(pt._held_quote_error(quotes.get(p["code"]), now_dt, check) for p, _ in remaining):
            return False  # 过时报价或成本价不能覆盖已核实的净值记录。
        mv = round(sum(p["shares"] * quotes[p["code"]]["price"] for p, _ in remaining), 2)
        tot = round(acct["cash"] + mv, 2)
        ret = round((tot / acct["initial_cash"] - 1.0) * 100.0, 2) if acct["initial_cash"] > 0 else 0.0
        db.desk_equity_upsert(self.desk_id, today_s, acct["cash"], mv, tot, ret, len(remaining))
        return True

    def record_closing_equity(self):
        """收盘后用当日收盘价覆盖盘中净值，每日成功一次。"""
        now = _now_cn()
        today = now.date().isoformat()
        if (self._closing_equity_day == today or now.weekday() >= 5 or now.strftime("%H:%M") < "15:01"
                or (sync.fetch_index_quote("sh.000001") or {}).get("date") != today):
            return False
        pt._load_corporate_actions([p["code"] for p in db.desk_positions_load(self.desk_id)], today)
        with self._lock:
            pt._apply_corporate_actions(db.desk_positions_load(self.desk_id), today, desk_id=self.desk_id)
            acct = db.desk_account_get(self.desk_id, get_config(self.desk_id)["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            if self._record_equity(acct, [(p, None) for p in positions], self._latest_prices_for([p["code"] for p in positions])):
                self._closing_equity_day = today
                return True
        return False

    def run_cycle(self, manual=False):
        if not pt._paper_session_error(_now_cn()):
            pt._load_corporate_actions([p["code"] for p in db.desk_positions_load(self.desk_id)], _now_cn().date().isoformat())
        with self._lock:
            cfg = get_config(self.desk_id)
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
            positions = db.desk_positions_load(self.desk_id)
            now_dt = _now_cn()
            hm = now_dt.strftime("%H:%M")
            actions = []
            sess_err = pt._paper_session_error(now_dt)
            if sess_err:
                if self.desk_id == "leader":
                    self._clear_leaders(sess_err)
                self._last_run_at = now_dt.strftime("%H:%M:%S")
                self._last_run_msg = sess_err
                return {"actions": [sess_err], "message": sess_err, "updated_at": self._last_run_at}

            actions = pt._apply_corporate_actions(positions, now_dt.date().isoformat(), desk_id=self.desk_id)
            if actions:
                acct = db.desk_account_get(self.desk_id, cfg["initial_cash"])
                positions = db.desk_positions_load(self.desk_id)
            in_buy_win = cfg["buy_start_time"] <= hm < cfg["buy_end_time"]
            now_mono = time.monotonic()
            if self.desk_id == "board" and in_buy_win:
                candidates = self._board_candidates(cfg, acct=acct, remaining=[(p, None) for p in positions])
            elif self.desk_id == "leader":
                # 先盯持仓。整批龙头的刷新失败或耗时不能跳过本轮止损。
                candidates = []
                if not in_buy_win:
                    self._leader_confirmations.clear()
                    if manual:
                        actions.append(self._leader_gate(cfg, now_dt))
            else:
                candidates = []  # 尾盘先处理持仓，只有空位才扫描全市场。
            strike_cands = [c for c in candidates if c.get("stage") == "strike" and not c.get("buy_block")]
            prewarn_cands = [c for c in candidates if c.get("stage") == "prewarn"]
            all_codes = list({p["code"] for p in positions} | {c["code"] for c in strike_cands})
            quotes = self._latest_prices_for(all_codes, live=True) if all_codes else {}
            ma5_by_code = _ma5_map([p["code"] for p in positions], now_dt.date().isoformat()) if (self.desk_id == "leader" and positions and cfg.get("ma5_exit_enabled", True)) else {}

            # 1. 次日持仓退出检查
            remaining = []
            hw_updates = []
            for p in positions:
                q = quotes.get(p["code"])
                cur_px = q["price"] if q and _finite(q.get("price")) and q["price"] > 0 else p["cost_price"]
                now_dt = _now_cn()
                hm = now_dt.strftime("%H:%M")
                if self.desk_id == "leader":
                    err = _leader_quote_error(q, now_dt)
                else:
                    err = pt._execution_quote_error(q, now_dt)
                if err:
                    remaining.append((p, cur_px))
                    actions.append(f"跳过{p['name']}：{err}")
                    continue
                if p["buy_date"] >= q["date"]:
                    remaining.append((p, cur_px))
                    continue
                # 仅从 T+1 可卖日起更新冲高高点，避免买入当日涨停/拉高导致次日开盘误触发回撤止盈
                new_hw = max(p["high_water"], cur_px)
                if new_hw > p["high_water"]:
                    hw_updates.append((new_hw, p["code"]))
                    p["high_water"] = new_hw
                at_lu = pt.is_limit_up(
                    p["code"], p["name"], q["pctChg"], price=cur_px,
                    limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
                    no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
                )
                if self.desk_id in ("board", "leader") and at_lu:
                    remaining.append((p, cur_px))
                    actions.append(f"连板格局 {p['name']}（涨停继续持有）")
                    continue
                sell_reason = ""
                if p["stop_loss"] and cur_px <= p["stop_loss"]:
                    sell_reason = f"触发止损位 {p['stop_loss']:.2f}"
                else:
                    act_px = pt._pct_price(p["cost_price"], cfg["profit_activate_pct"])
                    trail_px = pt._pct_price(p["high_water"], -cfg["profit_drawdown_pct"])
                    if p["high_water"] >= act_px and cur_px <= trail_px:
                        sell_reason = f"冲高回落止盈（高点 {p['high_water']:.2f} 回撤 {cfg['profit_drawdown_pct']:g}%）"
                    elif self.desk_id == "leader":
                        ma5 = ma5_by_code.get(p["code"])
                        held_days = pt._count_trade_days_between(p["buy_date"], q["date"], current_session=True)
                        if (p["buy_strategy"] in ("空间龙", "换手龙", "题材领涨") and hm >= "14:30"
                                and cur_px < min(q["prev_close"], q["amount"] / q["volume"])):
                            sell_reason = "龙头尾盘转弱，跌破昨收和分时均价"
                        elif cfg.get("ma5_exit_enabled", True) and ma5 and hm >= "14:30" and cur_px < ma5 * 0.995:
                            sell_reason = f"尾盘确认跌破5日线(MA5 {ma5:.2f})离场"
                        elif int(cfg.get("max_hold_days") or 0) > 0 and held_days >= int(cfg["max_hold_days"]):
                            sell_reason = f"持仓满 {cfg['max_hold_days']} 个交易日轮动离场"
                    elif hm >= cfg["exit_time"] and not (self.desk_id == "board" and at_lu):
                        sell_reason = (
                            f"次日未连板 · {cfg['exit_time']} 尾盘兑现"
                            if self.desk_id == "board"
                            else f"次日到点退出（{cfg['exit_time']}）"
                        )
                gap = pt._suspected_ex_gap(p["code"], q) if sell_reason.startswith(("触发止损位", "冲高回落止盈", "尾盘确认跌破")) else ""
                if gap:
                    sell_reason = ""
                    actions.append(f"跳过{p['name']}止损：{gap}")
                if sell_reason and pt.is_limit_down(
                    p["code"], p["name"], q["pctChg"], price=cur_px,
                    limit_down_px=q.get("limit_down"), trade_date=q.get("date"),
                    no_price_limit=q.get("no_price_limit"),
                ):
                    sell_reason = ""
                    actions.append(f"{p['name']} 跌停封死卖不出，顺延次日")
                if sell_reason:
                    try:
                        exec_px, pnl, pnl_pct = self._settle_sell(p, q, cfg, acct, sell_reason, now_dt)
                    except ValueError as exc:
                        remaining.append((p, cur_px))
                        actions.append(f"暂缓卖出{p['name']}：{exc}")
                        continue
                    msg_s = f"卖出 {p['name']} @ {exec_px:.2f}（{sell_reason}，{pnl:+.2f}元）"
                    actions.append(msg_s)
                    self._dispatch_notify(
                        f"【KLineRadar · {self.label}】卖出 {p['name']}",
                        msg_s,
                        code=p["code"],
                        name=p["name"],
                        lines=[
                            f"卖出价：{exec_px:.2f} 元 × {p['shares']} 股",
                            f"净盈亏：{pnl:+.2f} 元（{pnl_pct:+.2f}%）· 原因：{sell_reason}",
                        ],
                    )
                else:
                    remaining.append((p, cur_px))
            if hw_updates:
                db.desk_update_high_waters(self.desk_id, hw_updates)

            # 2. 提前冲板预警推送（距板 2%~4% 推券商条件单参考卡片，不虚拟成交，同股同日仅推一次）
            today_s = now_dt.date().isoformat()
            held = {p["code"] for p, _ in remaining}
            if (self.desk_id == "board" and in_buy_win and cfg.get("prewarn_enabled", True) and prewarn_cands
                    and not any(pt._execution_quote_error(quotes.get(p["code"]), _now_cn()) for p, _ in remaining)):
                # 清理昨日预警去重表
                self._prewarn_sent = {k: v for k, v in self._prewarn_sent.items() if v == today_s}
                for cand in prewarn_cands:
                    code_c = cand["code"]
                    if (code_c in held or self._prewarn_sent.get(code_c) == today_s
                            or self._board_gate(cfg, cand, _now_cn())):
                        continue
                    self._prewarn_sent[code_c] = today_s
                    digits = code_c.split(".")[-1]
                    lu_px, trig_px, sug_shares, est_amt = _estimate_cond_order(
                        code_c, cand.get("price"), cand.get("limit_up"), cfg,
                        acct["cash"] + sum(p["shares"] * px for p, px in remaining), acct["cash"],
                    )
                    cond_line = (
                        f"建议浮动委托：现价 ≥ {trig_px:.2f} 元随盘口浮动买入 {sug_shares} 股（封顶涨停价 {lu_px:.2f} 元，约 ¥{est_amt:,.0f}）"
                        if (lu_px and trig_px and sug_shares > 0)
                        else (f"参考涨停上限：{lu_px:.2f} 元（当前可用资金不足一手，仅作盯盘参考）" if lu_px else "请核对实时盘口浮动挂单")
                    )
                    assist_txt = (
                        f"板块助攻 ×{cand['sector_limit_ups']}（{cand['sector'] or '同行业'}）"
                        if cand.get("sector_limit_ups", 0) > 0
                        else f"独狼无板块助攻（{cand.get('sector') or '行业未核验'}）· 谨慎筛选"
                    )
                    amt_txt = f"{cand['amount_yi']:.2f} 亿" if cand.get("amount_yi") is not None else "--"
                    reseal_txt = " · 【炸板回封】" if cand.get("re_seal") else ""
                    self._dispatch_notify(
                        f"【打板提前预警 · 备条件单】{cand['name']} {digits}（冲板{cand['score']:g}分）",
                        cond_line,
                        code=code_c,
                        name=cand["name"],
                        lines=[
                            f"现价 {cand.get('price', 0):.2f} 元（{cand.get('pctChg', 0):+.2f}%）· 距涨停 {cand['dist_limit']:.1f}% · 冲板指数 {cand['score']:g}/99{reseal_txt}",
                            cond_line,
                            f"质量核验：日成交额 {amt_txt} · {assist_txt}",
                            "操作纪律：挂条件单等摸板自动触发，未封板不成交，严禁现价追高！",
                        ],
                    )
                    actions.append(f"提前预警 {cand['name']}（距板{cand['dist_limit']:.1f}%，已推条件单卡片）")

            # 3. 买入窗口内扫描建仓（仅对 strike 扫板区执行模拟建仓）
            slots_free = max(0, int(cfg["max_positions"]) - len(remaining))
            if (self.desk_id == "tail" and slots_free and in_buy_win
                    and (manual or now_mono - self._last_tail_scan_at >= 15.0)):
                self._last_tail_scan_at = now_mono
                strike_cands = self._tail_candidates(cfg)
                if strike_cands:
                    quotes = self._latest_prices_for(list(held | {c["code"] for c in strike_cands}), live=True)
                    remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or px) for p, px in remaining]
            if self.desk_id == "leader" and in_buy_win:
                if not slots_free:
                    self._leader_confirmations.clear()
                elif (manual or not positions or not _fresh_leader_time(self._leader_asof, _now_cn())
                      or now_mono - self._last_leader_scan_at >= sync._LEADERS_TTL):
                    candidates = self._leader_candidates(cfg, refresh=manual)
                    strike_cands = candidates
                    self._last_leader_scan_at = now_mono
                    gate = self._leader_gate(cfg, _now_cn())
                    if gate:
                        actions.append(gate)
                        self._leader_confirmations.clear()
                        for cand in strike_cands:
                            cand["decision"] = gate
                        strike_cands = []
                    elif strike_cands:
                        codes = list(held | {c["code"] for c in strike_cands})
                        quotes = self._latest_prices_for(codes, live=True)
                        remaining = [(p, (quotes.get(p["code"]) or {}).get("price") or px) for p, px in remaining]
            if slots_free > 0 and in_buy_win:
                for cand in strike_cands:
                    if slots_free <= 0:
                        break
                    if cand["code"] in held:
                        continue
                    assist_note = f" · 助攻×{cand['sector_limit_ups']}" if cand.get("sector_limit_ups", 0) > 0 else ""
                    reseal_note = " · 回封" if cand.get("re_seal") else ""
                    q_live = quotes.get(cand["code"]) or {}
                    live_dist = cand.get("dist_limit", 0.0)
                    if self.desk_id == "board" and _finite(q_live.get("limit_up")) and _finite(q_live.get("price")) and float(q_live["price"]) > 0:
                        live_dist = max(0.0, (float(q_live["limit_up"]) / float(q_live["price"]) - 1.0) * 100.0)
                    board_pos_txt = "板上实时买入" if live_dist <= 0.05 else f"浮动买入·距涨停{live_dist:.1f}%"
                    reason = (
                        f"{cand['tag']}{reseal_note} · 冲板指数{cand['score']:g} · {board_pos_txt}{assist_note}"
                        if self.desk_id == "board"
                        else (
                            f"{cand['tag']} · {cand.get('summary') or '主线龙头信号'}"
                            if self.desk_id == "leader"
                            else f"尾盘套利 · {cand.get('summary') or cand['tag']} · 评分{cand['score']:g}"
                        )
                    )
                    ok, msg, pos = self._buy_one(
                        cand["code"], cand["name"], cand["score"], cand["tag"], reason, cfg, acct, remaining, quotes, signal=cand
                    )
                    if ok:
                        held.add(cand["code"])
                        slots_free -= 1
                        actions.append(msg)
                        self._dispatch_notify(
                            f"【KLineRadar · {self.label}】买入 {pos['name']}",
                            msg,
                            code=pos["code"],
                            name=pos["name"],
                            lines=[
                                f"买入价：{pos['cost_price']:.2f} 元 × {pos['shares']} 股（约 ¥{pos['shares'] * pos['cost_price']:,.0f}）",
                                f"止损参考：{pos['stop_loss']:.2f} 元 · 依据：{reason}",
                            ],
                        )
                    else:
                        actions.append(f"跳过{cand['name']}：{msg}")

            if self.desk_id == "leader":
                self._observe_leaders(candidates)
            traded = any(a.startswith(("买入 ", "卖出 ")) for a in actions)
            if manual or traded or (time.monotonic() - self._last_eq_persist_at >= 60.0):
                self._record_equity(acct, remaining, quotes)
                self._last_eq_persist_at = time.monotonic()
            done_at = _now_cn().strftime("%H:%M:%S")
            done_msg = "；".join(actions) if actions else f"{self.label}巡检完成，当前无新触发信号"
            self._last_run_at, self._last_run_msg = done_at, done_msg
            return {"actions": actions, "message": done_msg, "updated_at": done_at}

    def _loop(self):
        while not self._stop.is_set():
            interval = 30.0
            t_start = time.monotonic()
            try:
                cfg = get_config(self.desk_id)
                if cfg.get("enabled"):
                    now_dt = _now_cn()
                    if not pt._paper_session_error(now_dt):
                        has_pos = bool(db.desk_positions_load(self.desk_id))
                        interval = 2.0 if has_pos else (5.0 if self.desk_id == "board" else 15.0)
                        self.run_cycle(manual=False)
                    else:
                        self.record_closing_equity()
            except Exception as exc:
                self._last_run_msg = f"{self.label}巡检异常：{exc}"
                logging.exception("%s 自动巡检失败", self.label)
            wait_sec = max(0.2, interval - (time.monotonic() - t_start))
            self._wake.wait(timeout=wait_sec)
            self._wake.clear()

    def get_state(self, with_live_quotes=True, *, async_leader=False):
        cfg = get_config(self.desk_id)
        with db.connect(timeout=15) as conn:
            conn.execute("BEGIN")
            acct = db.desk_account_get(self.desk_id, cfg["initial_cash"], connection=conn)
            positions = db.desk_positions_load(self.desk_id, connection=conn)
            all_trades = db.desk_trades_load(self.desk_id, limit=None, connection=conn)
            equity = db.desk_equity_load(self.desk_id, limit=None, connection=conn)
        trades = all_trades[:200]
        codes = [p["code"] for p in positions]
        quotes = self._latest_prices_for(codes, live=with_live_quotes) if codes else {}
        now_dt = _now_cn()
        today_s = now_dt.date().isoformat()
        mv_total = 0.0
        unreal_total = 0.0
        enriched = []
        valuation_ok = True
        check = _leader_quote_error if self.desk_id == "leader" else pt._execution_quote_error
        for p in positions:
            q = quotes.get(p["code"])
            verified = (not pt._held_quote_error(q, now_dt, check) if not pt._paper_session_error(now_dt) or q and q.get("suspended")
                        else pt._valuation_quote_status(q, now_dt)["quote_status"] in ("closed", "paused")
                        and _finite(q.get("price")) and q["price"] > 0)
            if not verified:
                valuation_ok = False
                enriched.append(dict(p, current_price=None, day_pct=None, market_value=None,
                                     unrealized_pnl=None, unrealized_pct=None, sellable=p["buy_date"] < today_s,
                                     at_limit_up=False))
                continue
            cur_px = q["price"]
            mv = round(p["shares"] * cur_px, 2)
            cost_val = round(p["shares"] * p["cost_price"] + p["buy_fee"], 2)
            upnl = round(mv - cost_val, 2)
            upct = round((upnl / cost_val) * 100.0, 2) if cost_val > 0 else 0.0
            mv_total += mv
            unreal_total += upnl
            at_lu = bool(q and pt.is_limit_up(
                p["code"], p["name"], q.get("pctChg"), price=cur_px,
                limit_up_px=q.get("limit_up"), trade_date=q.get("date"),
                no_price_limit=q.get("no_price_limit"), prev_close=q.get("prev_close"),
            ))
            enriched.append({
                **p,
                "current_price": round(cur_px, 2),
                "day_pct": round(float(q["pctChg"]), 2) if q and _finite(q.get("pctChg")) else None,
                "market_value": mv,
                "unrealized_pnl": upnl,
                "unrealized_pct": upct,
                "sellable": p["buy_date"] < today_s,
                "at_limit_up": at_lu,
            })
        tot_eq = round(acct["cash"] + mv_total, 2)
        ret_pct = round((tot_eq / acct["initial_cash"] - 1.0) * 100.0, 2) if acct["initial_cash"] > 0 else 0.0
        pos_pct = round((mv_total / tot_eq) * 100.0, 1) if tot_eq > 0 else 0.0
        # 当前净值也参与回撤；估值未核验时只用已保存记录。
        measured = [r for r in equity if r["day"] < today_s] + [{"day": today_s, "total_equity": tot_eq}] if valuation_ok else equity
        key = (str(db.CACHE_DB), acct["initial_cash"], len(all_trades), all_trades[0]["id"] if all_trades else 0,
               len(measured), tot_eq if valuation_ok else None)
        if self._metrics_cache[0] != key:
            self._metrics_cache = (key, _desk_trade_metrics(all_trades, equity=measured, initial_cash=acct["initial_cash"]))
        tm = dict(self._metrics_cache[1])
        analysis = tm.pop("analysis")
        sentiment = None
        issue = ""
        leader_loading = False
        watch_cands = []
        if self.desk_id == "board":
            cands = self._board_candidates(cfg, acct=acct, remaining=[(p, p["current_price"]) for p in enriched])
        elif self.desk_id == "leader":
            now = _now_cn()
            if async_leader:
                with self._leader_snapshot_lock:
                    asof = self._leader_asof
                    need_refresh = with_live_quotes and (not _fresh_leader_time(asof, now)
                                                         or (now - asof).total_seconds() >= sync._LEADERS_TTL)
                    if asof and not _fresh_leader_time(asof, now, display=True):
                        self._cached_leader_candidates = []
                        self._cached_leader_watch = []
                        self._last_leader_sentiment = {}
                        self._leader_asof = None
                        self._leader_issue = "龙头数据待更新，暂停买入"
                    issue = self._leader_issue
                    sentiment = dict(self._last_leader_sentiment)
                    cands = self._leader_view(cfg)
                    watch_cands = list(self._cached_leader_watch)
                if need_refresh:
                    self._trigger_leader_refresh_async()
                with self._leader_refresh_lock:
                    leader_loading = self._leader_refreshing
            else:
                with self._lock:
                    if with_live_quotes and (not _fresh_leader_time(self._leader_asof, now)
                                             or (now - self._leader_asof).total_seconds() >= sync._LEADERS_TTL):
                        self._leader_candidates(get_config(self.desk_id))
                    elif self._leader_asof and not _fresh_leader_time(self._leader_asof, now, display=True):
                        self._clear_leaders("龙头数据待更新，暂停买入")
                    issue = self._leader_issue
                    sentiment = dict(self._last_leader_sentiment)
                    cands = self._leader_view(cfg)
                    watch_cands = list(self._cached_leader_watch)
        else:
            cands = [dict(c, buy_block=self._tail_gate(cfg, c, now_dt)) for c in self._cached_tail_candidates]
        return {
            "desk_id": self.desk_id,
            "label": self.label,
            "config": cfg,
            "all_strategies": [],
            "sentiment": sentiment,
            "leader_issue": issue,
            "leader_loading": leader_loading,
            "metrics": {
                "initial_cash": round(acct["initial_cash"], 2),
                "cash": round(acct["cash"], 2),
                "valuation_ok": valuation_ok,
                "market_value": round(mv_total, 2) if valuation_ok else None,
                "total_equity": tot_eq if valuation_ok else None,
                "total_return_pct": ret_pct if valuation_ok else None,
                "unrealized_pnl": round(unreal_total, 2) if valuation_ok else None,
                "position_pct": pos_pct if valuation_ok else None,
                "positions_count": len(enriched),
                **tm,
            },
            "analysis": analysis,
            "positions": enriched,
            "trades": trades,
            "equity": equity[-180:],
            "candidates": cands,
            "watch_candidates": watch_cands,
            "runtime": {
                "running": bool(cfg.get("enabled") and self._thread and self._thread.is_alive()),
                "service": resident.status(background=True),
                "last_run_at": self._last_run_at,
                "last_run_msg": self._last_run_msg,
                "radar_enabled": bool(getattr(sync.get_radar_singleton(), "_enabled", False)),
            },
        }


_DESK_MANAGERS = {}
_DESK_MGR_LOCK = threading.Lock()


def get_manager(desk_id="board"):
    if desk_id not in VALID_DESKS:
        raise ValueError(f"不支持的子交易台：{desk_id}")
    if desk_id not in _DESK_MANAGERS:
        with _DESK_MGR_LOCK:
            if desk_id not in _DESK_MANAGERS:
                _DESK_MANAGERS[desk_id] = IndependentDeskTrader(desk_id)
    return _DESK_MANAGERS[desk_id]
