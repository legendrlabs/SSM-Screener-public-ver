from datetime import date

import pytest

from ssm.event_rules import MERGER_KINDS
from ssm.events import review_material_events
from ssm.pipeline import load_json


class ProxyFilings:
    def __init__(self, proxy, agreement=None):
        self.proxy = proxy
        self.agreement = agreement

    def submission_text(self, filename):
        return self.agreement if filename.endswith("agreement.htm") else self.proxy

    def submissions(self, cik):
        if self.agreement is None:
            return {}
        return {"filings": {"recent": {
            "form": ["8-K"], "filingDate": [date.today().isoformat()],
            "accessionNumber": ["agreement"], "primaryDocument": ["agreement.htm"],
            "items": ["1.01"],
        }}}


def review_proxy(text, form="DEF 14A", agreement=None):
    proxy = {"cik": "1", "form": form, "accession": "proxy",
             "filed": date.today().isoformat(), "filename": "proxy.htm"}
    return review_material_events(ProxyFilings(text, agreement), "1", proxy,
                                  load_json("config/default.json"))


ROUTINE_PROXY = (
    "Annual meeting proposals: elect directors; ratify the independent auditor; "
    "adjourn the meeting if necessary. Our insider trading policy covers periods "
    "when we are considering a business combination. Any future business combination "
    "may be subject to shareholder approval. The annual meeting is not a meeting "
    "to approve the proposed business combination. The sponsor owns private placement units."
)


@pytest.mark.parametrize("form", ["DEF 14A", "PRE 14A"])
def test_routine_proxy_does_not_report_merger_or_closing_terms(form):
    selected, _, warnings = review_proxy(ROUTINE_PROXY, form)
    assert not warnings
    assert selected["event_type"] not in MERGER_KINDS
    assert "closing_conditions" not in selected["terms"]


def test_merger_vote_proxy_still_reports_a_merger():
    selected, _, _ = review_proxy(
        "Proposal 1: To adopt the Agreement and Plan of Merger at the special meeting."
    )
    assert selected["event_type"] in MERGER_KINDS
    assert selected["event_status"] == "PRELIMINARY"


def test_signed_agreement_in_proxy_is_supported():
    selected, _, _ = review_proxy("On Monday, the Company entered into a merger agreement.")
    assert selected["event_type"] in MERGER_KINDS
    assert selected["event_status"] == "SIGNED"


def test_routine_proxy_preserves_separate_issuer_agreement():
    selected, reviewed, _ = review_proxy(
        ROUTINE_PROXY, agreement="Item 1.01 The Company entered into a merger agreement."
    )
    assert selected["accession"] == "agreement"
    assert selected["event_status"] == "SIGNED"
    assert next(row for row in reviewed if row["accession"] == "proxy")["event_type"] not in MERGER_KINDS


@pytest.mark.parametrize(("description", "conditions"), [
    ("The planned cash tender offer is described below. The investors would offer to acquire up to approximately 29.4 million shares of common stock, par value $0.01 per share, at $0.85 per share in cash.",
     {"tender_max_shares": 29_400_000}),
    ("The cash tender offer at $0.85 per share will accept tendered shares on a pro rata basis.",
     {"tender_proration": True}),
    ("The cash tender offer at $0.85 per share is conditioned upon completion of the merger.",
     {"tender_requires_merger_completion": True}),
    ("The cash tender offer at $0.85 per share will purchase a portion of the outstanding shares.",
     {}),
])
def test_tender_with_limited_entitlement_has_no_gross_spread(description, conditions):
    from ssm.gates import evaluate_gates
    from ssm.ma_discovery import extract_terms
    from ssm.ma_review import offer_spread_gate
    from ssm.models import Candidate
    from ssm.report import _terms

    terms = extract_terms(description, "SC TO-C")
    terms["ma_role"] = "TARGET"
    assert terms["cash_per_share_status"] != "FIXED"
    assert terms["cash_per_share_usd"] is None
    assert terms["tender_price_per_accepted_share_usd"] == 0.85
    assert {k: terms[k] for k in conditions} == conditions
    assert ("tender_max_shares" in terms) == ("tender_max_shares" in conditions)
    assert offer_spread_gate(terms, 0.49, event_type="M_AND_A_DISCOVERY")[::2] == ("DATA_HOLD", None)
    candidate = Candidate(ticker="TEST", name="Test Corp", cik="1", exchange="Nasdaq",
                          security_type="COMMON_EQUITY", event_type="M_AND_A_DISCOVERY",
                          event_terms=terms, price=0.49)
    assert evaluate_gates(candidate, {})[0] == "DATA_HOLD"
    assert "Cash at closing" not in _terms(candidate)


def test_cash_tender_for_all_outstanding_shares_keeps_fixed_terms():
    from ssm.ma_discovery import extract_terms

    terms = extract_terms(
        "The cash tender offer will purchase all outstanding shares at $0.85 per share.",
        "SC TO-T",
    )
    assert terms["cash_per_share_status"] == "FIXED"
    assert terms["cash_per_share_usd"] == 0.85
    assert "tender_max_shares" not in terms


def test_linked_partial_tender_cannot_keep_an_existing_target_pass(tmp_path, monkeypatch):
    from ssm import pipeline
    from ssm.models import Candidate

    ticker = {"ticker": "TEST", "cik": "1", "name": "Test Holdings Inc", "exchange": "Nasdaq"}
    filing = {"cik": "1", "form": "SC TO-C", "filed": "2026-12-29",
              "accession": "example", "filename": "example.htm"}

    class Sec:
        last_discovery_mode = "atom"

        def exchange_tickers(self):
            return [ticker]

        def recent_filings(self, days, forms):
            return [filing]

        def enrich_filing(self, cik, raw):
            return raw

    existing = Candidate(**ticker, event_type="MERGER_CASH", event_review_complete=True,
                         event_terms={"gross_cash_spread_pct": 73.47}, gate_status="PASS")
    linked = Candidate(**ticker, event_terms={"limited_tender_review_required": True})
    monkeypatch.setattr(pipeline, "SecClient", Sec)
    monkeypatch.setattr(pipeline, "resolve_security", lambda *args: {**ticker, "security_type": "COMMON_EQUITY"})
    monkeypatch.setattr(pipeline, "market_snapshots", lambda *args: {})
    monkeypatch.setattr(pipeline, "build_candidate", lambda *args: existing)
    monkeypatch.setattr(pipeline, "discover", lambda *args: linked)
    monkeypatch.setattr(pipeline, "_review_target_completion", lambda *args: False)
    rows, _ = pipeline.scan(2, "config/default.json", str(tmp_path / "watch"), str(tmp_path / "overrides"))
    assert rows == [existing]
    assert existing.gate_status == existing.bucket == "DATA_HOLD"
    assert "gross_cash_spread_pct" not in existing.event_terms


@pytest.mark.parametrize("wording", [
    "The investor sent a letter proposing to acquire 100% of the outstanding common stock "
    "at a purchase price of $1.50 per share.",
    "The investor sent its offer to acquire 100% of the outstanding common stock "
    "for $1.50 per share in cash.",
])
def test_ownership_proposal_active_wording_is_never_fixed_cash(wording):
    from ssm.ma_discovery import extract_terms

    terms = extract_terms(wording, "SCHEDULE 13D/A")
    assert terms["deal_status"] == "PRELIMINARY"
    assert terms["proposed_price_per_share_usd"] == 1.50
    assert terms["cash_per_share_usd"] is None
    assert terms["cash_per_share_status"] == "PROPOSED_NONBINDING"


def test_preexisting_delta_checkpoint_recovers_proposal_and_preserves_issuer_event(tmp_path, monkeypatch):
    from datetime import datetime, timezone
    import json
    from ssm import pipeline
    from ssm.models import Candidate
    from ssm.report import write_outputs

    today = date.today().isoformat()
    ticker = {"ticker": "TEST", "cik": "1", "name": "Test Holdings Inc", "exchange": "Nasdaq"}
    accession = "0000000001-26-000001"
    issuer_filing = {"cik": "1", "form": "8-K", "filed": today,
                     "accession": "issuer-event", "filename": "issuer.htm", "items": "8.01"}

    class Sec:
        last_discovery_mode = "atom"

        def exchange_tickers(self):
            return [ticker]

        def recent_filings(self, days, forms):
            return [issuer_filing]

        def enrich_filing(self, cik, filing):
            return filing

        def submissions(self, cik):
            return {"filings": {"recent": {
                "form": ["SCHEDULE 13D/A"], "filingDate": [today],
                "accessionNumber": [accession], "primaryDocument": ["primary_doc.xml"],
            }}}

        def submission_text(self, filename):
            return ("<issuerCik>1</issuerCik><issuerName>Test Holdings Inc</issuerName>"
                    "<reportingPersonName>Investor LLC</reportingPersonName>"
                    "The investor sent a letter proposing to acquire 100% of the outstanding common "
                    "stock at a purchase price of $1.50 per share.")

        def filing_documents(self, *args):
            return []

    monkeypatch.setattr(pipeline, "SecClient", Sec)
    monkeypatch.setattr(pipeline, "resolve_security", lambda *args: {**ticker, "security_type": "COMMON_EQUITY"})
    monkeypatch.setattr(pipeline, "market_snapshots", lambda *args: {})
    monkeypatch.setattr(pipeline, "build_candidate", lambda *args: Candidate(
        **ticker, event_type="ASSET_SALE_ACQUISITION", latest_event_date=today,
        latest_event_accession=issuer_filing["accession"], gate_status="DATA_HOLD",
    ))
    monkeypatch.setenv("GITHUB_RUN_ID", "new")
    checkpoint = tmp_path / "seen.json"
    checkpoint.write_text(json.dumps({
        "schema_version": 1, "ma_discovery_version": 1, "ownership_discovery_version": 1,
        "entries": {}, "run_id": "prior", "last_full_lookback_days": 7,
        "last_full_completed_at_utc": datetime.now(timezone.utc).isoformat(),
    }))
    args = (2, "config/default.json", str(tmp_path / "watch"), str(tmp_path / "overrides"), str(checkpoint))
    rows, cfg = pipeline.scan(*args)
    assert rows[0].event_type == "ASSET_SALE_ACQUISITION"
    proposal = rows[0].event_terms["active_ownership_proposals"][0]
    assert proposal["filed"] == today and proposal["accession"] == accession
    assert proposal["sources"][0].startswith("https://www.sec.gov/Archives/")
    assert proposal["proposed_price_per_share_usd"] == 1.50
    checkpoint.write_text(json.dumps(cfg["_seen_filings"]))
    rows, cfg = pipeline.scan(*args)
    assert rows == []
    write_outputs(rows, cfg, tmp_path / "out")
    report = (tmp_path / "out/latest.md").read_text()
    assert f"{today} / {accession}" in report
    assert "DATA_HOLD" in report

    withdrawn = {"cik": "1", "form": "SCHEDULE 13D/A", "filed": today,
                 "accession": "0000000001-26-000002", "filename": "withdrawal.xml"}
    monkeypatch.setattr(Sec, "recent_filings", lambda *args: [withdrawn, issuer_filing])
    monkeypatch.setattr(Sec, "submission_text", lambda *args:
                        "<issuerCik>1</issuerCik><reportingPersonName>Investor LLC</reportingPersonName>"
                        "The reporting person has withdrawn its proposal.")
    rows, cfg = pipeline.scan(*args)
    assert not cfg["_active_ownership_proposals"]
    assert not any(c.event_terms.get("active_ownership_proposals") for c in rows)


@pytest.mark.parametrize("phrase", [
    "completed its previously announced acquisition of Sample Holdings Inc.",
    "completed the merger with Sample Holdings Inc.",
])
def test_acquirer_completion_is_reported_pending_target_reconciliation(phrase):
    from ssm.ma_discovery import discover, name_index

    target = {"ticker": "TEST", "name": "Sample Holdings Inc", "cik": "1", "exchange": "Nasdaq"}
    filing = {"cik": "2", "form": "8-K", "filed": "2026-12-28",
              "accession": "example", "filename": "example.htm"}
    linked = discover(None, filing, name_index({"TEST": target}), text=(
        f"On December 28, 2026, Buyer Corp {phrase} "
        "The transaction was pursuant to the Agreement and Plan of Merger."
    ))
    assert linked.ticker == "TEST"
    assert linked.event_status == "COMPLETION_REPORTED"
    assert linked.gate_status == "DATA_HOLD"


@pytest.mark.parametrize("statement", [
    "On December 28, Buyer Corp completed the acquisition of Independent Holdings Inc.",
    "On March 1, 2021, Buyer Corp completed the acquisition of Sample Holdings Inc.",
    "Buyer Corp expected to have completed the merger with Sample Holdings Inc. by December.",
    "Buyer Corp would have completed the merger with Sample Holdings Inc. if approved.",
])
def test_completion_language_is_bound_to_current_target(statement):
    from ssm.ma_discovery import extract_terms

    text = ("Buyer Corp entered into a merger agreement to acquire Sample Holdings Inc. "
            + statement)
    terms = extract_terms(text, "8-K", target_name="Sample Holdings Inc", filed="2026-12-28")
    assert terms["deal_status"] == "SIGNED"


def test_issuer_common_conversion_reconciles_buyer_completion_but_awards_do_not(monkeypatch):
    from ssm import pipeline
    from ssm.models import Candidate

    closing = ("Sample Holdings Inc., a state corporation (“Sample”), filed this report. "
               "At the effective time, each share of Sample common stock outstanding "
               "converted into the right to receive cash and, if applicable, fractional cash.")
    awards = ("Sample Holdings Inc., a state corporation (“Sample”), filed this report. "
              "Each option to purchase a share of Sample common stock was canceled "
              "and converted into the right to receive cash.")
    monkeypatch.setattr(pipeline, "_watch_filing", lambda *args: {"form": "8-K"})
    selected = {"event_type": "MERGER_CASH_STOCK", "event_status": "SIGNED",
                "filed": "2026-12-28", "form": "8-K", "accession": "issuer", "terms": {}}
    monkeypatch.setattr(pipeline, "review_material_events", lambda *args:
                        ({**selected, "combined_text": awards}, [], []))
    candidate = Candidate(ticker="TEST", cik="1", name="Sample Holdings Inc",
                          latest_event_date="2026-12-28", event_type="M_AND_A_DISCOVERY",
                          event_status="COMPLETION_REPORTED",
                          event_terms={"target_completion_review_required": True})
    assert not pipeline._review_target_completion(None, candidate, {})
    assert candidate.gate_status == "DATA_HOLD"
    monkeypatch.setattr(pipeline, "review_material_events", lambda *args:
                        ({**selected, "combined_text": closing}, [], []))
    assert pipeline._review_target_completion(None, candidate, {})
    assert candidate.event_terms["target_common_conversion_verified"] is True
    assert "target_completion_review_required" not in candidate.event_terms
    assert candidate.event_status == "COMPLETED"
    assert candidate.gate_status == "EXCLUDED"
@pytest.mark.parametrize(("wording", "stale"), [
    ("As a result, on October 13, 2026, holders redeemed 3,344,937 public shares.", True),
    ("Ownership may not reflect redemptions made in connection with the extraordinary general meeting "
     "held on October 13, 2026.", True),
    ("Holders may redeem public shares at the October 13, 2026 meeting.", False),
    ("On October 3, 2026, holders redeemed 3,344,937 public shares.", False),
    ("On October 13, 2026, the Company redeemed its senior notes for cash.", False),
])
def test_spac_share_baseline_requires_post_redemption_reconciliation(wording, stale):
    from ssm.gates import evaluate_gates
    from ssm.models import Candidate, Dilution
    from ssm.spac_review import apply_spac_redemption_review

    candidate = Candidate(ticker="TEST", name="Test Inc", cik="1", exchange="Nasdaq",
                          event_type="MERGER_UNVERIFIED", event_proof=1, price=10.83,
                          price_as_of="2026-12-29", common_shares_as_of="2026-10-09",
                          dilution=Dilution(common_shares=10_134_518, confidence="high"))
    financial = "The Company is a blank check company formed to effect an initial business combination."
    events = [{"filed": "2026-12-29", "combined_text": wording,
               "sources": ["https://www.sec.gov/Archives/test.htm"]}]
    cfg = load_json("config/default.json")
    apply_spac_redemption_review(candidate, events, financial, cfg, today=date(2026, 12, 29))
    assert bool(candidate.event_terms.get("common_share_baseline_stale")) is stale
    assert (candidate.basic_market_cap() is None) is stale
    assert "spac_redemption_price_per_share_usd" not in candidate.event_terms
    assert evaluate_gates(candidate, cfg)[0] == "DATA_HOLD"


def test_spac_dated_redemption_price_and_quote_allow_comparison_only_with_evidence():
    from ssm.models import Candidate
    from ssm.spac_review import apply_spac_redemption_review

    candidate = Candidate(ticker="TEST", price=10.80, price_as_of="2026-12-29")
    financial = "We are a special purpose acquisition company."
    event = {"filed": "2026-12-30",
             "combined_text": "As of December 29, 2026, the public share redemption price was $10.50 per share.",
             "sources": ["https://www.sec.gov/Archives/test.htm"]}
    cfg = load_json("config/default.json")
    apply_spac_redemption_review(candidate, [event], financial, cfg, today=date(2026, 12, 30))
    assert candidate.event_terms["spac_redemption_price_per_share_usd"] == 10.50
    assert candidate.event_terms["spac_redemption_value_as_of"] == "2026-12-29"
    assert candidate.event_terms["spac_redemption_premium_pct"] == pytest.approx((10.8 / 10.5 - 1) * 100)
    assert not candidate.event_terms.get("spac_redemption_review_required")


def test_corporate_share_buybacks_and_debt_redemption_do_not_trigger_spac_review():
    from ssm.models import Candidate, Dilution
    from ssm.spac_review import apply_spac_redemption_review

    candidate = Candidate(ticker="TEST", price=5, common_shares_as_of="2026-10-09",
                          dilution=Dilution(common_shares=2_000_000, confidence="high"))
    event = {"filed": "2026-12-30",
             "combined_text": "The Company repurchased 200,000 shares and redeemed all its senior notes."}
    apply_spac_redemption_review(candidate, [event], "", load_json("config/default.json"))
    assert candidate.event_terms == {}
    assert candidate.basic_market_cap() == 10_000_000


@pytest.mark.parametrize("month", ["April", "May", "June"])
def test_proxy_agreement_date_month_preserves_signed_lifecycle(month):
    selected, _, _ = review_proxy(
        f"On {month} 13, 2026, the Company entered into a merger agreement."
    )
    assert (selected["event_proof"], selected["event_status"]) == (2, "SIGNED")


def test_modal_may_does_not_confirm_merger_agreement():
    selected, _, _ = review_proxy(
        "The Company may enter into a merger agreement if the parties agree."
    )
    assert selected["event_status"] != "SIGNED"


@pytest.mark.parametrize(("prefix", "verb", "expected"), [
    ("On May 13, 2026, Buyer Corp", "completed", "COMPLETED"),
    ("On May 13, 2026, Buyer Corp may have", "completed", "ANNOUNCED"),
])
def test_may_date_and_modal_are_distinct_for_buyer_completion(prefix, verb, expected):
    from ssm.ma_discovery import extract_terms

    text = f"{prefix} {verb} the merger with Sample Holdings Inc. under the merger agreement."
    assert extract_terms(text, "8-K", target_name="Sample Holdings Inc",
                         filed="2026-05-13")["deal_status"] == expected


@pytest.mark.parametrize(("qualifier", "converted"), [
    ("", True), ("may be ", False),
])
def test_may_date_and_modal_are_distinct_for_common_conversion(qualifier, converted):
    from ssm.ma_review import completed_target_common_conversion

    assert completed_target_common_conversion(
        f"On May 13, 2026, each share of Sample Holdings common stock {qualifier}"
        "converted into the right to receive cash.", "Sample Holdings Inc",
    ) is converted


@pytest.mark.parametrize("wording", [
    "You will retain the right to vote upon the proposed business combination "
    "when it is submitted to the shareholders.",
    "Shareholders will have the right to vote on the proposed business combination at a future meeting.",
    "If a business combination is submitted to shareholders, you may vote on the proposed business combination.",
])
def test_extension_proxy_future_business_combination_vote_is_not_an_agenda(wording):
    selected, _, _ = review_proxy("Proposal 1 concerns the extension of the SPAC deadline. " + wording)
    assert selected["event_type"] not in MERGER_KINDS
    assert selected["event_proof"] == 0


def test_present_proxy_vote_is_a_merger_agenda_even_in_future_tense():
    selected, _, _ = review_proxy(
        "At this special meeting, shareholders will be asked to vote upon the proposed business combination."
    )
    assert selected["event_type"] in MERGER_KINDS
    assert selected["event_proof"] == 1


@pytest.mark.parametrize("wording", [
    "The reporting person may propose to purchase additional shares of common stock in the open market.",
    "The reporting person proposes to nominate two directors and may acquire additional shares of Common Stock.",
    "The reporting persons do not have any plans or proposals. They may acquire additional shares of Common Stock.",
    "The reporting person may propose to acquire all outstanding shares if the board is receptive.",
    "The filing does not constitute a non-binding proposal to acquire all outstanding common stock.",
])
def test_ownership_boilerplate_does_not_create_an_acquisition_proposal(wording):
    from ssm.ma_discovery import extract_terms

    assert extract_terms(wording, "SCHEDULE 13D/A") is None


def test_ownership_bid_uses_its_own_price_and_ignores_unrelated_older_offers():
    from ssm.ma_discovery import extract_terms

    terms = extract_terms(
        "The reporting person withdrew a prior offer of $4.00 per share. "
        "The reporting person sent a proposal to acquire all outstanding common stock at a price of $1.50 per share.",
        "SCHEDULE 13D/A",
    )
    assert terms["proposed_price_per_share_usd"] == 1.50
    assert terms["cash_per_share_usd"] is None


def test_ownership_offer_can_include_same_clause_conditions():
    from ssm.ma_discovery import extract_terms

    terms = extract_terms(
        "The investor made a proposal, subject to the terms described in its letter, to acquire "
        "all of the outstanding shares it does not already own for $1.25 per share in cash.",
        "SCHEDULE 13D/A",
    )
    assert terms["proposed_price_per_share_usd"] == 1.25
    assert terms["cash_per_share_usd"] is None


@pytest.mark.parametrize(("wording", "terms_key", "maximum"), [
    ("The cash tender offer seeks up to $50 million of its common stock at $12.00 per share.",
     "tender_max_cash_usd", 50_000_000),
    ("The cash tender offer for 51% of the outstanding shares will pay $12.00 per share.",
     "tender_pct_outstanding", 51.0),
])
def test_tender_dollar_and_percentage_caps_are_not_fixed_cash(wording, terms_key, maximum):
    from ssm.ma_discovery import extract_terms
    from ssm.ma_review import offer_spread_gate

    terms = extract_terms(wording, "SC TO-T")
    assert terms[terms_key] == maximum
    assert "tender_max_shares" not in terms
    assert terms["cash_per_share_status"] == "CONDITIONAL_TENDER"
    assert terms["cash_per_share_usd"] is None
    assert terms["tender_price_per_accepted_share_usd"] == 12.0
    assert offer_spread_gate({**terms, "ma_role": "TARGET"}, 10, event_type="M_AND_A_DISCOVERY")[::2] == ("DATA_HOLD", None)


@pytest.mark.parametrize("quantity", ["all", "100% of the"])
def test_full_tender_with_minimum_tender_requirement_still_has_fixed_terms(quantity):
    from ssm.ma_discovery import extract_terms

    terms = extract_terms(
        f"The cash tender offer for {quantity} outstanding shares is $12.00 per share. "
        "The minimum tender condition requires 51% of the outstanding shares to be tendered.",
        "SC TO-T",
    )
    assert terms["cash_per_share_status"] == "FIXED"
    assert terms["cash_per_share_usd"] == 12.0
    assert "tender_pct_outstanding" not in terms
