"""Phone numbers and what fits in a text message."""

from __future__ import annotations

import re

GSM = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("^{}\\[~]|€\f")  # take two places each

# What the modem's own page allows: four parts.
MAX_GSM = 612
MAX_UNICODE = 268


def normalize(phone: str, country_code: str = "44") -> str:
    """One spelling per number, so 07... and +447... are one conversation."""
    phone = phone.strip()
    digits = re.sub(r"[\s().-]", "", phone)
    if not re.fullmatch(r"\+?\d+", digits):
        return phone  # a name, such as GOV.UK
    if digits.startswith("00"):
        return "+" + digits[2:]
    if digits.startswith("0") and len(digits) > 6:
        return f"+{country_code}{digits[1:]}"
    return digits


def split_number(text: str, country_code: str = "44") -> tuple[str, str]:
    """A number at the start of the text, and the rest; ("", text) if there is none.

    A number written with spaces is only taken if it comes out as a complete
    UK-style one. Otherwise "07700900123 2 pints" could go to another number.
    """
    first, _, rest = text.strip().partition(" ")
    whole = normalize(first, country_code)
    if len(whole) >= 11 or not first.startswith(("+", "0")):
        return (whole, rest.strip()) if can_reply(whole) else ("", text)
    words = text.split()
    for n in range(2, len(words) + 1):
        joined = normalize("".join(words[:n]), country_code)
        if not can_reply(joined):
            break
        if joined.startswith(f"+{country_code}") and len(joined) == 13:
            after = text.strip()
            for word in words[:n]:
                after = after[after.index(word) + len(word) :]
            return joined, after.strip()
    return "", text


def can_reply(phone: str) -> bool:
    return bool(re.fullmatch(r"\+?\d{3,15}", phone))


def utf16_length(text: str) -> int:
    """Length as the modem counts it: most emoji are two."""
    return len(text.encode("utf-16-le")) // 2


def is_gsm(text: str) -> bool:
    return all(c in GSM or c in GSM_EXTENDED for c in text)


def size(text: str) -> tuple[int, int]:
    """Places used and places available."""
    if is_gsm(text):
        return len(text) + sum(c in GSM_EXTENDED for c in text), MAX_GSM
    return utf16_length(text), MAX_UNICODE


def problem(text: str) -> str | None:
    if not text.strip():
        return "The message is empty."
    used, limit = size(text)
    if used > limit:
        kind = "" if limit == MAX_GSM else " when it has emoji or other special characters"
        return f"The message is too long: {used} characters, and at most {limit} fit{kind}."
    return None
