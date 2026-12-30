"""Conservative M&A economic and party-role review, never trading approval.

Only explicit source language is classified. Asset buyers, surviving acquirers,
and merger targets have different payoffs and must not share arbitrage gates.
"""
from __future__ import annotations
import re
from datetime import date
from .transactions import MODAL_MAY, sentences
from .financial_review import visible_filing_text

def issuer_role(text: str, issuer_name: str = "") -> tuple[str, str]:
    t = re.sub(r"\s+", " ", text)
    name = re.escape(issuer_name.strip()) if issuer_name else None
    issuer = r"(?:\bthe Company\b|\bwe\b|\bour company\b" + (r"|\b" + name + r"\b" if name else "") + r")"
    asset = (r".{0,160}\b(?:acquire|acquired|purchased|purchase of|"
             r"completed (?:the )?acquisition of|asset acquisition of)\b.{0,150}"
             r"\b(?:real (?:and personal )?property|facility|facilities|manufacturing plant|"
             r"equipment|land|production assets|assets|the Property)\b")
    buyer = (r".{0,120}\b(?:completed|consummated|closed)\s+(?:its|the|a|our)?\s*"
             r"(?:previously announced\s*)?(?:acquisition|merger)\s+(?:of|with)\b")
    target = r".{0,140}\b(?:will be acquired by|to be acquired by|has been acquired by|is being acquired by)\b"
    if re.search(issuer + asset, t, re.I):
        return "ASSET_BUYER", "issuer's acquisition of physical assets"
    if re.search(issuer + buyer, t, re.I):
        return "ACQUIRER", "issuer completed acquisition/merger of another company"
    if re.search(issuer + target, t, re.I):
        return "TARGET", "issuer to be acquired by a counterparty"
    if name and re.search(r"\b(?:merge with and into|merger of)\s+" + name + r"\b", t, re.I):
        return "TARGET", "merger sub being merged into issuer"
    return "UNVERIFIED", "issuer/target direction not explicit"

def completed_target_common_conversion(text, issuer_name=""):
    """Actual issuer common-share conversion, never options/notes or a plan."""
    t = visible_filing_text(text)
    names = [r"(?:the )?(?:Company|issuer)"]
    if issuer_name:
        legal = re.sub(r",?\s+(?:Inc\.?|Corp\.?|Corporation|Ltd\.?|Limited|LLC)$",
                       "", issuer_name, flags=re.I)
        names.append(re.escape(legal))
        defined = re.finditer(
            re.escape(legal) + r'[^.;()]{0,100}(?:\.?,[^.;()]{0,100})?\s*\([“"]([^”"]{2,50})[”"]',
            t, re.I)
        names.extend(re.escape(m[1]) for m in defined)
    issuer = "(?:" + "|".join(names) + ")"
    original = r"(?:common (?:stock|shares) of " + issuer + r"|" + issuer + r"[’']s common (?:stock|shares))"
    converted = r"\b(?:was |were )?(?:automatically )?(?:cancell?ed\s*,?\s*and )?converted into (?:the )?right to receive\b"
    common_entitlement = (
        r"(?:\beach (?:outstanding )?share of " + issuer + r" common (?:stock|shares)\b"
        r"|" + original + r")"
    )
    for clause in sentences(t):
        match = re.search(common_entitlement + r".{0,700}?" + converted, clause, re.I)
        if not match or re.search(
                r"\b(?:will|would|could|if|unless|subject to|expected|proposed|not)\b|" + MODAL_MAY,
                clause[:match.end()], re.I):
            continue
        if re.search(r"\b(?:option|warrant|restricted stock award|preferred)\b", clause[:match.start()], re.I):
            continue
        return True
    # Legacy issuer forms define the common class in a preceding sentence.
    if not re.search(original, t, re.I):
        return False
    return any(re.search(r"\b(?:each |the )?(?:Shares?|common stock)\b[^.!?]{0,700}?"
                         r"\b(?:was|were) (?:automatically )?converted (?:solely )?into "
                         r"(?:the )?right to receive\b", clause, re.I)
               and not re.search(r"\b(?:will|would|could|if|not|option|warrant|preferred|award)\b|" + MODAL_MAY,
                                 clause, re.I)
               for clause in sentences(t))


def variable_tender_terms(text: str) -> dict:
    t = re.sub(r"\s+", " ", str(text))
    gross = re.search(
        r"\b(?:net\s+)?aggregate (?:purchase )?price\s+of\s*\$?\s*"
        r"([\d,]+(?:\.\d+)?)\s*(million|billion)?", t, re.I)
    deduction = re.search(r"\b(?:less|reduced by|minus)\b.{0,110}"
                          r"\b(?:liabilities|indebtedness|debt)\b", t, re.I)
    shares = re.search(r"\bdivided by\b.{0,140}\b(?:shares|common stock)\b", t, re.I)
    if not (gross and deduction and shares):
        return {}
    base = float(gross.group(1).replace(",", ""))
    unit = (gross.group(2) or "").lower()
    scale = {"million": 1000000, "billion": 1000000000, "": 1}[unit]
    result = {
        "consideration_type": "VARIABLE_AGGREGATE_CASH",
        "cash_per_share_usd": None,
        "cash_per_share_status": "UNFINALIZED_FORMULA",
        "aggregate_cash_ceiling_usd": base * scale,
        "net_cash_aggregate_formula": "aggregate cash less record-date liabilities",
        "per_share_denominator": "record-date shares outstanding; FD review required",
        "liabilities_as_of": "UNVERIFIED",
        "shares_as_of": "UNVERIFIED",
        "fd_review_required": True,
        "variable_offer_review_required": True,
    }
    rec = re.search(r"\brecord date\s+(?:of|is)\s+"
                    r"((?:January|February|March|April|May|June|July|August|"
                    r"September|October|November|December)\s+\d{1,2},?\s+20\d\d)", t, re.I)
    if rec:
        result["formula_record_date"] = rec.group(1)
    return result

_TENDER_CAP = r"(?:up to|at most|no more than|a maximum of)\s+(?:approximately\s+)?"
_TENDER_MAGNITUDES = {"million": 10**6, "billion": 10**9, "": 1}


def limited_tender_terms(text: str) -> dict:
    """Describe a tender whose stated price applies only to accepted shares."""
    clauses = sentences(re.sub(r"\s+", " ", text))
    tender_clauses = [clause for clause in clauses if re.search(
        r"\b(?:tender(?:ed)?|offer to (?:acquire|purchase|buy|repurchase))\b", clause, re.I)]
    terms = {}
    for clause in tender_clauses:
        cap = re.search(
            r"\b" + _TENDER_CAP +
            r"([\d,]+(?:\.\d+)?)\s*(million|billion)?\s+"
            r"(?:shares of (?:common stock|ordinary shares)|(?:common |ordinary )?shares)\b",
            clause, re.I)
        if cap:
            scale = _TENDER_MAGNITUDES[(cap[2] or "").lower()]
            terms["tender_max_shares"] = int(float(cap[1].replace(",", "")) * scale)
        cash_cap = re.search(
            r"\b" + _TENDER_CAP +
            r"\$\s*([\d,]+(?:\.\d+)?)\s*(million|billion)?\s+"
            r"(?:in value |worth )?of\s+(?:its |the |our )?"
            r"(?:(?:outstanding )?common stock|(?:outstanding )?(?:common |ordinary )?shares)\b",
            clause, re.I)
        if cash_cap:
            scale = _TENDER_MAGNITUDES[(cash_cap[2] or "").lower()]
            terms["tender_max_cash_usd"] = float(cash_cap[1].replace(",", "")) * scale
        percent = re.search(
            r"\b(?:tender offer for|to (?:acquire|purchase|buy|repurchase))\s+"
            r"(?:" + _TENDER_CAP + r")?(\d+(?:\.\d+)?)\s*%\s+of\s+"
            r"(?:the |its |our )?outstanding (?:common |ordinary )?(?:shares|stock)\b",
            clause, re.I)
        if percent and 0 < float(percent[1]) < 100:
            terms["tender_pct_outstanding"] = float(percent[1])
        if re.search(r"\bpartial tender offer\b|\b(?:only |a )portion of (?:the )?outstanding shares\b",
                     clause, re.I):
            terms["tender_partial"] = True
        if re.search(r"\bpro[ -]rata\b|\bprorat(?:a|ion|ed|ing)\w*\b", clause, re.I):
            terms["tender_proration"] = True
        if re.search(
                r"\b(?:following|after|upon|subject to|conditioned (?:on|upon))\b.{0,65}"
                r"\b(?:completion|consummation|closing) of (?:the |a |such )?merger\b|"
                r"\bpost[- ]merger (?:cash )?tender offer\b", clause, re.I):
            terms["tender_requires_merger_completion"] = True
    if not terms:
        return {}
    terms["limited_tender_review_required"] = True
    terms["cash_per_share_status"] = "CONDITIONAL_TENDER"
    for clause in tender_clauses:
        for price in re.finditer(r"\$\s*(\d{1,5}(?:\.\d+)?)\s+per\s+(?:common\s+)?share\b",
                                 clause, re.I):
            prefix = clause[max(0, price.start() - 40):price.start()]
            if re.search(r"\b(?:par|stated|nominal) value(?: of)?\s*$", prefix, re.I):
                continue
            terms["tender_price_per_accepted_share_usd"] = float(price[1])
            return terms
    return terms


def limited_tender_description(terms: dict) -> str:
    parts = ["Conditional tender; eligibility and accepted quantity require review"]
    if "tender_price_per_accepted_share_usd" in terms:
        parts.append(f"${terms['tender_price_per_accepted_share_usd']:.2f} per accepted share")
    if "tender_max_shares" in terms:
        parts.append(f"up to {terms['tender_max_shares']:,} shares")
    if "tender_max_cash_usd" in terms:
        parts.append(f"up to ${terms['tender_max_cash_usd']:,.2f} in aggregate")
    if "tender_pct_outstanding" in terms:
        parts.append(f"{terms['tender_pct_outstanding']:g}% of outstanding shares")
    if terms.get("tender_proration"):
        parts.append("proration applies")
    if terms.get("tender_requires_merger_completion"):
        parts.append("dependent on merger completion")
    return "; ".join(parts)


def offer_spread_gate(terms: dict, price: float | None, *,
                      event_type: str = "", event_status: str = "",
                      price_as_of: str | None = None,
                      max_quote_age_days: int = 3, today: date | None = None):
    """Returns (status, reason, gross_spread_pct), or None when not a target merger."""
    if terms.get("ma_role") != "TARGET" or not ("MERGER" in event_type or event_type == "M_AND_A_DISCOVERY"):
        return None
    if event_status in {"TERMINAL", "COMPLETED", "CANCELLED", "TERMINATED"}:
        return ("EXCLUDED", "Transaction already completed/cancelled; no arbitrage entry.", None)
    if terms.get("target_completion_review_required"):
        return ("DATA_HOLD", "Completion reported; issuer common-share conversion requires reconciliation.", None)
    if terms.get("variable_offer_review_required"):
        return ("DATA_HOLD", "Variable tender amount: debt, record-date shares, and FD unresolved.", None)
    if terms.get("nonbinding_proposal_review_required"):
        return ("DATA_HOLD", "Non-binding proposal price is not assured cash entitlement.", None)
    if terms.get("limited_tender_review_required"):
        return ("DATA_HOLD", limited_tender_description(terms), None)
    fixed = terms.get("cash_per_share_usd")
    if (not isinstance(fixed, (int, float)) or fixed <= 0
            or terms.get("cash_per_share_status") not in {"FIXED", "FIXED_CONFIRMED"}
            or terms.get("consideration_type") not in {None, "CASH"}):
        return ("DATA_HOLD", "Fixed common-cash entitlement unverified.", None)
    if terms.get("cvr_conditional") or terms.get("cvr") not in {None, "UNVERIFIED", "ABSENT_VERIFIED"}:
        return ("DATA_HOLD", "CVR/additional consideration is not guaranteed cash.", None)
    if price is None or price <= 0:
        return ("DATA_HOLD", "Market price is unknown.", None)
    if price_as_of:
        try:
            days = ((today or date.today()) - date.fromisoformat(price_as_of[:10])).days
            if not 0 <= days <= max_quote_age_days:
                return ("DATA_HOLD", "Quote timestamp stale/future.", None)
        except (TypeError, ValueError):
            return ("DATA_HOLD", "Quote timestamp invalid.", None)
    spread = (fixed / price - 1.0) * 100
    if price >= fixed:
        return ("REJECT", f"Reverse/nonpositive gross cash spread: market {price:g} >= fixed consideration {fixed:g}.", spread)
    return ("DATA_HOLD", f"Gross spread {spread:.2f}% is indicative only; verify conditions, FD and settlement.", spread)
