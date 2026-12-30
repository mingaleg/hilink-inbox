"""Phone numbers and what fits in a text message."""

from __future__ import annotations

import re
import unicodedata

GSM = set(
    "@£$¥èéùìòÇ\nØø\rÅåΔ_ΦΓΛΩΠΨΣΘΞÆæßÉ !\"#¤%&'()*+,-./0123456789:;<=>?"
    "¡ABCDEFGHIJKLMNOPQRSTUVWXYZÄÖÑÜ§¿abcdefghijklmnopqrstuvwxyzäöñüà"
)
GSM_EXTENDED = set("^{}\\[~]|€\f")  # take two places each

# What the modem's own page allows: four parts.
MAX_GSM = 612
MAX_UNICODE = 268

MAX_MESSAGES = 10  # one text split into more is a mistake
ASK_FROM = 6  # SMS: confirm before spending this many

LOOKALIKES = str.maketrans(
    {
        **dict.fromkeys("“”„‟″«»", '"'),
        **dict.fromkeys("‘’‚‛′", "'"),
        **dict.fromkeys("‐‑‒–—―−", "-"),
        **dict.fromkeys("\u00a0\u2002\u2003\u2007\u2009\u202f", " "),
        **dict.fromkeys("\u200b\ufeff", ""),
        "…": "...",
    }
)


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


def prepare(text: str) -> str:
    """Look-alikes that phones and Telegram put in by themselves, made plain if that is
    all that keeps the text from fitting more. Otherwise the text as it is."""
    plain = text.translate(LOOKALIKES)
    return plain if is_gsm(plain) else text


def fits(text: str) -> bool:
    used, limit = size(text)
    return used <= limit


def split(text: str) -> list[str]:
    """What the modem takes at once, broken between words where possible."""
    messages = []
    text = text.strip()
    while text:
        end = _longest(text)
        if end < len(text):
            space = max(text.rfind(" ", 0, end + 1), text.rfind("\n", 0, end + 1))
            if space > end // 2:
                end = space
            else:  # a very long word: at least don't take a character apart
                while end > 1 and _joins(text[end - 1], text[end]):
                    end -= 1
        messages.append(text[:end].rstrip())
        text = text[end:].lstrip()
    return messages


def _longest(text: str) -> int:
    used_gsm = used_unicode = 0
    gsm = True
    for i, c in enumerate(text):
        gsm = gsm and (c in GSM or c in GSM_EXTENDED)
        used_gsm += 2 if c in GSM_EXTENDED else 1
        used_unicode += 2 if ord(c) > 0xFFFF else 1
        if (used_gsm > MAX_GSM) if gsm else (used_unicode > MAX_UNICODE):
            # Before a special character, more plain text may have been taken than fits with it.
            return i
    return len(text)


def _joins(before: str, after: str) -> bool:
    """Whether the two make one visible character: accents, skin tones, combined emoji, flags."""
    return (
        unicodedata.combining(after) != 0
        or after in "\u200d\ufe0f\ufe0e"
        or before == "\u200d"
        or 0x1F3FB <= ord(after) <= 0x1F3FF
        or (0x1F1E6 <= ord(before) <= 0x1F1FF and 0x1F1E6 <= ord(after) <= 0x1F1FF)
    )


def cost(text: str) -> int:
    """How many SMS the network counts."""
    total = 0
    for message in split(text):
        used, limit = size(message)
        one, each = (160, 153) if limit == MAX_GSM else (70, 67)
        total += 1 if used <= one else -(-used // each)
    return total


def problem(text: str) -> str | None:
    if not text.strip():
        return "The message is empty."
    if len(split(text)) > MAX_MESSAGES:
        return f"The message is too long: it would take more than {MAX_MESSAGES} messages."
    return None
