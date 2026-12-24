"""Kenyan phone numbers to WhatsApp ids (country code + number, digits only)."""

from __future__ import annotations

import re

# Mobile numbers start 7 or 1 after the leading 0 / 254 (e.g. 0712..., 0110...).
_KE = re.compile(r"^(?:\+?254|0)?([71]\d{8})$")


def normalize_ke(raw: str | None) -> str | None:
    """'0712 345 678', '+254712345678', '254712345678', '712345678' -> '254712345678'.

    Returns None for anything that is not a Kenyan mobile number. Foreign numbers
    are rejected on purpose: the templates and quiet hours assume Kenya.
    """
    if not raw:
        return None
    digits = re.sub(r"[\s\-().]", "", str(raw))
    m = _KE.match(digits)
    return f"254{m.group(1)}" if m else None


def mask(wa_id: str | None) -> str:
    """For logs: 2547****5678."""
    if not wa_id or len(wa_id) < 8:
        return "****"
    return wa_id[:4] + "****" + wa_id[-4:]
