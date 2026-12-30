"""Issuer-specific SPAC redemptions and source-reported trust values."""

from datetime import date
import re

from .financial_review import visible_filing_text
from .transactions import DATE, iso_date, sentences


_SPAC_IDENTITY = re.compile(
    r"\b(?:we|(?:the |our )?company|(?:the )?issuer|(?:the )?registrant)"
    r"\s+(?:is|was formed as|are)\s+(?:a |an )?(?:blank[- ]check company|"
    r"special[- ]purpose acquisition company)\b", re.I)
_REDEEMED = re.compile(
    r"\b(?:redeemed|exercised (?:their |the )?redemption rights (?:with respect to|for))\s+"
    r"(?:an aggregate of |approximately )?[1-9][\d,]*\s+(?:(?:public|class [a-z]|common|ordinary) )*shares\b|"
    r"\b[1-9][\d,]*\s+(?:(?:public|class [a-z]|common|ordinary) )*shares\s+"
    r"(?:were|have been|was) redeemed\b|"
    r"\bredemptions? (?:made|effected|completed) in connection with\b.{0,100}\bmeeting held\b",
    re.I)
_REDEMPTION_VALUE = re.compile(
    r"\b(?:per[- ]share redemption (?:price|value|amount)|redemption (?:price|value|amount))"
    r"\s+(?:per (?:public |ordinary |common )?share\s+)?(?:was|is|of|equal(?:ed|s) to)\s+"
    r"(?:approximately )?\$\s*(\d+(?:\.\d+)?)\s*(?:per (?:public |ordinary |common )?share\b)?",
    re.I)


def _issuer_spac(text):
    if _SPAC_IDENTITY.search(text):
        return True
    # The issuer holds its own IPO trust while pursuing its initial combination.
    return bool(re.search(r"\b(?:we|us|our)\b.{0,120}\binitial business combination\b", text, re.I)
                and re.search(r"\btrust account\b.{0,220}\bpublic (?:shares|shareholders)\b",
                              text, re.I))


def apply_spac_redemption_review(candidate, reviewed, financial_text, cfg, *, today=None):
    if candidate.event_status in {"COMPLETED", "TERMINAL", "CANCELLED"}:
        return
    today = today or date.today()
    docs = [(visible_filing_text(financial_text), candidate.latest_financial_filing_date, [])]
    docs.extend((visible_filing_text(row.get("combined_text") or row.get("text") or ""),
                 row.get("filed"), row.get("sources") or []) for row in reviewed)
    if not any(_issuer_spac(text) for text, _, _ in docs):
        return

    actions = []
    values = []
    unknown_chronology = False
    baseline = candidate.common_shares_as_of
    for text, filed, sources in docs:
        if not filed or filed > today.isoformat():
            continue
        for clause in sentences(text):
            if (hit := _REDEEMED.search(clause)) and not re.search(
                    r"\b(?:if|would|will|to be|not yet|no shares)\b", clause[:hit.end()], re.I):
                match = re.search(DATE, clause, re.I)
                when = iso_date(match[0]) if match else None
                if when and when <= filed:
                    actions.append(when)
                elif baseline and filed > baseline:
                    unknown_chronology = True

            valuation = re.search(r"\bas of\s+(" + DATE + r")", clause, re.I)
            cash = _REDEMPTION_VALUE.search(clause)
            if not valuation or not cash or not re.search(r"\bper[- ](?:\w+ )?share\b", cash[0], re.I):
                continue
            if re.search(r"\b(?:would|could|if|expected|subject to|assuming)\b", clause, re.I):
                continue
            as_of = iso_date(valuation[1])
            if as_of and as_of <= filed and float(cash[1]) > 0:
                values.append((as_of, filed, float(cash[1]), sources))

    last_action = max(actions, default="")
    terms = candidate.event_terms
    if baseline and last_action > baseline:
        terms["common_share_baseline_stale"] = True
        terms["spac_latest_reported_redemption_date"] = last_action
        candidate.dilution.confidence = "low"
        candidate.data_warnings.append(
            f"SPAC public-share redemptions on {last_action} postdate the common-share balance as of {baseline}.")
    terms["spac_redemption_review_required"] = True
    if unknown_chronology:
        terms["spac_redemption_date_unresolved"] = True
        candidate.dilution.confidence = "low"
        terms["common_share_baseline_stale"] = True
    if not values:
        return
    latest_value_date = max(value[0] for value in values)
    latest_values = [v for v in values if v[0] == latest_value_date]
    if len({v[2] for v in latest_values}) != 1:
        return
    as_of, _, amount, sources = max(latest_values, key=lambda value: value[1])
    if as_of < last_action:
        return
    terms.update(spac_redemption_price_per_share_usd=amount,
                 spac_redemption_value_as_of=as_of, spac_redemption_value_sources=sources)
    try:
        quote_date = date.fromisoformat((candidate.price_as_of or "")[:10])
    except ValueError:
        return
    if (unknown_chronology or not candidate.price or candidate.price <= 0
            or not 0 <= (today - quote_date).days <= cfg.get("market_data_max_age_days", 3)
            or not 0 <= (quote_date - date.fromisoformat(as_of)).days <= cfg.get("event_max_age_days", 60)):
        return
    terms["spac_redemption_premium_pct"] = (candidate.price / amount - 1) * 100
    terms.pop("spac_redemption_review_required")
