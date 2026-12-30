"""主线观察：只比较当时可见的价格和成分，不把缺失证据当成通过。"""
from statistics import median
import json
import math
import re

import db


# 只归并明确的别名和产业链分支；保留原始原因，不对新闻做关键词包含匹配。
_FAMILIES = {
    "机器人": ("人形机器人", "机器人关节模组壳体", "机器人关节模组", "机器人关节", "机器人减速器", "机器人丝杠", "机器人灵巧手", "人形机器人零部件", "宇树机器人", "优必选机器人", "小米机器人"),
    "人工智能": ("AI", "人工智能产业链"),
    "存储芯片": ("半导体存储器", "存储器芯片", "存储芯片封测", "存储测试", "HBM存储"),
    "低空经济": ("低空飞行", "低空经济产业链", "eVTOL"),
    "商业航天": ("商业火箭", "商业卫星", "商业航天产业链"),
    "智能驾驶": ("自动驾驶", "智能驾驶系统", "无人驾驶应用"),
    "算力租赁": ("算力出租", "算力租赁服务"),
    "光模块": ("高速光模块", "光模块产业链", "光模块器件"),
    "量子科技": ("量子通信", "量子计算", "量子SIM"),
}
_ALIASES = {alias: family for family, aliases in _FAMILIES.items() for alias in aliases}


def family(tag):
    key = tag.strip().removesuffix("概念")
    return _ALIASES.get(key, key)


def positive(value):
    return type(value) in (int, float) and math.isfinite(value) and value > 0


def constituents(detail, expected):
    # 同一只股票可分属多个环节。按代码去重以后再核对题材库的成分总数。
    codes = set()
    def walk(node):
        for stock in node.get("stocks") or []:
            codes.add(stock["code"])
        for child in node.get("categories") or node.get("children") or []:
            walk(child)
    walk(detail)
    if not codes or type(expected) is not int or len(codes) != expected or detail.get("stockCount") != expected:
        return set()
    return {("sh." if c.startswith("6") else "sz.") + c for c in codes if re.fullmatch(r"(?:60|68|00|30)\d{4}", c)}


def usable_quote(q):
    """原始行情的金额、股数和价格必须能互相解释。"""
    if not all(positive(q.get(k)) for k in ('open', 'high', 'low', 'close', 'prev_close', 'amount', 'volume')):
        return False
    tolerance = max(.02, q['close'] * .0005)
    return (q['low'] <= min(q['open'], q['close']) <= max(q['open'], q['close']) <= q['high']
            and q['low'] - tolerance <= q['amount'] / q['volume'] <= q['high'] + tolerance)


def _intraday_elapsed_ratio(quote_asof):
    """按沪深 240 分钟连续交易时长折算盘中已开盘比例，避免早盘量比被全天均额压低。"""
    m = re.search(r"(\d{2}):(\d{2})", str(quote_asof or ""))
    if not m:
        return 1.0
    hh, mm = int(m.group(1)), int(m.group(2))
    mins = hh * 60 + mm
    if mins <= 9 * 60 + 30:
        return 15.0 / 240.0
    if mins < 11 * 60 + 30:
        return max(15.0, float(mins - (9 * 60 + 30))) / 240.0
    if mins < 13 * 60:
        return 120.0 / 240.0
    if mins < 15 * 60:
        return float(120 + mins - 13 * 60) / 240.0
    return 1.0


def seal_quality(row, q, recent=None, *, max_opens=2):
    """封板数据只证明封住过；首封与末封之差不是开板时长。"""
    first, last, opens = row['first_seal'], row['last_seal'], row['open_times']
    resealed = bool(first and last and opens is not None and
                    ((opens == 0 and first == last) or (opens > 0 and last > first)))
    seal_ratio = (row['seal_yi'] / row['amt_yi']) if (positive(row['seal_yi']) and positive(row['amt_yi'])) else 0.0
    quality = (seal_ratio >= .01 and resealed and 0 <= opens <= max_opens)
    notes = [f"首封 {first} · 末封 {last} · 开板 {opens} 次" if resealed else '开板或回封记录待核验',
             f"封单占成交 {seal_ratio:.1%}" if seal_ratio > 0 else '封单比例待核验']
    outer, inner = q.get('outer_vol'), q.get('inner_vol')
    flow = None
    if (usable_quote(q) and positive(outer) and positive(inner)
            and abs(outer + inner - q['volume']) <= max(100, q['volume'] * .01)):
        flow = outer / (outer + inner)
    # 封死涨停后砸向买一封单的成交会被计入内盘，强封单(≥5%)不再因外盘倒挂误杀。
    strong_seal = seal_ratio >= .05 and (recent is None or recent >= .3)
    flow_ok = (flow is not None and flow > .5) or (usable_quote(q) and strong_seal)
    support = (flow_ok and q['close'] >= q['amount'] / q['volume']
               and q['low'] < q['close'] and abs(q['close'] - row['price']) < .005)
    notes.append(f'当日外盘占比 {flow:.1%} · 分时均价 {q["amount"] / q["volume"]:.2f}' if flow is not None else '外内盘或均价未核实')
    if recent is not None:
        notes.append(f'近一分钟外盘增量占比 {recent:.1%}')
        if not strong_seal:
            support = support and recent > .5
    return bool(quality and support and positive(row.get('turn')) and 5 <= row['turn'] <= 30
                and row.get('board_type') in ('换手板', 'T字板')), notes


def trend_metrics(quote, bars, peers):
    """bars 最新在前，均为信号日前的完整市场交易日。"""
    if len(bars) < 5 or not all(positive(b[0]) and positive(b[1]) for b in bars[:5]):
        return None
    px, amt = quote["close"], quote["amount"]
    ma5 = sum(b[0] for b in bars[:5]) / 5
    if px < ma5 or abs(quote["prev_close"] - bars[0][0]) > .005:
        return None
    ma10 = (sum(b[0] for b in bars[:10]) / 10 if len(bars) >= 10
            and all(positive(b[0]) and positive(b[1]) for b in bars[:10]) else None)
    base = [b[2] for b in bars[:5]]
    elapsed = _intraday_elapsed_ratio(quote.get("quote_asof"))
    volume_ratio = amt / ((sum(base) / 5) * elapsed) if all(map(positive, base)) else None
    prior_high = max(b[3] for b in bars[:5]) if all(positive(b[3]) for b in bars[:5]) else None
    breakout = px > prior_high if prior_high else None
    relative = quote['pctChg'] - median(peers) if len(peers) >= 3 else None
    live_ma5 = (px + sum(b[0] for b in bars[:4])) / 5
    live_ma10 = ((px + sum(b[0] for b in bars[:9])) / 10 if len(bars) >= 9
                 and all(positive(b[0]) and positive(b[1]) for b in bars[:9]) else None)
    rising = (
        (ma10 is not None and ma5 > ma10 and bars[0][0] > bars[5][0] and px > bars[4][0])
        or (live_ma10 is not None and live_ma5 > live_ma10 and px > bars[4][0])
    )
    rel_ok = relative is not None and relative > 0
    strong = (usable_quote(quote) and rising and breakout and volume_ratio is not None and volume_ratio >= 1 and rel_ok)
    return dict(ma5=ma5, ma10=ma10, rising=rising, breakout=breakout, prior_high=prior_high,
                amount_ratio=round(volume_ratio, 3) if volume_ratio is not None else None,
                relative_pct=round(relative, 2) if relative is not None else None,
                peer_count=len(peers), qualified=bool(strong))


def capacity(theme, members, quotes, history):
    """对完整沪深成分先排名再判断，不能从过滤后的赢家里补选第二名。"""
    if len(members) < 3 or not members.issubset(quotes):
        return [], "成分报价未齐"
    if not all(usable_quote(quotes[c]) and positive(quotes[c].get('float_market_cap')) for c in members):
        return [], "市值或成交额缺失"
    if not all(len(history.get(c, ())) >= 2 and all(all(map(positive, b[:3])) for b in history[c][:2]) for c in members):
        return [], "前两日成交未齐"
    amounts = {c: [quotes[c]['amount'], history[c][0][2], history[c][1][2]] for c in members}
    top = max(a[0] for a in amounts.values())
    cap_mid = median(quotes[c]['float_market_cap'] for c in members)
    winners = []
    for code in sorted(members):
        q = quotes[code]
        if amounts[code][0] != top or top < 15e8 or q['float_market_cap'] < cap_mid:
            continue
        ranks = [1 + sum(a[i] > amounts[code][i] for a in amounts.values()) for i in (1, 2)]
        if (min(ranks) > 3 or q['pctChg'] <= 0 or not positive(q.get('turn'))
                or 'ST' in q['name'].upper() or '退' in q['name']):
            continue
        peers = [quotes[c]['pctChg'] for c in members if c != code]
        relative = q['pctChg'] - median(peers)
        breadth = sum(v > 0 for v in peers) / len(peers)
        if (relative < 0 or breadth < .5 or q['close'] < top / q['volume'] or
                q['close'] < q['high'] * .97 or abs(history[code][0][0] - q['prev_close']) > .005):
            continue
        winners.append(dict(code=code, name=q['name'], sector=q.get('sector') or theme, theme=theme,
            current_lbc=0, price=q['close'], pctChg=q['pctChg'], quote_asof=q['quote_asof'],
            amt_yi=round(top / 1e8, 4), cap_yi=round(q['float_market_cap'] / 1e8, 4), turn=q.get('turn'),
            qualified=True, role="容量中军候选", ranks=ranks, member_count=len(members),
            evidence=[f"{theme} · 沪深成分 {len(members)} 只，当日成交额第 1，前两日第 {ranks[0]}、{ranks[1]}。",
                      f"其余成员上涨占比 {breadth:.0%}，强于中位数 {relative:.2f} 个百分点；守住分时均价，日内回落不超过 3%。"]))
    return winners, "" if winners else "成交持续性、抗跌或联动不足"


def cycle_state(breadth, pools, rows, sentiment):
    """在已核验日内找分歧低点和随后的修复，不以窗口最高板代替周期。"""
    state = dict(phase='样本不足', start='', evidence=[], candidates=[])
    if len(breadth) < 5 or len(pools) != len(breadth):
        return state
    prior, current = pools[-2:]
    high = [c for c, n in prior.items() if n >= 3]
    if (not high or not prior or any(c not in rows or rows[c]['quote_status'] not in ('live', 'snapshot')
                                     for c in high) or sentiment.get('zb_rate') is None or sentiment.get('dt_count') is None):
        state['phase'] = '高标或情绪待核验'
        return state
    losses = sum(rows[c]['live_pct'] < 0 for c in high)
    promotions = [sum(b.get(c) == n + 1 for c, n in a.items()) / len(a) if a else None
                  for a, b in zip(pools, pools[1:])]
    if None in promotions:
        return state
    state['evidence'] = [f'前日三板及以上 {len(high)} 只，今天下跌 {losses} 只；晋级率 {promotions[-1]:.1%}。']
    if (sentiment['phase'] in ('冰点防御', '分歧加剧') or losses * 2 >= len(high)
            or (len(current) < len(prior) and promotions[-1] < promotions[-2])):
        state['phase'] = '分歧或退潮'
        return state
    # 至少两次连续扩散，晋级率较分歧日恢复；最近的拐点优先。
    for i in range(len(pools) - 3, 0, -1):
        if (len(pools[i - 1]) > len(pools[i]) < len(pools[i + 1]) < len(pools[i + 2])
                and len(current) >= len(pools[i + 2]) and promotions[-1] > promotions[i - 1]
                and breadth[-1]['multi_board_count'] > breadth[i]['multi_board_count']):
            state.update(phase='分歧后修复', start=breadth[i]['date'])
            state['evidence'].append(f"从 {state['start']} 至今，涨停 {len(pools[i])} → {len(current)} 只，连板梯队扩大。")
            # 低点到修复必须有同一只股票持续晋级，并在最后两天均处于最高梯队。
            state['candidates'] = sorted(c for c, n in pools[i].items()
                if all(p.get(c) == n + j for j, p in enumerate(pools[i:]))
                and all(p[c] == max(p.values()) for p in (prior, current)))
            return state
    state['phase'] = '尚无连续修复'
    return state


def _outcome(series, horizon, shares):
    """信号后第 N 日收盘涨跌；次日开盘买，买入后第 N 个交易日收盘卖。"""
    result = {'days': horizon, 'change': None, 'net': None, 'status': '未到期'}
    blocked = ''
    for i, bar in enumerate(series[:horizon + 2]):
        if not bar or (i and bar[2] != series[i - 1][1]):
            result['status'] = blocked or '缺报价或价格不连续'
            return result
        if i == 1 and (not bar[3] or bar[0] >= bar[3] or bar[5] < shares):
            blocked = '次日涨停未买' if bar[3] and bar[0] >= bar[3] else '买入条件未核验'
        if i == horizon:
            result['change'] = round((bar[1] / series[0][1] - 1) * 100, 2)
    if len(series) < 2:
        return result
    if blocked:
        result['status'] = blocked
        return result
    entry = series[1][0]
    result['entry'] = entry / 100
    if len(series) < horizon + 2:
        return result
    exit_bar = series[horizon + 1]
    price, lower = exit_bar[1], exit_bar[4]
    if not lower or price <= lower or exit_bar[5] < shares:
        result['status'] = '跌停未卖' if lower and price <= lower else '卖出条件未核验'
        return result
    cost, proceeds = entry * shares, price * shares
    cost += db._cents(db.trade_fee(cost / 100, {}, sell=False))
    proceeds -= db._cents(db.trade_fee(proceeds / 100, {}, sell=True))
    result.update(exit=price / 100, net=round(100 * (proceeds - cost) / cost, 2), status='已测算')
    return result


def tracking(result, calendar, quotes, *, record):
    """只冻结当天实际看见的收盘候选和原始价格；不从复权日线反推历史成交。"""
    if not calendar:
        return []
    day = calendar[0]
    picks = {}
    if (record and result.get('data_status') == 'ok' and result.get('requested_days') == 5
            and not result.get('members_loading') and result.get('theme_complete', True)):
        groups = [(g['title'], g['candidates']) for g in result['role_groups']]
        groups += [('题材领涨', result['theme_leaders']), ('趋势大票', result['trend_midcaps'])]
        for role, candidates in groups:
            for r in candidates:
                if r.get('role') == '中军局部观察':
                    continue
                tags = picks.setdefault(r['code'], {})
                tags[role] = tags.get(role, False) or r.get('qualified') is True
    db._init_cache()
    with db.connect(timeout=3) as conn:
        if record:
            active = {code for code, in conn.execute('SELECT DISTINCT code FROM leader_picks WHERE day BETWEEN ? AND ?',
                      (calendar[min(6, len(calendar) - 1)], day))}
            for code in sorted(active | picks.keys()):
                q = quotes.get(code)
                if not q or q.get('date') != day or q['quote_asof'] < day + ' 15:00:00' or not usable_quote(q):
                    continue
                try:
                    op, cl, prev = (db._cents(q[k]) for k in ('open', 'close', 'prev_close'))
                    upper, lower = (db._cents(q[k]) if positive(q.get(k)) else None for k in ('limit_up', 'limit_down'))
                except ValueError:
                    continue
                if (upper and q['high'] > upper / 100) or (lower and q['low'] < lower / 100):
                    continue
                conn.execute('INSERT OR IGNORE INTO leader_marks VALUES(?,?,?,?,?,?,?,?)',
                             (day, code, op, cl, prev, upper, lower, int(q['volume'])))
                if code in picks:
                    conn.execute('INSERT OR IGNORE INTO leader_picks VALUES(?,?,?,?)',
                                 (day, code, q['name'], json.dumps(picks[code], ensure_ascii=False)))
        bounds = (calendar[-1], day)
        marks = {(d, c): bar for d, c, *bar in conn.execute(
            'SELECT * FROM leader_marks WHERE day BETWEEN ? AND ?', bounds)}
        rows = conn.execute('SELECT day,code,name,roles FROM leader_picks WHERE day BETWEEN ? AND ? '
                            'ORDER BY day DESC,code', bounds).fetchall()
    output = []
    for d, code, name, roles in rows:
        if d not in calendar:
            continue
        index = calendar.index(d)
        series = [marks.get((date, code)) for date in reversed(calendar[max(0, index - 6):index + 1])]
        shares = 200 if code.startswith(('sh.688', 'sh.689')) else 100
        output.append(dict(day=d, code=code, name=name, roles=json.loads(roles), shares=shares,
                           periods=[_outcome(series, n, shares) for n in (1, 3, 5)]))
    return output


def watchlist(market, calendar, memory, result, dual, single):
    """全市场观察名单。与交易候选独立，历史身份不作为建仓依据。"""
    records, hits, busy, pullbacks = memory
    quotes = market['quotes']
    missing = result['coverage']['total'] - len(quotes) - len(market['inactive'])
    conflicts = {r['code'] for r in result['items'] if r['quote_status'] == 'conflict'}
    sealed = {r['code'] for r in result['items'] if r['latest_zt'] and r['quote_status'] in ('live', 'snapshot')}
    ordered = sorted(quotes, key=lambda c: (-quotes[c]['amount'], c))
    out = []
    for rank, code in enumerate(ordered, 1):
        q = quotes[code]
        if 'ST' in q['name'].upper() or '退' in q['name']:
            continue
        previous = records.get(code, ())
        if not previous and rank > 50:
            continue
        recent = sum(i <= 60 for i in hits.get(code, ()))
        hot = code in dual or code in single
        # 缺报价的股票即使全部排在前面，也要能进入前50。
        popular = (rank + missing <= 50 and code not in conflicts and q['amount'] >= 20e8 and positive(q.get('turn')) and q['turn'] >= 5
                   and (recent >= 2 or previous) and (busy.get(code, 0) >= 2 or hot))
        if not previous and not popular:
            continue
        roles, reasons = [], []
        if popular:
            roles.append('人气龙')
            reasons.append(f"前5日有{busy.get(code, 0)}日成交前100，前60日涨停{recent}次" + ('，今日在热榜' if hot else ''))
        if previous:
            roles.append('历史龙头')
            idx, height, gain = max(previous, key=lambda x: (x[1], x[2], -x[0]))
            record = f'{height}连板' if height else f'20日涨{gain:g}%'
            reasons.append(f'{calendar[idx]} {record}' + (' · 行业成交领先' if height < 5 else ''))
        bars = market['history'].get(code, ())
        stage, trigger = '待核验', None
        px, pct = q['close'], q['pctChg']
        if (code not in conflicts and len(bars) >= 5 and all(all(map(positive, b[:4])) and b[3] >= b[0] for b in bars[:5])
                and abs(bars[0][0] - q['prev_close']) < .005 and positive(q.get('limit_up'))
                and px <= q['limit_up'] and (px == q['limit_up']) == (code in sealed)):
            ma = sum(b[0] for b in bars[:5]) / 5
            elapsed = _intraday_elapsed_ratio(q.get("quote_asof"))
            ratio = q['amount'] / ((sum(b[2] for b in bars[:5]) / 5) * elapsed)
            high = max(b[3] for b in bars[:5])
            if code in pullbacks and px > high and pct >= 5 and ratio >= 1.2:
                age, peak, trough = pullbacks[code]
                trigger = high
                roles.append('二波龙')
                reasons.append(f'{calendar[age]}入选，{calendar[peak]}高点至{calendar[trough]}收盘回调≥10%，'
                               f'突破前5日高点{high:.2f}，按交易时长折算，成交额为5日均值{ratio:.2f}倍')
            yesterday = bars[0]
            if (any(2 <= r[0] <= 60 for r in previous) and positive(yesterday[4]) and yesterday[4] <= yesterday[3]
                    and yesterday[0] < min(yesterday[4], bars[1][0]) and px > max(yesterday[3], bars[1][0])
                    and pct >= 3 and q['amount'] > yesterday[2] * elapsed):
                trigger = trigger or max(yesterday[3], bars[1][0])
                roles.append('龙头反包')
                reasons.append(f'昨日收阴，今天放量收复前天收盘价并越过昨日高点{yesterday[3]:.2f}')
            if '二波龙' in roles:
                stage = '二波'
            elif px < ma and px <= high * .85:
                stage = '退潮'
            elif px < ma or px < high * .95:
                stage = '调整'
            elif pct < 0 or q['high'] > px * 1.03:
                stage = '分歧'
            elif px > high and pct >= 3:
                trigger = trigger or high
                trend = trend_metrics(q, bars, ())
                stage = '主升' if trend and trend['rising'] and ratio >= 1 else '启动'
            else:
                stage = '整理'
        out.append(dict(code=code, name=q['name'], sector=q['sector'], price=px, pctChg=pct,
                        amt_yi=round(q['amount'] / 1e8, 2), rank=rank, stage=stage, roles=roles,
                        quote_asof=q.get('quote_asof', ''), evidence=reasons, qualified=False, trigger=trigger))
    return out
