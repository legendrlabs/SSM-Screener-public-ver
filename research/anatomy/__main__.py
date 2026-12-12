"""Spike-anatomy research CLI (operator-only; not shipped in the SSM skill/wheel).

  python -m research.anatomy collect --start 2024-12-01 --end 2026-12-11
  python -m research.anatomy build --sec --sec-max-rows 600

collect needs MASSIVE_API_KEY; --sec additionally needs SEC_USER_AGENT.
Raw provider data stays in data/anatomy (git-ignored). Do not commit or publish it.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import random
import sys
from pathlib import Path

from . import panel as P
from .report import lift_table, outcome_summary, ssm_coverage, write_report

DEFAULT_CACHE = "data/anatomy/massive"


def cmd_collect(args):
    from .massive import MassiveClient, collect
    start, end = dt.date.fromisoformat(args.start), dt.date.fromisoformat(args.end)
    client = MassiveClient(cache_dir=args.cache)
    result = collect(client, start, end)
    manifest = {"start": args.start, "end": args.end, "collected_at": dt.datetime.utcnow().isoformat() + "Z",
                **result}
    Path(args.cache).mkdir(parents=True, exist_ok=True)
    (Path(args.cache) / "manifest.json").write_text(json.dumps(manifest, indent=1), encoding="utf8")
    print(f"[anatomy] trading days {len(result['trading_days'])}, empty {len(result['empty_days'])}, "
          f"failed {len(result['failed_days'])}, splits {len(result['splits'])}, requests {result['requests']}")
    return 1 if result["failed_days"] else 0


def _sample(rows, n, seed):
    rows = list(rows)
    if len(rows) <= n:
        return rows
    return random.Random(seed).sample(rows, n)


def build(manifest, cache, out_dir, *, sec=None, sec_max_rows=600, controls_per_event=5, seed=7,
          include_prices=False):
    panel = P.load_panel(cache, manifest["trading_days"], manifest.get("splits", []))
    events, hit = P.detect_events(panel)
    controls, unmatched = P.sample_controls(panel, events, hit, per_event=controls_per_event, seed=seed)
    for row in events + controls:
        row.update(P.price_features(panel, row["i"], row["k"]))
    for ev in events:
        ev.update(P.outcomes(panel, ev["i"], ev["k"]))

    first = [e for e in events if e["cluster_first"]]
    first_keys = {(e["ticker"], e["day"]) for e in first}
    ctrl = {kind: [c for c in controls if c["kind"] == kind and (c["event_ticker"], c["day"]) in first_keys]
            for kind in ("random", "matched")}
    lifts = {"random": lift_table(first, ctrl["random"], P.PRICE_FEATURES),
             "matched": lift_table(first, ctrl["matched"], P.PRICE_FEATURES)}

    coverage = {}
    if sec is not None:
        from .sec_context import ticker_cik_map, sec_features, SEC_FEATURES
        cik_map = ticker_cik_map(sec)
        half = max(1, sec_max_rows // 2)
        sec_events = _sample(first, half, seed)
        sec_ctrls = _sample(ctrl["matched"], half, seed + 1)
        for row in sec_events + sec_ctrls:
            row.update(sec_features(sec, cik_map, panel, row))
            row["sec_sampled"] = True
        lifts["matched_sec"] = lift_table(sec_events, sec_ctrls, SEC_FEATURES)
        coverage = ssm_coverage(sec_events)

    holds = []
    if manifest.get("failed_days"):
        holds.append(f"MISSING_DAYS:{len(manifest['failed_days'])}")
    if len(panel.days) < 250:
        holds.append("SHORT_HISTORY_LT_250_DAYS")
    if not first:
        holds.append("NO_EVENTS")
    provider_contracts = manifest.get("provider_contracts") or {}
    required_contracts = ("grouped_daily_metadata", "grouped_daily_rows", "splits_metadata", "split_rows")
    if any(provider_contracts.get(key) is not True for key in required_contracts):
        holds.append("PROVIDER_CONTRACTS_NOT_FULLY_VERIFIED")
    if sec is None:
        holds.append("SEC_CONTEXT_NOT_RUN")
    else:
        if coverage.get("sec_error_count", 0):
            holds.append(f"SEC_SUBMISSIONS_ERRORS:{coverage['sec_error_count']}")
        if coverage.get("companyfacts_error_count", 0):
            holds.append(f"SEC_COMPANYFACTS_ERRORS:{coverage['companyfacts_error_count']}")
        if coverage.get("catalyst_docs_unverified_events", 0):
            holds.append(f"SEC_CATALYST_DOCS_UNVERIFIED:{coverage['catalyst_docs_unverified_events']}")
        if coverage.get("ssm_coverage_unverified_events", 0):
            holds.append(f"SEC_COVERAGE_UNVERIFIED:{coverage['ssm_coverage_unverified_events']}")
    if first and unmatched / len(first) > 0.2:
        holds.append("MATCHED_CONTROLS_UNAVAILABLE_GT_20PCT")
    for group, rows in lifts.items():
        for row in rows:
            if str(row.get("status", "")).startswith("DATA_HOLD"):
                holds.append(f"LIFT_DATA_HOLD:{group}:{row['feature']}:{row['status']}")
    quality = {"status": "DATA_HOLD" if holds else "READY_FOR_RESEARCH", "holds": holds,
               "start": manifest.get("start"), "end": manifest.get("end"), "trading_days": len(panel.days),
               "tickers": len(panel.tickers), "events": len(events), "events_cluster_first": len(first),
               "controls_random": len(ctrl["random"]), "controls_matched": len(ctrl["matched"]),
               "events_without_matched_bucket": unmatched, "empty_days": len(manifest.get("empty_days", [])),
               "failed_days": len(manifest.get("failed_days", [])), "provider_contracts": provider_contracts,
               "spike_ratio": P.SPIKE_RATIO, "min_prev_close": P.MIN_PREV_CLOSE, "seed": seed,
               "sec_enriched": sec is not None, "sec_coverage": coverage, "safe_to_act": False}
    write_report(out_dir, quality=quality, events=events, controls=controls, lifts=lifts,
                 outcomes=outcome_summary(first), coverage=coverage, include_prices=include_prices)
    return quality


def cmd_build(args):
    manifest = json.loads((Path(args.cache) / "manifest.json").read_text(encoding="utf8"))
    sec = None
    if args.sec:
        from ssm.providers.sec import SecClient
        sec = SecClient()
    out = args.output or f"output/anatomy/{dt.datetime.utcnow():%Y%m%dT%H%M%SZ}"
    quality = build(manifest, args.cache, out, sec=sec, sec_max_rows=args.sec_max_rows,
                    controls_per_event=args.controls, seed=args.seed, include_prices=args.include_prices)
    print(f"[anatomy] {quality['status']} events={quality['events']} cluster_first={quality['events_cluster_first']} → {out}")
    return 0


def main(argv=None):
    ap = argparse.ArgumentParser(prog="python -m research.anatomy")
    sub = ap.add_subparsers(dest="cmd", required=True)
    c = sub.add_parser("collect")
    c.add_argument("--start", required=True)
    c.add_argument("--end", required=True)
    c.add_argument("--cache", default=DEFAULT_CACHE)
    c.set_defaults(func=cmd_collect)
    b = sub.add_parser("build")
    b.add_argument("--cache", default=DEFAULT_CACHE)
    b.add_argument("--output")
    b.add_argument("--sec", action="store_true", help="add SEC context via SSM rules (needs SEC_USER_AGENT)")
    b.add_argument("--sec-max-rows", type=int, default=600)
    b.add_argument("--controls", type=int, default=5)
    b.add_argument("--seed", type=int, default=7)
    b.add_argument("--include-prices", action="store_true",
                   help="keep raw price columns in CSVs (local use only; never publish)")
    b.set_defaults(func=cmd_build)
    args = ap.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
