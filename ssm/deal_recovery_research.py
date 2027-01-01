"""Offline research evaluation of disclosed cash recovery on one deal timeline."""

from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
from typing import Iterable


# When multiple facts share a publication time, adverse evidence takes precedence.
_ORDER = {
    'TERMS_PUBLISHED': 0,
    'REGULATORY_CLEARED': 1,
    'REGULATORY_NOT_REQUIRED': 1,
    'APPRAISAL_TOTALS_REPORTED': 2,
    'REGULATORY_BLOCKED': 3,
    'RENEGOTIATION_ANNOUNCED': 4,
    'TERMS_WITHDRAWN': 5,
    'TERMINATION_CONFIRMED': 6,
}
_VERIFIED_REGULATORY_STATUSES = {'REGULATORY_CLEARED', 'REGULATORY_NOT_REQUIRED'}


@dataclass(frozen=True)
class Disclosure:
    kind: str
    published_at: datetime
    terms_id: str
    source: str
    recovery_price: Decimal | None = None
    appraisal_cap_each: Decimal | None = None
    appraisal_totals: tuple[Decimal, Decimal] | None = None

    def __post_init__(self) -> None:
        if self.kind not in _ORDER or not self.terms_id.strip() or not self.source.strip():
            raise ValueError('A recognized disclosure kind, terms ID, and source are required')
        if self.published_at.utcoffset() is None:
            raise ValueError('Disclosure publication time must include a time zone')
        for value in (self.recovery_price, self.appraisal_cap_each):
            if value is not None and (not value.is_finite() or value <= 0):
                raise ValueError('Published prices and appraisal caps must be finite and positive')
        if self.kind == 'APPRAISAL_TOTALS_REPORTED':
            if self.appraisal_totals is None or len(self.appraisal_totals) != 2:
                raise ValueError('Appraisal totals must cover the target and acquirer separately')
            if any(not total.is_finite() or total < 0 for total in self.appraisal_totals):
                raise ValueError('Appraisal totals must be finite and nonnegative')


@dataclass(frozen=True)
class RecoveryEvaluation:
    status: str
    contract_status: str
    regulatory_status: str
    terms_status: str
    renegotiation_pending: bool
    disclosed_reference_price: Decimal | None
    current_recovery_price: Decimal | None
    spread_pct: Decimal | None
    hold_reasons: tuple[str, ...]
    history: tuple[Disclosure, ...]
    safe_to_act: bool = False


def evaluate_recovery(
    disclosures: Iterable[Disclosure],
    *,
    as_of: datetime,
    market_price: Decimal | None = None,
    eligibility_verified_for: str | None = None,
    payment_conditions_verified_for: str | None = None,
) -> RecoveryEvaluation:
    """Evaluate versioned disclosures available at a cutoff with verified research inputs."""
    if as_of.utcoffset() is None:
        raise ValueError('The as-of time must include a time zone')
    if market_price is not None and (not market_price.is_finite() or market_price <= 0):
        raise ValueError('Market price must be finite and positive')

    history = tuple(sorted(
        (disclosure for disclosure in disclosures if disclosure.published_at <= as_of),
        key=lambda disclosure: (disclosure.published_at, _ORDER[disclosure.kind]),
    ))
    active_terms = None
    seen_terms = set()
    withdrawn_terms = set()
    last_revision_time = None
    regulator = 'UNVERIFIED'
    terms_status = 'UNVERIFIED'
    renegotiating = False
    cap_reached = False
    terminated = False

    for disclosure in history:
        if disclosure.kind == 'TERMS_PUBLISHED':
            if disclosure.terms_id in seen_terms:
                continue
            if disclosure.published_at == last_revision_time:
                raise ValueError('The order of different terms versions at one timestamp is ambiguous')
            active_terms = disclosure
            seen_terms.add(disclosure.terms_id)
            last_revision_time = disclosure.published_at
            terms_status = 'WITHDRAWN' if disclosure.terms_id in withdrawn_terms else 'PUBLISHED'
            renegotiating = False
            cap_reached = False
            if regulator in _VERIFIED_REGULATORY_STATUSES:
                regulator = 'UNVERIFIED'
            continue

        if disclosure.kind == 'REGULATORY_BLOCKED':
            regulator = 'REGULATORY_BLOCKED'
            continue
        if disclosure.kind == 'TERMINATION_CONFIRMED':
            terminated = True
            break
        if disclosure.kind == 'TERMS_WITHDRAWN':
            withdrawn_terms.add(disclosure.terms_id)
        if active_terms and disclosure.terms_id != active_terms.terms_id:
            continue

        if disclosure.kind == 'TERMS_WITHDRAWN':
            terms_status = 'WITHDRAWN'
        elif disclosure.kind == 'REGULATORY_CLEARED' and active_terms:
            regulator = 'REGULATORY_CLEARED'
        elif disclosure.kind == 'REGULATORY_NOT_REQUIRED' and active_terms and regulator == 'UNVERIFIED':
            regulator = 'REGULATORY_NOT_REQUIRED'
        elif disclosure.kind == 'RENEGOTIATION_ANNOUNCED':
            renegotiating = True
        elif disclosure.appraisal_totals is not None and disclosure.kind == 'APPRAISAL_TOTALS_REPORTED' and active_terms:
            cap = active_terms.appraisal_cap_each
            if cap is not None and max(disclosure.appraisal_totals) >= cap:
                cap_reached = True

    reference = None
    if active_terms and terms_status == 'PUBLISHED' and not terminated:
        reference = active_terms.recovery_price
    hold_reasons = []
    if not terminated:
        if regulator == 'REGULATORY_BLOCKED':
            hold_reasons.append('REGULATORY_BLOCKED')
        elif regulator not in _VERIFIED_REGULATORY_STATUSES:
            hold_reasons.append('REGULATORY_APPROVAL_UNVERIFIED')
        if terms_status == 'WITHDRAWN':
            hold_reasons.append('TERMS_WITHDRAWN')
        elif reference is None:
            hold_reasons.append('RECOVERY_PRICE_UNVERIFIED')
        if renegotiating:
            hold_reasons.append('DEAL_RENEGOTIATION_PENDING')
        if cap_reached:
            hold_reasons.append('APPRAISAL_CAP_REACHED')
        if active_terms and eligibility_verified_for != active_terms.terms_id:
            hold_reasons.append('APPRAISAL_ELIGIBILITY_UNVERIFIED')
        if active_terms and payment_conditions_verified_for != active_terms.terms_id:
            hold_reasons.append('PAYMENT_CONDITIONS_UNVERIFIED')

    current_price = reference if not hold_reasons else None
    spread = None
    if current_price is not None and market_price is not None:
        spread = (current_price - market_price) / market_price * 100
    return RecoveryEvaluation(
        status='EXCLUDED' if terminated else 'DATA_HOLD' if hold_reasons else 'OBSERVE_ONLY',
        contract_status='TERMINATED' if terminated else 'SIGNED' if active_terms else 'UNVERIFIED',
        regulatory_status=regulator,
        terms_status=terms_status,
        renegotiation_pending=renegotiating,
        disclosed_reference_price=reference,
        current_recovery_price=current_price,
        spread_pct=spread,
        hold_reasons=tuple(hold_reasons),
        history=history,
    )
