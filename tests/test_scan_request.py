import importlib.util
from pathlib import Path
import pytest

spec = importlib.util.spec_from_file_location("scan_request", Path(__file__).resolve().parents[1] / "scripts/scan_request.py")
module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(module)


@pytest.mark.parametrize("mode", ["full", "incremental", "auto", "validate"])
def test_modes(mode):
    assert module.parse_request({"request_id": "test-1", "mode": mode, "days": 7}) == ("test-1", mode, 7)


def test_legacy():
    assert module.parse_request({"request_id": "legacy"}) == ("legacy", "full", 7)


@pytest.mark.parametrize("patch", [{"mode": "bad"}, {"days": True}, {"days": 2}, {"schema_version": 2}, {"request_id": "bad\nmode=full"}])
def test_invalid(patch):
    with pytest.raises(ValueError):
        module.parse_request({"request_id": "valid", **patch})
