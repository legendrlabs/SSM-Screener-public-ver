"""Massive (formerly Polygon.io) end-of-day collector for the spike-anatomy research layer.

Free "Stocks Basic" plan: 5 API calls per minute, ~2 years of history, end-of-day only
(the current day becomes available after midnight US/Eastern). Every request is spaced
by MIN_INTERVAL so a run never exceeds the free quota.

Raw, *unadjusted* grouped-daily bars are used so prices are point-in-time. Splits are
fetched separately and applied explicitly. Raw provider payloads are cached locally and
must never be committed or published (provider redistribution terms).
"""
from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import time
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import requests

BASE_URL = "https://api.massive.com"
MIN_INTERVAL = 13.0          # 5 calls/minute with margin
RATE_LIMIT_SLEEP = 65.0      # back off a full window after HTTP 429


class MassiveError(RuntimeError):
    pass


class MassiveClient:
    def __init__(self, api_key=None, cache_dir="data/anatomy/massive", session=None,
                 min_interval=MIN_INTERVAL, max_retries=3, sleep=time.sleep, clock=time.monotonic):
        self.api_key = (api_key or os.getenv("MASSIVE_API_KEY", "")).strip()
        if not self.api_key:
            raise MassiveError("Set MASSIVE_API_KEY (free Massive/Polygon key) before collecting.")
        self.cache = Path(cache_dir)
        self.s = session or requests.Session()
        self.min_interval = min_interval
        self.max_retries = max_retries
        self._sleep = sleep
        self._clock = clock
        self._last = None
        self.request_count = 0
        self._auth_mode = "header"
        self.contracts = {
            "grouped_daily_metadata": False,
            "grouped_daily_rows": False,
            "splits_metadata": False,
            "split_rows": False,
        }

    # -- transport -----------------------------------------------------------------------
    def _get(self, url, params=None):
        params = dict(params or {})
        host = urlsplit(url).hostname
        if host not in {"api.massive.com", "api.polygon.io"}:
            raise MassiveError("unexpected Massive pagination host")
        last_error = None
        for attempt in range(self.max_retries):
            if self._last is not None:
                wait = self.min_interval - (self._clock() - self._last)
                if wait > 0:
                    self._sleep(wait)
            self._last = self._clock()
            self.request_count += 1
            request_params = dict(params)
            headers = {}
            if self._auth_mode == "header":
                headers["Authorization"] = f"Bearer {self.api_key}"
            else:
                request_params["apiKey"] = self.api_key
            try:
                r = self.s.get(url, params=request_params, timeout=60, headers=headers)
            except requests.RequestException as exc:
                last_error = MassiveError(f"network request failed: {type(exc).__name__}")
                if attempt < self.max_retries - 1:
                    self._sleep(5 * (attempt + 1))
                    continue
                break
            if r.status_code in (401, 403) and self._auth_mode == "header":
                # Some API configurations accept apiKey query authentication but not Bearer.
                # Do not include the key or request URL in diagnostics.
                self._auth_mode = "query"
                last_error = MassiveError("Bearer authentication rejected; retrying query authentication")
                continue
            if r.status_code == 429:
                last_error = MassiveError("HTTP 429 rate limited")
                self._sleep(RATE_LIMIT_SLEEP)
                continue
            if r.status_code in (500, 502, 503, 504):
                last_error = MassiveError(f"HTTP {r.status_code}")
                self._sleep(5 * (attempt + 1))
                continue
            if r.status_code >= 400:
                raise MassiveError(f"HTTP {r.status_code} from Massive")
            try:
                payload = r.json()
            except (TypeError, ValueError):
                raise MassiveError("Massive returned a non-JSON response") from None
            if not isinstance(payload, dict):
                raise MassiveError("Massive response must be a JSON object")
            return payload
        raise last_error or MassiveError("request failed")

    # -- grouped daily ---------------------------------------------------------------------
    def _day_path(self, day):
        return self.cache / "grouped" / f"{day.isoformat()}.json.gz"

    def grouped_daily(self, day: dt.date, *, today: dt.date | None = None):
        """Return the raw grouped-daily payload for one US trading day (cached).

        A day is cached only when it is at least two calendar days old, so a partial
        or not-yet-published day is never frozen into the cache."""
        path = self._day_path(day)
        cached = path.exists()
        if cached:
            with gzip.open(path, "rt", encoding="utf8") as fh:
                data = json.load(fh)
        else:
            data = self._get(f"{BASE_URL}/v2/aggs/grouped/locale/us/market/stocks/{day.isoformat()}",
                             {"adjusted": "false"})
        if data.get("status") != "OK":
            raise MassiveError(f"grouped daily status={data.get('status')} for {day}")
        if data.get("adjusted") is not False:
            raise MassiveError("grouped daily did not explicitly confirm adjusted=false")
        results = data.get("results")
        count = data.get("resultsCount")
        if not isinstance(results, list) or not isinstance(count, int) or count != len(results):
            raise MassiveError("grouped daily resultsCount/results contract mismatch")
        self.contracts["grouped_daily_metadata"] = True
        required = ("T", "o", "h", "l", "c", "v")
        for row in results:
            if not isinstance(row, dict) or any(key not in row or row[key] is None for key in required):
                raise MassiveError("grouped daily row is missing one of T,o,h,l,c,v")
        if results:
            self.contracts["grouped_daily_rows"] = True
        today = today or dt.date.today()
        if not cached and (today - day).days >= 2:
            path.parent.mkdir(parents=True, exist_ok=True)
            with gzip.open(path, "wt", encoding="utf8") as fh:
                json.dump(data, fh)
        return data

    # -- splits ---------------------------------------------------------------------------
    def splits(self, start: dt.date, end: dt.date):
        """All splits executed in [start, end]. Paginates via next_url."""
        url = f"{BASE_URL}/v3/reference/splits"
        params = {"execution_date.gte": start.isoformat(), "execution_date.lte": end.isoformat(),
                  "limit": 1000, "order": "asc", "sort": "execution_date"}
        out = []
        while url:
            data = self._get(url, params)
            if data.get("status") != "OK":
                raise MassiveError(f"splits response status={data.get('status')}")
            results = data.get("results")
            if not isinstance(results, list):
                raise MassiveError("splits response is missing its results array")
            self.contracts["splits_metadata"] = True
            for row in results:
                if not isinstance(row, dict) or not row.get("ticker"):
                    raise MassiveError("split row is missing ticker")
                try:
                    dt.date.fromisoformat(row["execution_date"])
                    split_from, split_to = float(row["split_from"]), float(row["split_to"])
                except (KeyError, TypeError, ValueError):
                    raise MassiveError("split row must contain execution_date, split_from and split_to") from None
                if split_from <= 0 or split_to <= 0:
                    raise MassiveError("split ratios must be positive")
                self.contracts["split_rows"] = True
            out.extend(results)
            next_url = data.get("next_url")
            if next_url:
                candidate = urljoin(f"{BASE_URL}/", next_url)
                if urlsplit(candidate).hostname not in {"api.massive.com", "api.polygon.io"}:
                    raise MassiveError("unexpected Massive splits pagination host")
                url = candidate
            else:
                url = None
            params = {}  # next_url already carries the cursor
        return out


def weekdays(start: dt.date, end: dt.date):
    day = start
    while day <= end:
        if day.weekday() < 5:
            yield day
        day += dt.timedelta(days=1)


def collect(client: MassiveClient, start: dt.date, end: dt.date, *, today=None, log=print):
    """Fetch every weekday in [start, end]. Holidays come back empty and are recorded."""
    if start > end:
        raise ValueError("start date must be on or before end date")
    days, empty, failed = [], [], []
    for day in weekdays(start, end):
        try:
            payload = client.grouped_daily(day, today=today)
        except MassiveError as exc:
            failed.append({"day": day.isoformat(), "error": str(exc)})
            log(f"[anatomy] {day} failed: {exc}")
            continue
        if payload.get("resultsCount", 0) == 0 or not payload.get("results"):
            empty.append(day.isoformat())
        else:
            days.append(day.isoformat())
    # Include enough pre-window history to adjust stale but still point-in-time share counts.
    splits = client.splits(start - dt.timedelta(days=400), end + dt.timedelta(days=40))
    return {"trading_days": days, "empty_days": empty, "failed_days": failed, "splits": splits,
            "provider_contracts": dict(client.contracts), "requests": client.request_count}
