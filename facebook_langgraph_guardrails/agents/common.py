import json


def json_payload(raw: str) -> dict:
    start = raw.find("{")
    end = raw.rfind("}")

    if start < 0 or end < start:
        raise ValueError("Agent did not return a JSON object")

    return json.loads(raw[start:end + 1])