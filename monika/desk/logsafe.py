"""Log redaction for the desk companion.

Every log record passes through PrivacyShield in STRICT mode, and known
secret values are replaced outright, so emails, tokens and keys do not end
up in journald or trace exports.
"""

from __future__ import annotations

import logging
import os

from monika.core.privacy import PrivacyLevel, PrivacyShield

from monika.desk.config import SECRET_KEYS


class RedactingFilter(logging.Filter):
    def __init__(self, secrets: list[str] | None = None):
        super().__init__()
        self.shield = PrivacyShield(PrivacyLevel.STRICT)
        if secrets is None:
            secrets = [os.environ.get(k, "") for k in SECRET_KEYS]
        self.secrets = [s for s in secrets if s and len(s) >= 8]

    def redact(self, text: str) -> str:
        for s in self.secrets:
            text = text.replace(s, "[SECRET]")
        return self.shield.redact(text)

    def filter(self, record: logging.LogRecord) -> bool:
        record.msg = self.redact(record.getMessage())
        record.args = None
        if record.exc_text:
            record.exc_text = self.redact(record.exc_text)
        return True


def setup_logging(level: int = logging.INFO) -> RedactingFilter:
    """Send logs to stderr (journald under systemd) with redaction on."""
    handler = logging.StreamHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    filt = RedactingFilter()
    handler.addFilter(filt)
    root = logging.getLogger()
    root.handlers[:] = [handler]
    root.setLevel(level)
    # The HTTP client logs request details at DEBUG. Keep them quiet.
    for noisy in ("httpx", "httpcore", "anthropic", "googleapiclient", "urllib3"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return filt


def redact_trace(trace: dict, filt: RedactingFilter) -> dict:
    """Redact every string in an exported trace."""
    if isinstance(trace, dict):
        return {k: redact_trace(v, filt) for k, v in trace.items()}
    if isinstance(trace, list):
        return [redact_trace(v, filt) for v in trace]
    if isinstance(trace, str):
        return filt.redact(trace)
    return trace
