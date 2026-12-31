from __future__ import annotations
import csv,json
import os
from pathlib import Path
from .validation_audit import summarize_invariants
from .event_rules import MERGER_KINDS

def _m(x):
    if x is None:return ""
    if abs(x)>=1e9:return f"${x/1e9:.2f}B"
    if abs(x)>=1e6:return f"${x/1e6:.1f}M"
    if abs(x)>=1e3:return f"${x/1e3:.1f}K"
    return f"${x:.2f}"

def _active_common(c):
    return c.security_type == 'COMMON_EQUITY' and c.gate_status != 'EXCLUDED' and c.event_status not in {'TERMINAL','CANCELLED','TERMINATED'}

def _currency_m(amount, currency):
    prefix = {'CAD':'C$', 'USD':'US$', 'AUD':'A$', 'HKD':'HK$', 'NZD':'NZ$', 'SGD':'S$', 'EUR':'€', 'GBP':'£'}.get(currency, currency + ' ')
    return prefix + _m(amount).removeprefix('$')

def _capital_terms(cap):
    parts=[]
    if cap:
        parts.append('Capital context: ' + cap['assessment'])
        if 'authorized_capacity_increase' in cap: parts.append(f"Authorized capacity +{cap['authorized_capacity_increase']:,.0f}; capacity alone is not issued shares")
        if cap.get('read_only'):parts.append('Historical financial evidence only; not added to current common/FD')
        if cap.get('classification'):parts.append(cap['classification']+' / current FD impact: '+cap.get('current_fd_impact','UNKNOWN'))
        if cap.get('source_conflict'):parts.append('Conflicting same-transaction amount/currency or retirement extent; financing link remains UNKNOWN')
        if cap.get('financing_date'):parts.append('Financing completed: '+cap['financing_date'])
        if cap['actual_common_issued'] is not None: parts.append(f"{'Historical' if cap.get('read_only') else 'Actual'} common issued in this {'transaction' if cap.get('read_only') else 'event'}: {cap['actual_common_issued']:,.0f}")
        if cap.get('actual_common_equivalent_shares') is not None: parts.append(f"Completed common or pre-funded warrant equivalents: {cap['actual_common_equivalent_shares']:,.0f}; common/warrant split unresolved")
        if cap.get('planned_common_equivalent_shares') is not None: parts.append(f"Planned common or equivalent total: {cap['planned_common_equivalent_shares']:,.0f}; not issued yet")
        if cap['issuance_increase_pct'] is not None: parts.append(f"Issued/pre-common: {cap['issuance_increase_pct']:.2f}%; existing-holder ownership reduction: {cap['existing_holder_ownership_reduction_pct']:.2f}%")
        elif cap['actual_common_issued']: parts.append('Pre-transaction common shares unresolved; dilution percentage unavailable')
        parts.append('Use of proceeds: ' + ', '.join(cap['use_of_proceeds']))
        if cap.get('reissued_instrument_identities'):parts.append('Issued/reissued senior instruments require matching: '+', '.join(cap['reissued_instrument_identities']))
        for claim in cap['retirements']:
            amount=_currency_m(claim['claim_amount'],claim['currency']) if claim['claim_amount'] is not None else 'amount unresolved'
            if claim.get('cash_paid') is not None:amount='Redemption cash '+_currency_m(claim['cash_paid'],claim['currency'])+'; liquidation-claim amount '+amount
            date=' / '+claim['transaction_date'] if claim.get('transaction_date') else ' / action date unresolved'
            link='' if claim.get('funding_link_confirmed') else ' / financing-use link unresolved'
            parts.append(f"{claim['identity'] or claim['instrument_type']}: {amount} / {claim['status']}"+date+link)
            if claim.get('retired_instrument_units') is not None:parts.append(f"Retired instrument units: {claim['retired_instrument_units']:,.0f}; units are not common shares or dollar claims")
            if claim.get('remaining_instrument_units') is not None:parts.append(f"Same-class remaining units: {claim['remaining_instrument_units']:,.0f}; partial retirement" if claim['remaining_instrument_units'] else 'Source reports zero remaining units')
        if cap.get('annual_fixed_charge_reduction_usd') is not None: parts.append(f"Source-reported annual fixed-charge reduction: {_currency_m(cap['annual_fixed_charge_reduction_usd'], 'USD')}")
        if cap.get('removed_fd_equivalents'): parts.append(f"Retired instrument FD equivalents removed after matching: {cap['removed_fd_equivalents']:,.0f}")
        if cap['reconciliation_required']: parts.append('FD reconciliation pending; context does not waive dilution risk or promote PASS')
    return parts

def _terms(c):
    t=c.event_terms; parts=_capital_terms(t.get('capital_context', {}))
    seen={json.dumps(t.get('capital_context', {}),sort_keys=True)}
    for record in t.get('capital_context_history', []):
        cap=record['context'];key=json.dumps(cap,sort_keys=True)
        if key in seen:continue
        seen.add(key)
        parts.append('Capital filing '+str(record.get('filed') or record.get('accession') or 'date unresolved'))
        parts.extend(_capital_terms(cap))
        if record.get('sources'):parts.append('Capital source: '+', '.join(record['sources']))
    if t.get('capital_structure_action') == 'DEBT_EQUITY_EXCHANGE': parts.append('Debt exchanged for common stock; incremental shares require reconciliation')
    if t.get('consideration_type') == 'STOCK':
        parts.append('Stock consideration')
        if 'legacy_holder_ownership_pct' in t: parts.append(f"Legacy holders: approximately {t['legacy_holder_ownership_pct']:g}%")
        if 'target_and_financing_ownership_pct' in t: parts.append(f"Target and financing holders: approximately {t['target_and_financing_ownership_pct']:g}%")
        if t.get('ownership_subject_to_closing_adjustments'): parts.append('Pro forma ownership subject to closing adjustments; not a current FD share count')
    if t.get('cvr_basis'): parts.append(t['cvr_basis'] + '; payment may be zero')
    if t.get('cvr_distribution_status') == 'CONTEMPLATED': parts.append('CVR distribution contemplated, subject to declaration and closing')
    if 'cash_per_share_usd' in t:
        cash = t['cash_per_share_usd']
        parts.append(f"Cash at closing: ${cash:.2f}/share" if isinstance(cash, (int, float)) and not isinstance(cash, bool) else "Cash at closing: UNVERIFIED (per-share amount unresolved)")
    if 'stock_exchange_ratio' in t:
        security = t.get('stock_consideration_ticker') or t.get('stock_consideration_security', 'consideration security')
        parts.append(f"Stock at closing: {t['stock_exchange_ratio']:g} shares of {security} per existing common share")
    if t.get('cash_adjustment_direction') == 'DOWNWARD': parts.append('Cash is subject to downward adjustment for a net working capital shortfall; the stated amount is not a guaranteed floor')
    if 'rights_offering_shares' in t: parts.append(f"Rights offering: {t['rights_offering_shares']:,} common shares at ${t['rights_subscription_price_usd']:.2f}; gross proceeds {_m(t['rights_gross_proceeds_usd'])}")
    if 'backstop_exchange_common_shares' in t: parts.append(f"Backstop exchange: {t['backstop_exchange_common_shares']:,} common shares to be issued")
    if 'combined_notes_principal_reduction_usd' in t: parts.append(f"Expected notes principal reduction: {_m(t['combined_notes_principal_reduction_usd'])}, combining exchange and par redemptions")
    if 'expected_post_transaction_common_shares' in t: parts.append(f"Expected post-transaction issued common shares: {t['expected_post_transaction_common_shares']:,}; requires reconciliation and is not the current FD share count")
    for key, label in [('new_common_shares_issued_reported', 'New common shares issued'), ('replacement_options_reported', 'Replacement options'), ('replacement_warrants_reported', 'Replacement warrants'), ('source_reported_post_merger_common_shares', 'Post-merger common shares'), ('source_reported_post_merger_fd_shares', 'Post-merger fully diluted shares')]:
        if key in t: parts.append(f"{label}, as reported: {t[key]:,}")
    if t.get('reported_share_units') == 'POST_REVERSE_SPLIT': parts.append('Reported share quantities reflect the reverse split')
    if t.get('capital_counts_require_reconciliation'): parts.append('Reported capital counts require reconciliation; computed FD economics remain unavailable')
    if 'post_transaction_ticker' in t: parts.append(f"Post-merger ticker: {t['post_transaction_ticker']}")
    if 'merger_terms_source_date' in t: parts.append(f"Consideration retained from the {t['merger_terms_source_date']} same-counterparty agreement; latest regulatory update retained")
    if t.get('closing_evidence'):parts.append('Actual transaction closing: '+t.get('transaction_date','date unresolved')+'; lifecycle source '+str(t.get('lifecycle_source_accession','unresolved')))
    if t.get('economics_reconciliation_required'):parts.append('Revised transaction economics unresolved; earlier affected terms invalidated')
    if t.get('cvr_conditional'):
        parts.append('CVR: contingent; ' + ('non-tradable' if t.get('cvr_transferable') is False else 'transfer terms require review'))
    if 'illustrative_total_per_share_usd' in t: parts.append(f"Full-performance illustration: ${t['illustrative_total_per_share_usd']:.2f}; per-share CVR varies, not a fixed guaranteed payout")
    if 'distribution_per_share_usd' in t: parts.append(f"Distribution: ${t['distribution_per_share_usd']:.2f}/share ({t.get('distribution_status','UNKNOWN')})")
    for key in ('record_date','payment_date','ex_dividend_date','last_trading_date','dissolution_date'):
        if key in t: parts.append(f"{key}: {t[key]}" + (' (planned)' if key in {'last_trading_date','dissolution_date'} else ''))
    if t.get('due_bills'): parts.append('Due bills apply; record date alone does not establish distribution entitlement')
    if 'new_warrant_shares' in t: parts.append(f"New warrants: {t['new_warrant_shares']:,} shares at ${t['new_warrant_exercise_price_usd']:.2f}; reconcile with outstanding baseline")
    if 'sale_price_amount' in t:
        price = _currency_m(t['sale_price_amount'], t['sale_price_currency'])
        if t.get('sale_payment_type') == 'CASH': price += ' cash'
        if t.get('usd_equivalent_source') == 'ISSUER_DISCLOSED': price += f" (~{_currency_m(t['sale_price_estimate_usd'], 'USD')}, issuer disclosed)"
        parts.append('Purchase price: ' + price)
    elif 'sale_price_estimate_usd' in t: parts.append(f"Sale price estimate: {_m(t['sale_price_estimate_usd'])}")
    if 'earnout_max_amount' in t: parts.append(f"Earnout: up to {_currency_m(t['earnout_max_amount'], t['earnout_currency'])} (contingent)")
    if 'repurchase_total_usd' in t: parts.append(f"Repurchase cap: {_m(t['repurchase_total_usd'])} total, increase {_m(t['repurchase_increment_usd'])}" + (' (conditional on closing)' if t.get('repurchase_conditional') else ''))
    if c.dilution.pending_stock_consideration_usd is not None: parts.append(f"Pending stock consideration: ${c.dilution.pending_stock_consideration_usd/1e6:.3f}M; incremental share count unresolved")
    return '; '.join(parts) or c.event_summary

def _prior_watch_tickers(cfg):
    prior = cfg.get("_prior_watch_tickers")
    if prior is None and (path := os.environ.get("SSM_PRIOR_WATCH_STATE")):
        try:
            prior = json.loads(Path(path).read_text(encoding="utf-8"))
        except (ValueError, OSError):
            return None
    if isinstance(prior, list) and all(isinstance(ticker, str) and ticker for ticker in prior):
        return set(prior)
    return None


def write_outputs(candidates,cfg,out_dir):
    out=Path(out_dir); out.mkdir(parents=True,exist_ok=True)
    scope = cfg.get("_scan_scope", "FULL")
    watch = [c for c in candidates if c.gate_status == "WATCH"]
    prior_watch = _prior_watch_tickers(cfg)
    watch_additions = [
        {"ticker": c.ticker, "name": c.name or c.ticker,
         "reason": " | ".join(dict.fromkeys(c.data_warnings)) or c.event_summary or
                   "Source-specific WATCH reason unavailable."}
        for c in watch if prior_watch is None or c.ticker not in prior_watch
    ]
    seen = cfg.get("_seen_filings")
    if seen is not None:
        watched = {c.ticker for c in watch}
        if scope == "INCREMENTAL_DELTA" and prior_watch is not None:
            watched.update(prior_watch - {c.ticker for c in candidates})
        seen = {**seen, "watch_tickers": sorted(watched)}
        (out / "seen_filings.json").write_text(
            json.dumps(seen, ensure_ascii=False, sort_keys=True) + "\n", encoding="utf-8")

    flat=[]
    for c in candidates:
        d=c.to_dict(); dil=d.pop("dilution")
        if not _active_common(c):
            d['fd_ratio']=None
            for key in dil: dil[key]=None
        d.update({f"dilution_{k}":v for k,v in dil.items()})
        for key in ('event_terms','event_sources','event_history','validation_audit'): d[key]=json.dumps(d[key],ensure_ascii=False,sort_keys=True)
        d["data_warnings"]=" | ".join(d.get("data_warnings") or []); flat.append(d)
    if flat:
        with (out/"candidates.csv").open("w",newline="",encoding="utf-8-sig") as f: w=csv.DictWriter(f,fieldnames=list(flat[0].keys()));w.writeheader();w.writerows(flat)
    else:(out/"candidates.csv").write_text("",encoding="utf-8")
    with (out/"dilution_check.csv").open("w",newline="",encoding="utf-8-sig") as f:
        fields=["ticker","common_shares","near_fd_shares","strict_fd_shares","fd_ratio","pre_funded_warrants_outstanding","ordinary_warrants_outstanding","warrant_units_as_of","atm_remaining_usd","atm_ratio","confidence","source"];w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for c in candidates:
            if not _active_common(c):
                w.writerow({'ticker':c.ticker,'source':'Excluded: capital metrics are not applicable'})
                continue
            w.writerow({"ticker":c.ticker,"common_shares":c.dilution.common_shares,"near_fd_shares":c.dilution.near_fd_shares if c.dilution.confidence != 'low' else None,"strict_fd_shares":c.dilution.strict_fd_shares if c.dilution.confidence != 'low' else None,"fd_ratio":c.dilution.fd_ratio,"pre_funded_warrants_outstanding":c.dilution.pre_funded_warrants_outstanding,"ordinary_warrants_outstanding":c.dilution.ordinary_warrants_outstanding,"warrant_units_as_of":c.dilution.warrant_units_as_of,"atm_remaining_usd":c.dilution.atm_remaining_usd,"atm_ratio":c.atm_ratio(),"confidence":c.dilution.confidence,"source":c.dilution.source})
    with (out/"event_ledger.csv").open("w",newline="",encoding="utf-8-sig") as f:
        fields=["ticker","security_type","event_date","most_recent_filing_date","form","event_type","event_status","event_proof","accession","summary","event_terms","event_sources","event_history","event_selection_reason","gate_status","bucket"];w=csv.DictWriter(f,fieldnames=fields);w.writeheader()
        for c in candidates:w.writerow({"ticker":c.ticker,"security_type":c.security_type,"event_date":c.latest_event_date,"most_recent_filing_date":c.most_recent_filing_date,"form":c.latest_event_form,"event_type":c.event_type,"event_status":c.event_status,"event_proof":c.event_proof,"accession":c.latest_event_accession,"summary":c.event_summary,"event_terms":json.dumps(c.event_terms,sort_keys=True),"event_sources":json.dumps(c.event_sources),"event_history":json.dumps(c.event_history,sort_keys=True),"event_selection_reason":c.event_selection_reason,"gate_status":c.gate_status,"bucket":c.bucket})
    ma_discoveries = [c for c in candidates if c.discovery_status == "M&A_DISCOVERY_REVIEW_REQUIRED"]
    action_candidates=[c for c in candidates if c.bucket=="A_RESEARCH_NOW"]
    safe=bool(action_candidates) and all(_active_common(c) and c.gate_status=="PASS" and c.financial_review_complete and c.event_review_complete for c in action_candidates)
    q={"SAFE_TO_ACT":safe,"sec_discovery_mode":cfg.get("_sec_discovery_mode","unknown"),"candidate_count":len(candidates),"financial_review_incomplete_count":sum(not c.financial_review_complete for c in candidates),"data_hold_count":sum(c.gate_status=="DATA_HOLD" for c in candidates),"pass_count":sum(c.gate_status=="PASS" for c in candidates),"watch_count":sum(c.gate_status=="WATCH" for c in candidates),"reject_count":sum(c.gate_status=="REJECT" for c in candidates)}
    q["ma_discovery_count"] = len(ma_discoveries)
    q["ma_asset_buyer_count"] = sum(c.event_terms.get("ma_role") == "ASSET_BUYER" for c in candidates)
    q["ma_acquirer_count"] = sum(c.event_terms.get("ma_role") == "ACQUIRER" for c in candidates)
    q["ma_target_count"] = sum(c.event_terms.get("ma_role") == "TARGET" for c in candidates)
    q["ma_variable_offer_count"] = sum(bool(c.event_terms.get("variable_offer_review_required")) for c in candidates)
    q["ma_nonpositive_spread_count"] = sum(
        isinstance(c.event_terms.get("gross_cash_spread_pct"), (int, float))
        and c.event_terms["gross_cash_spread_pct"] <= 0 for c in candidates)
    q["ma_acquirer_8k_reads"] = cfg.get("_ma_acquirer_8k_reads", 0)
    q["ma_ownership_reads"] = cfg.get("_ma_ownership_reads", 0)
    q["ma_ownership_budget_exceeded_count"] = cfg.get("_ma_ownership_budget_exceeded_count", 0)
    q["ma_unmatched_form_count"] = cfg.get("_ma_discovery_form_unmatched_count", 0)
    q["ma_budget_exceeded_count"] = cfg.get("_ma_8k_budget_exceeded_count", 0)
    q["ma_unresolved_filings"] = cfg.get("_ma_unresolved_filings", [])
    q["ma_discovery_partial"] = cfg.get("_ma_discovery_partial", False)
    q["scan_scope"] = scope
    q["watch_baseline_available"] = prior_watch is not None
    q["watch_additions"] = watch_additions
    q["incremental_source_run_id"] = cfg.get("_incremental_source_run_id")
    q["discovered_filing_count"] = cfg.get("_discovered_filing_count")
    q["new_filing_count"] = cfg.get("_new_filing_count")
    q['excluded_count']=sum(c.gate_status=='EXCLUDED' for c in candidates)
    q['active_common_count']=sum(_active_common(c) for c in candidates)
    # Gate counts and presentation counts must agree. Scores rank candidates;
    # they may not silently convert a WATCH or PASS into a rejected row.
    q['watch_reported_count']=sum(c.gate_status=='WATCH' for c in candidates)
    q['lower_priority_pass_count']=sum(c.gate_status=='PASS' and c.bucket!='A_RESEARCH_NOW' for c in candidates)
    q['gate_bucket_mismatch_count']=sum(
        (c.gate_status=='WATCH' and c.bucket not in {'B_WATCH','C_SPECULATIVE'})
        or (c.gate_status=='PASS' and c.bucket not in {'A_RESEARCH_NOW','B_WATCH','C_SPECULATIVE'})
        for c in candidates
    )
    q['completed_merger_fd_hold_count']=sum(
        c.gate_status=='DATA_HOLD' and c.event_status=='COMPLETED'
        and 'MERGER' in c.event_type for c in candidates
    )
    q['financial_review_incomplete_count']=sum(_active_common(c) and not c.financial_review_complete for c in candidates)
    audit=summarize_invariants(candidates)
    q['invariant_violation_count']=sum(r['violations'] for r in audit['invariants'].values())
    if q['invariant_violation_count'] or q['ma_discovery_partial']:
        safe = q['SAFE_TO_ACT'] = False
    q['quality_status'] = 'REVIEW_REQUIRED' if q['invariant_violation_count'] or q['ma_discovery_partial'] else 'CHECKS_PASSED'
    (out/'validation_audit.json').write_text(json.dumps(audit,indent=2),encoding='utf-8')
    (out/"quality.json").write_text(json.dumps(q,indent=2),encoding="utf-8")
    top=[c for c in candidates if c.gate_status=="PASS" and c.bucket=="A_RESEARCH_NOW"][:cfg["max_candidates"]]
    # Do not use bucket alone to decide which gate-status rows are reported.
    secondary_pass=[c for c in candidates if c.gate_status=="PASS" and c.bucket!="A_RESEARCH_NOW"]
    reject=[c for c in candidates if c.gate_status=="REJECT"][:10]
    hold=[c for c in candidates if c.gate_status=="DATA_HOLD"][:10]
    completed_merger_hold=[c for c in candidates
                           if c.gate_status=="DATA_HOLD" and c.event_status=="COMPLETED"
                           and "MERGER" in c.event_type][:15]
    md=["# Special Situation Microcap — latest","",f"**SAFE_TO_ACT: {'TRUE' if safe else 'FALSE'}**",
        "",f"Gate totals: PASS {q['pass_count']} / WATCH {q['watch_count']} / DATA_HOLD {q['data_hold_count']}.",
        f"WATCH rows displayed: {len(watch)}; gate/bucket mismatches: {q['gate_bucket_mismatch_count']}.",""]
    if scope == "INCREMENTAL_DELTA":
        md += [
            "","**INCREMENTAL DELTA ONLY — NOT A COMPLETE MARKET SNAPSHOT.**",
            f"Prior checkpoint run: {cfg.get('_incremental_source_run_id') or 'unresolved'}.",
            f"Newly discovered filings: {cfg.get('_new_filing_count')}; "
            "historical candidates not automatically revalidated.",
            "PASS/WATCH counts below include only issuers with newly discovered filings or explicit watchlist checks.",
            ""
        ]
    md += ["", "## New WATCH entries", ""]
    if prior_watch is None:
        md.append("Previous WATCH baseline unavailable. Current WATCH entries are shown with unverified membership changes.")
    if not watch_additions:
        md.append("- None")
    for row in watch_additions:
        md.append(f"- **{row['ticker']} — {row['name']}** — {row['reason']}")
    if ma_discoveries:
        md += ["", f"## M&A DISCOVERY / REVIEW REQUIRED — {len(ma_discoveries)} targets", "",
               "**Discovery only: DATA_HOLD is not approval; REJECT is not an investment opportunity. Tender cash is not guaranteed profit.**", ""]
        for c in ma_discoveries:
            t = c.event_terms.get("third_party_discovery", c.event_terms)
            price = t.get("cash_per_share_usd")
            price_text = f"${price:g} cash per share (unreconciled)" if price is not None else "price unresolved"
            if t.get("nonbinding_proposal_review_required"):
                proposed = t.get("proposed_price_per_share_usd")
                price_text = (f"${proposed:g} proposed per share (non-binding; not guaranteed cash)"
                              if proposed is not None else "non-binding proposal; price unresolved")
            md += [
                f"- **{c.ticker}** — {c.name} / {c.event_status} / gate {c.gate_status}; "
                f"{price_text}; consideration {t.get('consideration_type', 'UNVERIFIED')}; "
                f"source {t.get('source_form', 'SEC filing')} {t.get('discovery_accession', 'unresolved')}.",
                "  Target identity: " + t.get("counterparty_identification", "unresolved")
                + "; financing condition: " + t.get("financing_condition", "UNVERIFIED")
                + "; regulatory approvals: " + t.get("regulatory_approval", "UNVERIFIED")
                + "; minimum tender: " + t.get("minimum_tender", "UNVERIFIED") + ".",
                "  Sources: " + ", ".join(f"[SEC {i+1}]({url})" for i, url in enumerate(c.event_sources)),
            ]
    if q["ma_discovery_partial"]:
        md += ["", "**M&A discovery coverage incomplete:** "
               f"{q['ma_budget_exceeded_count']} acquirer 8-K filings outside inspection budget; "
               f"{q['ma_ownership_budget_exceeded_count']} ownership filings outside inspection budget; "
               f"{q['ma_unmatched_form_count']} third-party forms unresolved or not retrieved. "
               "No inferred PASS.", ""]
    for unresolved in q['ma_unresolved_filings'][:50]:
        md.append("- Unresolved source: " + str(unresolved.get('form', '')) + " / "
                  + str(unresolved.get('accession', '')) + "; " + str(unresolved.get('reason', ''))
                  + "; " + str(unresolved.get('source', '')))
    ma_roles = [c for c in candidates if
                c.event_terms.get("ma_role") in {"ASSET_BUYER", "ACQUIRER", "TARGET"}
                or c.event_terms.get("variable_offer_review_required")]
    if ma_roles:
        md += ["", "## M&A ECONOMICS & ROLE AUDIT — read-only, no trade approval", "",
               f"Asset buyers: {q['ma_asset_buyer_count']}; acquirers: {q['ma_acquirer_count']}; "
               f"targets: {q['ma_target_count']}; variable offers: {q['ma_variable_offer_count']}; "
               f"nonpositive cash spreads: {q['ma_nonpositive_spread_count']}.", ""]
        for c in ma_roles[:30]:
            terms = c.event_terms.get("third_party_discovery", c.event_terms)
            source = c.event_sources[0] if c.event_sources else "source unresolved"
            p = terms.get("cash_per_share_usd")
            cash = "cash price unresolved" if p is None else f"cash per common share: USD {p:g}"
            if terms.get("variable_offer_review_required"):
                cash = ("VARIABLE AGGREGATE CASH, NOT FIXED PER-SHARE; "
                        "debt, record-date denominator and FD unresolved")
            spread = terms.get("gross_cash_spread_pct", c.event_terms.get("gross_cash_spread_pct"))
            if isinstance(spread, (float, int)):
                cash += f"; indicative gross spread {spread:+.2f}%"
            md += [f"- **{c.ticker}** — {terms.get('ma_role', 'UNVERIFIED')} / "
                   f"{c.event_status} / {c.gate_status}. {cash}.",
                   f"  SEC source: {source}; filing accession: {c.latest_event_accession or 'unknown'}"]
        if len(ma_roles) > 30:
            md += [f"- {len(ma_roles) - 30} additional M&A-role records: inspect candidates.csv.", ""]
    material=[c for c in candidates if _active_common(c) and (
        c.event_type in MERGER_KINDS | {'LIQUIDATION_DISTRIBUTION'} or
        (c.event_type == 'DEBT_RESTRUCTURING' and c.event_terms.get('materiality') == 'STRUCTURAL') or
        c.dilution.pending_stock_consideration_usd is not None or
        any(k in c.event_terms for k in ('capital_context','capital_context_history','new_warrant_shares','sale_price_amount','sale_price_estimate_usd','repurchase_total_usd')))]
    if material:
        md += ['## Material special situations — source review required','']
        for c in material:
            md += [f"- **{c.ticker}** — {c.event_type} / {c.event_status} / {c.gate_status}. {_terms(c)}.",
                   '  Sources: ' + ', '.join(f'[SEC {i+1}]({url})' for i,url in enumerate(c.event_sources))]
    financial_history=[c for c in candidates if _active_common(c) and c.event_terms.get('financial_capital_context_history')]
    if financial_history:
        md += ['', '## Financial capital history — read-only, not a current catalyst', '']
        for c in financial_history:
            for record in c.event_terms['financial_capital_context_history']:
                md += [f"- **{c.ticker}** — {record['form']} filed {record.get('filed') or 'date unresolved'}. "+'; '.join(_capital_terms(record['context'])),
                       '  Sources: '+', '.join(f'[SEC {i+1}]({url})' for i,url in enumerate(record.get('sources',[])))]
    if not top:md += ["## NO CANDIDATE",""]
    else:
        md += ["## A — RESEARCH NOW","","|Ticker|Price|Basic MC|Near-FD MC|Strict FD MC|Event|Proof|10-Q/K|Score|","|---|---:|---:|---:|---:|---|---:|---|---:|"]
        for c in top:md.append(f"|{c.ticker}|{_m(c.price)}|{_m(c.basic_market_cap())}|{_m(c.near_fd_market_cap())}|{_m(c.strict_fd_market_cap())}|{c.event_type}|{c.event_proof}|{c.latest_financial_form or ''} {c.latest_financial_filing_date or ''}|{c.priority_score}|")
    if secondary_pass:
        md += ["", "## PASS — LOWER PRIORITY (not actionable without further research)", ""]
        for c in secondary_pass:
            md.append(f"- **{c.ticker}** — {c.bucket}, gate PASS, score {c.priority_score}.")
    if completed_merger_hold:
        md += ["", f"## COMPLETED MERGERS — FD RECONCILIATION PENDING ({q['completed_merger_fd_hold_count']})", ""]
        for c in completed_merger_hold:
            md.append(
                f"- **{c.ticker}** — {c.event_type} / COMPLETED / DATA_HOLD. "
                f"Common evidence: {c.common_shares_source or 'not dated'}; "
                f"FD confidence: {c.dilution.confidence}; "
                f"unresolved: {'; '.join(c.data_warnings[:3]) or 'current cap table not reconciled'}."
            )
    for title,arr in [("B/C — WATCH",watch),("DATA HOLD",hold),("REJECT",reject)]:
        md += ["",f"## {title}",""]
        if not arr:md.append("- None")
        for c in arr:md.append(f"- **{c.ticker}** — {c.bucket}, {c.event_type} / {c.event_status}, score {c.priority_score}. {'; '.join(c.data_warnings[:3])}")
    excluded=[c for c in candidates if c.gate_status=='EXCLUDED']
    md += ['',f'## EXCLUDED — {len(excluded)} securities','']
    for c in excluded[:20]: md.append(f"- **{c.ticker}** — {c.security_type} / {c.event_status}. {'; '.join(c.data_warnings[:2])}")
    (out/"latest.md").write_text("\n".join(md),encoding="utf-8")
