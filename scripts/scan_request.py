"""Parse a main-branch scan request without executing a scan."""
import json
import os
import urllib.request
import re
from pathlib import Path


def parse_request(data):
    if not isinstance(data, dict):
        raise ValueError("request must be an object")
    if type(data.get("schema_version", 1)) is not int or data.get("schema_version", 1) != 1:
        raise ValueError("unsupported schema version")
    request_id = data.get("request_id")
    if not isinstance(request_id, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", request_id):
        raise ValueError("invalid request_id")
    mode = data.get("mode", "full")
    if mode not in ("full", "incremental", "auto", "validate"):
        raise ValueError("invalid mode")
    days = data.get("days", 7)
    if type(days) is not int or days not in (1, 3, 7, 14, 30):
        raise ValueError("invalid days")
    return request_id, mode, days


def reject_duplicate(request_id, repo, token, current_run):
    # Check prior push runs, including failures; reruns of the same run are allowed.
    url = f"https://api.github.com/repos/{repo}/actions/workflows/sec-scan.yml/runs?event=push&branch=main&per_page=100"
    while url:
        req = urllib.request.Request(url, headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json"})
        with urllib.request.urlopen(req, timeout=30) as response:
            runs = json.load(response)["workflow_runs"]
            links = response.headers.get("Link", "")
        for run in runs:
            if int(run["id"]) >= int(current_run):
                continue
            sha = run["head_sha"]
            req = urllib.request.Request(f"https://api.github.com/repos/{repo}/contents/config/scan-request.json?ref={sha}", headers={"Authorization": f"Bearer {token}", "Accept": "application/vnd.github.raw+json"})
            with urllib.request.urlopen(req, timeout=30) as response:
                prior = json.load(response)
            if prior.get("request_id") == request_id:
                raise ValueError("duplicate request_id")
        url = next((part.split(";")[0].strip()[1:-1] for part in links.split(",") if 'rel="next"' in part), None)


if __name__ == "__main__":
    request_id, mode, days = parse_request(json.loads(Path("config/scan-request.json").read_text()))
    reject_duplicate(request_id, os.environ["GITHUB_REPOSITORY"], os.environ["GH_TOKEN"], os.environ["GITHUB_RUN_ID"])
    print(f"request_id={request_id}")
    print(f"mode={mode}")
    print(f"days={days}")
