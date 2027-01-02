import pytest
from agents.common import json_payload

def test_json_payload_parses_plain_json():
    assert json_payload('{"ok": true, "count": 2}') == {"ok": True, "count": 2}

def test_json_payload_extracts_json_from_surrounding_text():
    assert json_payload('Result: {"status": "ready"} done') == {"status": "ready"}

def test_json_payload_rejects_missing_json_object():
    with pytest.raises(ValueError, match="did not return a JSON object"):
        json_payload('not json')

def test_json_payload_rejects_invalid_json():
    with pytest.raises(ValueError):
        json_payload('{invalid json}')
