"""Lift tables, post-spike outcome statistics and the SSM coverage check."""
from __future__ import annotations

import csv
import json
import math
from pathlib import Path
from statistics import median


def wilson(successes, n, z=1.96):
    if n == 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return max(0.0, centre - half), min(1.0, centre + half)


def rate(rows, feature):
    vals = [r.get(feature) for r in rows]
    known = [v for v in vals if v is not None]
    hits = sum(1 for v in known if v)
    return hits, len(known), len(vals) - len(known)


def lift_table(events, controls, features, *, min_n=30):
    """Case-control comparison. Because controls are *sampled*, lift is a ratio of feature
    prevalence (spikes vs. controls), not an absolute probability of spiking."""
    out = []
    for f in features:
        eh, en, em = rate(events, f)
        ch, cn, cm = rate(controls, f)
        er, cr = (eh / en if en else None), (ch / cn if cn else None)
        lo_e, hi_e = wilson(eh, en)
        lo_c, hi_c = wilson(ch, cn)
        lift = (er / cr) if (er is not None and cr) else None
        status = "OK"
        if en < min_n or cn < min_n:
            status = "DATA_HOLD:SMALL_SAMPLE"
        elif (em / max(1, en + em)) > 0.2 or (cm / max(1, cn + cm)) > 0.2:
            status = "DATA_HOLD:MISSING_GT_20PCT"
        elif cr == 0:
            status = "DATA_HOLD:ZERO_CONTROL_RATE"
        elif lo_e is not None and lo_c is not None and (lo_e <= hi_c and lo_c <= hi_e):
            status = "OVERLAPPING_CI"
        out.append({"feature": f, "event_rate": er, "event_n": en, "event_missing": em,
                    "event_ci_low": lo_e, "event_ci_high": hi_e,
                    "control_rate": cr, "control_n": cn, "control_missing": cm,
                    "control_ci_low": lo_c, "control_ci_high": hi_c,
                    "lift": lift, "status": status})
    return out


def outcome_summary(events, horizons=(1, 5, 20)):
    out = []
    for h in horizons:
        rets = [e[f"ret_t{h}"] for e in events if e.get(f"ret_t{h}") is not None]
        kept = [e[f"gain_kept_t{h}"] for e in events if e.get(f"gain_kept_t{h}") is not None]
        absent = sum(1 for e in events if e.get(f"ret_t{h}") is None)
        out.append({"horizon_days": h, "n": len(rets), "absent_or_beyond_panel": absent,
                    "median_return_from_spike_close": median(rets) if rets else None,
                    "share_below_spike_close": (sum(r < 0 for r in rets) / len(rets)) if rets else None,
                    "share_lost_half_gain": (sum(k < 0.5 for k in kept) / len(kept)) if kept else None,
                    "share_fully_round_tripped": (sum(k <= 0 for k in kept) / len(kept)) if kept else None})
    return out


def ssm_coverage(events):
    """Report SSM coverage without counting unreadable SEC filings as misses."""
    mapped = [e for e in events if e.get("sec_status") == "OK"]
    with_catalyst = [e for e in mapped if e.get("catalyst_filing")]
    docs_verified = [e for e in with_catalyst if e.get("catalyst_docs_status") == "VERIFIED"]
    docs_unverified = [e for e in with_catalyst if e.get("catalyst_docs_status") != "VERIFIED"]
    evaluable = [e for e in mapped if e.get("ssm_material_event") is not None]
    material = [e for e in evaluable if e.get("ssm_material_event") is True]
    labels = {}
    for event in material:
        label = event.get("ssm_event_label") or "UNLABELLED"
        labels[label] = labels.get(label, 0) + 1
    unmapped = sum(1 for e in events if e.get("sec_status") == "UNMAPPED")
    errors = sum(1 for e in events if str(e.get("sec_status") or "").startswith("SUBMISSIONS_ERROR"))
    companyfacts_errors = sum(
        1 for e in mapped if str(e.get("companyfacts_status") or "").startswith("ERROR")
    )
    companyfacts_unavailable = sum(
        1 for e in mapped if e.get("companyfacts_status") == "NO_AS_OF_SHARES"
    )
    return {
        "events_with_sec_context": len(mapped),
        "unmapped_events": unmapped,
        "sec_error_count": errors,
        "companyfacts_error_count": companyfacts_errors,
        "companyfacts_unavailable_count": companyfacts_unavailable,
        "unmapped_or_error": unmapped + errors,
        "catalyst_filing_events": len(with_catalyst),
        "catalyst_filing_share": (len(with_catalyst) / len(mapped)) if mapped else None,
        "catalyst_docs_verified_events": len(docs_verified),
        "catalyst_docs_unverified_events": len(docs_unverified),
        "catalyst_docs_verified_share": (len(docs_verified) / len(with_catalyst)) if with_catalyst else None,
        "ssm_coverage_evaluable_events": len(evaluable),
        "ssm_coverage_unverified_events": len(mapped) - len(evaluable),
        "ssm_coverage_verified_share": (len(evaluable) / len(mapped)) if mapped else None,
        "ssm_material_events": len(material),
        "ssm_material_event_share": (len(material) / len(evaluable)) if evaluable else None,
        "ssm_material_event_share_denominator": "evaluable SEC-mapped events",
        "ssm_event_labels": dict(sorted(labels.items(), key=lambda kv: -kv[1])),
    }


def _write_csv(path, rows):
    if not rows:
        Path(path).write_text("", encoding="utf8")
        return
    keys = list(dict.fromkeys(k for r in rows for k in r))
    with open(path, "w", newline="", encoding="utf8") as fh:
        w = csv.DictWriter(fh, fieldnames=keys)
        w.writeheader()
        w.writerows(rows)


def _fmt(x, pct=False):
    if x is None:
        return "—"
    return f"{x * 100:.1f}%" if pct else (f"{x:.2f}" if isinstance(x, float) else str(x))


def write_report(out_dir, *, quality, events, controls, lifts, outcomes, coverage, include_prices=False):
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    price_keys = {"prev_close", "open", "high", "close", "volume", "market_cap_t1"}
    strip = (lambda r: r) if include_prices else (lambda r: {k: v for k, v in r.items() if k not in price_keys})
    _write_csv(out / "events.csv", [strip(e) for e in events])
    _write_csv(out / "controls.csv", [strip(c) for c in controls])
    for kind, rows in lifts.items():
        _write_csv(out / f"lift_{kind}.csv", rows)
    _write_csv(out / "outcomes.csv", outcomes)
    (out / "quality.json").write_text(json.dumps({**quality, "ssm_coverage": coverage}, indent=2, default=str),
                                      encoding="utf8")
    lines = ["# Spike Anatomy — SSM verification layer", "",
             f"- Window: {quality.get('start')} → {quality.get('end')} ({quality.get('trading_days')} trading days)",
             f"- Status: **{quality.get('status')}** {('; '.join(quality.get('holds', [])) or '')}",
             f"- Spike events (≥ +100% close or intraday high vs previous close): {quality.get('events')}"
             f" · cluster-first used for statistics: {quality.get('events_cluster_first')}",
             "", "## What happened after the spike (cluster-first events)", "",
             "| Horizon | n | Median return vs spike close | Below spike close | Lost ≥ half the gain | Fully round-tripped |",
             "|---|---|---|---|---|---|"]
    for o in outcomes:
        lines.append(f"| T+{o['horizon_days']} | {o['n']} | {_fmt(o['median_return_from_spike_close'], True)} | "
                     f"{_fmt(o['share_below_spike_close'], True)} | {_fmt(o['share_lost_half_gain'], True)} | "
                     f"{_fmt(o['share_fully_round_tripped'], True)} |")
    for kind, rows in lifts.items():
        lines += ["", f"## Feature lift vs {kind} controls", "",
                  "| Feature | Spikes | Controls | Lift | Status |", "|---|---|---|---|---|"]
        for r in sorted(rows, key=lambda r: -(r["lift"] or 0)):
            lines.append(f"| {r['feature']} | {_fmt(r['event_rate'], True)} (n={r['event_n']}) | "
                         f"{_fmt(r['control_rate'], True)} (n={r['control_n']}) | {_fmt(r['lift'])} | {r['status']} |")
    lines += ["", "## SSM coverage (coincident catalyst window D[i-1]..D[i])", ""]
    for k, v in coverage.items():
        lines.append(f"- {k}: {_fmt(v, k.endswith('share')) if not isinstance(v, dict) else v}")
    lines += ["", "Notes: case-control design — lift compares feature prevalence, not the probability of a spike. "
                  "Matched controls share price/dollar-volume buckets, so those variables show lift≈1 by construction. "
                  "Coincident SEC filings can post-date the move and are not predictive features. "
                  "Delisted tickers missing from today's SEC map stay unmapped."]
    (out / "latest.md").write_text("\n".join(lines) + "\n", encoding="utf8")
