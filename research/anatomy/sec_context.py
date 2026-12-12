"""Point-in-time SEC context for spike events and controls, reusing SSM's own rules.

Only information filed on or before the relevant cut-off is used:
- catalyst window  : filings dated D[i-1] .. D[i] (after-close T-1 and pre/intraday T).
                     Same-day filings may post-date the move; they are labelled as the
                     *coincident* catalyst, not as a predictive feature.
- predictive window: filings dated before D[i-1] (strictly prior information).
Delisted or renamed tickers that are absent from today's SEC ticker map stay
unmapped (None), never guessed.
"""
from __future__ import annotations

import datetime as dt
import re

from ssm.event_rules import classify_event

CATALYST_FORMS = {"8-K", "8-K/A", "6-K", "6-K/A"}
SUPPLY_FORMS = re.compile(r"^(S-1|S-1/A|S-3|S-3/A|F-1|F-1/A|F-3|F-3/A|424B[1-8])$")
OWNERSHIP_FORMS = {"SC 13D", "SC 13D/A", "SCHEDULE 13D", "SCHEDULE 13D/A"}
SEC_FEATURES = ("dilution_supply_90d", "ownership_13d_90d", "microcap_lt_50m")
COINCIDENT = ("catalyst_filing", "ssm_material_event")


def ticker_cik_map(sec):
    out = {}
    for row in sec.exchange_tickers():
        t = str(row.get("ticker") or "").upper()
        if t and row.get("cik") is not None and t not in out:
            out[t] = int(row["cik"])
    return out


def _recent(sec, cik):
    recent = sec.submissions(cik).get("filings", {}).get("recent", {})
    n = len(recent.get("form", []))
    keys = list(recent)
    return [{k: (recent[k][j] if j < len(recent.get(k, [])) else None) for k in keys} for j in range(n)]


def shares_as_of(companyfacts, asof: dt.date):
    """Latest dei:EntityCommonStockSharesOutstanding *filed* on or before asof."""
    node = companyfacts.get("facts", {}).get("dei", {}).get("EntityCommonStockSharesOutstanding")
    if not node:
        return None
    rows = [r for unit in node.get("units", {}).values() for r in unit
            if r.get("val") is not None and r.get("filed") and r.get("end")
            and r["filed"] <= asof.isoformat() and r["end"] <= asof.isoformat()]
    if not rows:
        return None
    best = max(rows, key=lambda r: (r["end"], r["filed"]))
    return {"shares": float(best["val"]), "end": best["end"], "filed": best["filed"]}


def sec_features(sec, cik_map, panel, row, *, read_catalyst_docs=2, companyfacts=True):
    i, t = row["i"], row["ticker"]
    d0, d1 = panel.days[i], panel.days[i - 1]
    out = {"cik": None, "sec_status": "UNMAPPED",
           **{f: None for f in SEC_FEATURES + COINCIDENT},
           "catalyst_forms": "", "catalyst_items": "", "ssm_event_label": "",
           "ssm_event_proof": None, "catalyst_docs_status": "NOT_CHECKED",
           "catalyst_docs_total": 0, "catalyst_docs_read": 0,
           "catalyst_docs_failed": 0, "companyfacts_status": "NOT_REQUESTED",
           "market_cap_t1": None}
    cik = cik_map.get(t)
    if cik is None:
        return out
    out["cik"] = cik
    try:
        filings = _recent(sec, cik)
    except Exception as exc:
        out["sec_status"] = f"SUBMISSIONS_ERROR:{type(exc).__name__}"
        return out
    out["sec_status"] = "OK"

    def dated(f):
        try:
            return dt.date.fromisoformat(f.get("filingDate") or "")
        except (TypeError, ValueError):
            return None

    prior = [(dated(f), f) for f in filings]
    prior = [(d, f) for d, f in prior if d]
    out["dilution_supply_90d"] = any(
        d0 - dt.timedelta(days=90) <= d < d1 and SUPPLY_FORMS.match(f.get("form") or "")
        for d, f in prior
    )
    out["ownership_13d_90d"] = any(
        d0 - dt.timedelta(days=90) <= d < d1 and (f.get("form") or "") in OWNERSHIP_FORMS
        for d, f in prior
    )
    catalysts = sorted(
        [f for d, f in prior if d1 <= d <= d0 and (f.get("form") or "") in CATALYST_FORMS],
        key=lambda f: f.get("filingDate") or "", reverse=True,
    )
    out["catalyst_filing"] = bool(catalysts)
    out["catalyst_docs_total"] = len(catalysts)
    out["catalyst_forms"] = ";".join(sorted({f.get("form") or "" for f in catalysts if f.get("form")}))
    out["catalyst_items"] = ";".join(sorted({
        it.strip() for f in catalysts for it in (f.get("items") or "").split(",") if it.strip()
    }))

    best = ("", 0)
    docs_read = 0
    docs_failed = 0
    selected = catalysts[:max(0, int(read_catalyst_docs))]
    for filing in selected:
        accession, document = filing.get("accessionNumber"), filing.get("primaryDocument")
        if not accession or not document:
            docs_failed += 1
            continue
        try:
            text = sec.submission_text(
                f"edgar/data/{int(cik)}/{accession.replace('-', '')}/{document}"
            )
        except Exception:
            docs_failed += 1
            continue
        docs_read += 1
        label, proof, _ = classify_event(text)
        if proof > best[1] or (proof == best[1] and label != "OTHER" and not best[0]):
            best = (label if label != "OTHER" else "", proof)

    out["catalyst_docs_read"] = docs_read
    out["catalyst_docs_failed"] = docs_failed
    docs_complete = bool(catalysts) and docs_read == len(catalysts) and docs_failed == 0 and len(selected) == len(catalysts)
    if not catalysts:
        out["catalyst_docs_status"] = "NO_CATALYST"
        out["ssm_material_event"] = False
    else:
        out["catalyst_docs_status"] = (
            "VERIFIED" if docs_complete else ("PARTIAL" if docs_read else "UNVERIFIED")
        )
        if best[0] and best[1] >= 2:
            out["ssm_material_event"] = True
        elif docs_complete:
            out["ssm_material_event"] = False
        else:
            out["ssm_material_event"] = None
    out["ssm_event_label"] = best[0]
    out["ssm_event_proof"] = best[1] if docs_read else None

    if companyfacts:
        try:
            facts = sec.companyfacts(cik)
            info = shares_as_of(facts, d1)
            out["companyfacts_status"] = "OK" if info else "NO_AS_OF_SHARES"
        except Exception as exc:
            info = None
            out["companyfacts_status"] = f"ERROR:{type(exc).__name__}"
        if info:
            fact_end = dt.date.fromisoformat(info["end"])
            # Shares reported before a later split, expressed in T-1 share terms.
            shares = info["shares"] / panel.factor(t, fact_end, d1)
            mcap = float(panel.C[i - 1, row["k"]]) * shares
            out["market_cap_t1"] = mcap
            out["microcap_lt_50m"] = mcap < 50_000_000
    return out
