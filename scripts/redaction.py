"""Shared secret and sensitive-path redaction for all OJW persistence."""

from __future__ import annotations

import re
from typing import Any

_HIGH_CONFIDENCE_SECRET_PATTERNS = (
    re.compile(r"\bsk-(?:proj-)?[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bsk-ant-[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bgh[pousr]_[A-Za-z0-9]{12,}\b", re.I),
    re.compile(r"\bgithub_pat_[A-Za-z0-9_]{12,}\b", re.I),
    re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{12,}\b"),
    re.compile(r"\bxox[baprs]-[A-Za-z0-9-]{8,}\b", re.I),
    re.compile(r"\bAIza[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bGOCSPX-[A-Za-z0-9_-]{10,}\b"),
    re.compile(r"\b(?:ya29\.|1//)[0-9A-Za-z._/-]{10,}\b"),
    re.compile(r"\beyJ[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\.[A-Za-z0-9_-]{8,}\b"),
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{8,}=*"),
    re.compile(
        r"-----BEGIN [^-\r\n]*(?:PRIVATE KEY|OPENSSH PRIVATE KEY)-----.*?"
        r"-----END [^-\r\n]*(?:PRIVATE KEY|OPENSSH PRIVATE KEY)-----",
        re.I | re.S,
    ),
)

_GENERIC_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?:api[_ -]?key|authorization|password|passwd|secret|token|credential)"
    r"\s*[:=]\s*[^\s,;]+"
)
_LITERAL_SECRET_ASSIGNMENT = re.compile(
    r"(?i)\b(?P<name>api[_ -]?key|authorization|password|passwd|secret|token|credential)"
    r"\s*[:=]\s*(?P<quote>['\"])(?P<value>[^'\"\r\n]{1,500})(?P=quote)"
)
_OUTPUT_ONLY_PATTERNS = (
    re.compile(r"(?i)\bBearer\s+[A-Za-z0-9._~+/-]{8,}=*"),
    _GENERIC_SECRET_ASSIGNMENT,
    re.compile(r"https://accounts\.google\.com/\S+", re.I),
    re.compile(r"\b[A-Z0-9._%+-]+@[A-Z0-9.-]+\.[A-Z]{2,}\b", re.I),
)

_SECRET_PATTERNS = _HIGH_CONFIDENCE_SECRET_PATTERNS + _OUTPUT_ONLY_PATTERNS

_SENSITIVE_PATH_PATTERNS = (
    re.compile(r"(?i)(?:^|[\s'\"`(])(?:~|/Users/[^/\s]+)/(?:\.ssh|\.gnupg)(?:/[^\s'\"`)]+)?"),
    re.compile(r"(?i)(?:^|[\s'\"`(])(?:~|/Users/[^/\s]+)/(?:\.aws/credentials|\.codex/auth\.json|\.config/gcloud)(?:/[^\s'\"`)]+)?"),
    re.compile(r"(?i)(?:^|[/\s'\"`(])\.env(?:\.[A-Za-z0-9_.-]+)?(?:$|[\s'\"`)])"),
)


def redact_text(value: str, limit: int = 2_000) -> str:
    text = value[: max(0, limit)]
    for pattern in _SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)
    for pattern in _SENSITIVE_PATH_PATTERNS:
        text = pattern.sub(" [SENSITIVE_PATH]", text)
    return text


def _looks_like_literal_secret(name: str, value: str) -> bool:
    normalized = value.strip().casefold()
    placeholders = {
        "none",
        "null",
        "nil",
        "password",
        "secret",
        "token",
        "credential",
        "changeme",
        "change-me",
        "placeholder",
    }
    if (
        not normalized
        or normalized in placeholders
        or any(marker in normalized for marker in ("example", "dummy", "fake", "test-only"))
        or "${" in value
        or "{{" in value
        or "getenv" in normalized
    ):
        return False
    minimum = 6 if name.casefold() in {"password", "passwd", "secret", "credential"} else 12
    return len(value) >= minimum


def contains_high_confidence_secret(value: str) -> bool:
    if any(pattern.search(value) for pattern in _HIGH_CONFIDENCE_SECRET_PATTERNS):
        return True
    return any(
        _looks_like_literal_secret(match.group("name"), match.group("value"))
        for match in _LITERAL_SECRET_ASSIGNMENT.finditer(value)
    )


def redact_source_text(value: str, limit: int = 100_000) -> str:
    """Redact actual secret material while preserving ordinary auth-related source code."""
    text = value[: max(0, limit)]
    for pattern in _HIGH_CONFIDENCE_SECRET_PATTERNS:
        text = pattern.sub("[REDACTED]", text)

    def redact_literal(match: re.Match[str]) -> str:
        if not _looks_like_literal_secret(match.group("name"), match.group("value")):
            return match.group(0)
        prefix = match.group(0)[: match.start("value") - match.start(0)]
        suffix = match.group("quote")
        return f"{prefix}[REDACTED]{suffix}"

    text = _LITERAL_SECRET_ASSIGNMENT.sub(redact_literal, text)
    for pattern in _SENSITIVE_PATH_PATTERNS:
        text = pattern.sub(" [SENSITIVE_PATH]", text)
    return text


def redact(value: Any) -> Any:
    if isinstance(value, str):
        return redact_text(value)
    if isinstance(value, list):
        return [redact(item) for item in value[:100]]
    if isinstance(value, tuple):
        return [redact(item) for item in value[:100]]
    if isinstance(value, dict):
        return {redact_text(str(key), 160): redact(item) for key, item in list(value.items())[:100]}
    if isinstance(value, (bool, int, float)) or value is None:
        return value
    return redact_text(str(value))


def is_sensitive_relative_path(value: str) -> bool:
    normalized = value.replace("\\", "/").casefold()
    parts = [part for part in normalized.split("/") if part not in {"", "."}]
    sensitive_parts = {
        ".ssh",
        ".gnupg",
        ".aws",
        ".git",
        ".codex",
        ".config",
        ".env",
        "id_rsa",
        "id_ed25519",
        "credentials",
        "credentials.json",
        "secrets.yaml",
        "auth.json",
    }
    if any(part in sensitive_parts for part in parts):
        return True
    if any(part.startswith(".env.") for part in parts):
        return True
    return any(part.endswith((".pem", ".key", ".p12", ".pfx")) for part in parts)
