"""Preflight for complete outbound text batches. Never log rejected content."""
import os
import unicodedata
from urllib.parse import unquote
from html import unescape


def compact(value):
    text = unicodedata.normalize("NFKC", unescape(unquote(value))).casefold()
    return "".join(c for c in text if c.isalnum())


def check_batch(parts, *, previous="", terms=None):
    """Use before emitting any part. Persist returned suffix per destination."""
    if terms is None:
        terms = os.environ.get("YINYUE_PRIVATE_TERMS", "").split("|")
    blocked = {compact(t) for t in terms} - {""}
    if not blocked or not isinstance(parts, (tuple, list)):
        raise ValueError("Privacy preflight not configured or invalid text batch")
    joined = compact(previous + "".join(parts))
    if any(t in joined for t in blocked):
        raise ValueError("Private text blocked")
    length = max(map(len, blocked)) - 1
    return joined[-length:] if length else ""
