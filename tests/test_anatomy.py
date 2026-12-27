import datetime as dt
import gzip
import json

import numpy as np
import pytest

from research.anatomy import panel as P
from research.anatomy.__main__ import build
from research.anatomy.massive import MassiveClient, MassiveError, collect
from research.anatomy.report import lift_table, outcome_summary, ssm_coverage, wilson
from research.anatomy.sec_context import sec_features, shares_as_of

D0 = dt.date(2026, 1, 5)


def trading_days(n):
    out, d = [], D0
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d += dt.timedelta(days=1)
    return out


def flat_bars(n_days, tickers, price=2.0, vol=100_000):
    return [{t: (price, price, price, vol) for t in tickers} for _ in range(n_days)]


# ---------------------------------------------------------------- panel / events
def test_symbol_filter_excludes_warrants_units_rights():
    assert P.symbol_ok("ABC") and P.symbol_ok("ABCDE")
    for bad in ("ABCDW", "ABCDU", "ABCDR", "BRK.B", "abc", "ABCDEF", ""):
        assert not P.symbol_ok(bad)


def test_detects_close_and_intraday_spikes_but_not_split_days():
    days = trading_days(30)
    bars = flat_bars(30, ["AAA", "BBB", "CCC", "DDDDW"])
    bars[25]["AAA"] = (2.1, 6.0, 5.0, 9e6)      # close +150%
    bars[25]["BBB"] = (2.1, 4.5, 2.2, 5e6)      # intraday only +125%
    bars[25]["CCC"] = (20.0, 21.0, 20.0, 1e5)   # 1:10 reverse split executes today
    bars[25]["DDDDW"] = (2.0, 9.0, 9.0, 1e5)    # warrant ignored
    splits = [{"ticker": "CCC", "execution_date": days[25].isoformat(), "split_from": 10, "split_to": 1}]
    panel = P.build_panel(days, bars, splits)
    events, hit = P.detect_events(panel)
    got = {e["ticker"]: e for e in events}
    assert set(got) == {"AAA", "BBB"}
    assert got["AAA"]["close_spike"] and not got["AAA"]["intraday_only"]
    assert got["BBB"]["intraday_only"]
    assert got["AAA"]["ret_close"] == pytest.approx(1.5)


def test_requires_previous_trading_day_bar():
    days = trading_days(5)
    bars = flat_bars(5, ["AAA"])
    del bars[2]["AAA"]
    bars[3]["AAA"] = (2, 9, 9, 1e6)  # no close on day 2 -> no comparison
    events, _ = P.detect_events(P.build_panel(days, bars, []))
    assert events == []


def test_cluster_first_flag():
    days = trading_days(40)
    bars = flat_bars(40, ["AAA"])
    bars[10]["AAA"] = (2, 5, 5, 1e6)
    bars[11]["AAA"] = (5, 12, 12, 1e6)
    bars[30]["AAA"] = (12, 30, 30, 1e6)
    events, _ = P.detect_events(P.build_panel(days, bars, []))
    assert [e["cluster_first"] for e in events] == [True, False, True]


def test_features_use_only_prior_information_and_adjust_splits():
    days = trading_days(60)
    bars = flat_bars(60, ["AAA"], price=1.0)
    # 1:10 reverse split on day 40: raw price jumps 1 -> 10 but that is not a return
    for i in range(40, 60):
        bars[i]["AAA"] = (10.0, 10.0, 10.0, 10_000)
    bars[55]["AAA"] = (10, 25, 25, 2e6)
    splits = [{"ticker": "AAA", "execution_date": days[40].isoformat(), "split_from": 10, "split_to": 1}]
    panel = P.build_panel(days, bars, splits)
    events, _ = P.detect_events(panel)
    assert [e["i"] for e in events] == [55]
    f = P.price_features(panel, 55, events[0]["k"])
    assert f["ret_20d"] == pytest.approx(0.0)        # split-adjusted, not +900%
    assert f["reverse_split_120d"] is True
    assert f["price_lt_1"] is False and f["price_1_to_5"] is False


def test_outcomes_split_adjusted_and_absent_is_none():
    days = trading_days(40)
    bars = flat_bars(40, ["AAA"], price=1.0)
    bars[10]["AAA"] = (1, 3, 3, 1e6)                 # spike close 3 (prev 1)
    for i in range(11, 40):
        bars[i]["AAA"] = (1.5, 1.5, 1.5, 1e5)       # gives back half the gain
    bars[13]["AAA"] = (15, 15, 15, 1e5)              # 1:10 reverse split on day 13
    for i in range(14, 40):
        bars[i]["AAA"] = (15, 15, 15, 1e5)
    del bars[30]["AAA"]                               # halted on T+20
    splits = [{"ticker": "AAA", "execution_date": days[13].isoformat(), "split_from": 10, "split_to": 1}]
    panel = P.build_panel(days, bars, splits)
    events, _ = P.detect_events(panel)
    ev = next(e for e in events if e["i"] == 10)
    out = P.outcomes(panel, 10, ev["k"])
    assert out["ret_t1"] == pytest.approx(-0.5)
    assert out["ret_t5"] == pytest.approx(-0.5)       # 15 / (3*10) - 1
    assert out["gain_kept_t5"] == pytest.approx(0.25)
    assert out["ret_t20"] is None


def test_controls_never_include_spikes_and_are_seeded():
    days = trading_days(30)
    tickers = ["B" + chr(65 + n // 26) + chr(65 + n % 26) for n in range(60)]
    bars = flat_bars(30, tickers)
    bars[20][tickers[0]] = (2, 6, 6, 1e6)
    panel = P.build_panel(days, bars, [])
    events, hit = P.detect_events(panel)
    a, _ = P.sample_controls(panel, events, hit, per_event=5, seed=3)
    b, _ = P.sample_controls(panel, events, hit, per_event=5, seed=3)
    assert a == b
    assert {c["kind"] for c in a} == {"random", "matched"}
    assert all(c["ticker"] != tickers[0] for c in a)


# ---------------------------------------------------------------- report
def test_wilson_bounds_and_lift_status():
    lo, hi = wilson(5, 10)
    assert 0.2 < lo < 0.5 < hi < 0.8
    events = [{"x": True}] * 40 + [{"x": False}] * 10
    controls = [{"x": True}] * 10 + [{"x": False}] * 40
    row = lift_table(events, controls, ["x"])[0]
    assert row["lift"] == pytest.approx(4.0) and row["status"] == "OK"
    small = lift_table(events[:5], controls[:5], ["x"])[0]
    assert small["status"].startswith("DATA_HOLD")
    missing = lift_table(events + [{"x": None}] * 20, controls, ["x"])[0]
    assert missing["status"] == "DATA_HOLD:MISSING_GT_20PCT"


def test_outcome_summary_shares():
    ev = [{"ret_t1": -0.5, "gain_kept_t1": 0.25}, {"ret_t1": 0.1, "gain_kept_t1": 1.1}, {"ret_t1": None, "gain_kept_t1": None}]
    s = outcome_summary(ev, horizons=(1,))[0]
    assert s["n"] == 2 and s["absent_or_beyond_panel"] == 1
    assert s["share_below_spike_close"] == 0.5 and s["share_lost_half_gain"] == 0.5


# ---------------------------------------------------------------- SEC context
class FakeSec:
    def __init__(self, filings, facts=None, texts=None):
        self._f, self._facts, self._texts = filings, facts or {}, texts or {}

    def exchange_tickers(self):
        return [{"ticker": "AAA", "cik": 123}]

    def submissions(self, cik):
        keys = ["form", "filingDate", "accessionNumber", "primaryDocument", "items"]
        return {"filings": {"recent": {k: [f.get(k) for f in self._f] for k in keys}}}

    def submission_text(self, path):
        return self._texts.get(path, "")

    def companyfacts(self, cik):
        return self._facts


def test_sec_features_point_in_time_and_ssm_rules():
    days = trading_days(30)
    bars = flat_bars(30, ["AAA"], price=0.5)
    bars[25]["AAA"] = (0.5, 2, 2, 1e7)
    panel = P.build_panel(days, bars, [])
    d0, d1 = days[25], days[24]
    filings = [
        {"form": "8-K", "filingDate": d1.isoformat(), "accessionNumber": "0000000000-26-000001",
         "primaryDocument": "a.htm", "items": "1.01,9.01"},
        {"form": "424B5", "filingDate": (d0 - dt.timedelta(days=30)).isoformat()},
        {"form": "S-3", "filingDate": (d0 + dt.timedelta(days=1)).isoformat()},   # after the move: ignored
        {"form": "SC 13D", "filingDate": (d0 - dt.timedelta(days=200)).isoformat()},
    ]
    text = ("On the date hereof the Company entered into an Agreement and Plan of Merger. "
            "Each share will be converted into the right to receive $3.00 in cash.")
    facts = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"val": 10_000_000, "end": "2025-09-30", "filed": "2025-11-10"},
        {"val": 99_000_000, "end": "2026-03-31", "filed": "2026-05-10"},   # filed after T-1: ignored
    ]}}}}}
    sec = FakeSec(filings, facts, {"edgar/data/123/000000000026000001/a.htm": text})
    row = {"i": 25, "k": 0, "ticker": "AAA"}
    out = sec_features(sec, {"AAA": 123}, panel, row)
    assert out["sec_status"] == "OK"
    assert out["catalyst_filing"] is True and out["catalyst_items"] == "1.01;9.01"
    assert out["dilution_supply_90d"] is True
    assert out["ownership_13d_90d"] is False
    assert out["market_cap_t1"] == pytest.approx(5_000_000)
    assert out["microcap_lt_50m"] is True
    assert out["ssm_event_label"].startswith("MERGER")


def test_unmapped_ticker_stays_none():
    days = trading_days(5)
    panel = P.build_panel(days, flat_bars(5, ["ZZZ"]), [])
    out = sec_features(FakeSec([]), {}, panel, {"i": 3, "k": 0, "ticker": "ZZZ"})
    assert out["sec_status"] == "UNMAPPED" and out["dilution_supply_90d"] is None


def test_shares_as_of_uses_filed_date():
    facts = {"facts": {"dei": {"EntityCommonStockSharesOutstanding": {"units": {"shares": [
        {"val": 1, "end": "2026-01-01", "filed": "2026-02-01"}]}}}}}
    assert shares_as_of(facts, dt.date(2026, 1, 31)) is None
    assert shares_as_of(facts, dt.date(2026, 2, 1))["shares"] == 1


# ---------------------------------------------------------------- Massive client
class Resp:
    def __init__(self, status, payload):
        self.status_code, self._p = status, payload

    def json(self):
        return self._p


class FakeSession:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []

    def get(self, url, params=None, timeout=None, headers=None):
        self.calls.append((url, dict(params or {}), headers))
        return self.responses.pop(0)


def test_client_spacing_429_backoff_and_cache(tmp_path):
    sleeps, now = [], [0.0]
    payload = {"status": "OK", "adjusted": False, "resultsCount": 1,
               "results": [{"T": "AAA", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
    session = FakeSession([Resp(429, {}), Resp(200, payload), Resp(200, payload)])
    c = MassiveClient(api_key="k", cache_dir=tmp_path, session=session, sleep=sleeps.append, clock=lambda: now[0])
    day = dt.date(2026, 1, 5)
    assert c.grouped_daily(day, today=dt.date(2026, 2, 1))["resultsCount"] == 1
    assert sleeps[0] == 65.0 and any(abs(s - 13.0) < 1e-9 for s in sleeps)
    assert session.calls[0][1]["adjusted"] == "false"
    assert "Bearer k" in session.calls[0][2]["Authorization"]
    # second read comes from cache: no new request
    c.grouped_daily(day, today=dt.date(2026, 2, 1))
    assert len(session.calls) == 2
    # a too-recent day is never cached
    c.grouped_daily(dt.date(2026, 1, 31), today=dt.date(2026, 2, 1))
    assert not (tmp_path / "grouped" / "2026-01-31.json.gz").exists()


def test_client_rejects_adjusted_and_missing_key(tmp_path, monkeypatch):
    monkeypatch.delenv("MASSIVE_API_KEY", raising=False)
    with pytest.raises(MassiveError):
        MassiveClient(cache_dir=tmp_path)
    session = FakeSession([Resp(200, {"status": "OK", "adjusted": True, "results": []})])
    c = MassiveClient(api_key="k", cache_dir=tmp_path, session=session, sleep=lambda s: None)
    with pytest.raises(MassiveError):
        c.grouped_daily(dt.date(2026, 1, 5), today=dt.date(2026, 2, 1))


# ---------------------------------------------------------------- end to end (offline)
def test_build_end_to_end_offline(tmp_path):
    days = trading_days(60)
    tickers = ["A" + chr(65 + n // 26) + chr(65 + n % 26) for n in range(80)]
    bars = flat_bars(60, tickers, price=0.8, vol=50_000)
    for n in range(40):
        i = 30 + n % 25
        bars[i][tickers[n]] = (0.8, 2.5, 2.0, 5e6)
        for j in range(i + 1, 60):
            bars[j][tickers[n]] = (1.0, 1.0, 1.0, 5e5)
    cache = tmp_path / "cache"
    (cache / "grouped").mkdir(parents=True)
    for d, b in zip(days, bars):
        results = [{"T": t, "o": o, "h": h, "c": c, "v": v} for t, (o, h, c, v) in b.items()]
        with gzip.open(cache / "grouped" / f"{d.isoformat()}.json.gz", "wt") as fh:
            json.dump({"status": "OK", "adjusted": False, "resultsCount": len(results), "results": results}, fh)
    manifest = {"start": days[0].isoformat(), "end": days[-1].isoformat(),
                "trading_days": [d.isoformat() for d in days], "failed_days": [], "splits": []}
    q = build(manifest, cache, tmp_path / "out", controls_per_event=3)
    assert q["events"] == 40 and q["status"] == "DATA_HOLD" and "SHORT_HISTORY_LT_250_DAYS" in q["holds"]
    assert q["safe_to_act"] is False
    text = (tmp_path / "out" / "latest.md").read_text()
    assert "Feature lift vs random controls" in text and "volume_surge_t1" in text
    header = (tmp_path / "out" / "events.csv").read_text().splitlines()[0]
    assert "prev_close" not in header and "close" not in header.split(",")   # prices stripped by default


def test_volume_surge_requires_twenty_valid_prior_sessions():
    days = trading_days(25)
    bars = flat_bars(25, ["AAA"], price=1.0, vol=100_000)
    bars[0]["AAA"] = (1.0, 1.0, 1.0, None)
    bars[20]["AAA"] = (1.0, 1.0, 1.0, 400_000)  # T-1
    panel = P.build_panel(days, bars, [])
    assert P.price_features(panel, 21, 0)["volume_surge_t1"] is None

    bars[0]["AAA"] = (1.0, 1.0, 1.0, 100_000)
    panel = P.build_panel(days, bars, [])
    assert P.price_features(panel, 21, 0)["volume_surge_t1"] is True


def test_prior_spike_requires_full_250_session_negative_lookback():
    days = trading_days(300)
    bars = flat_bars(300, ["AAA"], price=1.0)
    panel = P.build_panel(days, bars, [])
    assert P.price_features(panel, 100, 0)["prior_spike_250d"] is None
    assert P.price_features(panel, 251, 0)["prior_spike_250d"] is False

    bars[50]["AAA"] = (1.0, 2.0, 1.0, 100_000)  # intraday +100% counts as a prior spike
    panel = P.build_panel(days, bars, [])
    assert P.price_features(panel, 100, 0)["prior_spike_250d"] is True


def test_sec_unreadable_catalyst_is_unverified_not_a_miss():
    days = trading_days(10)
    bars = flat_bars(10, ["AAA"], price=1.0)
    panel = P.build_panel(days, bars, [])
    filing_day = days[8]
    sec = FakeSec([{
        "form": "8-K", "filingDate": filing_day.isoformat(),
        "accessionNumber": "", "primaryDocument": "", "items": "1.01",
    }])
    out = sec_features(sec, {"AAA": 123}, panel, {"i": 9, "k": 0, "ticker": "AAA"})
    assert out["sec_status"] == "OK"
    assert out["catalyst_docs_status"] == "UNVERIFIED"
    assert out["catalyst_docs_read"] == 0
    assert out["ssm_material_event"] is None


def test_sec_coverage_excludes_unverified_docs_from_miss_denominator():
    events = [
        {"sec_status": "OK", "catalyst_filing": True, "catalyst_docs_status": "UNVERIFIED",
         "ssm_material_event": None, "ssm_event_label": ""},
        {"sec_status": "OK", "catalyst_filing": False, "ssm_material_event": False},
        {"sec_status": "OK", "catalyst_filing": True, "catalyst_docs_status": "VERIFIED",
         "ssm_material_event": True, "ssm_event_label": "MERGER_CASH"},
    ]
    out = ssm_coverage(events)
    assert out["ssm_coverage_evaluable_events"] == 2
    assert out["ssm_coverage_unverified_events"] == 1
    assert out["ssm_material_event_share"] == pytest.approx(0.5)


def test_grouped_daily_rejects_missing_raw_bar_fields(tmp_path):
    payload = {"status": "OK", "adjusted": False, "resultsCount": 1,
               "results": [{"T": "AAA", "o": 1, "h": 1, "c": 1, "v": 1}]}
    client = MassiveClient(api_key="k", cache_dir=tmp_path, session=FakeSession([Resp(200, payload)]),
                           sleep=lambda _: None)
    with pytest.raises(MassiveError, match="T,o,h,l,c,v"):
        client.grouped_daily(dt.date(2026, 1, 5), today=dt.date(2026, 2, 1))


def test_splits_response_contract_is_checked(tmp_path):
    payload = {"status": "OK", "results": [{
        "ticker": "AAA", "execution_date": "2026-01-05", "split_from": 10, "split_to": 1,
    }]}
    client = MassiveClient(api_key="k", cache_dir=tmp_path, session=FakeSession([Resp(200, payload)]),
                           sleep=lambda _: None)
    rows = client.splits(dt.date(2026, 1, 1), dt.date(2026, 1, 31))
    assert rows[0]["split_from"] == 10
    assert client.contracts["splits_metadata"] is True
    assert client.contracts["split_rows"] is True


def test_massive_bearer_auth_falls_back_to_query_key(tmp_path):
    payload = {"status": "OK", "adjusted": False, "resultsCount": 1,
               "results": [{"T": "AAA", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
    session = FakeSession([Resp(401, {}), Resp(200, payload)])
    client = MassiveClient(api_key="secret", cache_dir=tmp_path, session=session, sleep=lambda _: None)
    client.grouped_daily(dt.date(2026, 1, 5), today=dt.date(2026, 2, 1))
    assert session.calls[0][2].get("Authorization") == "Bearer secret"
    assert session.calls[1][1]["apiKey"] == "secret"
    assert "Authorization" not in session.calls[1][2]



def test_cached_grouped_daily_payload_is_revalidated_and_marks_contracts(tmp_path):
    day = dt.date(2026, 1, 5)
    payload = {"status": "OK", "adjusted": False, "resultsCount": 1,
               "results": [{"T": "AAA", "o": 1, "h": 1, "l": 1, "c": 1, "v": 1}]}
    path = tmp_path / "grouped" / f"{day.isoformat()}.json.gz"
    path.parent.mkdir(parents=True)
    with gzip.open(path, "wt", encoding="utf8") as fh:
        json.dump(payload, fh)
    client = MassiveClient(api_key="k", cache_dir=tmp_path, session=FakeSession([]))
    client.grouped_daily(day, today=dt.date(2026, 2, 1))
    assert client.contracts["grouped_daily_metadata"] is True
    assert client.contracts["grouped_daily_rows"] is True
    assert client.request_count == 0


def test_build_panel_rejects_malformed_split_rows():
    days = trading_days(5)
    bars = flat_bars(5, ["AAA"])
    with pytest.raises(ValueError, match="split rows"):
        P.build_panel(days, bars, [{"ticker": "AAA", "execution_date": days[2].isoformat(),
                                    "split_from": 0, "split_to": 1}])


def test_zero_control_feature_rate_is_data_hold():
    events = [{"x": True}] * 40
    controls = [{"x": False}] * 40
    row = lift_table(events, controls, ["x"])[0]
    assert row["lift"] is None
    assert row["status"] == "DATA_HOLD:ZERO_CONTROL_RATE"
