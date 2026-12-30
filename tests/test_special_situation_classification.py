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
