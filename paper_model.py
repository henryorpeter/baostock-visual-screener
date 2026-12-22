"""Learn candidate quality for the ordinary paper account, without placing orders."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
import json
import logging
import math
from pathlib import Path

import numpy as np

import db
import sync


VERSION = 'paper-log-growth-v1'
BUDGETS = (25, 50, 75, 100)
FEATURES = ('change', 'turn', 'volume_ratio', 'atr_pct', 'stop_distance', 'target_distance',
            'drawing', 'above_5pct', 'hits')
SETTINGS = ('strategies initial_cash max_positions max_pos_pct min_score exclude_st exclude_gem_star '
            'use_drawing_filter min_amount_yi min_vol_ratio max_chase_pct max_5d_gain_pct '
            'market_guard_enabled market_min_up_ratio market_max_idx_drop buy_start_time '
            'vwap_guard_enabled max_intraday_pullback_pct stop_loss_pct trailing_activate_pct '
            'trailing_drop_pct partial_tp_enabled partial_tp_pct partial_tp_ratio max_hold_days '
            'commission_rate stamp_duty_rate slippage_bps atr_sizing_enabled atr_stop_mult risk_per_trade_pct').split()


def _directory():
    return Path(db.CACHE_DB).resolve().parent / '.runtime' / (Path(db.CACHE_DB).stem + '-model')


def _settings(cfg):
    return {k: cfg[k] for k in SETTINGS}


def _budgets(cfg):
    # Percent of current equity, never above the user's ceiling.
    return [cfg['max_pos_pct'] * fraction / 100 for fraction in BUDGETS]


def _features(item, strategies):
    price = item['price']
    draw = sum(p['value'] for p in item['score_components'] if p['label'] == '画线结构')
    pct = item['pctChg']
    hits = item['strategies']
    values = [pct, item['turn'], item['vol_ratio'], 100*item['atr14']/price,
              100*(1-(item['stop_loss'] or price)/price), 100*((item['take_profit'] or price)/price-1),
              draw, max(0., pct-5), len(hits), *(int(s in hits) for s in strategies)]
    if not all(v is not None and math.isfinite(v) for v in values):
        raise ValueError('候选指标缺失')
    return values


def _fit(rows, cfg):
    # One unit of weight per date, even when a strong session produced twelve similar picks.
    counts = Counter(r['day'] for r in rows)
    if len(counts) < 30 or len(rows) < 120:
        raise ValueError('有效天数或样本不足，保留原模型')
    w = np.array([1 / counts[r['day']] / len(counts) for r in rows])
    raw = np.array([r['x'] for r in rows], dtype=float)
    mean = w @ raw
    scale = np.sqrt(w @ (raw-mean)**2).clip(min=1e-6)
    x = np.clip((raw-mean)/scale, -4, 4)
    # E[log(next equity / current equity)] adds across trades. Cash is a zero-growth alternative.
    y = np.array([r['growth'] for r in rows])
    intercept = w @ y
    gram = x.T @ (w[:, None]*x)
    beta = np.linalg.solve(gram + .15*np.eye(len(mean)), x.T @ (w[:, None]*(y-intercept)))
    return dict(version=VERSION, mode='shadow', settings=_settings(cfg),
                budgets=_budgets(cfg), features=[*FEATURES, *cfg['strategies']], mean=mean.tolist(), scale=scale.tolist(),
                coefficients=beta.tolist(), intercept=intercept.tolist(), samples=len(rows),
                days=len(counts), last_signal=max(counts), through=max(r['end'] for r in rows))


def _predict(model, raw):
    x = np.clip((np.asarray(raw)-model['mean']) / model['scale'], -4, 4)
    return model['intercept'] + x @ model['coefficients']


def _decision(model, raw, item):
    growth = _predict(model, raw)
    if not np.isfinite(growth).all():
        raise ValueError('模型分值无效')
    cfg = model['settings']
    import paper_trader as pt
    choices = [(0., 0)]
    price = item['price']
    for g, b in zip(growth, model['budgets']):
        if g <= 0:
            continue
        # Screen out budgets that cannot cover even one lot, including estimated risk and fees.
        plan = pt._size_buy(price, dict(cfg, max_pos_pct=b), cfg['initial_cash'], [],
                            item['stop_loss'], item['take_profit'], price*1.1, price*.9,
                            code=item['code'], atr14=item['atr14'])
        if plan['allowed']:
            choices.append((float(g), b))
    return max(choices, key=lambda pair: pair[0])


def _outcome(bars, item, cfg):
    """Independent training label from a signal price, never an account or portfolio replay."""
    import paper_trader as pt
    code, day, price = item['code'], item['signal_date'], item['price']
    prev = bars[0][4]
    ratio = sync._board_limit_ratio(code, '', day)
    plan = pt._size_buy(price, cfg, cfg['initial_cash'], [], item['stop_loss'], item['take_profit'],
                        sync._price_limit(prev, ratio), sync._price_limit(prev, -ratio),
                        code=code, atr14=item['atr14'])
    if not plan['allowed']:
        return 0. if plan.get('insufficient_budget') else None
    cost = plan['amount'] + plan['fee']
    p = dict(shares=plan['shares'], cost_price=plan['entry_price'], high_water=plan['entry_price'],
             stop_loss=plan['stop_loss'], take_profit=plan['take_profit'], partial_sold=False)
    proceeds = 0.
    for held, (date, op, high, low, close, _, st) in enumerate(bars[2:], 1):
        ratio = sync._board_limit_ratio(code, 'ST' if st=='1' else '', date)
        lower = sync._price_limit(bars[held][4], -ratio)
        upper = sync._price_limit(bars[held][4], ratio)
        # Ordinary rotation happens on the first eligible inspection, not at the end of day 3.
        hi, lo, cl = (op, op, op) if held == cfg['max_hold_days'] else (high, low, close)
        for attempt in range(2):
            signal = pt._replay_exit_signal(p, cfg, op, hi, lo, cl, held, opening=attempt == 0)
            if signal is None:
                break
            trigger, _, stamp, partial = signal
            raw = op if stamp == '09:30:00' else max(lo, min(hi, trigger))
            if raw > upper or raw <= lower + .005:
                break
            shares = p['shares']
            if partial:
                shares = max(100, min(shares-100, int(shares*cfg['partial_tp_ratio']/100//100)*100))
            amount = round(shares * max(lower, pt._slippage_price(raw, -cfg['slippage_bps'])), 2)
            proceeds += amount - pt.calc_sell_fee(amount, cfg)
            if not partial:
                return 100*math.log1p(round(proceeds-cost, 2)/cfg['initial_cash'])
            p.update(shares=p['shares']-shares, partial_sold=True,
                     stop_loss=max(p['stop_loss'], round(p['cost_price']*1.003, 2)))
            if stamp != '09:30:00':
                op, lo = raw, min(raw, cl)
        p['high_water'] = max(p['high_water'], high)
    return None


def _index_changes(conn, dates, cfg):
    if not cfg['market_guard_enabled'] or not cfg['market_max_idx_drop']:
        return {}
    values = dict(conn.execute("SELECT date,pctChg FROM daily WHERE code='sh.000001'"))
    if all(values.get(d) is not None and math.isfinite(values[d]) for d in dates[120:]):
        return values
    frame = sync.fetch_kline_history('sh.000001', end_str=dates[-1])
    if frame is None:
        raise ValueError('未取得上证指数，保留原模型')
    close = {d.strftime('%Y-%m-%d'): float(px) for d, px in zip(frame['date'], frame['close'])}
    sessions = dates[119:]
    if (sorted(d for d in close if sessions[0] <= d <= sessions[-1]) != sessions or
            not all(0 < close[d] < math.inf for d in sessions)):
        raise ValueError('指数与股票日期不连续，保留原模型')
    return {d: (close[d]/close[previous]-1)*100 for previous, d in zip(sessions, sessions[1:])}


def _collect(conn, cfg, day, index):
    import paper_trader as pt
    result = pt.select_good_stocks(cfg, day, live=False, top_n=12)
    if result.get('stale') or result['date'] != day:
        raise ValueError('训练期间数据改变或日期不匹配')
    up, down = conn.execute("SELECT SUM(pctChg>0),SUM(pctChg<0) FROM daily WHERE volume>0 AND date=? "
                            "AND code!='sh.000001'", (day,)).fetchone()
    guard = pt._check_market_guard(cfg, dict(up_cnt=up, down_cnt=down), idx_pct=index.get(day))
    for item in result['items']:
        hi, lo, vol, amount, px = conn.execute(
            f'SELECT high,low,volume,{db.DAILY_AMOUNT_SQL},close FROM daily WHERE code=? AND date=?',
            (item['code'], day)).fetchone()
        item['guard'] = guard or pt._check_vwap_pullback(dict(price=px, high=hi, low=lo, volume=vol, amount=amount), cfg)
    return result['items']


def _samples(conn, cfg, dates, collect):
    rows, counts = [], Counter()
    for i in range(120, len(dates)-cfg['max_hold_days']):
        day = dates[i]
        window = dates[i-1:i+cfg['max_hold_days']+1]
        for item in collect(conn, cfg, day):
            if item['signal_date'] != day:
                raise ValueError('信号日期错误')
            counts['candidates'] += 1
            if item['guard']:
                counts['guarded'] += 1
                continue
            code = item['code']
            bars = conn.execute('SELECT date,open,high,low,close,volume,isST FROM daily WHERE code=? '
                                'AND date BETWEEN ? AND ? ORDER BY date', (code, window[0], window[-1])).fetchall()
            if (len(bars) < 2 or [b[0] for b in bars[:2]] != window[:2] or bars[1][-1] != '0'
                    or not bars[0][4] or not bars[1][3]-.00501 <= item['price'] <= bars[1][2]+.00501):
                counts['invalid_signal'] += 1
                continue
            prev = bars[0][4]
            limit = sync._board_limit_ratio(code, '', day)
            if not sync._price_limit(prev, -limit) <= item['price'] <= sync._price_limit(prev, limit):
                counts['outside_band'] += 1
                continue
            # Never let a future missing price steer validation toward another candidate.
            if [b[0] for b in bars] != window or not all(
                    vol and vol > 0 and lo and hi and op and cl and 0 < lo <= min(op,cl) <= max(op,cl) <= hi < math.inf
                    for _, op, hi, lo, cl, vol, _ in bars):
                raise ValueError(f'{code} {day} 后续行情不完整，无法核验训练结果')
            growth = [_outcome(bars, item, dict(cfg, max_pos_pct=b)) for b in _budgets(cfg)]
            if None in growth:
                raise ValueError(f'{code} {day} 未完成退出，不能忽略该样本')
            rows.append(dict(day=day, end=window[-1], code=item['code'], rank=item['rank'], score=item['score'],
                             price=item['price'], stop_loss=item['stop_loss'], take_profit=item['take_profit'],
                             atr14=item['atr14'], x=_features(item, cfg['strategies']), growth=growth))
    return rows, dict(counts)


def _validate(model, test):
    groups = defaultdict(list)
    for r in test:
        if r['day'] <= model['through']:
            raise ValueError('训练标签与验证日期重叠')
        groups[r['day']].append(r)
    results = []
    for day, group in sorted(groups.items()):
        candidate = min(group, key=lambda r:r['rank'])
        baseline = candidate['growth'][-1] if candidate['score'] >= model['settings']['min_score'] else None
        score, size, pick = max(((*_decision(model, r['x'], r), r) for r in group), key=lambda t:t[0])
        learned = pick['growth'][model['budgets'].index(size)] if size else None
        results.append(dict(day=day, rule=baseline, learned=learned, size=size, predicted=score))
    return results


def train(cfg, collect=None):
    import paper_trader as pt
    if not (cfg['max_hold_days'] > 0 and cfg['max_positions'] == 1):
        raise ValueError('仅支持有持仓期限的单票训练')
    version = db._cache_version()
    cutoff = pt._completed_market_day()
    with db.connect() as conn:
        conn.execute('BEGIN')
        dates = pt._known_trade_days(conn, '1990-01-01', cutoff)
        if len(dates) <= 160 + cfg['max_hold_days']:
            raise ValueError('训练日期不足')
        if collect is None:
            from functools import partial
            collect = partial(_collect, index=_index_changes(conn, dates, cfg))
        rows, counts = _samples(conn, cfg, dates, collect)
    if db._cache_version() != version:
        raise ValueError('训练期间行情发生变化')
    first_test = dates[-40-cfg['max_hold_days']]
    fitted = _fit([r for r in rows if r['end'] < first_test], cfg)
    test = [r for r in rows if r['day'] >= first_test]
    if len({r['day'] for r in test}) < 10:
        raise ValueError('可验证日期不足')
    results = _validate(fitted, test)
    final = _fit(rows, cfg)
    final.update(counts=counts, validation=dict(start=first_test, through=fitted['through'],
                 samples=len(test), trained=fitted['samples'], results=results))
    return final, rows


def save(model):
    folder = _directory()
    folder.mkdir(parents=True, exist_ok=True)
    path = folder / ('weights-risk.json' if model['settings']['atr_sizing_enabled'] else 'weights.json')
    tmp = path.with_suffix('.tmp')
    tmp.write_text(json.dumps(model, ensure_ascii=False, allow_nan=False, indent=2), encoding='utf8')
    tmp.replace(path)
    return path


def _shadow(model, result, cfg):
    day = result['date']
    if (model['version'] != VERSION or model['mode'] != 'shadow' or model['through'] >= day
            or model['settings'] != _settings(cfg) or model['budgets'] != _budgets(cfg)
            or model['features'] != [*FEATURES, *cfg['strategies']]):
        return None
    picks = []
    start = max('0930', cfg['buy_start_time'].replace(':', ''))
    for item in result['items']:
        stamp = item.get('signal_ts') or ''
        if (item.get('analysis_mode') != 'intraday' or item.get('signal_date') != day
                or len(stamp) != 14 or not stamp.isdigit() or stamp[:8] != day.replace('-', '')
                or stamp[8:12] < start or stamp[8:12] >= '1457' or '1130' < stamp[8:12] < '1300'):
            continue
        x = _features(item, cfg['strategies'])
        score, size = _decision(model, x, item)
        picks.append(dict(code=item['code'], stamp=stamp, price=item['price'], rank=item['rank'],
                          rule_score=item['score'], stop_loss=item['stop_loss'], take_profit=item['take_profit'],
                          atr14=item['atr14'], x=x, size=size, predicted=score))
    if not picks:
        return None
    best = max(picks, key=lambda p:p['predicted'])
    return dict(day=day, version=VERSION, through=model['through'], settings=model['settings'],
                picks=picks, choice=best['code'] if best['size'] else None, size=best['size'])


def observe(result, cfg):
    """Keep the first eligible intraday shortlist each day, separate from account, orders and UI."""
    try:
        if (result.get('stale') or result.get('display_only') or not result.get('items')
                or (result.get('analysis') or {}).get('mode') != 'intraday'):
            return
        folder = _directory()
        weights = folder / ('weights-risk.json' if cfg['atr_sizing_enabled'] else 'weights.json')
        if not weights.is_file():
            return
        day = result['date']
        if day != datetime.now(timezone(timedelta(hours=8))).date().isoformat():
            return
        path = folder / (day + ('-risk.json' if cfg['atr_sizing_enabled'] else '.json'))
        if path.exists():
            return
        record = _shadow(json.loads(weights.read_text(encoding='utf8')), result, cfg)
        if record:
            text = json.dumps(record, ensure_ascii=False, allow_nan=False)
            with path.open('x', encoding='utf8') as output:
                output.write(text)
    except FileExistsError:
        pass
    except Exception:
        logging.exception('模拟模型观察记录跳过')


if __name__ == '__main__':
    import paper_trader
    settings = paper_trader.get_config()
    trained, _ = train(settings)
    if _settings(paper_trader.get_config()) != _settings(settings):
        raise ValueError('训练期间设置已改变，保留原模型')
    print('仅观察，模型文件：', save(trained))
