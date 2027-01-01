"""
Shared sanitization, HTML escaping, and credential redaction helpers for
the Premium-Tech AppStore pipeline (F-01, F-02, F-05).
"""

import html
import os
import re

# Strip NUL and non-printable ASCII control characters (keeping \t and \n)
_CONTROL_CHARS_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")

# URLs embedding credentials, Xtream/M3U query strings, or plaintext HTTP host:port IPTV endpoints
_CREDENTIAL_URL_PATTERNS = [
    re.compile(
        r"https?://[^\s<>\"']*get\.php\?[^\s<>\"']*",
        re.IGNORECASE,
    ),
    re.compile(
        r"https?://[^\s<>\"']*[?&](?:username|user|password|pass|pwd)=[^\s<>\"']+",
        re.IGNORECASE,
    ),
    re.compile(
        r"https?://[^:\s/@]+:[^@\s/]+@[^\s<>\"']+",
        re.IGNORECASE,
    ),
    re.compile(
        r"http://[a-z0-9.-]+:\d+(?:/[^\s<>\"']*)?",
        re.IGNORECASE,
    ),
]

# Short credential lines such as "U== username" / "P== password"
_CREDENTIAL_SHORT_EQ_RE = re.compile(
    r"(?P<label>^[ \t]*[UP][ \t]*==[ \t]*)(?!\[redacted\])(?P<value>\S[^\r\n]*)",
    re.IGNORECASE | re.MULTILINE,
)

# Key-value plaintext credential lines (English & Arabic, optional parenthetical labels)
_CREDENTIAL_KV_RE = re.compile(
    r"(?P<label>"
    r"(?:(?:👤|🔑|🔐|🗝️?)\s*)?"
    r"(?:"
    r"\b(?:username|user\s*name|password|passwd)\b"
    r"|اسم\s*المستخدم(?:\s*\([^)\r\n]{1,24}\))?"
    r"|كلمة\s*(?:المرور|السر)(?:\s*\([^)\r\n]{1,24}\))?"
    r"|باسورد(?:\s*\([^)\r\n]{1,24}\))?"
    r"|يوزر(?:\s*\([^)\r\n]{1,24}\))?"
    r")"
    r"[ \t]*[:=：][ \t]*)"
    r"(?!\[redacted\])(?P<value>\S[^\r\n]*)",
    re.IGNORECASE,
)


def sanitize_text(text, max_len=None):
    """Normalize line endings and strip NUL / control characters."""
    if text is None:
        return ""
    cleaned = str(text).replace("\r\n", "\n").replace("\r", "\n")
    cleaned = _CONTROL_CHARS_RE.sub("", cleaned)
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[:max_len]
    return cleaned


def redact_credentials(text):
    """Redact plaintext IPTV/Xtream URLs and username/password lines."""
    if not text:
        return ""
    result = sanitize_text(text)
    for pattern in _CREDENTIAL_URL_PATTERNS:
        result = pattern.sub("[redacted-url]", result)
    result = _CREDENTIAL_SHORT_EQ_RE.sub(lambda m: f"{m.group('label')}[redacted]", result)
    result = _CREDENTIAL_KV_RE.sub(lambda m: f"{m.group('label')}[redacted]", result)
    return result


def contains_credentials(text):
    """Return True if text appears to contain unredacted plaintext credentials."""
    if not text:
        return False
    for pattern in _CREDENTIAL_URL_PATTERNS:
        if pattern.search(text):
            return True
    if _CREDENTIAL_SHORT_EQ_RE.search(text):
        return True
    if _CREDENTIAL_KV_RE.search(text):
        return True
    return False


def escape_seo_field(text, max_len=None):
    """Sanitize, collapse whitespace, truncate, and HTML-escape for index.html."""
    cleaned = sanitize_text(text).replace("\n", " ").strip()
    if max_len is not None and len(cleaned) > max_len:
        cleaned = cleaned[:max_len] + "..."
    return html.escape(cleaned, quote=True)


def get_telegram_api_credentials():
    """Load Telegram MTProto API_ID and API_HASH strictly from environment variables."""
    api_id_raw = os.environ.get("TELEGRAM_API_ID", "").strip()
    api_hash = os.environ.get("TELEGRAM_API_HASH", "").strip()
    if not api_id_raw or not api_hash:
        raise RuntimeError(
            "TELEGRAM_API_ID and TELEGRAM_API_HASH environment variables must be set. "
            "Obtain them from https://my.telegram.org and store them in GitHub Secrets / .env."
        )
    try:
        api_id = int(api_id_raw)
    except ValueError as exc:
        raise RuntimeError("TELEGRAM_API_ID must be a valid integer.") from exc
    return api_id, api_hash
