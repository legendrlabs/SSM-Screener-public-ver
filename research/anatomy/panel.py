"""Point-in-time price panel, spike events, controls, features and outcomes.

Everything here is deterministic and network-free so it can be tested with synthetic bars.
Conventions
- Day index i is a US trading day with data. A spike on day i compares day-i bars with the
  close of day i-1 (the immediately preceding trading day in the panel).
- Prices are raw (unadjusted). A split executing on day i excludes that ticker-day. Returns
  that span a split are converted with factor = split_from / split_to.
- Features only use information available at the close of day i-1.
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import math
import random
import re
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SPIKE_RATIO = 2.0             # +100% vs previous close
MIN_PREV_CLOSE = 0.05
LOW_DOLLAR_VOLUME = 250_000   # matches SSM adv20_watch_min scale
HORIZONS = (1, 5, 20)
CLUSTER_GAP = 5               # trading days; later spikes in a cluster are not independent

_SYMBOL = re.compile(r"^[A-Z]{1,5}$")


def symbol_ok(ticker: str) -> bool:
    """Common-share-like symbols only. Nasdaq 5th-letter W/U/R/Z = warrant/unit/right/misc."""
    if not _SYMBOL.fullmatch(ticker or ""):
        return False
    return not (len(ticker) == 5 and ticker[-1] in "WURZ")


@dataclass
class Panel:
    days: list
    tickers: list
    O: np.ndarray
    H: np.ndarray
    C: np.ndarray
    V: np.ndarray
    splits: dict = field(default_factory=dict)   # ticker -> [(date, split_from, split_to)]

    def __post_init__(self):
        self.t_index = {t: k for k, t in enumerate(self.tickers)}
        self.d_index = {d: k for k, d in enumerate(self.days)}
        self.ok = np.array([symbol_ok(t) for t in self.tickers], dtype=bool)
        self.split_day = np.zeros(self.C.shape, dtype=bool)
        self._eligible_cache = None
        for t, rows in self.splits.items():
            k = self.t_index.get(t)
            if k is None:
                continue
            for day, _, _ in rows:
                i = self.d_index.get(day)
                if i is not None:
                    self.split_day[i, k] = True

    # ---------------------------------------------------------------------------------
    def factor(self, ticker: str, d_from: dt.date, d_to: dt.date) -> float:
        """Multiply a price observed on d_from by this to express it in d_to share terms."""
        f = 1.0
        for day, s_from, s_to in self.splits.get(ticker, []):
            if d_from < day <= d_to and s_to:
                f *= s_from / s_to
        return f

    def eligible_prev(self):
        """Mask (n_days, n_tickers): a valid day-i comparison against close i-1."""
        if self._eligible_cache is not None:
            return self._eligible_cache
        m = np.zeros(self.C.shape, dtype=bool)
        prev_c, prev_v = self.C[:-1], self.V[:-1]
        with np.errstate(invalid="ignore"):
            m[1:] = (np.isfinite(prev_c) & (prev_c >= MIN_PREV_CLOSE) & np.isfinite(prev_v) & (prev_v > 0)
                     & np.isfinite(self.C[1:]) & np.isfinite(self.H[1:])
                     & np.isfinite(self.V[1:]) & (self.V[1:] > 0) & ~self.split_day[1:])
        self._eligible_cache = m & self.ok[None, :]
        return self._eligible_cache

    def ratios(self):
        rc = np.full(self.C.shape, np.nan)
        rh = np.full(self.C.shape, np.nan)
        with np.errstate(divide="ignore", invalid="ignore"):
            rc[1:] = self.C[1:] / self.C[:-1]
            rh[1:] = self.H[1:] / self.C[:-1]
        return rc, rh


def load_panel(cache_dir, trading_days, splits_rows):
    """Build a Panel from cached grouped-daily files (raw bars)."""
    days = sorted(dt.date.fromisoformat(d) for d in trading_days)
    per_day = []
    tickers = set()
    for day in days:
        path = Path(cache_dir) / "grouped" / f"{day.isoformat()}.json.gz"
        with gzip.open(path, "rt", encoding="utf8") as fh:
            payload = json.load(fh)
        bars = {}
        for r in payload.get("results") or []:
            t = r.get("T")
            if not t or t in bars:
                continue
            bars[t] = (r.get("o"), r.get("h"), r.get("c"), r.get("v"))
        per_day.append(bars)
        tickers.update(bars)
    return build_panel(days, per_day, splits_rows, tickers)


def build_panel(days, per_day_bars, splits_rows, tickers=None):
    tickers = sorted(tickers or {t for bars in per_day_bars for t in bars})
    idx = {t: k for k, t in enumerate(tickers)}
    shape = (len(days), len(tickers))
    O, H, C, V = (np.full(shape, np.nan) for _ in range(4))
    for i, bars in enumerate(per_day_bars):
        for t, (o, h, c, v) in bars.items():
            k = idx[t]
            O[i, k], H[i, k], C[i, k], V[i, k] = (np.nan if x is None else float(x) for x in (o, h, c, v))
    splits = {}
    for r in splits_rows or []:
        try:
            day = dt.date.fromisoformat(r["execution_date"])
            ticker = str(r["ticker"]).strip()
            s_from, s_to = float(r["split_from"]), float(r["split_to"])
        except (KeyError, TypeError, ValueError):
            raise ValueError("split rows must contain ticker, execution_date, split_from and split_to") from None
        if not ticker or s_from <= 0 or s_to <= 0:
            raise ValueError("split rows must contain a ticker and positive split ratios")
        splits.setdefault(ticker, []).append((day, s_from, s_to))
    for rows in splits.values():
        rows.sort()
    return Panel(list(days), tickers, O, H, C, V, splits)


# ---------------------------------------------------------------------------------------
def detect_events(panel: Panel):
    elig = panel.eligible_prev()
    rc, rh = panel.ratios()
    with np.errstate(invalid="ignore"):
        hit = elig & ((rc >= SPIKE_RATIO) | (rh >= SPIKE_RATIO))
    events = []
    last_spike = {}
    for i, k in sorted(zip(*np.nonzero(hit))):
        t = panel.tickers[k]
        prev = last_spike.get(t)
        events.append({
            "day": panel.days[i].isoformat(), "i": int(i), "k": int(k), "ticker": t,
            "prev_close": float(panel.C[i - 1, k]), "open": float(panel.O[i, k]),
            "high": float(panel.H[i, k]), "close": float(panel.C[i, k]), "volume": float(panel.V[i, k]),
            "ret_close": float(rc[i, k] - 1), "ret_high": float(rh[i, k] - 1),
            "close_spike": bool(rc[i, k] >= SPIKE_RATIO), "intraday_only": bool(rc[i, k] < SPIKE_RATIO),
            "cluster_first": prev is None or i - prev > CLUSTER_GAP,
        })
        last_spike[t] = i
    return events, hit


def _bucket(x):
    return math.floor(math.log10(x) * 2) if x and x > 0 and math.isfinite(x) else None


def sample_controls(panel: Panel, events, hit, *, per_event=5, seed=7):
    """Two control sets drawn from eligible non-spike ticker-days on the same day.
    random  : uniform over the day's eligible universe (base rate vs the whole market)
    matched : same half-decade bucket of previous close and previous-day dollar volume
              (within-microcap comparison; matched variables have lift ~1 by design)."""
    rng = random.Random(seed)
    elig = panel.eligible_prev() & ~hit
    out, unmatched = [], 0
    by_day = {}
    for ev in events:
        by_day.setdefault(ev["i"], []).append(ev)
    for i in sorted(by_day):
        pool = list(np.nonzero(elig[i])[0])
        if not pool:
            continue
        buckets = {}
        for k in pool:
            pc, pv = panel.C[i - 1, k], panel.V[i - 1, k]
            buckets.setdefault((_bucket(pc), _bucket(pc * pv)), []).append(k)
        for ev in by_day[i]:
            for k in rng.sample(pool, min(per_event, len(pool))):
                out.append({"kind": "random", "event_ticker": ev["ticker"], "day": ev["day"], "i": int(i),
                            "k": int(k), "ticker": panel.tickers[k]})
            key = (_bucket(ev["prev_close"]), _bucket(ev["prev_close"] * panel.V[i - 1, ev["k"]]))
            cands = buckets.get(key, [])
            if not cands:
                unmatched += 1
            for k in rng.sample(cands, min(per_event, len(cands))):
                out.append({"kind": "matched", "event_ticker": ev["ticker"], "day": ev["day"], "i": int(i),
                            "k": int(k), "ticker": panel.tickers[k]})
    return out, unmatched


# ---------------------------------------------------------------------------------------
PRICE_FEATURES = ("price_lt_1", "price_1_to_5", "low_dollar_volume", "beaten_down_20d", "run_up_20d",
                  "volume_surge_t1", "prior_spike_250d", "reverse_split_120d")


def price_features(panel: Panel, i: int, k: int):
    t = panel.tickers[k]
    d0 = panel.days[i]
    pc, pv = panel.C[i - 1, k], panel.V[i - 1, k]
    f = {"price_lt_1": bool(pc < 1), "price_1_to_5": bool(1 <= pc < 5),
         "low_dollar_volume": bool(pc * pv < LOW_DOLLAR_VOLUME)}
    # 20-day return measured on close i-1 vs close i-21, split-adjusted.
    j = i - 21
    if j >= 0 and np.isfinite(panel.C[j, k]) and panel.C[j, k] > 0:
        base = panel.C[j, k] * panel.factor(t, panel.days[j], panel.days[i - 1])
        r20 = pc / base - 1
        f["beaten_down_20d"], f["run_up_20d"] = bool(r20 <= -0.5), bool(r20 >= 0.5)
        f["ret_20d"] = float(r20)
    else:
        f["beaten_down_20d"] = f["run_up_20d"] = None
        f["ret_20d"] = None
    # T-1 volume versus the median of the 20 preceding valid sessions (excluding T-1).
    window = panel.V[max(0, i - 21):i - 1, k]
    window = window[np.isfinite(window) & (window > 0)]
    f["volume_surge_t1"] = bool(pv / np.median(window) >= 3) if len(window) == 20 else None
    # A positive hit can be established on a partial history; a negative requires all 250 sessions.
    lo = max(1, i - 250)
    eligible = panel.eligible_prev()
    prev_hits = False
    for j in range(lo, i):
        if not eligible[j, k]:
            continue
        prev_close = panel.C[j - 1, k]
        if (panel.C[j, k] / prev_close >= SPIKE_RATIO
                or panel.H[j, k] / prev_close >= SPIKE_RATIO):
            prev_hits = True
            break
    full_lookback = (i - lo) >= 250
    f["prior_spike_250d"] = True if prev_hits else (False if full_lookback else None)
    f["reverse_split_120d"] = any(s_from > s_to and d0 - dt.timedelta(days=120) < day < d0
                                  for day, s_from, s_to in panel.splits.get(t, []))
    return f


def outcomes(panel: Panel, i: int, k: int):
    """Close-to-close returns after the spike day, split-adjusted; None when the ticker
    has no bar on that day (halt/delisting) or the horizon is beyond the panel."""
    t = panel.tickers[k]
    c0 = panel.C[i, k]
    pc = panel.C[i - 1, k]
    out = {}
    for h in HORIZONS:
        j = i + h
        key = f"ret_t{h}"
        if j >= len(panel.days) or not np.isfinite(panel.C[j, k]):
            out[key] = None
            out[f"gain_kept_t{h}"] = None
            continue
        f = panel.factor(t, panel.days[i], panel.days[j])
        out[key] = float(panel.C[j, k] / (c0 * f) - 1)
        # share of the spike-day gain still held: 1 = all kept, 0 = back to previous close
        gain = c0 - pc
        out[f"gain_kept_t{h}"] = float((panel.C[j, k] / f - pc) / gain) if gain > 0 else None
    return out
