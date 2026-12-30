from __future__ import annotations
import re
from typing import Tuple
from .financial_review import visible_filing_text
from .transactions import MODAL_MAY, closing_evidence, reverse_structure, sentences


def operative_text(text: str) -> str:
    """Read the transaction narrative, excluding cover and cautionary boilerplate."""
    t = visible_filing_text(text)
    item = re.search(r'\bIntroductory\s+Note\b|\bItem\s+(?:1\.01|2\.01|7\.01|8\.01)\b', t, re.I)
    if item:
        t = t[item.start():]
    t = re.split(r'\bItem\s+9\.01\b|\bSIGNATURES?\b|Forward[- ]Looking Statements|Certain statements contained in', t, maxsplit=1, flags=re.I)[0]
    return t

EVENT_KEYWORDS = {
    "MERGER_UNVERIFIED": [r"\bmerger agreement\b", r"\breverse merger\b", r"\bbusiness combination\b", r"\bmerger consideration\b", r"agreement and plan of merger"],
    "ASSET_SALE_ACQUISITION": [r"\bacquisition\b", r"\bacquire[sd]?\b", r"\basset sale\b", r"\bdisposition\b", r"\bpurchase agreement\b"],
    "STRATEGIC_INVESTMENT_PIPE": [r"\bstrategic investment\b", r"\bprivate placement\b", r"\bpipe\b", r"\bsecurities purchase agreement\b"],
    "DEBT_RESTRUCTURING": [r"\bredemption\b", r"\brefinanc", r"\bdebt repayment\b", r"\bdebt extinguish", r"\bnotes? repaid\b"],
    "LARGE_CONTRACT": [r"\bmaster services agreement\b", r"\bpurchase order\b", r"\bcontract value\b", r"\bgovernment contract\b", r"\btake-or-pay\b"],
    "BUSINESS_PIVOT": [r"\bstrategic pivot\b", r"\btransition(?:ing)? to\b", r"\brebrand", r"\bname change\b", r"\bai infrastructure\b", r"\bdata center\b", r"\bgpu\b", r"\bbitcoin treasury\b", r"\brobotics\b"],
    "LISTING_CAPITAL_STRUCTURE": [r"\breverse stock split\b", r"\bminimum bid price\b", r"\bnasdaq deficiency\b", r"\bwarrant inducement\b"]
}

MERGER_KINDS = {'MERGER_REVERSE_MERGER', 'MERGER_CASH_CVR', 'REVERSE_MERGER_CVR',
                'MERGER_CVR_UNVERIFIED', 'MERGER_CASH_STOCK', 'MERGER_STOCK',
                'MERGER_CASH','MERGER_STOCK_CVR','MERGER_UNVERIFIED','REVERSE_MERGER'}


def completed_merger(t):
    return bool(closing_evidence(t))


# Securities trades by reporting persons are not issuer asset transactions.
# Ownership filings use acquisition/disposition vocabulary for shares, so an
# asset label needs an asset/business object, never share language alone.
SECURITIES_CONTEXT = re.compile(
    r'beneficial ownership|reporting persons?|shares? of (?:common )?stock|'
    r'(?:sales?|purchases?|transactions?) (?:of|in) (?:common )?(?:stock|shares)|'
    r'common (?:shares|stock)|open market|item 5\(c\)|dispose or direct the disposition|'
    r'power to (?:vote|dispose)', re.I)
ASSET_OBJECT = re.compile(
    r'\bassets?\b|\bbusiness\b|\bdivision\b|\bsubsidiar\w*\b|\bsegment\b|'
    r'\bproperties\b|\boperations\b|\bplants?\b|\bfacilit\w*\b', re.I)
ASSET_TRANSACTION = re.compile(
    r'asset (?:purchase|sale) agreement|(?:sale|acquisition|disposition|purchase) of '
    r'(?:the |its |certain |substantially all )?(?:[\w-]+ ){0,4}?(?:assets?|business|division|'
    r'subsidiar\w*|segment|operations)|(?:sold|acquired|purchased) (?:the |its |certain )?'
    r'(?:[\w-]+ ){0,4}?(?:assets?|business|division|subsidiar\w*|segment|operations)|'
    # Selling a whole subsidiary (100% / all issued shares of a wholly
    # owned subsidiary) is a business disposition, unlike a reporting
    # person's noncontrolling stake in the issuer.
    r'(?:sell|sale of|acquire|acquisition of|disposition of).{0,60}?'
    r'(?:100%|all of the issued shares|all issued shares|'
    r'all of the outstanding shares).{0,120}?subsidiar\w*|'
    r'(?:sale|disposition) of (?:the |its )?(?:[\w-]+ ){0,4}?subsidiar\w*|'
    r'completion of (?:acquisition or disposition|disposition or acquisition) of assets', re.I)


def asset_transaction_evidence(t):
    """Operative asset/business deal clauses, excluding securities trades."""
    evidence = []
    for sentence in sentences(t):
        if ASSET_TRANSACTION.search(sentence) and not re.search(
                r'\bif\b|\bwould\b|' + MODAL_MAY + r'|\bpropos\w*\b|\bconsider\w*\b', sentence, re.I):
            evidence.append(sentence)
    return evidence


# The object of a closing verb decides what closed. Securities objects
# (shares, warrants, notes...) never close an asset deal, and asset words
# elsewhere in the sentence (a signed agreement in another clause, a use
# of proceeds such as "to finance its operations") do not supply one.
SECURITIES_OBJECT = re.compile(
    r'\b(?:shares?|stock|warrants?|options?|notes?|securities|units?|bonds?|'
    r'debentures?|beneficial ownership|convertible|preferred|common stock)\b', re.I)
_CLOSING_VERB = r'(?:completed|consummated|closed|effected)'
_TRANSACTION_NOUN = r'(?:sale|acquisition|disposition|purchase)'
# Object phrase after "of": stop at purpose/price/source adjuncts so words
# there ("to finance its operations", "for cash") are not the object.
_OBJECT = (r'(?P<object>[^,;.]{1,80}?)(?=\s+(?:pursuant|for|to|from|under|'
           r'in connection|as contemplated|was|were|has been|have been|'
           r'occurred)\b|[,;.]|$)')


# A named company as the object ("acquisition of Seller Corp") is explicit
# evidence of a business transaction even without an asset word.
ENTITY_OBJECT = re.compile(
    r'\b(?:corp|corporation|inc|llc|ltd|limited|company|holdings|'
    r'group|partners|lp|llp)\b\.?$', re.I)
# Objects that are never an asset/business disposition by themselves:
# ordinary-course subscription sales, debt issuance to investors, and a
# reporting person's noncontrolling stake are revenue, financing, and a
# securities position change respectively.
NON_ASSET_OBJECT = re.compile(
    r'\bsubscriptions?\b|\bunsecured debt\b|\bdebt securities\b|'
    r'\bnon[- ]?controlling (?:membership )?(?:interest|stake|equity)\b|'
    r'\bminority (?:membership )?(?:interest|stake)\b|'
    r'\bmembership interests?\b', re.I)
# An interest/stake IN an entity is a position in that entity, not the
# entity itself: "non-controlling membership interest in an affiliated
# LLC" must not borrow the trailing LLC suffix as company-acquisition
# evidence. Only an object that is the entity ("acquisition of Seller
# Corp") counts.
STAKE_IN_ENTITY = re.compile(
    r'\b(?:interest|stake|equity) in\b.{0,60}\b(?:corp|corporation|inc|'
    r'llc|ltd|limited|company|holdings|group|partners|lp|llp)\b\.?$', re.I)


def _asset_object_ok(transaction, obj):
    obj = obj.strip()
    if not obj or SECURITIES_OBJECT.search(obj):
        return False
    if NON_ASSET_OBJECT.search(obj):
        return False
    if STAKE_IN_ENTITY.search(obj):
        return False
    # Explicit evidence only: the object itself must name assets, a
    # business/division/segment/operations being transferred, or a
    # specific company being acquired or sold. A bare sale/acquisition/
    # disposition of anything else (subscriptions, debt, a stake, "the
    # transaction") proves nothing about an asset deal.
    if ASSET_OBJECT.search(obj):
        return True
    return bool(ENTITY_OBJECT.search(obj))


def _clauses(sentence):
    return re.split(r';\s*|,\s+(?:and|but|while|whereas)\s+|'
                    r'\s+(?:while|whereas)\s+', sentence)


def asset_closing_evidence(t):
    """Past-tense closing bound to an asset/business transaction object.

    The closing verb must govern the asset transaction itself, in the
    same clause: a share purchase completed in another clause, or asset
    vocabulary elsewhere in the sentence, never closes an asset deal.
    """
    patterns = [
        # completed/closed the sale|acquisition|disposition|purchase of X
        re.compile(r'\b' + _CLOSING_VERB + r'\b(?:\s+on)?\s+(?:the\s+|its\s+|'
                   r'their\s+)?(?P<txn>' + _TRANSACTION_NOUN + r')\s+of\s+' +
                   _OBJECT, re.I),
        # the sale|acquisition|disposition|purchase of X was completed
        # (the object phrase ends before was/were/has been/have been)
        re.compile(r'\b(?P<txn>' + _TRANSACTION_NOUN + r')\s+of\s+' +
                   _OBJECT + r'\s+(?:was|were|has been|have been)\s+' +
                   _CLOSING_VERB + r'\b', re.I),
        # the closing of the sale|acquisition|disposition|purchase of X
        # occurred -- same asset-object test as every other pattern, so
        # closing a warrant/share purchase is not an asset closing
        re.compile(r'\bclosing\s+of\s+(?:the\s+|its\s+|their\s+)?'
                   r'(?P<txn>' + _TRANSACTION_NOUN + r')\s+of\s+' +
                   _OBJECT + r'\s+(?:occurred|was completed|'
                   r'was consummated|has occurred)\b', re.I),
    ]
    # Asset-named closings only. The Item 2.01 caption ("Completion of
    # Acquisition or Disposition of Assets") is a form heading and is
    # never closing evidence by itself; the body must report the closing.
    closing_of = re.compile(
        r'\bclosing\s+of\s+(?:the\s+)?asset (?:purchase|sale|acquisition|'
        r'disposition)(?:\s+agreement)?\b[^,;.]{0,40}?'
        r'\b(?:occurred|completed|consummated|closed)\b|'
        r'\b(?:completed|consummated|closed)\b(?:\s+on)?\s+(?:the\s+)?'
        r'asset (?:purchase|sale|acquisition|disposition)(?:\s+agreement)?\b',
        re.I)
    # Whole-subsidiary closings: the object is shares, but 100% / all
    # issued shares of a (wholly owned) subsidiary is the whole business,
    # so the blanket securities-object exclusion must not block it. The
    # subsidiary must directly modify the company being sold: it is the
    # object head ("shares of the wholly owned subsidiary") or an
    # appositive after a comma ("Birmingham Bank Limited, a wholly
    # owned subsidiary of the Company"). A subsidiary named as the
    # subject of a separate clause ("..., and the Company's subsidiary
    # entered into a lease") is not evidence for this transaction, so
    # the span may not cross a clause conjunction and the subsidiary
    # may not be followed by its own verb. A noncontrolling/minority
    # stake never qualifies. Note "100%" ends in a non-word character,
    # so no \b may follow it before a space.
    _whole = (r'(?:100%\s+of\s+(?:the\s+)?(?:issued|outstanding)\s+shares|'
              r'100%|all of the issued shares|all issued shares|'
              r'all of the outstanding shares|all outstanding shares|'
              r'all of the shares)')
    _to_subsidiary = (r'(?:(?!\s*,\s+(?:and|but)\b|;|'
                      r'\s+(?:while|whereas)\b)[^.;]){0,160}?'
                      r'\bsubsidiar\w*\b'
                      r'(?=\s+(?:of|to|for|in|pursuant)\b|\s*[,.;]|'
                      r'\s+(?:was|were|has been|have been)\s+'
                      + _CLOSING_VERB + r'\b|'
                      r'\s+(?:occurred|has occurred)\b|$)')
    whole_subsidiary = [
        re.compile(r'\b' + _CLOSING_VERB + r'\b(?:\s+on)?\s+(?:the\s+|'
                   r'its\s+|their\s+)?' + _TRANSACTION_NOUN + r'\s+of\s+'
                   + _whole + _to_subsidiary, re.I),
        re.compile(r'\b' + _TRANSACTION_NOUN + r'\s+of\s+' + _whole +
                   _to_subsidiary + r'[^.;]{0,40}?'
                   r'\b(?:was|were|has been|have been)\s+' +
                   _CLOSING_VERB + r'\b', re.I),
        re.compile(r'\bclosing\s+of\s+(?:the\s+|its\s+|their\s+)?' +
                   _TRANSACTION_NOUN + r'\s+of\s+' + _whole +
                   _to_subsidiary + r'[^.;]{0,40}?'
                   r'\b(?:occurred|was completed|was consummated|'
                   r'has occurred)\b', re.I),
    ]
    # Defined-term closings: a filing may define a property/asset
    # acquisition in one item ("to acquire property operated as a
    # hotel ... (the "Acquisition")") and report the closing later by
    # the defined term alone ("the Property Owner completed the
    # Acquisition"). Bind the term to its definition: the defining
    # clause must name an asset/property object, so a defined share
    # purchase never qualifies, and a separate credit amendment in
    # the same filing is not the closing evidence.
    # SEC-displayed bodies use curly quotes around defined terms
    # ((the “Acquisition”)); straight quotes alone miss them.
    for definition in re.finditer(r'\(the\s+["“](?P<term>[^"”]+)["”]\)',
                                  t, re.I):
        prefix = t[max(t.rfind('.', 0, definition.start()),
                       t.rfind(';', 0, definition.start())) + 1:
                   definition.start()]
        asset_match = re.search(
            r'\b(?:acquire|acquisition|purchase|sale|disposition)\b'
            r'[^.;]{0,160}?\b(?:property|real estate|hotel|assets?|'
            r'business|division|segment|facilit\w*|plants?|operations)\b',
            prefix, re.I)
        if not asset_match:
            continue
        # The securities exclusion applies to the transaction object
        # only, never to the whole defining sentence: institution
        # names in the lead-in ("filed with the U.S. Securities and
        # Exchange Commission (the “SEC”) ... to acquire property
        # ... (the “Acquisition”)") are not the thing being bought.
        # A defined share purchase ("to acquire shares of common
        # stock ... (the “Acquisition”)") still fails here because
        # the object span itself names securities.
        object_span = re.sub(
            r'securities and exchange commission|securities act|'
            r'exchange act', '', prefix[asset_match.start():], flags=re.I)
        if SECURITIES_OBJECT.search(object_span):
            continue
        term = re.escape(definition.group('term').strip().lower())
        closing_term = re.compile(
            r'\b(?:completed|consummated|closed)\b(?:\s+on)?\s+the\s+'
            + term + r'\b|\bclosing\s+of\s+the\s+' + term +
            r'\b[^.;]{0,40}?\b(?:occurred|has occurred)\b', re.I)
        for sentence in sentences(t):
            if re.search(r'\bif\b|\bnot\b|\bwill\b|\bwould\b|' + MODAL_MAY + r'|'
                         r'\bexpected\b|\banticipat\w*\b|\bsubject to\b|'
                         r'\bupon\b', sentence, re.I):
                continue
            if closing_term.search(sentence):
                return sentence
    for sentence in sentences(t):
        if not re.search(r'\bif\b|\bnot\b|\bwill\b|\bwould\b|' + MODAL_MAY + r'|'
                         r'\bexpected\b|\banticipat\w*\b|\bsubject to\b|'
                         r'\bupon\b', sentence, re.I):
            for pattern in whole_subsidiary:
                match = pattern.search(sentence)
                if match and not NON_ASSET_OBJECT.search(match.group()):
                    return sentence
        for clause in _clauses(sentence):
            if re.search(r'\bif\b|\bnot\b|\bwill\b|\bwould\b|' + MODAL_MAY + r'|'
                         r'\bexpected\b|\banticipat\w*\b|\bsubject to\b|'
                         r'\bupon\b', clause, re.I):
                continue
            if closing_of.search(clause):
                return sentence
            for pattern in patterns:
                for match in pattern.finditer(clause):
                    if _asset_object_ok(match.group('txn').lower(),
                                        match.group('object')):
                        return sentence
    return None


def merger_parent_name(t):
    # Bind the legal entity immediately preceding Parent, never across a clause.
    parent = re.search(r'\b([A-Z][A-Za-z0-9&.-]*(?:\s+[A-Z][A-Za-z0-9&.-]*){0,6},?\s+(?:Inc\.|Corporation|Corp\.|Limited|Ltd\.))'
                       r'(?:,?\s+a[n]?\s+[A-Za-z ]{1,50}\s+(?:corporation|company))?\s*\([“"]Parent[”"]\)', t)
    return parent.group(1) if parent else None



def merger_cash_consideration(t):
    """A cash entitlement for common holders, never a financing/conversion price."""
    for clause in sentences(t):
        entitlement=re.search(r'(?:converted into(?: (?:the )?right to receive)?|(?:will |shall )?receive)\b',clause,re.I)
        deal_price=bool(re.search(r'merger agreement.{0,80}?for\s*\$',clause,re.I))
        if not entitlement and not deal_price:continue
        scope=clause[:entitlement.start()] if entitlement else clause
        holders=list(re.finditer(r'\beach (?:outstanding )?share\b|\b(?:common )?(?:shareholders|stockholders)\b',scope,re.I))
        if not holders and not deal_price:continue
        holder=scope[holders[-1].start():] if holders else ''
        if holders and (re.search(r'preferred|warrant|option|award|SAFE',holder,re.I) or not re.search(r'common stock|common (?:shareholders|stockholders)',holder,re.I)):continue
        payout=clause[entitlement.end():] if entitlement else clause
        payout=re.split(r'\beach (?:outstanding |unvested |vested )?(?:option|warrant|award|restricted stock)\b',payout,maxsplit=1,flags=re.I)[0]
        cash=re.search(r'\$\s*(\d+(?:\.\d+)?)\s+(?:per (?:common )?share\s+)?(?:in )?cash\b',payout,re.I)
        if cash and not re.search(r'cash in lieu of fractional',payout[:cash.end()],re.I):return cash
    return None

def signed_merger_agreement(t):
    for clause in sentences(t):
        if not re.search(r'(?:entered into|executed|signed).{0,300}(?:merger agreement|agreement and plan of merger|business combination agreement)',clause,re.I):continue
        if not re.search(r'\bif\b|\bwould\b|\bcould\b|' + MODAL_MAY + r'|\bexpects? to enter\b|\bplans? to enter\b',clause,re.I):return True
    return False

def merger_share_consideration(t):
    """Common-holder exchange terms; cash for awards/fractions is not deal cash."""
    for clause in re.split(r'(?<=[.;])\s+', t):
        if not re.search(r'each share|shareholders|stockholders', clause, re.I):
            continue
        for exchange in re.finditer(r'(?:converted into (?:the )?right to receive|will receive)\s*(?:\([ivx]+\)\s*)?.{0,400}?(\d+(?:\.\d+)?)\s+(?:shares\b|of a.{0,100}?share\b)', clause, re.I):
            source = clause[:exchange.start()]
            holders = list(re.finditer(r'\beach share\b|\b(?:common )?(?:shareholders|stockholders)\b', source, re.I))
            source = source[holders[-1].start():] if holders else source
            if re.search(r'preferred', source, re.I) or not re.search(r'common stock|common (?:shareholders|stockholders)', source, re.I):
                continue
            payout = re.split(r'\beach (?:outstanding |unvested |vested )?(?:option|warrant|award|restricted stock|share of .{0,60}?preferred stock)\b|\bholders of .{0,60}?preferred stock\b', clause[exchange.start():], maxsplit=1, flags=re.I)[0]
            if not re.search(r'common stock', payout, re.I):
                continue
            terms = {'consideration_type': 'STOCK', 'stock_exchange_ratio': float(exchange.group(1))}
            if re.search(r'common stock of the surviving corporation', payout, re.I):
                terms['stock_consideration_security'] = 'Surviving corporation common stock'
            else:
                owner = re.search(r'common stock.{0,70}?of\s+([A-Za-z]+)', payout, re.I)
                if not owner and re.search(r'Parent Common Stock', payout, re.I):
                    parent = merger_parent_name(t)
                    if parent:
                        owner = re.match(r'(.+)', parent)
                if owner:
                    terms['stock_consideration_security'] = owner.group(1).title() + ' common stock'
                    ticker = re.search(re.escape(owner.group(1).split()[0]) + r'.{0,80}?\(?(?:NASDAQ|NYSE)\s*:\s*([A-Z]+)', t, re.I)
                    if ticker:
                        terms['stock_consideration_ticker'] = ticker.group(1).upper()
            cash = re.search(r'\$\s*(\d+(?:\.\d+)?)\s+(?:per (?:common )?share\s+)?in cash', payout, re.I)
            if cash and not re.search(r'cash in lieu of fractional', payout[:cash.end()], re.I):
                terms.update(consideration_type='CASH_AND_STOCK', cash_per_share_usd=float(cash.group(1)))
                if re.search(r'downward adjustment.{0,100}net working capital shortfall', payout, re.I):
                    terms.update(cash_adjustment_direction='DOWNWARD', cash_adjustment_basis='NET_WORKING_CAPITAL_SHORTFALL')
            return terms
    return {}

def liquidation_evidence(t):
    """Return operative liquidation clauses, not hypothetical security rights."""
    plan = r'(?:plan of (?:sale and )?liquidation|(?:liquidation|dissolution) plan)'
    distribution = r'liquidating (?:cash )?distribution'
    action = r'\b(?:approved|approves|adopted|adopts|declared|declares)\b'
    for sentence in re.split(r'(?<=[.;])\s+', t):
        if not re.search(r'\bliquidat(?:ion|ing)\b|\bdissolution\b', sentence, re.I):
            continue
        if re.search(r'\bif\b|\bunless\b|\bwould\b|\bmay (?:approve|adopt|declare|commence)\b|\b(?:not|never)\s+(?:yet\s+)?(?:approved|adopted|declared|commenced)|articles.{0,80}provide', sentence, re.I):
            continue
        if (re.search(action + r'.{0,100}(?:' + plan + '|' + distribution + ')', sentence, re.I)
                or re.search(plan + r'.{0,80}' + action, sentence, re.I)
                or re.search(r'\b(?:ongoing|continuing|commenced|undertaking|begun|initiated)\b.{0,35}\b(?:liquidation activities|(?:voluntary )?liquidation (?:process|proceedings))\b', sentence, re.I)):
            yield sentence


def current_liquidation(t):
    return next(liquidation_evidence(t), None) is not None


def adopted_rights_plan(t):
    for sentence in re.split(r'(?<=[.;])\s+', t):
        if re.search(r'\bif\b|\bunless\b|\bwould\b|' + MODAL_MAY + r'|\b(?:not|never)\s+(?:yet\s+)?(?:adopted|approved)\b', sentence, re.I):
            continue
        if re.search(r'\b(?:adopted|approved)\b.{0,90}\b(?:stockholder|shareholder)(?: protection)? rights plan\b', sentence, re.I):
            return True
    return False


def resale_registration(t):
    for sentence in re.split(r'(?<=[.;])\s+', t[:2500]):
        if re.search(r'\bif\b|\bwould\b|' + MODAL_MAY + r'|\bnot\b', sentence, re.I):
            continue
        if re.search(r'\b(?:company|registrant|issuer)\b.{0,40}registered for resale\b', sentence, re.I):
            return True
    return False


def closed_debt_equity_exchange(t):
    closed = any(re.search(r'\b(?:closed|completed|consummated)\b.{0,50}backstop exchange\b', sentence, re.I)
                 and not re.search(r'\bif\b|\bwill\b|' + MODAL_MAY + r'|\bwould\b|\bnot\b|\bexpected\b', sentence, re.I)
                 for sentence in re.split(r'(?<=[.;])\s+', t))
    return bool(closed and re.search(r'\bnotes\b.{0,120}\bfor\b.{0,30}\b(?:shares of )?common stock\b', t, re.I))


def merger_consideration(t):
    # Financing proceeds and fractional-share cash are not cash merger prices.
    if re.search(r'all[- ]stock|stock[- ]for[- ]stock', t):
        return 'STOCK'
    if merger_cash_consideration(t):
        return 'CASH'
    if re.search(r'exchange ratio|converted into.{0,80}(?:shares of common stock|ordinary shares)', t):
        return 'STOCK'
    return 'UNVERIFIED'

PROXY_FORMS = frozenset({"DEF 14A", "PRE 14A"})

_PROXY_MERGER_VOTE = re.compile(
    r"\b(?:to (?:consider and )?(?:vote (?:on|upon)|approve|adopt)|"
    r"vote (?:on|upon|for)|proposal to (?:approve|adopt))\s+"
    r"(?:and (?:approve|adopt)\s+)?(?:the |our |proposed )*"
    r"(?:agreement and plan of merger|merger(?: agreement| proposal)?|"
    r"business combination(?: agreement| proposal)?)\b"
)


_PROXY_FUTURE_VOTE = re.compile(
    r"\b(?:right|eligible|entitled) to (?:consider and )?(?:vote|approve)\b|"
    r"\b(?:if|once|when)\b.{0,65}\b(?:submitted|presented|brought)\b|"
    r"\bat (?:a|an) (?:future|subsequent|later) (?:special )?(?:general )?meeting\b"
)


def classify_event(text: str, *, cleaned=False, form=None) -> Tuple[str, int, str]:
    t = (text if cleaned else operative_text(text)).lower()
    signed_proxy_merger = form in PROXY_FORMS and signed_merger_agreement(t)
    proxy_merger_vote = form in PROXY_FORMS and any(
        _PROXY_MERGER_VOTE.search(clause)
        and not re.search(r"\b(?:not|never|no meeting|hypothetical)\b", clause)
        and not _PROXY_FUTURE_VOTE.search(clause)
        for clause in sentences(t)
    )
    allow_merger = form not in PROXY_FORMS or signed_proxy_merger or proxy_merger_vote
    terminal = bool(re.search(r'(?:separate existence.{0,60}ceased|ceased to exist as a separate entity)', t)
                    and re.search(r'converted into.{0,140}(?:cash|\$)|no longer.{0,50}(?:listed|traded)', t))
    anchor = None
    if terminal:
        anchor = 'TERMINAL_MERGER'
    elif any(re.search(r'(?:has |have |company |parties )terminated.{0,40}(?:merger|business combination) agreement|(?:merger|business combination) agreement (?:was|has been) terminated',clause)
             and not re.search(r'\bif\b|\bwould\b|\bwill\b|' + MODAL_MAY + r'|\bnot\b|\bsubject to\b',clause) for clause in sentences(t)):
        anchor = 'MERGER_TERMINATED'
    elif current_liquidation(t):
        anchor = 'LIQUIDATION_DISTRIBUTION'
    elif adopted_rights_plan(t):
        anchor = 'LISTING_CAPITAL_STRUCTURE'
    elif resale_registration(t):
        anchor = 'LISTING_CAPITAL_STRUCTURE'
    elif re.search(r'merger agreement|agreement and plan of merger|to be acquired', t) and re.search(r'contingent value right|\bcvr\b', t):
        structure={}
        legacy=re.search(r'pre[- ]merger (?:company|parent) stockholders.{0,180}?approximately\s*([\d.]+)%',t)
        target=re.search(r'stockholders\s*\(inclusive of investors in the private placement\).{0,180}?approximately\s*([\d.]+)%',t)
        if legacy:structure['legacy_holder_ownership_pct']=float(legacy[1])
        if target:structure['target_and_financing_ownership_pct']=float(target[1])
        stock_kind='REVERSE_MERGER_CVR' if reverse_structure(t,structure) else 'MERGER_STOCK_CVR'
        anchor = {'STOCK':stock_kind, 'CASH': 'MERGER_CASH_CVR', 'UNVERIFIED': 'MERGER_CVR_UNVERIFIED'}[merger_consideration(t)]
    elif completed_merger(t):
        payout=merger_share_consideration(t)
        anchor='MERGER_CASH_STOCK' if payout.get('consideration_type')=='CASH_AND_STOCK' else 'MERGER_STOCK' if payout else 'MERGER_CASH' if merger_consideration(t)=='CASH' else 'MERGER_UNVERIFIED'
    elif (re.search(r'merger agreement|agreement and plan of merger', t)
          and not re.search(r'\bspac\b|special purpose acquisition|reverse merger', t)
          and merger_share_consideration(t)):
        anchor = 'MERGER_CASH_STOCK' if merger_share_consideration(t)['consideration_type'] == 'CASH_AND_STOCK' else 'MERGER_STOCK'
    elif re.search(r'merger agreement|agreement and plan of merger',t) and merger_consideration(t)=='CASH':
        anchor='MERGER_CASH'
    elif reverse_structure(t,{}):
        anchor='REVERSE_MERGER'
    elif signed_merger_agreement(t):
        anchor='MERGER_UNVERIFIED'
    elif re.search(r'(?:consummated|completed|closed).{0,100}initial public offering', t):
        anchor = 'IPO_COMPLETED'
    elif asset_closing_evidence(t):
        # A completed asset/business transaction is the representative
        # event even when the same filing also amends a credit
        # agreement to permit it (separate event, Item 1.01 vs 8.01).
        anchor = 'ASSET_SALE_ACQUISITION'
    elif re.search(r'(?:entered into|amends and restates|executed|amended).{0,300}(?:credit(?: and security)? agreement|loan agreement)', t):
        anchor = 'DEBT_RESTRUCTURING'
    elif re.search(r'exchange agreement', t) and re.search(r'senior notes|principal amount|debt', t):
        anchor = 'DEBT_RESTRUCTURING'
    elif closed_debt_equity_exchange(t):
        anchor = 'DEBT_RESTRUCTURING'
    elif re.search(r'(?:entered into|executed|signed).{0,140}securities purchase agreement', t):
        anchor = 'STRATEGIC_INVESTMENT_PIPE'
    elif asset_transaction_evidence(t) and re.search(
            r'(?:entered into|signed|executed).{0,180}(?:asset purchase agreement|'
            r'definitive (?:share|stock) purchase agreement)', t):
        anchor = 'ASSET_SALE_ACQUISITION'
    elif asset_closing_evidence(t):
        anchor = 'ASSET_SALE_ACQUISITION'
    elif re.search(r'(?:forward|reverse) (?:stock|share) split', t):
        anchor = 'LISTING_CAPITAL_STRUCTURE'
    elif re.search(r'manufacturing.{0,70}agreement|supply agreement|contract extension', t):
        anchor = 'LARGE_CONTRACT'
    scores = {}
    for label, pats in EVENT_KEYWORDS.items():
        hits = sum(bool(re.search(p, t)) for p in pats)
        if hits:
            scores[label] = hits
    # Keyword hits alone never make an asset deal: acquisition/disposition
    # of shares or beneficial ownership is a securities transaction.
    if 'ASSET_SALE_ACQUISITION' in scores and not asset_transaction_evidence(t):
        del scores['ASSET_SALE_ACQUISITION']
    if not allow_merger:
        # An issuer's historical private placements, redemptions and other
        # keyword hits do not turn a routine proxy into a current catalyst.
        scores.clear()
        if anchor in MERGER_KINDS | {'MERGER_TERMINATED', 'TERMINAL_MERGER'}:
            anchor = None
            terminal = False
        if not scores and not anchor:
            return 'OTHER', 0, ''
    if not anchor and proxy_merger_vote:
        anchor = 'MERGER_UNVERIFIED'
    label = anchor or (max(scores, key=scores.get) if scores else "OTHER")
    if proxy_merger_vote and not signed_proxy_merger and label in MERGER_KINDS:
        return label, 1, label.replace("_", " ").title()
    proof = 0
    nonbinding = bool(re.search(r"\bnon[- ]binding\b|\bletter of intent\b|\bpreliminary\b|\bexplor(?:e|ing)\b|\bconsidering\b", t))
    if nonbinding:
        proof = 1
    else:
        if re.search(r"\bdefinitive agreement\b|\bbinding agreement\b|\bentered into\b|\bexecuted\b|\bsigned\b", t): proof = max(proof, 2)
        for sentence in re.split(r'(?<=[.;])\s+', t):
            if re.search(r'\bclosed\b|\bconsummated\b|\bcompleted\b|\bfunded\b|\beffected\b', sentence) and not re.search(r'\bif\b|\bnot\b|\bwill\b|\bwould\b|' + MODAL_MAY + r'|\bexpected\b|\banticipat\w*\b|\bsubject to\b|\bupon\b', sentence):
                # Securities trades effected/completed by reporting persons
                # do not complete an issuer transaction.
                if SECURITIES_CONTEXT.search(sentence) and not asset_transaction_evidence(sentence):
                    continue
                # Funding escrow (or a capital tranche) before closing
                # conditions are met is not the transaction closing.
                if (re.search(r'\bfunded\b', sentence)
                        and re.search(r'\bescrow\b', sentence)
                        and not re.search(r'\bclosed\b|\bconsummated\b|'
                                          r'\bcompleted\b|\beffected\b',
                                          sentence)):
                    continue
                proof = max(proof, 3)
        if re.search(r"\bgo-live\b|\bcommenced operations\b|\brevenue recognized\b|\bcommercial operations\b|\bplaced into service\b", t): proof = max(proof, 4)
    if label in MERGER_KINDS and proof >= 3:
        # Completing a filing or funding a tranche does not close the merger.
        if not completed_merger(t):
            proof = 2
    if label in MERGER_KINDS and completed_merger(t):
        proof = 3
    if label == 'ASSET_SALE_ACQUISITION':
        # Same discipline as mergers: COMPLETED needs closing evidence for
        # the asset/business transaction itself (e.g. 8-K Item 2.01).
        proof = 3 if asset_closing_evidence(t) else min(proof, 2)
    if terminal:
        proof = 3
    if anchor == 'LISTING_CAPITAL_STRUCTURE' and adopted_rights_plan(t):
        proof = 2
    if anchor == 'LISTING_CAPITAL_STRUCTURE' and resale_registration(t):
        proof = 2
    if anchor == 'STRATEGIC_INVESTMENT_PIPE':
        for sentence in re.split(r'(?<=[.;])\s+', t):
            if re.search(r'\b(?:financing|private placement|investment)\b.{0,30}\b(?:closed|was completed|was consummated)\b', sentence) and not re.search(r'\bif\b|\bnot\b|\bwill\b|\bwould\b|' + MODAL_MAY + r'|\bexpected\b|\bsubject to\b', sentence):
                proof = 3
    return label, proof, label.replace("_", " ").title() if label != "OTHER" else ""
