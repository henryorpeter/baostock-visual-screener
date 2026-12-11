"""Leader evidence must keep requested dates, completeness and quote times intact."""
from datetime import datetime

import pytest

import sync


FETCH_THEMES = sync._fetch_leader_themes
NOW = datetime(2026, 12, 11, 16, 0, tzinfo=sync._CHINA_TZ)


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return NOW.astimezone(tz) if tz else NOW.replace(tzinfo=None)


def pool_row(symbol="000721", **changes):
    return dict({"c": symbol, "m": 0, "n": "测试股", "p": 11000, "zdp": 10.,
                 "amount": 8e8, "fund": 2e8, "ltsz": 80e8, "hs": 8., "lbc": 3,
                 "fbt": 93500, "lbt": 93500, "zbc": 0, "hybk": "酒店餐饮",
                 "zttj": {"days": 3, "ct": 3}}, **changes)


def quote(symbol="000721", **changes):
    return dict({"code": "sz." + symbol, "date": "2026-12-11", "quote_ts": "20261211150000",
                 "open": 10.2, "high": 11., "low": 10.1, "close": 11., "prev_close": 10.,
                 "pctChg": 10., "amount": 8e8, "turn": 8., "limit_up": 11.,
                 "is_delisted": False}, **changes)


@pytest.fixture(autouse=True)
def isolated_leaders(monkeypatch):
    monkeypatch.setattr(sync, "datetime", Clock)
    monkeypatch.setattr(sync, "_LEADERS_CACHE", {})
    monkeypatch.setattr(sync, "_ZT_DAY_CACHE", {})
    monkeypatch.setattr(sync, "_ZT_QDATE_CACHE", {})
    monkeypatch.setattr(sync, "_LEADER_SESSION_CACHE", None)
    monkeypatch.setattr(sync, "_LEADER_THEME_CACHE", {})
    monkeypatch.setattr(sync, "fetch_hot_ranks", lambda **kw: {"dual": [], "ths": [], "em": []})


def market(monkeypatch, pools, quotes=None, sessions=None):
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **kw: sessions or sorted(pools, reverse=True))
    monkeypatch.setattr(sync, "_fetch_zt_pool_day", lambda day, *a, **kw: pools.get(day))
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: quotes or {})


def test_theme_source_pagination_and_exact_historical_reasons(monkeypatch):
    calls = []
    def provider(url, params, *a, **kw):
        calls.append(params.copy())
        page = params["page"]
        return {"status_code": 0, "data": {"date": params["date"], "page": {"total": 2}, "info": [{
            "code": "000721" if page == 1 else "000888", "reason_type": "机器人+回购+机器人",
            "last_limit_up_time": int(datetime(2026, 12, 10, 10, 0, tzinfo=sync._CHINA_TZ).timestamp())}]}}
    monkeypatch.setattr(sync, "_https_json", provider)
    result = FETCH_THEMES("20261210", "20261211", True)
    assert len(result) == 2 and len(calls) == 2
    assert result["sz.000721"]["themes"] == ["机器人", "回购"]
    assert result["sz.000721"]["source_date"] == "20261210"
    assert all(call["date"] == "20261210" for call in calls)
    assert FETCH_THEMES("20261210", "20261211") is result and len(calls) == 2


@pytest.mark.parametrize("problem", ["date", "duplicate", "timestamp", "future", "reason", "count", "fractional_time"])
def test_theme_source_rejects_corruption_without_success_cache(monkeypatch, problem):
    row = {"code": "000721", "reason_type": "机器人",
           "last_limit_up_time": int(NOW.replace(hour=15).timestamp())}
    payload = {"status_code": 0, "data": {"date": "20261211", "page": {"total": 1}, "info": [row]}}
    if problem == "date": payload["data"]["date"] = "20261210"
    if problem == "duplicate": payload["data"]["info"].append(dict(row))
    if problem == "timestamp": row["last_limit_up_time"] -= 86400
    if problem == "future": row["last_limit_up_time"] += 7200
    if problem == "reason": row["reason_type"] = ["机器人"]
    if problem == "count": payload["data"]["page"]["total"] = True
    if problem == "fractional_time": row["last_limit_up_time"] += .5
    monkeypatch.setattr(sync, "_https_json", lambda *a, **kw: payload)
    assert FETCH_THEMES("20261211", "20261211", True) is None
    assert not sync._LEADER_THEME_CACHE


def test_theme_leaders_require_shared_persistent_current_verified_evidence(monkeypatch):
    symbols = ["000721", "000888", "000999"]
    today = [pool_row(c, lbc=3 if i < 2 else 1, fbt=93500 + i * 100, lbt=93500 + i * 100) for i, c in enumerate(symbols)]
    pools = {"20261211": today, "20261210": today}
    market(monkeypatch, pools, {"sz." + c: quote(c) for c in symbols})
    reasons = {ds: {"sz." + c: {"reason": "机器人+不同原因", "themes": ["机器人"], "source_date": ds}
                    for c in symbols} for ds in pools}
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda ds, *a: reasons.get(ds))
    result = sync._build_market_leaders(2, True)
    assert result["theme_complete"] is True
    assert {r["code"] for r in result["theme_leaders"]} == {"sz.000721", "sz.000888"}
    assert [r["later_sealed_count"] for r in result["theme_leaders"]] == [2, 1]
    assert all("不等同于因果" in r["notice"] for r in result["theme_leaders"])
    # A historical reason must not be backfilled as a current catalyst.
    for info in reasons["20261211"].values(): info["themes"] = ["最新题材"]
    result = sync._build_market_leaders(2, True)
    assert not result["theme_leaders"]
    assert all("机器人" not in row.get("theme_tags", []) for row in result["items"])
    # Missing one source day suppresses theme recognition, even with valid pool and quotes.
    reasons.pop("20261210")
    result = sync._build_market_leaders(2, True)
    assert result["theme_complete"] is False and not result["theme_leaders"]


def test_theme_pool_conflict_and_unverified_quote_never_crown_a_leader(monkeypatch):
    symbols = ["000721", "000888", "000999"]
    rows = [pool_row(c) for c in symbols]
    market(monkeypatch, {"20261211": rows}, {"sz." + c: quote(c) for c in symbols[:2]})
    reasons = {"sz." + c: {"reason": "机器人", "themes": ["机器人"], "source_date": "20261211"} for c in symbols}
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a: reasons)
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["theme_complete"] is True and not result["theme_leaders"]
    assert result["themes"][0]["verified_count"] == 2
    reasons["sz.001111"] = dict(reasons["sz.000721"])
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["theme_complete"] is False and not result["theme_leaders"]


def test_future_quote_and_missing_money_are_not_valid_current_evidence(monkeypatch):
    rows = [pool_row("000721", amount=None, fund=None)]
    market(monkeypatch, {"20261211": rows}, {"sz.000721": quote(quote_ts="20261211170000")})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert not result["core_leaders"]
    assert result["items"][0]["live_price"] is None
    assert result["sectors"][0]["total_amt_yi"] is None
    assert result["sectors"][0]["total_seal_yi"] is None


def test_qdate_is_not_the_historical_pool_date(monkeypatch):
    def provider(url, params, *a, **kw):
        price = 11000 if params["date"] == "20261211" else 10000
        return {"rc": 0, "data": {"qdate": 20261211, "tc": 1, "pool": [pool_row(p=price)]}}

    monkeypatch.setattr(sync, "_urllib_json", provider)
    monkeypatch.setattr(sync, "_leader_sessions", lambda *a, **kw: ["20261211", "20261210"])
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {"sz.000721": quote()})
    result = sync.fetch_market_leaders(force=True, days=5)
    assert result["days"] == 2
    assert result["date_range"] == "2026-12-10 ~ 2026-12-11"
    assert result["items"][0]["zt_days"] == 2


def test_pool_paginates_until_provider_total_is_complete(monkeypatch):
    rows = [pool_row(f"{i:06d}") for i in range(1, 202)]
    pages = []

    def provider(url, params, *a, **kw):
        page, size = int(params["Pageindex"]), int(params["pagesize"])
        pages.append(page)
        return {"rc": 0, "data": {"qdate": 20261211, "tc": len(rows),
                                  "pool": rows[page * size:(page + 1) * size]}}

    monkeypatch.setattr(sync, "_urllib_json", provider)
    result = sync._fetch_zt_pool_day("20261210", "20261211", force=True)
    assert len(result) == 201
    assert len({row["c"] for row in result}) == 201
    assert len(pages) >= 2


def test_damaged_pool_retries_whole_sample_without_merging_conflicting_rows(monkeypatch):
    sorts = []

    def provider(url, params, *a, **kw):
        sorts.append(params["sort"])
        rows = ([pool_row(p=99000), pool_row()] if len(sorts) == 1 else
                [pool_row(), pool_row("000888")])
        return {"rc": 0, "data": {"qdate": 20261211, "tc": 2, "pool": rows}}

    monkeypatch.setattr(sync, "_urllib_json", provider)
    result = sync._fetch_zt_pool_day("20261210", "20261211", force=True)
    assert [(row["c"], row["p"]) for row in result] == [("000721", 11000), ("000888", 11000)]
    assert len(sorts) == 2 and sorts[0] != sorts[1]


@pytest.mark.parametrize("payload", [None, {"rc": 1, "data": None}, {"rc": 0, "data": None},
                                     {"rc": 0, "data": {"tc": 2, "pool": [pool_row()]}},
                                     {"rc": 0, "data": {"tc": 2, "pool": [pool_row(), pool_row(p=99000)]}}])
def test_failed_or_incomplete_pool_is_not_cached_as_valid_empty(monkeypatch, payload):
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **kw: payload)
    assert sync._fetch_zt_pool_day("20261210", "20261211", force=True) is None
    assert "20261210" not in sync._ZT_DAY_CACHE


def test_force_refresh_bypasses_historical_pool_cache(monkeypatch):
    calls = []

    def provider(*a, **kw):
        calls.append(True)
        return {"rc": 0, "data": {"qdate": 20261211, "tc": 1,
                                  "pool": [pool_row(amount=len(calls) * 1e8)]}}

    monkeypatch.setattr(sync, "_urllib_json", provider)
    first = sync._fetch_zt_pool_day("20261210", "20261211")
    cached = sync._fetch_zt_pool_day("20261210", "20261211")
    refreshed = sync._fetch_zt_pool_day("20261210", "20261211", force=True)
    assert first == cached
    assert refreshed[0]["amount"] != first[0]["amount"]
    assert len(calls) == 2


def test_valid_empty_pool_remains_distinct_from_provider_failure(monkeypatch):
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **kw:
                        {"rc": 0, "data": {"qdate": 20261211, "tc": 0, "pool": []}})
    assert sync._fetch_zt_pool_day("20261210", "20261211", force=True) == []


def test_missing_session_is_visible_and_cannot_generate_trade_leaders(monkeypatch):
    market(monkeypatch, {"20261211": [pool_row()], "20261210": None},
           {"sz.000721": quote()}, ["20261211", "20261210"])
    result = sync.fetch_market_leaders(force=True, days=5)
    assert result["complete"] is False
    assert result["missing_dates"]
    assert result["notice"]
    assert result["leader_map"] == {}


def test_historical_height_cannot_crown_a_broken_stock_as_current_leader(monkeypatch):
    market(monkeypatch, {"20261211": [pool_row("000721", lbc=3)],
                        "20261210": [pool_row("000888", lbc=9)],
                        "20261209": [], "20261208": [], "20261207": []},
           {"sz.000721": quote(), "sz.000888": quote("000888", close=9., pctChg=-10.)})
    result = sync.fetch_market_leaders(force=True, days=5)
    rows = {row["code"]: row for row in result["items"]}
    assert rows["sz.000888"]["max_lbc"] == 9
    assert rows["sz.000888"]["today_lbc"] == 0
    assert rows["sz.000888"]["today_zt"] is False
    assert rows["sz.000888"]["role"] == ""
    assert rows["sz.000721"]["role"] == "连板高度候选"


def test_equal_height_keeps_both_candidates_without_inventing_a_unique_winner(monkeypatch):
    market(monkeypatch, {"20261211": [pool_row("000721"), pool_row("000888")]},
           {"sz.000721": quote(), "sz.000888": quote("000888")})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert {row["code"] for row in result["core_leaders"]
            if row["role"] == "连板高度候选"} == {"sz.000721", "sz.000888"}


def test_missing_quote_for_highest_board_does_not_promote_a_lower_board(monkeypatch):
    market(monkeypatch, {"20261211": [pool_row("000721", lbc=5, fbt=92500, lbt=92500),
                                      pool_row("000888", lbc=3)]},
           {"sz.000888": quote("000888")})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["current_max_lbc"] == 5
    assert not any(row["role"] == "连板高度候选" for row in result["core_leaders"])


@pytest.mark.parametrize("invalid", [96699, 136099, 240000, float("inf")])
def test_invalid_provider_clock_is_not_treated_as_an_early_seal(invalid):
    row = sync._parse_zt_row(pool_row(fbt=invalid, lbt=invalid), set(), {})
    assert row["first_seal"] == row["last_seal"] == ""
    assert row["is_auction_sealed"] is False


@pytest.mark.parametrize("change", [{"date": "2026-12-10", "quote_ts": "20261210150000"},
                                    {"quote_ts": "20261211145900"}, {"pctChg": None},
                                    {"quote_ts": "broken"}])
def test_unverified_quotes_are_not_shown_as_current_or_eligible(monkeypatch, change):
    market(monkeypatch, {"20261211": [pool_row()]}, {"sz.000721": quote(**change)})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["items"][0]["live_pct"] is None
    assert "sz.000721" not in result["leader_map"]


def test_snapshot_disagreement_revokes_current_sealed_board(monkeypatch):
    market(monkeypatch, {"20261211": [pool_row()]},
           {"sz.000721": quote(close=10.5, pctChg=5.)})
    result = sync.fetch_market_leaders(force=True, days=1)
    row = result["items"][0]
    assert row["quote_status"] == "conflict"
    assert row["latest_zt"] is False and row["today_zt"] is False
    assert row["role"] == "" and result["leader_map"] == {}
    assert "当前3板" not in row["board_label"]
    assert "未封板" in row["board_label"]


def test_capacity_candidate_cannot_promote_second_largest_when_top_already_has_role(monkeypatch):
    rows = [pool_row("000721", amount=30e8), pool_row("000888", lbc=1, amount=20e8),
            pool_row("000001", lbc=1, amount=16e8)]
    market(monkeypatch, {"20261211": rows},
           {"sz." + row["c"]: quote(row["c"]) for row in rows})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["sectors"][0]["is_mainline"] is True
    assert next(row for row in result["items"] if row["code"] == "sz.000721")["role"] == "连板高度候选"
    assert not any(row["role"] == "行业容量候选" for row in result["items"])


@pytest.mark.parametrize("verified", [2, 3])
def test_industry_quote_verification_counts_all_current_seals(monkeypatch, verified):
    rows = [pool_row(symbol) for symbol in ("000721", "000888", "000001")]
    market(monkeypatch, {"20261211": rows},
           {"sz." + row["c"]: quote(row["c"]) for row in rows[:verified]})
    sector = sync.fetch_market_leaders(force=True, days=1)["sectors"][0]
    assert sector["latest_day_zt"] == 3
    assert sector["verified_latest_count"] == verified
    assert sector["quote_verified"] is (verified == 3)


def test_intraday_quote_age_is_checked_at_the_source_time(monkeypatch):
    monkeypatch.setitem(globals(), "NOW", NOW.replace(hour=10))
    market(monkeypatch, {"20261211": [pool_row()]},
           {"sz.000721": quote(quote_ts="20261211095829")})
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["items"][0]["live_pct"] is None
    assert result["leader_map"] == {}


def test_all_valid_rows_are_returned_without_silent_120_stock_cap(monkeypatch):
    rows = [pool_row(f"{i:06d}", lbc=1) for i in range(1, 132)]
    market(monkeypatch, {"20261211": rows})
    result = sync.fetch_market_leaders(force=True, days=5)
    assert len(result["items"]) == result["total_zt"] == 131


def test_sessions_follow_index_dates_instead_of_guessing_holidays(monkeypatch):
    now = NOW.replace(month=10, day=9)
    rows = [[day, "1", "1", "1", "1", "100"]
            for day in ["2026-09-29", "2026-09-30", "2026-10-08", "2026-10-09",
                        "2026-10-10", "2026-10-12"]]
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: {"data": {"sh000001": {"day": rows}}})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-10-09")
    assert sync._leader_sessions(5, now) == ["20261009", "20261008", "20260930", "20260929"]


def test_sessions_fail_closed_when_calendar_source_is_unavailable(monkeypatch):
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "")
    with pytest.raises(ValueError):
        sync._leader_sessions(5, NOW)
