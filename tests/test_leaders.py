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
    monkeypatch.setattr(sync, "_LEADER_SESSION_CACHE", None)
    monkeypatch.setattr(sync, "_LEADER_THEME_CACHE", {})
    monkeypatch.setattr(sync, "_SENTIMENT_POOL_CACHE", {})
    monkeypatch.setattr(sync, "_TREND_MIDCAP_CACHE", {})
    monkeypatch.setattr(sync, "_fetch_sentiment_pools", lambda *a, **kw: {"zb_count": None, "dt_count": None})
    monkeypatch.setattr(sync, "_fetch_trend_midcaps", lambda *a, **kw: [])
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
            "code": "000721" if page == 1 else "000888", "reason_type": "机器人+回购+机器人", "limit_up_type": "换手板",
            "latest": "11.00",
            "last_limit_up_time": int(datetime(2026, 12, 10, 10, 0, tzinfo=sync._CHINA_TZ).timestamp())}]}}
    monkeypatch.setattr(sync, "_https_json", provider)
    result = FETCH_THEMES("20261210", "20261211", True)
    assert len(result) == 2 and len(calls) == 2
    assert result["sz.000721"]["themes"] == ["机器人", "回购"]
    assert result["sz.000721"]["source_date"] == "20261210"
    assert result["sz.000721"]["board_type"] == "换手板"
    assert result["sz.000721"]["price"] == 11
    assert all(call["date"] == "20261210" for call in calls)
    assert FETCH_THEMES("20261210", "20261211") is result and len(calls) == 2


@pytest.mark.parametrize("problem", ["date", "duplicate", "timestamp", "future", "reason", "count", "fractional_time",
                                    "bool_price", "negative_price", "nonfinite_price"])
def test_theme_source_rejects_corruption_without_success_cache(monkeypatch, problem):
    row = {"code": "000721", "reason_type": "机器人",
           "last_limit_up_time": int(NOW.replace(hour=15).timestamp())}
    payload = {"status_code": 0, "data": {"date": "20261211", "page": {"total": 1}, "info": [row]}}
    if problem == "bool_price": row["latest"] = True
    if problem == "negative_price": row["latest"] = -1
    if problem == "nonfinite_price": row["latest"] = "nan"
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


def test_failed_force_refresh_cannot_resurrect_an_old_unverified_pool(monkeypatch):
    day = "20261210"
    sync._ZT_DAY_CACHE[day] = (sync.time.monotonic(), [pool_row()])
    sync._LEADER_THEME_CACHE[day] = (sync.time.monotonic(), {"sz.000721": {"price": 11.}})
    monkeypatch.setattr(sync, "_urllib_json", lambda *a, **kw: {})
    monkeypatch.setattr(sync, "_https_json", lambda *a, **kw: {})
    for force in (True, False):
        assert sync._fetch_zt_pool_day(day, "20261211", force) is None
        assert FETCH_THEMES(day, "20261211", force) is None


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


def test_history_archive_needs_independent_same_day_codes_and_prices(monkeypatch):
    archive = {}
    monkeypatch.setattr(sync.db, "_setting_get", archive.get)
    monkeypatch.setattr(sync.db, "_setting_set", archive.__setitem__)
    sessions = ["20261211", "20261210"]
    old = [pool_row(), pool_row("000888")]
    pools = {sessions[0]: [pool_row()], sessions[1]: old}
    records = {"sz." + r["c"]: {"source_date": sessions[1], "price": 11., "themes": []} for r in old}
    reasons = {sessions[1]: records}
    assert sync._restore_leader_history(sessions, pools, reasons) == []
    assert archive and sync._restore_leader_history(sessions, {}, {}) == []
    monkeypatch.setattr(sync.db, "_setting_set", lambda *args: pytest.fail("Unchanged history must not be rewritten"))
    pools[sessions[1]] = old[::-1]
    assert sync._restore_leader_history(sessions, pools, reasons) == []
    # Simulate an incomplete response after a restart, without current-day data.
    pools.clear()
    assert sync._restore_leader_history(sessions, pools, reasons) == [sessions[1]]
    assert pools == {sessions[1]: old}
    for change in ({"price": 10.99}, {"source_date": sessions[0]}, {"price": None}):
        unmatched = {**records, "sz.000721": {**records["sz.000721"], **change}}
        assert sync._restore_leader_history(sessions, {}, {sessions[1]: unmatched}) == []
    assert not sync._confirmed_history_pool(sessions[1], [old[0], old[0]], records)
    assert not sync._confirmed_history_pool(sessions[1], old[:1], records)
    assert sync._restore_leader_history(sessions[1:], {}, reasons) == []
    for bad in ([pool_row(p=10000), old[1]], [pool_row(p=11001), old[1]], old[:1], []):
        pools[sessions[1]] = bad
        assert sync._restore_leader_history(sessions, pools, reasons) == [] and not pools
    assert not sync._confirmed_history_pool(sessions[1], [pool_row(p=1000)], {
        "sz.000721": {"source_date": sessions[1], "price": True}})


def test_unreadable_archive_preserves_live_sample_and_never_overwrites_history(monkeypatch):
    def busy(*args):
        raise sync.sqlite3.OperationalError("busy")
    monkeypatch.setattr(sync.db, "_setting_get", busy)
    monkeypatch.setattr(sync.db, "_setting_set", lambda *args: pytest.fail("Read failure must not overwrite history"))
    pools = {"20261210": [pool_row()]}
    reasons = {"20261210": {"sz.000721": {"source_date": "20261210", "price": 11.}}}
    assert sync._restore_leader_history(["20261211", "20261210"], pools, reasons) == []
    assert pools == {"20261210": [pool_row()]}


def test_current_price_conflict_suspends_themes_but_keeps_independently_verified_height(monkeypatch):
    symbols = ["000721", "000888", "000999"]
    market(monkeypatch, {"20261211": [pool_row(c) for c in symbols]}, {"sz." + c: quote(c) for c in symbols})
    reasons = {"sz." + c: {"price": 10.99 if i == 0 else 11., "source_date": "20261211",
                            "reason": "机器人", "themes": ["机器人"]} for i, c in enumerate(symbols)}
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a: reasons)
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["complete"] and result["core_leaders"]
    assert not result["theme_complete"] and not result["theme_leaders"]
    assert result["workflow"]["status"] == "paused" and "价格差异" in result["theme_notice"]
    assert "sz.000721" not in result["themes"][0]["member_codes"]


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


@pytest.mark.parametrize("invalid", [96699, 136099, 240000, float("inf"), 93500.5, True])
def test_invalid_provider_clock_is_not_treated_as_an_early_seal(invalid):
    row = sync._parse_zt_row(pool_row(fbt=invalid, lbt=invalid), set(), {})
    assert row["first_seal"] == row["last_seal"] == ""
    assert row["is_auction_sealed"] is False


@pytest.mark.parametrize("change", [{"date": "2026-12-10", "quote_ts": "20261210150000"},
                                    {"quote_ts": "20261211145900"}, {"pctChg": None},
                                    {"quote_ts": "broken"}, {"prev_close": None}, {"prev_close": 20.}])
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


def themed_market(monkeypatch, rows, board_type="换手板"):
    market(monkeypatch, {"20261211": rows},
           {"sz." + row["c"]: quote(row["c"]) for row in rows})
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda ds, *a: {
        "sz." + row["c"]: {"reason": "机器人", "themes": ["机器人"],
                             "board_type": board_type, "source_date": ds}
        for row in rows})


@pytest.mark.parametrize("board_type", ["换手板", "T字板"])
def test_role_groups_keep_multiple_identities_without_changing_trade_role(monkeypatch, board_type):
    rows = [pool_row("000721", lbc=4, amount=30e8, ltsz=120e8),
            pool_row("000888", lbc=2, amount=20e8, ltsz=80e8),
            pool_row("000999", lbc=1, amount=16e8, ltsz=60e8)]
    themed_market(monkeypatch, rows, board_type)
    result = sync.fetch_market_leaders(force=True, days=1)
    groups = {group["key"]: group for group in result["role_groups"]}
    assert {key: group["title"] for key, group in groups.items()} == {
        "height": "空间龙", "exchange": "换手龙", "capacity": "中军龙", "cycle": "周期总龙"}
    assert all(group["scope"] and group["criteria"] and group["notice"] for group in groups.values())
    for key in ("height", "exchange", "capacity"):
        assert {row["code"] for row in groups[key]["candidates"]} == {"sz.000721"}
    row = next(row for row in result["items"] if row["code"] == "sz.000721")
    assert any("换手" in tag for tag in row["role_tags"])
    assert any("中军" in tag for tag in row["role_tags"])
    assert row["role"] == result["leader_map"][row["code"]]["role"] == "连板高度候选"
    assert groups["cycle"]["status"] == "insufficient"
    assert all(row["role"] == "周期核心观察" for row in groups["cycle"]["candidates"])


@pytest.mark.parametrize("board_type,turn", [("", 8.), ("一字板", 8.), ("换手板", None), ("换手板", 0.), ("换手板", True)])
def test_exchange_role_requires_original_board_type_and_nonzero_turnover(monkeypatch, board_type, turn):
    rows = [pool_row(symbol, hs=turn) for symbol in ("000721", "000888", "000999")]
    themed_market(monkeypatch, rows, board_type)
    result = sync.fetch_market_leaders(force=True, days=1)
    exchange = next(group for group in result["role_groups"] if group["key"] == "exchange")
    assert exchange["candidates"] == []
    assert not any("换手龙" in tag for row in result["items"] for tag in row["role_tags"])


def test_capacity_role_retains_ties_and_discloses_its_limit_up_sample_scope(monkeypatch):
    rows = [pool_row("000721", amount=30e8, ltsz=120e8),
            pool_row("000888", amount=30e8, ltsz=100e8),
            pool_row("000999", amount=16e8, ltsz=60e8)]
    themed_market(monkeypatch, rows)
    result = sync.fetch_market_leaders(force=True, days=1)
    capacity = next(group for group in result["role_groups"] if group["key"] == "capacity")
    assert {row["code"] for row in capacity["candidates"]} == {"sz.000721", "sz.000888"}
    assert all(row["amt_yi"] == 30 and row["cap_yi"] >= 100 for row in capacity["candidates"])
    assert "涨停" in capacity["scope"] and "未涨停" in capacity["scope"] + capacity["notice"]
    assert "不能确认全题材中军" in capacity["notice"]


@pytest.mark.parametrize("missing,value", [("amount", None), ("ltsz", None), ("amount", 0), ("ltsz", 0)])
def test_capacity_role_does_not_promote_a_known_runner_up_when_one_member_is_missing(monkeypatch, missing, value):
    rows = [pool_row("000721", amount=30e8, ltsz=120e8),
            pool_row("000888", amount=20e8, ltsz=100e8),
            pool_row("000999", amount=16e8, ltsz=60e8)]
    rows[0][missing] = value
    themed_market(monkeypatch, rows)
    result = sync.fetch_market_leaders(force=True, days=1)
    capacity = next(group for group in result["role_groups"] if group["key"] == "capacity")
    assert capacity["candidates"] == []


def test_theme_followers_only_include_strictly_later_verified_seals_in_time_order(monkeypatch):
    rows = [pool_row("000721", lbc=4, fbt=93500),
            pool_row("001333", lbc=1, fbt=93800, lbt=93800),
            pool_row("000888", lbc=1, fbt=93500),
            pool_row("001111", lbc=1, fbt=93400),
            pool_row("001222", lbc=1, fbt=0),
            pool_row("000999", lbc=1, fbt=93600, lbt=93600)]
    themed_market(monkeypatch, rows)
    result = sync.fetch_market_leaders(force=True, days=1)
    leader, = result["theme_leaders"]
    assert [(row["code"], row["first_seal"], row["lag_seconds"]) for row in leader["followers"]] == [
        ("sz.000999", "09:36:00", 60), ("sz.001333", "09:38:00", 180)]
    assert leader["later_sealed_count"] == 2
    assert leader["timing_known_count"] == 5 and leader["timing_total"] == 6
    assert leader["follow_status"]
    assert all(row["quote_asof"] == "2026-12-11 15:00:00" for row in leader["followers"])
    assert "不等同于因果" in leader["notice"]


@pytest.mark.parametrize("first,last", [(140000, 140000), (93600, 140000), (93700, 93600)])
def test_conflicting_seal_times_never_enter_followers_or_timing_coverage(monkeypatch, first, last):
    monkeypatch.setitem(globals(), "NOW", NOW.replace(hour=10))
    rows = [pool_row("000721", lbc=4), pool_row("000888", lbc=1, fbt=first, lbt=last),
            pool_row("000999", lbc=1, fbt=94000, lbt=94000)]
    themed_market(monkeypatch, rows)
    monkeypatch.setattr(sync, "_fetch_tencent_snapshots", lambda *a, **kw: {
        "sz." + row["c"]: quote(row["c"], quote_ts="20261211100000") for row in rows})
    result = sync.fetch_market_leaders(force=True, days=1)
    leader, = result["theme_leaders"]
    assert [row["code"] for row in leader["followers"]] == ["sz.000999"]
    assert leader["timing_known_count"] == 2 and leader["timing_total"] == 3
    invalid = next(row for row in result["items"] if row["code"] == "sz.000888")
    assert invalid["first_seal"] == invalid["last_seal"] == ""
    assert invalid["seal_time_status"] == "conflict"
    assert "已剔除其时间证据" in result["notice"]


@pytest.mark.parametrize("hour", [4, 12, 18])
def test_theme_source_rejects_nontrading_seal_times(monkeypatch, hour):
    monkeypatch.setitem(globals(), "NOW", NOW.replace(hour=20))
    monkeypatch.setattr(sync, "_https_json", lambda *a, **kw: {
        "status_code": 0, "data": {"date": "20261211", "page": {"total": 1}, "info": [{
            "code": "000721", "reason_type": "机器人", "last_limit_up_time": int(NOW.replace(hour=hour).timestamp())}]}})
    assert FETCH_THEMES("20261211", "20261211", True) is None
    assert not sync._LEADER_THEME_CACHE


def test_incomplete_role_evidence_never_publishes_display_candidates(monkeypatch):
    rows = [pool_row(symbol, amount=30e8) for symbol in ("000721", "000888", "000999")]
    themed_market(monkeypatch, rows)
    market(monkeypatch, {"20261211": rows, "20261210": None},
           {"sz." + row["c"]: quote(row["c"]) for row in rows}, ["20261211", "20261210"])
    result = sync._build_market_leaders(2, True)
    assert {group["key"] for group in result["role_groups"]} == {"height", "exchange", "capacity", "cycle"}
    assert all(not group["candidates"] for group in result["role_groups"])
    assert all(group["status"] in ("paused", "insufficient") for group in result["role_groups"])
    assert not result["leader_map"]


def test_preopen_cache_cannot_hide_the_first_open_session(monkeypatch):
    before = NOW.replace(hour=9, minute=29, second=59)
    after = NOW.replace(hour=9, minute=30, second=1)
    monkeypatch.setattr(sync, "_ifzq_json", lambda *a, **k: {
        "data": {"sh000001": {"day": [["2026-12-10", 1, 1, 1, 1, 1]]}}})
    monkeypatch.setattr(sync, "_probe_snapshot_date", lambda: "2026-12-11")
    assert sync._leader_sessions(1, before) == ["20261210"]
    assert sync._leader_sessions(1, after) == ["20261211"]


def test_isolated_untagged_intraday_stock_does_not_suspend_verified_themes(monkeypatch):
    symbols = ["000721", "000888", "000999", "002992"]
    rows = [pool_row(c, lbc=4 if i == 0 else (2 if i == 1 else 1), amount=25e8, ltsz=120e8)
            for i, c in enumerate(symbols)]
    market(monkeypatch, {"20261211": rows}, {"sz." + c: quote(c) for c in symbols})
    reasons = {
        "sz." + c: ({"reason": "", "themes": [], "board_type": "换手板", "source_date": "20261211", "price": 11.}
                    if c == "002992" else
                    {"reason": "机器人", "themes": ["机器人"], "board_type": "换手板", "source_date": "20261211", "price": 11.})
        for c in symbols
    }
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a: reasons)
    result = sync.fetch_market_leaders(force=True, days=1)
    assert result["theme_complete"] is True
    assert "暂未公布涨停原因" in result["theme_notice"]
    assert {r["code"] for r in result["theme_leaders"]} == {"sz.000721"}
    assert "sz.002992" not in result["themes"][0]["member_codes"]
    # Bulk untagged (>2 and >5%) must still pause theme recognition.
    bulk = {code: {**val, "reason": "", "themes": []} for code, val in reasons.items()}
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda *a: bulk)
    paused = sync.fetch_market_leaders(force=True, days=1)
    assert paused["theme_complete"] is False and "无题材原因" in paused["theme_notice"]
    assert not paused["theme_leaders"]


def test_sentiment_cycle_board_ladder_and_turnover_health(monkeypatch):
    prev = [pool_row("000721", lbc=2), pool_row("000888", lbc=1), pool_row("000999", lbc=1)]
    today = [
        pool_row("000721", lbc=3, hs=12.5, amount=15e8, fbt=93200),
        pool_row("000888", lbc=2, hs=38.0, amount=12e8, fbt=94500),
        pool_row("000666", lbc=2, hs=18.0, amount=10e8, fbt=93600),
        pool_row("000555", lbc=1, hs=6.0, amount=5e8, fbt=101000),
    ]
    market(monkeypatch, {"20261211": today, "20261210": prev},
           {"sz." + r["c"]: quote(r["c"]) for r in today + prev})
    monkeypatch.setattr(sync, "_fetch_sentiment_pools", lambda *a, **kw: {"zb_count": 4, "dt_count": 1})
    reasons = {
        "20261211": {
            "sz.000721": {"reason": "机器人", "themes": ["机器人"], "board_type": "换手板", "source_date": "20261211", "price": 11.},
            "sz.000888": {"reason": "AI", "themes": ["AI"], "board_type": "换手板", "source_date": "20261211", "price": 11.},
            "sz.000666": {"reason": "AI", "themes": ["AI"], "board_type": "换手板", "source_date": "20261211", "price": 11.},
            "sz.000555": {"reason": "AI", "themes": ["AI"], "board_type": "换手板", "source_date": "20261211", "price": 11.},
        },
        "20261210": {
            "sz." + r["c"]: {"reason": "AI", "themes": ["AI"], "board_type": "换手板", "source_date": "20261210", "price": 11.}
            for r in prev
        },
    }
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda ds, *a: reasons.get(ds))
    result = sync._build_market_leaders(2, True)
    sent = result["sentiment"]
    assert sent["zt_count"] == 4 and sent["zb_count"] == 4 and sent["zb_rate"] == 50.0 and sent["dt_count"] == 1
    assert sent["phase"] == "分歧加剧"
    assert sent["promo_overall"] == {"from": 3, "to": 2, "rate": 66.7}
    assert sent["promo_1to2"] == {"from": 2, "to": 1, "rate": 50.0}
    assert sent["promo_2to3"] == {"from": 1, "to": 1, "rate": 100.0}
    ladder = result["board_ladder"]
    assert [r["boards"] for r in ladder["rungs"]] == [3, 2]
    assert ladder["first_board_count"] == 1
    ex_group = next(g for g in result["role_groups"] if g["key"] == "exchange")
    # At 2 boards in AI, healthy 18% turnover (000666) must rank ahead of overheated 38% (000888).
    assert [c["code"] for c in ex_group["candidates"]] == ["sz.000666", "sz.000888"]
    assert [c["turn_health_label"] for c in ex_group["candidates"]] == ["健康换手", "过热高换"]


def test_bse_rows_in_zt_pool_do_not_break_history_or_completeness(monkeypatch):
    bse = pool_row("920304", m=0, n="迪尔化工", p=18500, zdp=30., lbc=1)
    st = pool_row("000001", m=0, n="*ST测试", p=5000, zdp=5., lbc=1)
    valid = [pool_row("000721", lbc=2), pool_row("000888", lbc=1)]
    pools = {"20261211": valid + [bse], "20261210": valid + [bse, st]}
    reasons = {
        ds: {
            "sz.000721": {"reason": "机器人", "themes": ["机器人"], "board_type": "换手板", "source_date": ds, "price": 11.},
            "sz.000888": {"reason": "机器人", "themes": ["机器人"], "board_type": "换手板", "source_date": ds, "price": 11.},
        }
        for ds in pools
    }
    assert sync._confirmed_history_pool("20261210", pools["20261210"], reasons["20261210"]) is True
    # Corrupt non-BSE rows must still fail confirmation and completeness.
    bad_code = pool_row("999999", m=0, n="坏代码")
    assert sync._confirmed_history_pool("20261210", valid + [bad_code], reasons["20261210"]) is False
    market(monkeypatch, pools, {"sz.000721": quote("000721"), "sz.000888": quote("000888")})
    monkeypatch.setattr(sync, "_fetch_leader_themes", lambda ds, *a: reasons.get(ds))
    result = sync._build_market_leaders(2, True)
    assert result["complete"] is True and result["theme_complete"] is True
    assert result["missing_dates"] == [] and result["days"] == 2
    assert {it["code"] for it in result["items"]} == {"sz.000721", "sz.000888"}
    # Introducing a genuinely corrupt SH/SZ row must still invalidate completeness.
    corrupt_pools = {"20261211": valid + [pool_row("000999", p=0)], "20261210": valid + [bse]}
    market(monkeypatch, corrupt_pools, {"sz.000721": quote("000721"), "sz.000888": quote("000888")})
    broken = sync._build_market_leaders(2, True)
    assert broken["complete"] is False and "字段异常" in broken["notice"]

    # EastMoney suspended-stock sentinel row (zero turnover/seal, zdp=-100) must be skipped, not trigger invalidation.
    suspended = pool_row("603360", m=1, n="百傲化学", p=13130, zdp=-100.0, amount=0, hs=0.0, lbc=2, fbt=0, lbt=0, fund=0, zbc=0)
    assert sync._is_excluded_zt_row(suspended) is True
    assert sync._confirmed_history_pool("20261210", valid + [suspended], reasons["20261210"]) is True
    susp_pools = {"20261211": valid + [suspended], "20261210": valid + [bse]}
    market(monkeypatch, susp_pools, {"sz.000721": quote("000721"), "sz.000888": quote("000888")})
    clean = sync._build_market_leaders(2, True)
    assert clean["complete"] is True and "字段异常" not in clean["notice"]
    assert {it["code"] for it in clean["items"]} == {"sz.000721", "sz.000888"}
    # A non-suspended row with negative zdp (non-zero trading) must still be caught as corrupt.
    fake_susp = pool_row("603360", m=1, n="异常行", p=13130, zdp=-100.0, amount=1e7, hs=1.0, lbc=2, fbt=0, lbt=0, fund=0)
    assert sync._is_excluded_zt_row(fake_susp) is False


def test_mainline_deduplicates_known_aliases_without_relabeling_originals(monkeypatch):
    symbols = ['000721', '000888', '000999']
    labels = [['人形机器人', '机器人'], ['机器人关节模组壳体'], ['机器人']]
    pools = {'20261211': [pool_row(c, lbc=2, fbt=93500 + i * 100, lbt=93500 + i * 100) for i, c in enumerate(symbols)],
             '20261210': [pool_row(c, lbc=1) for c in symbols]}
    market(monkeypatch, pools, {'sz.' + c: quote(c, name='样本', volume=75000000, outer_vol=45000000,
                                               inner_vol=30000000) for c in symbols})
    monkeypatch.setattr(sync, '_fetch_leader_themes', lambda ds, *a: {
        'sz.' + c: dict(reason='原始原因', themes=t, source_date=ds, board_type='换手板') for c, t in zip(symbols, labels)})
    data = sync._build_market_leaders(2, True)
    theme, = data['themes']
    assert (theme['theme'], theme['count'], theme['active_days']) == ('机器人', 3, 2)
    assert data['items'][0]['theme_tags'] == labels[0]
    first = data['board_ladder']['rungs'][0]['stocks'][0]
    assert first['theme'] == '人形机器人' and first['board_type'] == '换手板' and '换手龙候选' in first['role_tags']
    assert sync.ls.family('非机器人业务') == '非机器人业务'
    assert [r['qualified'] for r in data['theme_leaders']] == [True, True, False]
    assert all(c['qualified'] for c in data['role_groups'][1]['candidates'])


def test_non_limit_leader_requires_complete_constituents_and_history(monkeypatch):
    import review
    codes = ['sz.000721', 'sz.000888', 'sz.000999', 'sh.600001']
    stocks = [{'code': c[3:]} for c in codes]
    detail = dict(id=3, name='人形机器人', stockCount=4, categories=[{'stocks': stocks[:2],
                    'children': [{'stocks': stocks[1:]}]}])
    def fetch(kind, **kw):
        return {'data': {'items': [dict(id=3, name='人形机器人', stockCount=4)]} if kind == 'themes' else detail}
    monkeypatch.setattr(review, 'fetch', fetch)
    members = sync._leader_theme_members(['机器人'])['机器人']
    assert members == set(codes)
    stocks.pop()
    detail['categories'][0]['children'][0]['stocks'] = stocks[1:]
    assert not sync._leader_theme_members(['机器人'])
    q = {c: dict(name=c, prev_close=10, close=10.2, high=10.4, low=9.9, open=10, amount=2e9,
                 volume=2e8, float_market_cap=2e10, turn=8, pctChg=2, quote_asof='2026-12-11 15:00:00') for c in codes}
    q[codes[-1]].update(close=10.4, pctChg=4, amount=3e9, volume=3e8)
    hist = {c: [(10, 1e8, 1e9, 10.2)] * 2 for c in codes}
    def picks():
        return sync.ls.capacity('机器人', members, q, hist)[0]
    assert [r['code'] for r in picks()] == [codes[-1]]
    hist[codes[0]] = []
    assert not picks()
    hist[codes[0]] = hist[codes[1]]
    q[codes[-1]]['high'] = 11
    assert not picks()  # 当日第一回落过深，不补选第二名。
    q.pop(codes[-1])
    assert not picks()


def test_cycle_requires_consecutive_repair_and_high_board_feedback():
    pools = [dict(a=1, b=1, c=1, d=1), dict(a=2, b=1), dict(a=3, d=1, e=1),
             dict(a=4, d=2, e=1, f=1), dict(a=5, d=3, e=2, f=1, g=1)]
    breadth = [dict(date=str(i), multi_board_count=sum(n > 1 for n in pool.values())) for i, pool in enumerate(pools)]
    rows = {'a': dict(quote_status='live', live_pct=10)}
    sentiment = dict(phase='活跃发酵', dt_count=5, zb_rate=12)
    def state():
        return sync.ls.cycle_state(breadth, pools, rows, sentiment)
    assert state()['start'] == '1' and state()['candidates'] == ['a']
    rows['a']['live_pct'] = -5
    assert state()['phase'] == '分歧或退潮' and not state()['candidates']
    rows['a']['live_pct'] = 10
    pools[2]['a'] = 1
    assert not state()['candidates']


def test_radar_reuse_only_fetches_missing_quotes_and_rejects_counter_reset(monkeypatch):
    monkeypatch.setitem(globals(), 'NOW', NOW.replace(hour=10))
    radar = sync.IntradayRadar()
    monkeypatch.setattr(sync, '_RADAR_SINGLETON', radar)
    radar._enabled = True
    radar._quotes_at = sync.time.monotonic()
    code, other = 'sz.000721', 'sh.600001'
    q = quote(quote_ts='20261211100000', outer_vol=110, inner_vol=60, amount=1700.)
    radar._last_quotes = {code: q}
    radar._history[code] = [(35980, 10, 1, 900., 60, 30, '20261211095940'),
                            (35990, 10, 1, 1300., 90, 40, '20261211095950'),
                            (36000, 11, 10, 1700., 110, 60, q['quote_ts'])]
    requests = []
    monkeypatch.setattr(sync, '_fetch_tencent_snapshots', lambda codes, **kw: requests.append(codes) or {})
    assert sync._leader_quotes({code, other}, q['date'], True)[code] == q and requests == [[other]]
    assert sync._leader_recent_flow(code, q) == .625
    radar._history[code][1] = (35990, 10, 1, 1300., 40, 90, '20261211095950')
    assert sync._leader_recent_flow(code, q) is None
    radar._last_quotes[code] = dict(q, quote_ts='20261211095845')
    assert sync._leader_quotes({code}, q['date'], True) == {} and requests[-1] == [code]
    radar._last_quotes[code] = q
    radar._quotes_at -= 5
    assert sync._leader_quotes({code}, q['date'], True) == {} and requests[-1] == [code]


def test_exchange_role_merges_duplicate_stock_across_mainline_themes(monkeypatch):
    symbols = ['002212', '000881', '000882', '000991', '000992']
    pools = {
        '20261211': [
            pool_row('002212', n='天融信', lbc=4, hs=19.84, fbt=93500, lbt=93500),
            pool_row('000881', n='样本A1', lbc=1, hs=12.0),
            pool_row('000882', n='样本A2', lbc=1, hs=12.0),
            pool_row('000991', n='样本B1', lbc=1, hs=12.0),
            pool_row('000992', n='样本B2', lbc=1, hs=12.0),
        ],
        '20261210': [
            pool_row('002212', n='天融信', lbc=3, hs=15.0),
            pool_row('000881', n='样本A1', lbc=1, hs=12.0),
            pool_row('000882', n='样本A2', lbc=1, hs=12.0),
            pool_row('000991', n='样本B1', lbc=1, hs=12.0),
            pool_row('000992', n='样本B2', lbc=1, hs=12.0),
        ],
    }
    market(monkeypatch, pools, {'sz.' + c: quote(c, volume=75000000, outer_vol=45000000, inner_vol=30000000) for c in symbols})
    monkeypatch.setattr(sync, '_fetch_leader_themes', lambda ds, *a: {
        'sz.002212': dict(reason='AI安全+网络安全', themes=['AI安全', '网络安全'], source_date=ds, board_type='换手板'),
        'sz.000881': dict(reason='AI安全', themes=['AI安全'], source_date=ds, board_type='换手板'),
        'sz.000882': dict(reason='AI安全', themes=['AI安全'], source_date=ds, board_type='换手板'),
        'sz.000991': dict(reason='网络安全', themes=['网络安全'], source_date=ds, board_type='换手板'),
        'sz.000992': dict(reason='网络安全', themes=['网络安全'], source_date=ds, board_type='换手板'),
    })
    data = sync._build_market_leaders(2, True)
    ex_group = next(g for g in data['role_groups'] if g['key'] == 'exchange')
    assert [c['code'] for c in ex_group['candidates']] == ['sz.002212']
    cand = ex_group['candidates'][0]
    assert set(cand['theme'].split(' / ')) == {'AI安全', '网络安全'}
    assert len(cand['evidence']) == len(set(cand['evidence']))
