"""Synthetic input and output shared by the mock and the benchmark driver."""

import json
import re

USAGE = {"prompt_tokens": 41, "completion_tokens": 17, "total_tokens": 58}
MARKER = re.compile(r"\bbench-(ok|sustain|fallback|cut|cancel)-[a-p]{16}\b")
SYNTHETIC_EMAIL = "benchmark-contact@example.org"
UPSTREAM_KEY = "benchmark-upstream-key"


def fragments(marker):
    return ["Synthetic answer ", marker, " verified."]


def event(data):
    payload = data if isinstance(data, str) else json.dumps(data, separators=(",", ":"))
    return f"data: {payload}\n\n".encode()
