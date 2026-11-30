"""Redaction helpers — the single sanctioned way to log anything near user data.

LiteLLM/httpx exceptions quote the failed **request body**, and this app's request
bodies contain sampled note text (`Title: … / Snippet: …`). So `str(e)`, `repr(e)`
and `traceback.print_exc()` are all note-text leaks — and `*.log` is gitignored, so
nobody would ever notice. Per AGENTS.md: log exception
**types** and structural metadata only, never prompts, note titles or note bodies.
Generated tag names are fine; sampled note text never is. No dependencies by design.
"""

from __future__ import annotations

import logging
import re
from typing import Any, Optional

# Truncation for string values in safe_meta: enough to debug a generated tag,
# far too short to carry a note. Trades detail for containment.
MAX_VALUE_LEN = 40

_BEARER_RE = re.compile(r"(Bearer\s+)[^\s\"']+", re.IGNORECASE)
_KEY_RE = re.compile(r"\b(sk-[A-Za-z0-9_-]{4,}|AIza[0-9A-Za-z_-]{10,}|ghp_[0-9A-Za-z]{10,})")
_CRED_URL_RE = re.compile(r"([a-zA-Z][a-zA-Z0-9+.-]*://)([^/\s:@]+:[^/\s@]+@)")
_QUERY_PARAM_RE = re.compile(r"(?i)(api_key|token|password|secret)=([^\s&\"']+)")


def _status_code(e: BaseException) -> Optional[int]:
    """HTTP status from a provider/transport exception, if it exposes one."""
    code = getattr(e, "status_code", None)
    if code is None:
        code = getattr(getattr(e, "response", None), "status_code", None)
    if isinstance(code, bool):
        return None
    if isinstance(code, int):
        return code
    return int(code) if isinstance(code, str) and code.isdigit() else None


def safe_exc(e: BaseException) -> str:
    """Exception type (plus status code when present) — never the message."""
    code = _status_code(e)
    return f"{type(e).__name__}(status={code})" if code is not None else type(e).__name__


def safe_meta(**kw: Any) -> str:
    """Format counts/ids/shapes/timings as `key=value`.

    Never pass note text, prompts or exception messages (use `safe_exc`); the
    `MAX_VALUE_LEN` truncation of string values is a backstop, not a licence.
    """
    parts = []
    for key, value in kw.items():
        if isinstance(value, str):
            suffix = f"+{len(value) - MAX_VALUE_LEN}" if len(value) > MAX_VALUE_LEN else ""
            parts.append(f"{key}={value[:MAX_VALUE_LEN]!r}{suffix}")
        elif isinstance(value, float):
            parts.append(f"{key}={value:.3f}")
        else:
            parts.append(f"{key}={value}")
    return " ".join(parts)


def strip_query_string(text: str) -> str:
    """Remove any URL ``?query`` component so query values never reach logs (L3)."""
    if "?" not in text:
        return text
    return text.split("?", 1)[0]


def scrub_sensitive_text(text: str) -> str:
    """Scrub credential headers, tokens, API keys, and URLs with embedded userinfo."""
    cleaned = _BEARER_RE.sub(r"\1[REDACTED]", text)
    cleaned = _KEY_RE.sub("[REDACTED]", cleaned)
    cleaned = _CRED_URL_RE.sub(r"\1[REDACTED]@", cleaned)
    cleaned = _QUERY_PARAM_RE.sub(r"\1=[REDACTED]", cleaned)
    return cleaned


class RedactingAccessLogFilter(logging.Filter):
    """Log failed requests by method/status; raw paths can contain private values."""

    def filter(self, record: logging.LogRecord) -> bool:
        args = record.args
        method = args[1] if isinstance(args, tuple) and len(args) == 5 else None
        status = args[4] if isinstance(args, tuple) and len(args) == 5 else None
        method = (
            method
            if method in ("GET", "POST", "PUT", "PATCH", "DELETE", "HEAD", "OPTIONS")
            else "other"
        )
        status = status if isinstance(status, int) and 100 <= status <= 599 else 0
        record.msg = "HTTP request: method=%s status=%d"
        record.args = (method, status)
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return not 100 <= status < 400


class RedactingServerLogFilter(logging.Filter):
    """Keep exception categories without server-rendered messages or tracebacks."""

    def filter(self, record: logging.LogRecord) -> bool:
        error = record.exc_info[1] if record.exc_info else None
        record.msg = (
            f"server diagnostic: exc={safe_exc(error)}"
            if error is not None
            else "server diagnostic"
        )
        record.args = ()
        record.exc_info = None
        record.exc_text = None
        record.stack_info = None
        return True
