import pytest

from ssm.events import _read_event_filing, select_event
from ssm.gates import evaluate_gates
from ssm.ma_discovery import extract_terms
from ssm.models import Candidate
from ssm.pipeline import load_json
from ssm.report import write_outputs

CFG = load_json("config/default.json")
TERMINATION = [
    "FullBeauty terminated the merger agreement on December 29, 2026.",
    "FullBeauty notified DXL that it was terminating the merger agreement.",
    "FullBeauty delivered a notice of termination of the merger agreement.",
]
VOTE = ("DXL stockholders did not approve the proposal to issue shares of DXL common stock "
        "as consideration in the proposed merger with FullBeauty.")


class Source:
    def __init__(self, body):
        self.body = body

    def submission_text(self, path):
        return self.body


def issuer_event(body, filed="2026-12-30", accession="latest"):
    return _read_event_filing(Source(body), "1", {
        "form": "8-K", "filename": f"{accession}.htm", "filed": filed, "accession": accession,
    })


def gate_for(event):
    return evaluate_gates(Candidate(ticker="TEST", event_type=event["event_type"],
                                   event_status=event["event_status"], event_terms=event["terms"]), CFG)[0]


@pytest.mark.parametrize("sentence", TERMINATION)
def test_explicit_merger_termination_in_issuer_and_discovery(sentence):
    event = issuer_event(sentence)
    assert event["event_status"] == "TERMINATED"
    assert gate_for(event) == "EXCLUDED"
    assert extract_terms(sentence, "8-K")["deal_status"] == "TERMINATED"


def test_failed_issuance_vote_holds_until_explicit_termination():
    event = issuer_event(VOTE)
    assert event["event_status"] == "VOTE_FAILED"
    assert gate_for(event) == "DATA_HOLD"
    assert extract_terms(VOTE, "8-K")["deal_status"] == "VOTE_FAILED"
    assert issuer_event(VOTE + " " + TERMINATION[1])["event_status"] == "TERMINATED"


@pytest.mark.parametrize("text", [
    "FullBeauty may terminate the merger agreement.",
    "The merger agreement requires a termination fee.",
    "No notice of termination of the merger agreement was delivered.",
    "If FullBeauty terminated the merger agreement, a termination fee would apply.",
    "Neither party delivered a notice of termination of the merger agreement.",
])
def test_merger_termination_rights_fees_and_negation_are_not_actual(text):
    assert issuer_event(text)["event_status"] not in {"CANCELLED", "TERMINATED", "VOTE_FAILED"}
    assert extract_terms(text, "8-K")["deal_status"] == "ANNOUNCED"


def test_board_recommendation_or_rejection_is_not_a_shareholder_vote():
    text = "The board of directors rejected the merger proposal and recommended that stockholders vote against it."
    assert issuer_event(text)["event_status"] != "VOTE_FAILED"


@pytest.mark.parametrize(("ending", "status", "gate"), [
    (TERMINATION[1], "TERMINATED", "EXCLUDED"),
    (VOTE, "VOTE_FAILED", "DATA_HOLD"),
])
def test_later_disclosure_takes_precedence_over_old_signed(ending, status, gate):
    signed = issuer_event("DXL entered into a definitive merger agreement with FullBeauty.",
                          "2026-12-20", "signed")
    assert signed["event_status"] == "SIGNED"
    latest = select_event([issuer_event(ending), signed])
    assert latest["event_status"] == status
    assert gate_for(latest) == gate


def test_watch_additions_include_name_and_gate_reasons(tmp_path):
    rows = [
        Candidate(ticker="OLD", name="Existing Corp", gate_status="WATCH", bucket="C_SPECULATIVE"),
        Candidate(ticker="NEW", name="New Holdings Inc.", gate_status="WATCH", bucket="B_WATCH",
                  data_warnings=["Liquidity only qualifies for WATCH."]),
    ]
    write_outputs(rows, {**CFG, "_prior_watch_tickers": ["OLD"]}, tmp_path)
    result = (tmp_path / "latest.md").read_text()
    section = result.split("## New WATCH entries", 1)[1].split("\n## ", 1)[0]
    assert "NEW" in section and "New Holdings Inc." in section
    assert "Liquidity only qualifies for WATCH." in section
    assert "OLD" not in section


def test_delta_watch_checkpoint_preserves_unreviewed_members(tmp_path):
    import json

    rows = [
        Candidate(ticker="OLD", name="Existing Corp", gate_status="DATA_HOLD"),
        Candidate(ticker="NEW", name="New Holdings", gate_status="WATCH", bucket="B_WATCH",
                  event_summary="Definitive merger agreement signed."),
    ]
    write_outputs(rows, {**CFG, "_scan_scope": "INCREMENTAL_DELTA",
                         "_prior_watch_tickers": ["OLD", "UNSEEN"], "_seen_filings": {}}, tmp_path)
    saved = json.loads((tmp_path / "seen_filings.json").read_text())
    assert saved["watch_tickers"] == ["NEW", "UNSEEN"]
    quality = json.loads((tmp_path / "quality.json").read_text())
    assert quality["watch_additions"] == [
        {"ticker": "NEW", "name": "New Holdings", "reason": "Definitive merger agreement signed."}
    ]


def test_report_displays_watch_reasons_when_previous_baseline_is_unavailable(tmp_path):
    rows = [Candidate(ticker="DEMO", name="Demo Inc.", gate_status="WATCH", bucket="C_SPECULATIVE",
                      data_warnings=["Preliminary non-binding event."])]
    write_outputs(rows, CFG, tmp_path)
    section = (tmp_path / "latest.md").read_text().split("## New WATCH entries", 1)[1].split("\n## ", 1)[0]
    assert "Previous WATCH baseline unavailable" in section
    assert "Demo Inc." in section and "Preliminary non-binding event." in section


def test_full_report_compares_watch_using_verified_artifact_state(tmp_path, monkeypatch):
    import json
    from datetime import datetime, timezone
    from scripts import scan_checkpoint

    env = tmp_path / "github-env"
    env.touch()
    monkeypatch.setenv("GITHUB_ENV", str(env))
    monkeypatch.setenv("GH_TOKEN", "test-token")
    monkeypatch.setattr(scan_checkpoint, "find_checkpoint", lambda *args: (
        "123", {"completed_at_utc": datetime.now(timezone.utc).isoformat()}, {"watch_tickers": ["OLD"]},
    ))
    monkeypatch.setattr("sys.argv", ["scan_checkpoint", "--repo", "o/r", "--out", str(tmp_path),
                                     "--requested", "full"])
    scan_checkpoint.main()
    key, path = env.read_text().strip().split("=", 1)
    assert key == "SSM_PRIOR_WATCH_STATE"
    monkeypatch.setenv(key, path)
    rows = [Candidate(ticker="OLD", name="Old Inc.", gate_status="WATCH", bucket="B_WATCH"),
            Candidate(ticker="NEW", name="New Inc.", gate_status="WATCH", bucket="B_WATCH",
                      data_warnings=["Liquidity only qualifies for WATCH."])]
    write_outputs(rows, {**CFG, "_seen_filings": {}}, tmp_path / "report")
    report = json.loads((tmp_path / "report" / "quality.json").read_text())
    assert [x["ticker"] for x in report["watch_additions"]] == ["NEW"]


def test_termination_survives_a_later_generic_merger_reference():
    ending = issuer_event(TERMINATION[2], "2026-12-30", "terminate")
    background = issuer_event("See the merger agreement for other information.", "2026-12-31", "background")
    assert select_event([ending, background])["event_status"] == "TERMINATED"
