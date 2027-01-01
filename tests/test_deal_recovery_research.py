from datetime import datetime, timedelta, timezone
from decimal import Decimal

import pytest

from ssm.deal_recovery_research import Disclosure, evaluate_recovery


OCTOBER = datetime(2026, 10, 7, 9, tzinfo=timezone.utc)
DECEMBER = datetime(2026, 12, 30, 3, tzinfo=timezone.utc)
OLD_PRICE = Decimal('439252')
CAP = Decimal('1200000000000')


def event(kind, published_at, *, terms_id='original', **values):
    return Disclosure(kind, published_at, terms_id, f'fixture:{kind}', **values)


def original_terms():
    return event('TERMS_PUBLISHED', OCTOBER, recovery_price=OLD_PRICE, appraisal_cap_each=CAP)


def evaluate(disclosures, *, as_of=DECEMBER, **kwargs):
    return evaluate_recovery(disclosures, as_of=as_of, market_price=Decimal('114000'), **kwargs)


def test_dunamu_prohibition_and_amendment_remove_current_price_without_termination():
    terms = original_terms()
    history = [
        event('RENEGOTIATION_ANNOUNCED', DECEMBER),
        event('TERMS_WITHDRAWN', DECEMBER),
        event('REGULATORY_BLOCKED', DECEMBER),
        terms,
    ]
    before = evaluate(history, as_of=DECEMBER - timedelta(seconds=1))
    after = evaluate(history, eligibility_verified_for="original", payment_conditions_verified_for="original")

    assert before.disclosed_reference_price == OLD_PRICE
    assert before.history == (terms,)
    assert after.contract_status == 'SIGNED'
    assert after.regulatory_status == 'REGULATORY_BLOCKED'
    assert after.terms_status == 'WITHDRAWN'
    assert after.renegotiation_pending is True
    assert after.status == 'DATA_HOLD'
    assert after.disclosed_reference_price is None
    assert after.current_recovery_price is None
    assert after.spread_pct is None
    assert after.safe_to_act is False
    assert terms in after.history


@pytest.mark.parametrize('target, acquirer', [(CAP, Decimal(0)), (Decimal(0), CAP)])
def test_either_company_reaching_its_own_limit_holds_without_confirming_termination(target, acquirer):
    result = evaluate([
        original_terms(),
        event('REGULATORY_CLEARED', OCTOBER),
        event('APPRAISAL_TOTALS_REPORTED', DECEMBER, appraisal_totals=(target, acquirer)),
    ], eligibility_verified_for="original", payment_conditions_verified_for="original")

    assert result.hold_reasons == ('APPRAISAL_CAP_REACHED',)
    assert result.status == 'DATA_HOLD'
    assert result.contract_status == 'SIGNED'
    assert result.current_recovery_price is None
    assert result.spread_pct is None


def test_appraisal_totals_from_the_two_companies_are_never_added_for_the_cap():
    result = evaluate([
        original_terms(),
        event('REGULATORY_CLEARED', OCTOBER),
        event('APPRAISAL_TOTALS_REPORTED', DECEMBER, appraisal_totals=(CAP - 1, CAP - 1)),
    ], eligibility_verified_for="original", payment_conditions_verified_for="original")

    assert result.status == 'OBSERVE_ONLY'
    assert result.current_recovery_price == OLD_PRICE
    assert result.safe_to_act is False


def test_renegotiation_and_republished_old_terms_do_not_restore_recovery():
    result = evaluate([
        original_terms(),
        event('REGULATORY_CLEARED', OCTOBER),
        event('TERMS_WITHDRAWN', DECEMBER),
        event('RENEGOTIATION_ANNOUNCED', DECEMBER),
        event('TERMS_PUBLISHED', DECEMBER + timedelta(days=1), recovery_price=OLD_PRICE),
    ], as_of=DECEMBER + timedelta(days=2), eligibility_verified_for="original", payment_conditions_verified_for="original")

    assert result.terms_status == 'WITHDRAWN'
    assert result.status == 'DATA_HOLD'
    assert result.current_recovery_price is None


def test_revised_recovery_uses_new_price_after_clearance_for_new_terms():
    revised_at = DECEMBER + timedelta(days=1)
    new_price = Decimal('125400')
    disclosures = [
        original_terms(),
        event('REGULATORY_BLOCKED', DECEMBER),
        event('TERMS_WITHDRAWN', DECEMBER),
        event('TERMS_PUBLISHED', revised_at, terms_id='revised', recovery_price=new_price),
        event('REGULATORY_CLEARED', revised_at, terms_id='original'),
    ]
    flags = dict(as_of=revised_at, eligibility_verified_for="revised", payment_conditions_verified_for="revised")
    blocked = evaluate(disclosures, **flags)
    restored = evaluate(disclosures + [event('REGULATORY_CLEARED', revised_at, terms_id='revised')], **flags)

    assert blocked.status == 'DATA_HOLD'
    assert blocked.current_recovery_price is None
    assert restored.status == 'OBSERVE_ONLY'
    assert restored.current_recovery_price == new_price
    assert restored.spread_pct == Decimal('10')
    assert restored.safe_to_act is False

    stale_verification = evaluate(
        disclosures + [event('REGULATORY_CLEARED', revised_at, terms_id='revised')],
        as_of=revised_at, eligibility_verified_for='original', payment_conditions_verified_for='original',
    )
    assert stale_verification.status == 'DATA_HOLD'
    assert stale_verification.current_recovery_price is None


def test_published_terms_alone_do_not_prove_holder_eligibility_or_payment():
    result = evaluate([original_terms(), event('REGULATORY_CLEARED', OCTOBER)])

    assert result.disclosed_reference_price == OLD_PRICE
    assert result.hold_reasons == ('APPRAISAL_ELIGIBILITY_UNVERIFIED', 'PAYMENT_CONDITIONS_UNVERIFIED')
    assert result.current_recovery_price is None
    assert result.spread_pct is None


def test_confirmed_termination_excludes_even_if_terms_are_published_later():
    later = DECEMBER + timedelta(days=1)
    result = evaluate([
        original_terms(),
        event('TERMINATION_CONFIRMED', DECEMBER),
        event('TERMS_PUBLISHED', later, terms_id='unrelated_contract', recovery_price=OLD_PRICE),
    ], as_of=later, eligibility_verified_for="original", payment_conditions_verified_for="original")

    assert result.status == 'EXCLUDED'
    assert result.contract_status == 'TERMINATED'
    assert result.current_recovery_price is None
    assert result.safe_to_act is False


def test_new_terms_at_same_time_cannot_hide_regulatory_block():
    result = evaluate([
        original_terms(),
        event('TERMS_PUBLISHED', DECEMBER, terms_id='revised', recovery_price=Decimal('125400')),
        event('REGULATORY_BLOCKED', DECEMBER),
    ], eligibility_verified_for='revised', payment_conditions_verified_for='revised')

    assert result.status == 'DATA_HOLD'
    assert result.hold_reasons == ('REGULATORY_BLOCKED',)
    assert result.spread_pct is None


def test_late_copy_of_original_terms_keeps_earlier_withdrawal_effective():
    later = DECEMBER + timedelta(days=1)
    result = evaluate([
        event('TERMS_WITHDRAWN', DECEMBER),
        event('TERMS_PUBLISHED', later, recovery_price=OLD_PRICE),
        event('REGULATORY_CLEARED', later),
    ], as_of=later, eligibility_verified_for='original', payment_conditions_verified_for='original')

    assert result.terms_status == 'WITHDRAWN'
    assert result.status == 'DATA_HOLD'
    assert result.disclosed_reference_price is None
    assert result.current_recovery_price is None


def test_recovery_requires_regulatory_evidence_even_when_other_conditions_are_verified():
    approval_after_cutoff = event('REGULATORY_CLEARED', DECEMBER + timedelta(days=1))
    result = evaluate([
        original_terms(), approval_after_cutoff,
    ], eligibility_verified_for='original', payment_conditions_verified_for='original')

    assert result.status == 'DATA_HOLD'
    assert result.regulatory_status == 'UNVERIFIED'
    assert result.hold_reasons == ('REGULATORY_APPROVAL_UNVERIFIED',)
    assert result.disclosed_reference_price == OLD_PRICE
    assert result.current_recovery_price is None
    assert result.spread_pct is None


@pytest.mark.parametrize('old_regulatory_evidence', ['REGULATORY_CLEARED', 'REGULATORY_NOT_REQUIRED'])
def test_regulatory_evidence_for_old_terms_does_not_apply_to_revised_terms(old_regulatory_evidence):
    revised_price = Decimal('125400')
    result = evaluate([
        original_terms(),
        event(old_regulatory_evidence, OCTOBER),
        event('TERMS_PUBLISHED', DECEMBER, terms_id='revised', recovery_price=revised_price),
    ], eligibility_verified_for='revised', payment_conditions_verified_for='revised')

    assert result.status == 'DATA_HOLD'
    assert result.regulatory_status == 'UNVERIFIED'
    assert result.hold_reasons == ('REGULATORY_APPROVAL_UNVERIFIED',)
    assert result.disclosed_reference_price == revised_price
    assert result.current_recovery_price is None
    assert result.spread_pct is None


def test_explicit_not_required_evidence_allows_research_recovery():
    evidence = event('REGULATORY_NOT_REQUIRED', DECEMBER)
    result = evaluate([
        original_terms(), evidence,
    ], eligibility_verified_for='original', payment_conditions_verified_for='original')

    assert result.status == 'OBSERVE_ONLY'
    assert result.regulatory_status == 'REGULATORY_NOT_REQUIRED'
    assert result.current_recovery_price == OLD_PRICE
    assert result.hold_reasons == ()
    assert result.safe_to_act is False
    assert evidence in result.history


def test_not_required_disclosure_needs_source_evidence():
    with pytest.raises(ValueError, match='source'):
        Disclosure('REGULATORY_NOT_REQUIRED', DECEMBER, 'original', ' ')


def test_not_required_evidence_does_not_override_regulatory_block():
    result = evaluate([
        original_terms(),
        event('REGULATORY_BLOCKED', OCTOBER),
        event('REGULATORY_NOT_REQUIRED', DECEMBER),
    ], eligibility_verified_for='original', payment_conditions_verified_for='original')

    assert result.status == 'DATA_HOLD'
    assert result.regulatory_status == 'REGULATORY_BLOCKED'
    assert result.hold_reasons == ('REGULATORY_BLOCKED',)
    assert result.current_recovery_price is None
