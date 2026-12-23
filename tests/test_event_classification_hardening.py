"""Ownership filings report securities trades, not issuer asset transactions.

Regression for the NRC Schedule 13D/A false positive: trust open-market
share sales described as "effected" were classified
ASSET_SALE_ACQUISITION / COMPLETED.
"""
import json
from pathlib import Path

import pytest

from ssm.event_rules import classify_event
from ssm.events import event_status, review_material_events

FIXTURES = Path(__file__).parent / "fixtures" / "ownership"
NRC = [
    ("nrc_20261106_13da_amend5.xml", "0001008886-26-000231", "2026-11-06"),
    ("nrc_20261124_13da_amend6.xml", "0001008886-26-000254", "2026-11-24"),
    ("nrc_20261221_13da_amend7.xml", "0001008886-26-000270", "2026-12-21"),
]


@pytest.mark.parametrize("name,accession,filed", NRC)
def test_nrc_ownership_body_is_not_asset_transaction(name, accession, filed):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) != "COMPLETED"
    assert proof < 3


class _Sec:
    def __init__(self, text):
        self._text = text

    def submissions(self, cik):
        return {"filings": {"recent": {"form": [], "filingDate": [],
                                       "accessionNumber": [], "primaryDocument": [],
                                       "items": []}}}

    def submission_text(self, filename):
        return self._text


@pytest.mark.parametrize("name,accession,filed", NRC)
def test_nrc_review_preserves_ownership_change(name, accession, filed):
    text = (FIXTURES / name).read_text(encoding="utf-8")
    filing = {"cik": "70487", "form": "SCHEDULE 13D/A", "filed": filed,
              "accession": accession,
              "filename": f"edgar/data/70487/{accession.replace('-', '')}/primary_doc.xml"}
    cfg = json.load(open("config/default.json"))
    selected, reviewed, warnings = review_material_events(_Sec(text), "70487", filing, cfg)
    assert not warnings
    assert selected["event_type"] == "OWNERSHIP_CHANGE"
    assert selected["event_status"] != "COMPLETED"
    assert selected["event_proof"] < 3
    # Party distinction is recorded: reporting persons trade issuer shares;
    # the issuer is not a party to an asset transaction here.
    assert selected["terms"]["transaction_subject"] == "SECURITIES"
    assert selected["terms"]["issuer_is_transaction_party"] is False


def test_securities_disposition_language_is_not_asset_evidence():
    text = ("The reporting persons have sole power to vote or direct the vote and "
            "sole power to dispose or direct the disposition of the shares of "
            "common stock beneficially owned. The following sales of common stock "
            "were effected in open market transactions. This statement relates to "
            "the acquisition of beneficial ownership.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"
    assert proof < 3


def test_asset_sale_signed_not_completed_without_closing_evidence():
    text = ("Item 1.01 The Company entered into an Asset Purchase Agreement to sell "
            "its oxygen rental business for $40 million in cash. The closing is "
            "subject to regulatory approval and is expected next quarter.")
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) == "SIGNED"


def test_asset_sale_completed_with_real_closing_evidence():
    text = ("Item 2.01 On December 1, 2026, the Company completed the sale of its "
            "oxygen rental business pursuant to the Asset Purchase Agreement for "
            "$40 million in cash. The disposition of the business assets closed "
            "on that date.")
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof >= 3
    assert event_status(text, label, proof) == "COMPLETED"


def test_asset_acquisition_completed_8k_201():
    text = ("Item 2.01 Completion of Acquisition or Disposition of Assets. "
            "The Company completed its acquisition of the manufacturing assets "
            "and related business of Seller Corp for $25 million in cash.")
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) == "COMPLETED"


def test_share_purchase_completion_is_not_asset_completion():
    text = ("The investor completed the purchase of 2,000,000 shares of common "
            "stock in open market transactions. The acquisition of beneficial "
            "ownership was effected through brokers.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) != "COMPLETED"


def test_other_clause_share_purchase_closing_is_not_asset_closing():
    # The closing verb binds to the investor's share purchase in the second
    # clause, not to the signed Asset Purchase Agreement in the first.
    text = ("The Company signed an Asset Purchase Agreement to acquire the "
            "manufacturing assets, and the investor completed the purchase of "
            "shares of common stock in open market transactions.")
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof < 3
    assert event_status(text, label, proof) == "SIGNED"


def test_warrant_purchase_to_finance_operations_is_not_asset_deal():
    # "operations" here is the use of proceeds, not the transaction object;
    # the object of the completed purchase is investor warrants (securities).
    text = ("The registrant completed the purchase of investor warrants to "
            "finance its operations.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_item_201_heading_alone_is_not_closing_evidence():
    # The Item 2.01 caption is a form heading, not closing evidence; the
    # body only reports a signed agreement awaiting approval.
    text = ("Item 2.01 Completion of Acquisition or Disposition of Assets. "
            "The Company signed an Asset Purchase Agreement to acquire the "
            "manufacturing assets. The closing is subject to regulatory "
            "approval and shareholder approval.")
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof < 3
    assert event_status(text, label, proof) == "SIGNED"


def test_passive_asset_sale_completion_is_completed():
    text = "The sale of the manufacturing assets was completed."
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof >= 3
    assert event_status(text, label, proof) == "COMPLETED"


def test_closing_of_warrant_purchase_is_not_asset_deal():
    # "closing of ... occurred" still needs an asset/business object;
    # investor warrants are securities.
    text = ("The closing of the purchase of investor warrants occurred "
            "on December 1, 2026.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_maintenance_subscription_sale_is_not_asset_deal():
    # Selling subscriptions is ordinary-course revenue, not a disposition
    # of assets or a business unit.
    text = ("The Company completed the sale of maintenance subscriptions "
            "to enterprise customers during the quarter.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_unsecured_debt_issuance_is_not_asset_deal():
    # Issuing unsecured debt to investors is a financing, not an asset sale.
    text = ("The Company completed the sale of unsecured debt to investors "
            "for aggregate proceeds of $50 million.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_reporting_person_noncontrolling_stake_sale_is_not_asset_deal():
    # A reporting person's sale of a noncontrolling stake is a securities
    # position change, not an issuer asset disposition.
    text = ("The reporting person completed the sale of its noncontrolling "
            "interest in the Company to institutional investors.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_noncontrolling_membership_interest_in_llc_is_not_asset_deal():
    # The object is a membership interest in an LLC, not the LLC itself:
    # the trailing entity suffix must not turn a stake sale into a
    # company acquisition/disposition.
    text = ("The reporting person completed the sale of its "
            "non-controlling membership interest in an affiliated LLC "
            "to institutional investors.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


BETR_8K = (
    "Item 1.01 Entry into a Material Definitive Agreement. "
    "On December 16, 2026, Better Home & Finance Holding Company (the "
    "\"Company\") and its subsidiary, Better Finance, Ltd (collectively, "
    "the \"Sellers\") entered into a definitive share purchase agreement "
    "(the \"Share Purchase Agreement\") with B Singh Capital Ltd (the "
    "\"Purchaser\"). Under the Share Purchase Agreement, the Sellers "
    "agreed to sell, and the Purchaser agreed to acquire, all of the "
    "issued shares of Birmingham Bank Limited (\"Birmingham Bank\"), a "
    "wholly owned UK bank subsidiary of the Company. "
    "As previously announced, the buyer consortium funded £10 million "
    "into escrow in October 2026 in connection with the proposed "
    "transaction. Completion of the transaction is subject to receipt "
    "of required regulatory approvals, including approval from the UK "
    "Prudential Regulation Authority, and satisfaction of other "
    "customary closing conditions. The Company expects the transaction "
    "to close in the first quarter of 2027.")

BETR_PRESS_RELEASE = (
    "Better and B Singh Capital Sign Agreement for Sale of Birmingham "
    "Bank; PRA Approval Process Underway. Completes the sale process "
    "for Better's UK bank subsidiary; expected to close in the first "
    "quarter of 2027, subject to PRA approvals. "
    "Better Home & Finance Holding Company today announced that it has "
    "entered into a definitive share purchase agreement to sell 100% of "
    "Birmingham Bank Limited (\"Birmingham Bank\"), Better's UK bank "
    "subsidiary, to B Singh Capital Limited, subject to regulatory "
    "approval. B Singh Capital funded £10 million in October 2026 for "
    "Tier 2 capital as part of the transaction which was previously "
    "approved by the PRA. Better will sell 100% of its interests in "
    "Birmingham Bank for a gross consideration of 0.95x Tangible Net "
    "Asset Value as of the closing date of the sale. Completion is "
    "subject to regulatory approvals, and to other customary closing "
    "conditions. The transaction is expected to be completed in the "
    "first quarter of 2027.")


@pytest.mark.parametrize("text", [BETR_8K, BETR_PRESS_RELEASE,
                                  BETR_8K + " " + BETR_PRESS_RELEASE])
def test_betr_wholly_owned_subsidiary_sale_signed_not_completed(text):
    # Selling 100% / all issued shares of a wholly owned subsidiary is
    # an asset/business disposition, but escrow funding before
    # regulatory approval is not the transaction closing.
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof < 3
    assert event_status(text, label, proof) == "SIGNED"


def test_escrow_funding_alone_is_not_completion():
    text = ("The buyer consortium funded $10 million into escrow in "
            "connection with the proposed transaction.")
    label, proof, _ = classify_event(text)
    assert proof < 3
    assert event_status(text, label, proof) != "COMPLETED"


def test_completed_acquisition_of_named_company_still_recognized():
    # Acquiring a named company is an asset/business transaction even
    # without an asset word in the object phrase.
    text = "The Company completed the acquisition of Seller Corp."
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) == "COMPLETED"


@pytest.mark.parametrize("text", [
    # Closing stated alone: all issued shares of a wholly owned
    # subsidiary is the whole business, not a securities position.
    ("The Company completed the sale of all of the issued shares of "
     "Birmingham Bank Limited, a wholly owned subsidiary of the Company."),
    # Same closing preceded by the signing sentence (BETR structure):
    # the completed sale must advance SIGNED to COMPLETED.
    ("The Company entered into a definitive share purchase agreement to "
     "sell all of the issued shares of Birmingham Bank Limited, a wholly "
     "owned subsidiary of the Company. The Company completed the sale of "
     "all of the issued shares of Birmingham Bank Limited, a wholly "
     "owned subsidiary of the Company."),
    # Passive and closing-occurred forms of the same whole-subsidiary sale.
    ("The sale of all of the issued shares of the Company's wholly owned "
     "subsidiary was completed."),
    ("The closing of the sale of all issued shares of the wholly owned "
     "subsidiary occurred."),
])
def test_completed_whole_subsidiary_sale_is_asset_completed(text):
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof == 3
    assert event_status(text, label, proof) == "COMPLETED"


@pytest.mark.parametrize("text", [
    # "100% of the issued shares" spelling, active and passive: the
    # percent sign must not break whole-share recognition.
    ("The Company completed the sale of 100% of the issued shares of "
     "Birmingham Bank Limited, a wholly owned subsidiary of the Company."),
    ("The sale of 100% of the issued shares of the Company's wholly "
     "owned subsidiary was completed."),
])
def test_completed_100pct_subsidiary_sale_is_asset_completed(text):
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof == 3
    assert event_status(text, label, proof) == "COMPLETED"


@pytest.mark.parametrize("whole", ["all of the issued shares",
                                   "100% of the issued shares"])
def test_subsidiary_in_separate_clause_is_not_closing_evidence(whole):
    # The investor bought the Company's shares; the subsidiary named in
    # a separate clause (lease signing) does not modify the sold
    # company and must not turn a share purchase into an asset closing.
    text = (f"An investor completed the purchase of {whole} of the "
            "Company, and the Company's subsidiary entered into a lease "
            "agreement for office space.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"


def test_betr_signed_unchanged_alongside_boundary_cases():
    label, proof, _ = classify_event(BETR_8K)
    assert label == "ASSET_SALE_ACQUISITION"
    assert event_status(BETR_8K, label, proof) == "SIGNED"


# PLBY 8-K filed 2026-12-18, accession 0001628280-26-080488 (CIK 1803914).
# Item 8.01 defines the Miami Beach hotel property purchase as "the
# Acquisition" and later reports "the Property Owner completed the
# Acquisition"; Item 1.01 is a separate credit agreement amendment.
PLBY_8K = (
    "Item 1.01 Entry into a Material Definitive Agreement. "
    "On December 15, 2026, Playboy, Inc. (the \"Company\") entered into "
    "Amendment No. 9 to its Amended and Restated Credit and Guaranty "
    "Agreement, to, substantially concurrently with the closing of the "
    "Acquisition and the formation of the Miami JV (each as defined in "
    "Item 8.01 below), amend the terms of the credit agreement. "
    "Item 8.01 Other Events. Completion of Miami Beach Property "
    "Acquisition and Formation of Miami JV. Playboy MB JV LLC (the "
    "\"Miami JV\"), then an indirect wholly-owned subsidiary of the "
    "Company, entered into a Purchase and Sale Agreement on November 2, "
    "2026 (the \"PSA\") to acquire property operated as a hotel in Miami "
    "Beach, Florida (the \"Acquisition\"), commonly known as the "
    "Freehand Miami (the \"Property\"), for a purchase price of $12.5 "
    "million. On December 15, 2026, the Miami JV assigned to its "
    "wholly-owned subsidiary, Playboy MB JV Property LLC (the "
    "\"Property Owner\"), all of its right, title and interest as "
    "purchaser under the PSA. On December 15, 2026, the Property Owner "
    "completed the Acquisition.")


def test_plby_defined_property_acquisition_completed():
    # The defined term binds the closing sentence to the property
    # acquisition defined in Item 8.01; the credit amendment in
    # Item 1.01 is a separate event and must not take the label.
    label, proof, _ = classify_event(PLBY_8K)
    assert label == "ASSET_SALE_ACQUISITION"
    assert proof == 3
    assert event_status(PLBY_8K, label, proof) == "COMPLETED"


def test_plby_item_801_alone_completed():
    text = PLBY_8K[PLBY_8K.index("Item 8.01"):]
    label, proof, _ = classify_event(text)
    assert label == "ASSET_SALE_ACQUISITION"
    assert event_status(text, label, proof) == "COMPLETED"


def test_defined_securities_acquisition_is_not_asset_deal():
    # A defined term bound to a share purchase does not become an
    # asset closing just because the closing sentence reuses the term.
    text = ("Item 8.01 The investor entered into a purchase agreement "
            "to acquire shares of common stock of the Company (the "
            "\"Acquisition\"). On December 15, 2026, the investor "
            "completed the Acquisition.")
    label, proof, _ = classify_event(text)
    assert label != "ASSET_SALE_ACQUISITION"
