"""Find hardcoded secrets, and remove them from text that leaves this service."""
import re

# name = "value", "name": "value". The name may have a prefix (AWS_SECRET_ACCESS_KEY).
_ASSIGNED_RE = re.compile(
    r"((?:password|passwd|secret|secret_key|api_?key|access_?key|private_?key|auth_?token)"
    r"[\"']?\s*[:=]\s*)([\"'])([^\"'\s]{8,})\2",
    re.IGNORECASE,
)
# Formats that are recognisable whatever they are assigned to.
_KNOWN_TOKEN_RE = re.compile(
    r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b|\bgh[pousr]_[A-Za-z0-9]{36,}|\bgithub_pat_\w{22,}|-----BEGIN [A-Z ]*PRIVATE KEY-----"
)
_PRIVATE_KEY_BLOCK_RE = re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?(?:-----END [A-Z ]*PRIVATE KEY-----|\Z)", re.DOTALL)
_PLACEHOLDER_RE = re.compile(r"^(?:your[-_]|example|changeme|placeholder|x{4,}|\*{4,}|<|\$\{|\{\{)", re.IGNORECASE)

REDACTED = "[REDACTED]"


def contains_secret(line: str) -> bool:
    if _KNOWN_TOKEN_RE.search(line):
        return True
    return any(not _PLACEHOLDER_RE.match(m.group(3)) for m in _ASSIGNED_RE.finditer(line))


def redact(text: str) -> str:
    text = _PRIVATE_KEY_BLOCK_RE.sub(REDACTED, text)
    text = _KNOWN_TOKEN_RE.sub(REDACTED, text)
    return _ASSIGNED_RE.sub(lambda m: f"{m.group(1)}{m.group(2)}{REDACTED}{m.group(2)}", text)
