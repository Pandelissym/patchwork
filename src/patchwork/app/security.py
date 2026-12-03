"""Webhook signature check and sanitising of untrusted text before it is echoed to GitHub."""

from __future__ import annotations

import hashlib
import hmac
import re

ZWSP = chr(0x200B)  # zero-width space
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f‪-‮⁦-⁩‎‏؜]")
_MENTION = re.compile(r"(?<!\w)@(?=[A-Za-z0-9])")
_REF = re.compile(r"(?<!&)#(?=\d)")
_HTML_COMMENT = re.compile(r"<!--.*?(?:-->|$)", re.DOTALL)
_IMAGE = re.compile(r"!\[[^\]]*\]\([^)]*\)")
_RAW_TAG = re.compile(r"<\s*(img|iframe|script|style|object|embed)\b[^>]*>?", re.IGNORECASE)


def verify_signature(secret: bytes, body: bytes, header: str | None) -> bool:
    """Check ``X-Hub-Signature-256`` in constant time. A missing or malformed header fails."""
    if not header or not header.startswith("sha256="):
        return False
    expected = "sha256=" + hmac.new(secret, body, hashlib.sha256).hexdigest()
    return hmac.compare_digest(expected.encode(), header.encode("utf-8", "replace"))


def sanitize_text(text: str, limit: int = 2000) -> str:
    """Make untrusted text safe to post: no pings, no auto-closing refs, no hidden content.

    @mentions and ``#123`` references get a zero-width space so they stop linking; HTML comments,
    images and raw tags are dropped; control and bidi characters are removed; length is capped.
    """
    text = _CONTROL.sub("", text.replace("\r\n", "\n").replace("\r", "\n"))
    while (stripped := _HTML_COMMENT.sub("", text)) != text:  # nested tricks need several passes
        text = stripped
    text = _IMAGE.sub("[image removed]", text)
    text = _RAW_TAG.sub("[html removed]", text)
    text = _MENTION.sub("@" + ZWSP, text)
    text = _REF.sub("#" + ZWSP, text)
    text = text.strip()
    if len(text) > limit:
        text = text[:limit].rstrip() + f"\n[truncated: {len(text) - limit} more characters]"
    return text


def sanitize_line(text: str, limit: int = 100) -> str:
    """One line only (titles, step labels)."""
    line = " ".join(sanitize_text(text, limit * 4).split())
    return line[:limit].rstrip()


def fence(text: str, lang: str = "") -> str:
    """A fenced code block whose fence is longer than any backtick run inside."""
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{text}\n{ticks}"
