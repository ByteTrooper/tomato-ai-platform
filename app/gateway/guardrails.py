"""Guardrails that run before the provider sees anything.

Three jobs:
  1. redact PII from prompts (and therefore from the request logs we keep)
  2. refuse blocked topics
  3. validate JSON output against a schema, with one automatic repair retry
"""
import json
import re

from jsonschema import Draft7Validator

PHONE = re.compile(r"(?:\+91[-\s]?)?[6-9]\d{9}\b")
EMAIL = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
AADHAAR = re.compile(r"\b\d{4}[\s-]?\d{4}[\s-]?\d{4}\b")
PAN = re.compile(r"\b[A-Z]{5}\d{4}[A-Z]\b")

PATTERNS = {
    "phone": (PHONE, "[PHONE_REDACTED]"),
    "email": (EMAIL, "[EMAIL_REDACTED]"),
    "aadhaar": (AADHAAR, "[AADHAAR_REDACTED]"),
    "pan": (PAN, "[PAN_REDACTED]"),
}


def redact_text(text: str):
    counts = {}
    for name, (pattern, replacement) in PATTERNS.items():
        text, n = pattern.subn(replacement, text)
        if n:
            counts[name] = n
    return text, counts


def redact_messages(messages):
    total = {}
    out = []
    for m in messages:
        m2 = dict(m)
        content = m2.get("content")
        if isinstance(content, str):
            m2["content"], counts = redact_text(content)
            for k, v in counts.items():
                total[k] = total.get(k, 0) + v
        elif isinstance(content, list):
            parts = []
            for part in content:
                if isinstance(part, dict) and isinstance(part.get("text"), str):
                    new_text, counts = redact_text(part["text"])
                    for k, v in counts.items():
                        total[k] = total.get(k, 0) + v
                    parts.append({**part, "text": new_text})
                else:
                    parts.append(part)
            m2["content"] = parts
        if isinstance(m2.get("tool_calls"), list):
            calls = []
            for call in m2["tool_calls"]:
                fn = (call or {}).get("function") or {}
                if isinstance(fn.get("arguments"), str):
                    new_args, counts = redact_text(fn["arguments"])
                    for k, v in counts.items():
                        total[k] = total.get(k, 0) + v
                    call = {**call, "function": {**fn, "arguments": new_args}}
                calls.append(call)
            m2["tool_calls"] = calls
        out.append(m2)
    return out, total


def _user_text(messages):
    bits = []
    for m in messages:
        if m.get("role") == "user" and isinstance(m.get("content"), str):
            bits.append(m["content"])
    return " ".join(bits).lower()


def blocked_topic(messages, blocked):
    text = _user_text(messages)
    for topic in blocked:
        topic = topic.strip().lower()
        if topic and topic in text:
            return topic
    return None


def validate_json(schema, text):
    try:
        data = json.loads(text)
    except json.JSONDecodeError as exc:
        return False, "not valid JSON: %s" % exc
    errors = sorted(Draft7Validator(schema).iter_errors(data), key=lambda e: list(e.path))
    if errors:
        return False, "; ".join(e.message for e in errors[:5])
    return True, None
