"""The made-up-fact check: every number and date in a reply must exist in the evidence.

This is plain code, not a model, so it cannot be talked round. Evidence is the query results,
the small tables shown in full, and what the customer wrote.
"""
import re

NUMBER = re.compile(r"\d+(?:,\d+)*(?:\.\d+)?")
SCALED = re.compile(r"(\d+(?:\.\d+)?)\s*(k|thousand|lakhs?|lacs?|crores?|cr|million|mn)\b", re.I)
SCALES = {"k": 1e3, "t": 1e3, "l": 1e5, "c": 1e7, "m": 1e6}
MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
MONTH = r"(jan|feb|mar|apr|may|jun|jul|aug|sep|oct|nov|dec)[a-z]*"
DAY = r"(\d{1,2})(?:st|nd|rd|th)?"
DAY_MONTH = re.compile(rf"\b{DAY}\s*(?:of\s+)?[- ]?{MONTH}\b|\b{MONTH}\.?\s+{DAY}\b", re.I)
ISO_DATE = re.compile(r"\d{4}-(\d\d)-(\d\d)")
SLASH_DATE = re.compile(r"\b(\d{1,2})[/.-](\d{1,2})[/.-]\d{4}\b")
CLOCK = re.compile(r"\b(\d{1,2}):(\d\d)")


def numbers_in(text: str) -> set[float]:
    found = {float(n.replace(",", "")) for n in NUMBER.findall(text)}
    return found | {float(n) * SCALES[unit[0].lower()] for n, unit in SCALED.findall(text)}


def days_in(text: str) -> set[tuple[int, int]]:
    """(month, day) pairs, from '2026-11-08', '08/11/2026' and '8 Nov'."""
    pairs = {(int(m), int(d)) for m, d in ISO_DATE.findall(text)}
    for a, b in SLASH_DATE.findall(text):   # could be either order, so accept both
        pairs |= {(int(a), int(b)), (int(b), int(a))}
    for day1, month1, month2, day2 in DAY_MONTH.findall(text):
        pairs.add((MONTHS.index((month1 or month2)[:3].lower()) + 1, int(day1 or day2)))
    return pairs


def unsupported(reply: str, evidence: str) -> list[str]:
    """The numbers and dates in the reply that the evidence does not contain."""
    known = numbers_in(evidence)
    known |= {float(int(hour) % 12 or 12) for hour, _ in CLOCK.findall(evidence)}  # 21:00 may be said as 9 PM
    digits = re.sub(r"[^\d\n|]", "", evidence)   # phone numbers can be spaced differently

    # In "1.2 lakh" only the scaled value counts, so blank those out before reading plain numbers.
    claims = [(n + " " + unit, float(n) * SCALES[unit[0].lower()], 0) for n, unit in SCALED.findall(reply)]
    for text in NUMBER.findall(SCALED.sub(" ", reply)):
        decimals = len(text.partition(".")[2])
        claims.append((text, float(text.replace(",", "")), decimals))

    missing = []
    for text, value, decimals in claims:
        exact = value in known
        rounded = any(round(k, decimals) == value for k in known if k != int(k))
        in_long_number = len(text) >= 5 and text.replace(",", "") in digits
        if not (exact or rounded or in_long_number):
            missing.append(text)

    known_days = days_in(evidence)
    for day1, month1, month2, day2 in DAY_MONTH.findall(reply):
        month, day = (month1 or month2)[:3].title(), int(day1 or day2)
        if (MONTHS.index(month.lower()) + 1, day) not in known_days:
            missing.append(f"{day} {month}")
    return list(dict.fromkeys(missing))
