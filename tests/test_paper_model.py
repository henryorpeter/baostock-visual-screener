"""Checks for the research model; no account or network required."""
import copy
from datetime import datetime, timedelta, timezone
import json
import math

import pytest

import db
import paper_model as model
import paper_trader as paper


def test_growth_includes_costs_and_does_not_sell_on_purchase_day():
    cfg = dict(paper.DEFAULT_CONFIG, initial_cash=30000., max_pos_pct=100., max_hold_days=3,
               slippage_bps=0, partial_tp_enabled=True, partial_tp_pct=6, partial_tp_ratio=50)
    item = dict(code='sh.600001', signal_date='2026-12-01', price=10., stop_loss=9.6,
                take_profit=None, atr14=.3)
    bars = [('2026-11-30', 10, 10, 10, 10, 1000, '0'), ('2026-12-01', 10, 11, 9, 10, 1000, '0'),
            ('2026-12-02', 10.6, 10.7, 10.01, 10.1, 1000, '0')]
    # Buy 2900 at 10, reduce 1400 at 10.60 on the next open, then protect 1500 at 10.03.
    profit = 1400*.60 + 1500*.03 - paper.calc_buy_fee(29000, cfg) - paper.calc_sell_fee(14840, cfg) - paper.calc_sell_fee(15045, cfg)
    assert model._outcome(bars, item, cfg) == pytest.approx(100 * math.log1p(profit/30000))


def test_growth_prefers_cash_to_zero_mean_swings_and_only_observes(tmp_path, monkeypatch):
    monkeypatch.setattr(db, 'CACHE_DB', tmp_path/'test.sqlite3')
    cfg = dict(paper.DEFAULT_CONFIG, strategies=['趋势起点策略'], initial_cash=30000., max_pos_pct=100., max_positions=1)
    day = datetime.now(timezone(timedelta(hours=8))).date().isoformat()
    item = dict(code='sh.600001', price=10., stop_loss=9.6, take_profit=None, atr14=.3, pctChg=3.,
                vol_ratio=1.5, turn=4., score=95., score_components=[], rank=1, strategies=cfg['strategies'],
                analysis_mode='intraday', signal_date=day, signal_ts=day.replace('-', '')+'101500')
    x = model._features(item, cfg['strategies'])
    rows = [dict(day=f'2025-01-{i+1:02}', end='2025-02-05', x=x,
                 growth=[100*math.log1p(sign*b/1000) for b in model.BUDGETS])
            for i in range(30) for sign in (-1, 1, -1, 1)]
    fit = model._fit(rows, cfg)
    assert model._decision(fit, x, item) == (0., 0)
    with pytest.raises(ValueError, match='重叠'):
        model._validate(fit, rows)
    result = dict(date=day, analysis={'mode':'intraday', 'available':True}, items=[item])
    assert model._shadow(fit, result, dict(cfg, stop_loss_pct=3)) is None
    before = copy.deepcopy(result)
    path = model.save(fit).parent / (day+'.json')
    model.observe(dict(result, stale=True), cfg)
    assert not path.exists()
    model.observe(result, cfg)
    assert result == before and not db.CACHE_DB.exists()
    item['price'] = 11.
    model.observe(result, cfg)
    saved = json.loads(path.read_text(encoding='utf8'))
    assert saved['choice'] is None and saved['picks'][0]['price'] == 10.


def test_compound_sizing_counts_both_fees_slippage_and_current_equity():
    cfg = dict(paper.DEFAULT_CONFIG, atr_sizing_enabled=True, risk_per_trade_pct=1.,
               stop_loss_pct=4., max_pos_pct=25., slippage_bps=5.)
    sizes = []
    for equity in (20000., 30000., 50000.):
        plan = paper._size_buy(10., cfg, equity, [], limit_up=11., limit_down=9., atr14=.5)
        sizes.append(plan['shares'])
        exit_px = paper._slippage_price(plan['stop_loss'], -5)
        amount = exit_px * plan['shares']
        loss = plan['amount'] + plan['fee'] - amount + paper.calc_sell_fee(amount, cfg)
        assert 0 < loss <= equity*.01
        assert plan['amount'] + plan['fee'] <= equity*.25
    assert sizes[0] < sizes[1] < sizes[2]
    small = paper._size_buy(24., cfg, 10000., [], limit_up=26.4, limit_down=21.6, atr14=2.)
    assert not small['allowed'] and '风险预算' in small['reasons'][0]


def test_sale_can_trigger_drawdown_before_equity_snapshot(monkeypatch):
    cfg = dict(paper.DEFAULT_CONFIG, week_drawdown_limit=3.)
    monkeypatch.setattr(db, 'paper_equity_load', lambda limit: [
        {'day':'2026-12-15', 'total_equity':30000.}, {'day':'2026-12-16', 'total_equity':29900.}])
    monkeypatch.setattr(db, 'paper_trades_load', lambda limit: [])
    assert '近5日回撤' in paper._live_cooldown(cfg, '2026-12-16', 29000., [], 30000.)
    assert not paper._live_cooldown(cfg, '2026-12-16', 19000., [({'shares':1000}, 11.)], 30000.)
