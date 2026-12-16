"""Parse a main-branch scan request without executing a scan."""
import json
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


if __name__ == "__main__":
    request_id, mode, days = parse_request(json.loads(Path("config/scan-request.json").read_text()))
    print(f"request_id={request_id}")
    print(f"mode={mode}")
    print(f"days={days}")
