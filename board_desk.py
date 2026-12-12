"""Causal limit-up observation. Quotes are evidence, never an execution report."""
from datetime import datetime, timedelta
from decimal import Decimal, ROUND_FLOOR, ROUND_HALF_UP
import json
import math
import re
import threading
import time
import uuid

import db
import paper_trader as paper
import sync

VERSION = "board-observer-v1"
SOURCE = "腾讯行情"
LIMITS = {"quote_max_age_seconds": 15, "order_max_age_seconds": 3,
          "single_exposure_pct": 10, "board_exposure_pct": 20,
          "daily_entries": 2, "watch_limit": 20}
MODES = {"first": "首板观察", "reseal": "回封观察"}
LABELS = {"near": "临板观察", "touch": "触板待核", "sealed": "封板快照",
          "opened": "触板后开板", "resealed": "观察到回封", "watch": "等待临板"}
_CODE = re.compile(r"^(?:sh\.60[0-9]{4}|sz\.00[0-9]{4})$")
_STORAGE_SQL = (
    """CREATE TABLE IF NOT EXISTS board_latest (
        day TEXT NOT NULL, code TEXT NOT NULL, quote_ts TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(day, code))""",
    """CREATE TABLE IF NOT EXISTS board_samples (
        day TEXT NOT NULL, code TEXT NOT NULL, quote_ts TEXT NOT NULL,
        payload TEXT NOT NULL, PRIMARY KEY(day, code, quote_ts))""",
    """CREATE TABLE IF NOT EXISTS board_events (
        id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT NOT NULL, code TEXT NOT NULL,
        quote_ts TEXT NOT NULL, kind TEXT NOT NULL, payload TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS idx_board_events_day ON board_events(day, code, id)",
    """CREATE TABLE IF NOT EXISTS board_watchlist (
        code TEXT PRIMARY KEY, added_at TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS board_requests (
        request_id TEXT PRIMARY KEY, day TEXT NOT NULL, code TEXT NOT NULL,
        mode TEXT NOT NULL, created_at TEXT NOT NULL, payload TEXT NOT NULL)""",
)


def _now():
    return datetime.now(sync._CHINA_TZ)


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _storage():
    db._init_cache()
    with db.connect() as conn:
        for statement in _STORAGE_SQL:
            conn.execute(statement)


def _number(value, name):
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ValueError(name + "缺失或不是有效数字")
    return value


def _cents(value, name):
    _number(value, name)
    amount = Decimal(str(value)) * 100
    if amount != amount.to_integral_value() or amount < 0:
        raise ValueError(name + "不符合0.01元价格精度")
    return int(amount)


def normalize_quote(code, raw, now):
    """Preserve missing book values; never derive price limits from a percentage."""
    if not _CODE.fullmatch(code) or not isinstance(raw, dict) or raw.get("code") != code:
        raise ValueError("股票身份不匹配或不在主板范围")
    stamp = raw.get("quote_ts")
    if not isinstance(stamp, str) or not re.fullmatch(r"[0-9]{14}", stamp):
        raise ValueError("缺少完整行情时间戳")
    try:
        moment = datetime.strptime(stamp, "%Y%m%d%H%M%S").replace(tzinfo=sync._CHINA_TZ)
    except ValueError:
        raise ValueError("行情时间戳无效") from None
    if raw.get("date") != moment.date().isoformat() or moment > now:
        raise ValueError("行情日期冲突或时间在未来")
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip():
        raise ValueError("行情缺少股票名称")
    if raw.get("isST") != "0" or "ST" in name.upper() or "退" in name or raw.get("is_delisted"):
        raise ValueError("风险警示或退市整理股票不参与")
    prices = {key: _cents(raw.get(key), key) for key in
              ("close", "prev_close", "open", "high", "low", "limit_up", "limit_down")}
    px, prev, op, hi, lo, up, down = (prices[k] for k in
                                     ("close", "prev_close", "open", "high", "low", "limit_up", "limit_down"))
    volume, amount = (_number(raw.get(key), key) for key in ("volume", "amount"))
    if volume <= 0 or volume != int(volume) or amount <= 0:
        raise ValueError("未确认有效成交量额，可能停牌或数据缺失")
    if not 0 < down < prev < up or not down <= lo <= min(op, px) <= max(op, px) <= hi <= up:
        raise ValueError("价格、涨跌停价或高低开收关系冲突")
    # Average transaction price must lie in the reported trading range (one cent tolerance).
    if not (lo / 100 - .01) * volume <= amount <= (hi / 100 + .01) * volume:
        raise ValueError("成交量单位或成交额与价格区间冲突")
    change = (Decimal(px) / Decimal(prev) - 1) * 100
    if abs(float(change) - _number(raw.get("pctChg"), "涨跌幅")) > .03:
        raise ValueError("涨跌幅与现价、昨收不一致")
    turn = raw.get("turn")
    if turn is not None and (isinstance(turn, bool) or not isinstance(turn, (int, float)) or not math.isfinite(turn) or turn < 0):
        turn = None
    book = {}
    for side in ("bid", "ask"):
        bp, bq = raw.get("best_" + side), raw.get("best_" + side + "_shares")
        if bp is None or bq is None:
            book[side + "_cents"] = book[side + "_shares"] = None
            continue
        cp, qty = _cents(bp, side + "价"), _number(bq, side + "量")
        if qty < 0 or qty != int(qty) or (cp == 0) != (qty == 0) or (cp and not down <= cp <= up):
            raise ValueError("买卖盘口价格或数量无效")
        book[side + "_cents"], book[side + "_shares"] = cp, int(qty)
    if book["bid_cents"] and book["ask_cents"] and book["bid_cents"] > book["ask_cents"]:
        raise ValueError("买卖盘口交叉")
    return {"code": code, "name": name.strip(), "day": moment.date().isoformat(), "quote_ts": stamp,
            **{k + "_cents": v for k, v in prices.items()}, **book,
            "volume": int(volume), "amount": amount, "turn": turn,
            "pct": float(change.quantize(Decimal(".01"), rounding=ROUND_HALF_UP)),
            "source": SOURCE, "received_at": now.isoformat()}


def quote_age(quote, now):
    moment = datetime.strptime(quote["quote_ts"], "%Y%m%d%H%M%S").replace(tzinfo=sync._CHINA_TZ)
    return (now - moment).total_seconds()


def observe(quote, previous=None):
    """Only describe sampled events. Intrainterval openings and queue position are unknown."""
    if previous:
        if quote["quote_ts"] <= previous["quote_ts"]:
            raise ValueError("行情时间重复或倒退")
        if (quote["volume"] < previous["volume"] or quote["amount"] < previous["amount"]
                or quote["high_cents"] < previous["high_cents"] or quote["low_cents"] > previous["low_cents"]):
            raise ValueError("累计成交量额或日内高低价倒退")
        if any(quote[k] != previous[k] for k in ("limit_up_cents", "limit_down_cents", "prev_close_cents")):
            raise ValueError("同日涨跌停价或昨收改变，需复核")
    up, px = quote["limit_up_cents"], quote["close_cents"]
    sealed = px == up and quote["bid_cents"] == up and quote["bid_shares"] > 0 and quote["ask_cents"] == 0
    base = "sealed" if sealed else "touch" if px == up else "opened" if quote["high_cents"] == up else "near" if px >= up * .96 else "watch"
    moment = datetime.strptime(quote["quote_ts"], "%Y%m%d%H%M%S")
    prev_moment = datetime.strptime(previous["quote_ts"], "%Y%m%d%H%M%S") if previous else None
    gap = bool(previous and (moment - prev_moment).total_seconds() > 8)
    opens = previous.get("observed_opens", 0) if previous else 0
    reseals = previous.get("observed_reseals", 0) if previous else 0
    if previous and previous["state"] in ("sealed", "resealed") and px < up:
        opens += 1
    if sealed and previous and previous["state"] == "opened":
        reseals += 1
    state = "resealed" if sealed and reseals else base
    return {**quote, "version": VERSION, "state": state, "observed_opens": opens, "observed_reseals": reseals,
            "gap_count": (previous.get("gap_count", 0) if previous else 0) + int(gap),
            "coverage": "离散快照；开板次数仅为已观察下限；不能证明首次触板或首次回封",
            "gap": gap}


def budget_preview(quote, account):
    """An upper-bound illustration, not an approved quantity or maximum possible loss."""
    equity = Decimal(str(account["metrics"]["total_equity"]))
    cash = Decimal(str(account["metrics"]["cash"]))
    price = Decimal(quote["limit_up_cents"]) / 100
    lot_amount = price * 100
    cfg = account.get("config") or paper.get_config()
    if equity <= 0 or cash < 0:
        return {"shares": 0, "reason": "账户净值无效"}
    budget = min(cash, equity * Decimal(".10"))
    lots = max(0, int((budget / lot_amount).to_integral_value(rounding=ROUND_FLOOR)))
    shares = lots * 100
    # Recalculate the complete order fee; minimum commission is not a per-lot charge.
    while shares and Decimal(shares) * price + Decimal(str(paper.calc_buy_fee(float(Decimal(shares) * price), cfg))) > budget:
        shares -= 100
    return {"shares": shares, "price": float(price), "budget": float(budget.quantize(Decimal(".01"))),
            "reason": "仅按现金和单股10%上限估算；未通过风险预算，不可作为委托数量"}


class BoardDesk:
    def __init__(self):
        self._lock = threading.Lock()
        self._last_scan = 0.0
        self._market = None
        self._errors = {}
        self._notice = ""

    def watch(self, code, remove=False):
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ValueError("仅支持沪深主板普通A股代码，如 sh.600000")
        with self._lock:
            _storage()
            with db.connect() as conn:
                if remove:
                    conn.execute("DELETE FROM board_watchlist WHERE code=?", (code,))
                else:
                    if not conn.execute("SELECT 1 FROM stock_names WHERE code=?", (code,)).fetchone():
                        raise ValueError("股票不在已同步股票池内，请先同步并核对代码")
                    count = conn.execute("SELECT COUNT(*) FROM board_watchlist").fetchone()[0]
                    exists = conn.execute("SELECT 1 FROM board_watchlist WHERE code=?", (code,)).fetchone()
                    if not exists and count >= LIMITS["watch_limit"]:
                        raise ValueError("最多同时关注20只，请先移除其他股票")
                    conn.execute("INSERT OR IGNORE INTO board_watchlist VALUES (?,?)", (code, _now().isoformat()))
        return self.state()

    def _previous_board(self, quote, conn, prior_day):
        # A stale local calendar must not skip a whole missing session. Holiday gaps
        # remain unverified until a verified calendar is available.
        expected = datetime.fromisoformat(quote["day"]) - timedelta(days=1)
        while expected.weekday() >= 5:
            expected -= timedelta(days=1)
        if prior_day != expected.date().isoformat():
            return None
        prior = conn.execute("SELECT payload FROM board_latest WHERE day=? AND code=?",
                             (prior_day, quote["code"])).fetchone()
        if not prior or not prior_day or (datetime.fromisoformat(quote["day"]) - datetime.fromisoformat(prior_day)).days > 10:
            return None
        data = json.loads(prior[0])
        if data["quote_ts"][8:] < "150000" or data["close_cents"] != quote["prev_close_cents"]:
            return None
        return data["close_cents"] == data["limit_up_cents"]

    def _store(self, quote, conn, focus, prior_day=False):
        row = conn.execute("SELECT payload FROM board_latest WHERE day=? AND code=?",
                           (quote["day"], quote["code"])).fetchone()
        previous = json.loads(row[0]) if row else None
        if previous and previous["quote_ts"] == quote["quote_ts"]:
            keys = [k for k in quote if k != "received_at"]
            if any(quote[k] != previous.get(k) for k in keys):
                raise ValueError("同时间戳行情内容冲突")
            return previous
        data = observe(quote, previous)
        if prior_day is False:
            prior_day = conn.execute("SELECT MAX(date) FROM daily WHERE date<?", (quote["day"],)).fetchone()[0]
        data["previous_limit_up"] = self._previous_board(quote, conn, prior_day)
        # Industry metadata is descriptive and retains its date; it is never a theme/trade signal.
        profile = conn.execute("SELECT industries_json, updated_at FROM stock_profile WHERE code=?", (quote["code"],)).fetchone()
        data["industry"], data["industry_updated_at"] = None, None
        if profile:
            try:
                industries = json.loads(profile[0] or "[]")
                if isinstance(industries, list) and industries and isinstance(industries[0], str):
                    data["industry"], data["industry_updated_at"] = industries[0], profile[1]
            except (TypeError, ValueError):
                pass
        conn.execute("INSERT INTO board_latest VALUES (?,?,?,?) ON CONFLICT(day,code) DO UPDATE SET quote_ts=excluded.quote_ts,payload=excluded.payload",
                     (data["day"], data["code"], data["quote_ts"], _json(data)))
        changed = not previous or previous["state"] != data["state"] or data["gap"]
        if focus or data["high_cents"] == data["limit_up_cents"]:
            last = conn.execute("SELECT MAX(quote_ts) FROM board_samples WHERE day=? AND code=?", (data["day"], data["code"])).fetchone()[0]
            if changed or not last or (datetime.strptime(data["quote_ts"], "%Y%m%d%H%M%S") - datetime.strptime(last, "%Y%m%d%H%M%S")).total_seconds() >= 15:
                conn.execute("INSERT OR IGNORE INTO board_samples VALUES (?,?,?,?)",
                             (data["day"], data["code"], data["quote_ts"], _json(data)))
            if changed:
                conn.execute("INSERT INTO board_events(day,code,quote_ts,kind,payload) VALUES (?,?,?,?,?)",
                             (data["day"], data["code"], data["quote_ts"], "gap" if data["gap"] else data["state"], _json(data)))
        return data

    def scan(self):
        # ponytail: one process-local observer; use a single worker deployment for one local account.
        if not self._lock.acquire(blocking=False):
            raise RuntimeError("打板扫描正在进行，请稍候")
        try:
            _storage()
            now = _now()
            universe = [(c, n) for c, n in db.cache_universe_load()
                        if _CODE.fullmatch(c) and "ST" not in n.upper() and "退" not in n]
            if not universe:
                raise ValueError("本地主板股票池为空，请先同步行情")
            with db.connect() as conn:
                watched = {r[0] for r in conn.execute("SELECT code FROM board_watchlist")}
                latest_day = conn.execute("SELECT MAX(day) FROM board_latest").fetchone()[0]
                recent = [json.loads(r[0]) for r in conn.execute("SELECT payload FROM board_latest WHERE day=?", (latest_day,))]
            full = self._market is None or time.monotonic() - self._last_scan >= 60
            candidates = sorted((q for q in recent if q["high_cents"] == q["limit_up_cents"] or q["close_cents"] >= q["limit_up_cents"] * .96),
                                key=lambda q: (q["close_cents"] / q["limit_up_cents"], q["amount"]), reverse=True)
            codes = [c for c, _ in universe] if full else list(dict.fromkeys([*sorted(watched), *[q["code"] for q in candidates[:30]]]))
            raw_quotes = sync._fetch_tencent_snapshots(codes, progress=None) or {}
            now = _now()  # The provider may take time; do not judge age at request start.
            good, errors = [], {}
            focus_codes = set(codes) if not full else watched | {q["code"] for q in candidates[:30]}
            with db.connect() as conn:
                prior_days = {}
                for code in codes:
                    try:
                        quote = normalize_quote(code, raw_quotes.get(code), now)
                        if latest_day and quote["day"] < latest_day:
                            raise ValueError("行情交易日倒退，未覆盖最新观察记录")
                        if quote["day"] not in prior_days:
                            prior_days[quote["day"]] = conn.execute("SELECT MAX(date) FROM daily WHERE date<?", (quote["day"],)).fetchone()[0]
                        data = self._store(quote, conn, code in focus_codes or quote["close_cents"] >= quote["limit_up_cents"] * .96,
                                           prior_days[quote["day"]])
                        good.append(data)
                    except ValueError as exc:
                        errors[code] = str(exc)
            if full:
                self._market = self._temperature(good, len(codes), now)
                self._last_scan = time.monotonic()
                self._errors = errors
            else:
                for code in codes:
                    self._errors.pop(code, None)
                self._errors.update(errors)
            self._notice = f"{'主板全池' if full else '关注池'}扫描：核验通过{len(good)}/{len(codes)}只；缺失或拒收{len(errors)}只"
        finally:
            self._lock.release()
        return self.state()

    @staticmethod
    def _temperature(quotes, expected, now):
        fresh = [q for q in quotes if q["day"] == now.date().isoformat() and 0 <= quote_age(q, now) <= 15]
        touched = [q for q in fresh if q["high_cents"] == q["limit_up_cents"]]
        opened = [q for q in touched if q["close_cents"] < q["limit_up_cents"]]
        yesterday = [q for q in fresh if q["previous_limit_up"] is True]
        coverage = len(fresh) / expected if expected else 0
        return {"as_of": now.isoformat(), "expected": expected, "fresh_count": len(fresh),
                "valid_until": (min(datetime.strptime(q["quote_ts"], "%Y%m%d%H%M%S").replace(tzinfo=sync._CHINA_TZ)
                                    for q in fresh) + timedelta(seconds=15)).isoformat() if fresh else now.isoformat(),
                "coverage_pct": round(coverage * 100, 2), "limit_up": sum(q["close_cents"] == q["limit_up_cents"] for q in fresh),
                "limit_down": sum(q["close_cents"] == q["limit_down_cents"] for q in fresh),
                "touched": len(touched), "opened": len(opened),
                "open_ratio_pct": round(len(opened) / len(touched) * 100, 2) if touched else None,
                "yesterday_sample": len(yesterday),
                "yesterday_premium_pct": round(sum(q["pct"] for q in yesterday) / len(yesterday), 2) if yesterday else None,
                "adequate": coverage >= .95 and len(fresh) >= 100,
                "scope": "主板非风险警示有效快照；开板比例为当前开板/当日触板，非逐笔炸板率"}

    def _decision(self, quote, account, now):
        age = quote_age(quote, now)
        issues = []
        if quote["day"] != now.date().isoformat() or not 0 <= age <= LIMITS["order_max_age_seconds"]:
            issues.append("行情超过打板3秒审核时限或不是当日")
        session = paper._paper_session_error(now) or paper._paper_session_error(now - timedelta(seconds=age))
        if session:
            issues.append(session)
        if quote["code"] in self._errors:
            issues.append(self._errors[quote["code"]])
        if any(p["code"] == quote["code"] for p in account["positions"]):
            issues.append("已持有该股，不重复追买")
        if quote["previous_limit_up"] is None:
            issues.append("缺少上一交易日历、昨收或涨停价完整留档，首板身份待核验")
        elif quote["previous_limit_up"]:
            issues.append("上一交易日已涨停，不在首板范围")
        if quote["gap_count"]:
            issues.append("观察存在时间缺口，不能确认首次回封")
        if quote["state"] not in ("sealed", "resealed"):
            issues.append("当前快照未确认有效封板")
        issues.append("题材强度与成交承接缺少可回放证据，未作为买入信号")
        if not self._market or not self._market["adequate"] or now > datetime.fromisoformat(self._market["valid_until"]):
            issues.append("市场有效新鲜样本覆盖不足95%或少于100只")
        issues.extend(["缺少可回放逐笔委托和成交数据，无法核实排队撮合",
                       "打板独立收益与滑点检验尚未通过，自动委托锁定"])
        checks = [
            {"label": "主板身份与价格关系", "passed": True, "detail": "已校验代码、当日名称、实际涨跌停价及高低开收"},
            {"label": "打板行情时效", "passed": not session and quote["day"] == now.date().isoformat() and 0 <= age <= 3 and quote["code"] not in self._errors,
             "detail": "连续竞价、当日报价且不超过3秒"},
            {"label": "首板身份", "passed": None if quote["previous_limit_up"] is None else not quote["previous_limit_up"],
             "detail": "必须有上一交易日历、收盘与涨停价留档"},
            {"label": "该次封板盘口", "passed": quote["state"] in ("sealed", "resealed"),
             "detail": "现价与买一为涨停价、买一有量、卖一为空；不是成交证明"},
            {"label": "题材与逐笔承接", "passed": None, "detail": "缺少可回放的题材与逐笔数据，不能用行业标签替代"},
            {"label": "撮合及策略检验", "passed": False, "detail": "排队成交和独立扣费检验未通过，委托保持锁定"},
        ]
        return {"allowed": False, "reasons": list(dict.fromkeys(issues)), "queue_position": None,
                "fill_probability": None, "checks": checks, "mode": "reseal" if quote["observed_reseals"] else "first",
                "signal": "回封观察" if quote["observed_reseals"] else "首板待核验" if quote["previous_limit_up"] is None else "首板观察" if not quote["previous_limit_up"] else "连板排除"}

    def state(self):
        with self._lock:
            _storage()
            now = _now()
            account = paper.get_manager().get_state(False)
            with db.connect() as conn:
                day = conn.execute("SELECT MAX(day) FROM board_latest").fetchone()[0]
                quotes = [json.loads(r[0]) for r in conn.execute("SELECT payload FROM board_latest WHERE day=?", (day,))]
                watches = [r[0] for r in conn.execute("SELECT code FROM board_watchlist ORDER BY added_at,code")]
                names = dict(conn.execute("SELECT code,name FROM stock_names"))
                requests = [json.loads(r[0]) for r in conn.execute("SELECT payload FROM board_requests ORDER BY created_at DESC, request_id DESC LIMIT 50")]
                events = [json.loads(r[0]) | {"kind": r[1]} for r in conn.execute("SELECT payload,kind FROM board_events ORDER BY id DESC LIMIT 80")]
                stats = conn.execute("SELECT COUNT(*),COUNT(DISTINCT day),MIN(day),MAX(day) FROM board_samples").fetchone()
            by_code = {q["code"]: q for q in quotes}
            selected = sorted(quotes, key=lambda q: (q["close_cents"] / q["limit_up_cents"], q["amount"]), reverse=True)
            visible = list(dict.fromkeys([*watches, *[q["code"] for q in selected if q["high_cents"] == q["limit_up_cents"] or q["close_cents"] >= q["limit_up_cents"] * .96][:30]]))
            rows = []
            for code in visible:
                q = by_code.get(code)
                if not q:
                    rows.append({"code": code, "name": names.get(code, code), "state": "missing", "state_label": "等待有效行情",
                                 "watched": True, "fresh": False, "decision": {"allowed": False, "reasons": [self._errors.get(code, "尚未取得有效行情")], "signal": "等待核验"}})
                    continue
                age = quote_age(q, now)
                rows.append({**q, "state_label": LABELS[q["state"]], "age_seconds": round(age, 1),
                             "fresh": q["day"] == now.date().isoformat() and 0 <= age <= 15 and code not in self._errors,
                             "watched": code in watches, "decision": self._decision(q, account, now),
                             "budget": budget_preview(q, account)})
            market = dict(self._market) if self._market else None
            if market:
                market["stale"] = now > datetime.fromisoformat(market["valid_until"]) or now < datetime.fromisoformat(market["as_of"])
            return {"version": VERSION, "now": now.isoformat(), "day": day, "source": SOURCE,
                    "mode": "observation", "execution_allowed": False, "broker_connected": False,
                    "limits": LIMITS, "notice": self._notice or "点击扫描机会，核验主板行情并建立观察记录",
                    "market": market, "items": rows, "watches": watches, "events": events, "requests": requests,
                    "risk": account["risk"], "account": {"cash": account["metrics"]["cash"], "equity": account["metrics"]["total_equity"]},
                    "errors": [{"code": c, "reason": e} for c, e in list(self._errors.items())[:50]],
                    "validation": {"passed": False, "samples": stats[0], "days": stats[1], "start": stats[2], "end": stats[3],
                                   "closed_trades": 0, "return_pct": None, "win_rate": None,
                                   "reason": "当前为快照观察回放，不能检验队列成交、策略收益或胜率；不使用日线假定成交"}}

    def request(self, code, mode, request_id):
        if not isinstance(code, str) or not _CODE.fullmatch(code) or not isinstance(mode, str) or mode not in MODES:
            raise ValueError("股票代码或打板模式无效")
        try:
            if str(uuid.UUID(request_id)) != request_id:
                raise ValueError()
        except (TypeError, ValueError, AttributeError):
            raise ValueError("申请编号必须是规范UUID") from None
        # No order can be created with this data provider, even with fabricated client fields.
        current = self.state()
        row = next((q for q in current["items"] if q["code"] == code), None)
        reasons = (row or {}).get("decision", {}).get("reasons") or ["缺少服务端有效观察记录"]
        reasons = list(reasons)
        if mode == "reseal" and (row or {}).get("observed_reseals") != 1:
            reasons.insert(0, "回封模式要求恰好观察到一次回封；首次身份仍需逐笔核验")
        if mode == "first" and (row or {}).get("observed_reseals", 0):
            reasons.insert(0, "已观察到回封，不再按首次封板申请")
        now = _now()
        result = {"request_id": request_id, "day": now.date().isoformat(), "code": code, "mode": mode,
                  "created_at": now.isoformat(), "status": "blocked", "reasons": reasons,
                  "quote_ts": (row or {}).get("quote_ts"), "reserved_cash": 0, "filled_shares": 0,
                  "version": VERSION, "checks": (row or {}).get("decision", {}).get("checks", []),
                  "quote_evidence": {key: (row or {}).get(key) for key in
                                     ("source", "day", "quote_ts", "close_cents", "limit_up_cents", "limit_down_cents",
                                      "observed_opens", "observed_reseals", "gap_count", "previous_limit_up")},
                  "market_evidence": current["market"], "risk_evidence": current["risk"],
                  "message": "申请被拦截；未生成委托、未冻结资金、未记成交"}
        with self._lock, db.connect() as conn:
            existing = conn.execute("SELECT code,mode,payload FROM board_requests WHERE request_id=?", (request_id,)).fetchone()
            if existing:
                if existing[:2] != (code, mode):
                    raise ValueError("申请编号已用于另一笔申请")
                return json.loads(existing[2])
            conn.execute("INSERT INTO board_requests VALUES (?,?,?,?,?,?)",
                         (request_id, result["day"], code, mode, result["created_at"], _json(result)))
        return result

    def replay(self, code, day):
        if not isinstance(code, str) or not _CODE.fullmatch(code):
            raise ValueError("回放股票代码无效")
        try:
            if datetime.strptime(day, "%Y-%m-%d").date().isoformat() != day or day > _now().date().isoformat():
                raise ValueError()
        except (TypeError, ValueError):
            raise ValueError("回放日期无效或位于未来") from None
        _storage()
        with db.connect() as conn:
            rows = [json.loads(r[0]) for r in conn.execute(
                "SELECT payload FROM board_samples WHERE day=? AND code=? ORDER BY quote_ts", (day, code))]
        return {"version": VERSION, "code": code, "day": day, "samples": rows, "count": len(rows),
                "execution_verified": False, "return_pct": None, "win_rate": None,
                "notice": "仅展示当时保存的有效快照；采样间隔内的开板、个人排队和成交未知；不补造历史盘口"}


_DESK = BoardDesk()


def get_desk():
    return _DESK
