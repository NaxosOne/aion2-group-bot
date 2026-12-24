"""Parsing of the schedule text typed in /event and the Edit modal.

Accepted formats (time is required for new events; date-only or time-only edits
reuse the existing event's missing half):
    "21:00"  "21h30"  "9pm"  "9:30pm"   -> today, or tomorrow if already past
    "tomorrow 8pm"  "tmr at 8:30pm"  "today 20:30"  "tonight 9pm"
    "Friday 10pm"  "sun 6pm"  "next wed 8pm"
    "Dec 6 8pm"  "6 Dec 20:00"  "2026-12-06 20:00"
    "12/6 8pm" (US/Americas tz -> month/day)  "30/08 21:00" (day/month)
    Optional trailing timezone abbreviation: "8pm PST", "10pm EST", "20:00 UTC"

French keywords (aujourd'hui, demain, lundi..dimanche, mois) and the "21h30"
style also work.

Error messages are localised: each parse function takes the server's language
and raises ParseError already carrying a translated, user-ready message.
"""

import re
from datetime import UTC, date, datetime, timedelta, timezone
from zoneinfo import ZoneInfo

from .. import i18n

# Fixed English month abbreviations (independent of the host OS locale).
_EN_MONTHS = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

# English first, French and common Discord shorthand kept as aliases.
DAY_KEYWORDS = {
    "today": 0,
    "tonight": 0,
    "tomorrow": 1,
    "tmr": 1,
    "tmrw": 1,
    "aujourd'hui": 0,
    "aujourdhui": 0,
    "auj": 0,
    "ce soir": 0,
    "demain": 1,
}

WEEKDAY_NAMES = {
    "mon": 0,
    "monday": 0,
    "tue": 1,
    "tues": 1,
    "tuesday": 1,
    "wed": 2,
    "weds": 2,
    "wednesday": 2,
    "thu": 3,
    "thur": 3,
    "thurs": 3,
    "thursday": 3,
    "fri": 4,
    "friday": 4,
    "sat": 5,
    "saturday": 5,
    "sun": 6,
    "sunday": 6,
    "lun": 0,
    "lundi": 0,
    "mar": 1,
    "mardi": 1,
    "mer": 2,
    "mercredi": 2,
    "jeu": 3,
    "jeudi": 3,
    "ven": 4,
    "vendredi": 4,
    "sam": 5,
    "samedi": 5,
    "dim": 6,
    "dimanche": 6,
}

MONTH_NAMES = {
    "jan": 1,
    "january": 1,
    "janv": 1,
    "janvier": 1,
    "feb": 2,
    "february": 2,
    "fev": 2,
    "fév": 2,
    "fevr": 2,
    "févr": 2,
    "fevrier": 2,
    "février": 2,
    "mar": 3,
    "march": 3,
    "mars": 3,
    "apr": 4,
    "april": 4,
    "avr": 4,
    "avril": 4,
    "may": 5,
    "mai": 5,
    "jun": 6,
    "june": 6,
    "juin": 6,
    "jul": 7,
    "july": 7,
    "juil": 7,
    "juillet": 7,
    "aug": 8,
    "august": 8,
    "aout": 8,
    "août": 8,
    "sep": 9,
    "sept": 9,
    "september": 9,
    "septembre": 9,
    "oct": 10,
    "october": 10,
    "octobre": 10,
    "nov": 11,
    "november": 11,
    "novembre": 11,
    "dec": 12,
    "december": 12,
    "déc": 12,
    "decembre": 12,
    "décembre": 12,
}

# Common timezone abbreviations players type after a time ("10pm PST", "8pm EST").
_TZ_ABBREVS = {
    "pt": ZoneInfo("America/Los_Angeles"),
    "mt": ZoneInfo("America/Denver"),
    "ct": ZoneInfo("America/Chicago"),
    "et": ZoneInfo("America/New_York"),
    "pst": timezone(timedelta(hours=-8)),
    "pdt": timezone(timedelta(hours=-7)),
    "mst": timezone(timedelta(hours=-7)),
    "mdt": timezone(timedelta(hours=-6)),
    "cst": timezone(timedelta(hours=-6)),
    "cdt": timezone(timedelta(hours=-5)),
    "est": timezone(timedelta(hours=-5)),
    "edt": timezone(timedelta(hours=-4)),
    "utc": UTC,
    "gmt": UTC,
    "cet": timezone(timedelta(hours=1)),
    "cest": timezone(timedelta(hours=2)),
}

_AMERICAS_TZ_PREFIXES = ("America/", "US/", "Canada/", "Pacific/Honolulu")


class ParseError(ValueError):
    """Parsing error, with a message that can be shown to the user."""


_MONTH_ALT = "|".join(
    sorted((re.escape(k) for k in MONTH_NAMES), key=len, reverse=True)
)
_WEEKDAY_ALT = "|".join(
    sorted((re.escape(k) for k in WEEKDAY_NAMES), key=len, reverse=True)
)
_TZ_ALT = "|".join(sorted(_TZ_ABBREVS, key=len, reverse=True))

_ISO_DATE_RE = re.compile(r"^(\d{4})-(\d{1,2})-(\d{1,2})(?=\s|,|$)")
_NUM_DATE_RE = re.compile(r"^(\d{1,2})[/-](\d{1,2})(?:[/-](\d{2,4}))?(?=\s|,|$)")
_MONTH_DAY_RE = re.compile(
    rf"^({_MONTH_ALT})\.?\s+(\d{{1,2}})(?:st|nd|rd|th)?(?:\s*,?\s*(\d{{4}}))?(?=\s|,|$)"
)
_DAY_MONTH_RE = re.compile(
    rf"^(\d{{1,2}})(?:st|nd|rd|th)?\s+({_MONTH_ALT})\.?(?:\s*,?\s*(\d{{4}}))?(?=\s|,|$)"
)
_WEEKDAY_RE = re.compile(
    rf"^(?:(next|this)\s+)?({_WEEKDAY_ALT})(?:\s+(prochain))?(?=\s|,|$)"
)
_TRAILING_TZ_RE = re.compile(rf"\s+({_TZ_ALT})$")
_CONNECTOR_RE = re.compile(r"^(?:,\s*)?(?:(?:at|@|à)\s+|@)?")
_TIME_RE = re.compile(r"^(\d{1,2})(?:\s*[h:]\s*(\d{2})?)?\s*(am|pm)?$")


def _prefers_mdy(tz, lang: str = "en") -> bool:
    """Whether ambiguous numeric dates like `12/06` mean month/day.

    French always uses day/month; English in Americas timezones (e.g. Pacific,
    Eastern) uses month/day, while European/other English timezones stay
    day/month.
    """
    if lang == "fr":
        return False
    key = getattr(tz, "key", "") or ""
    return key.startswith(_AMERICAS_TZ_PREFIXES)


def _resolve_numeric_date(a: int, b: int, tz, lang: str) -> tuple[int, int]:
    """Resolves numeric `(a, b)` into `(day, month)` using clear bounds first."""
    if a > 12 and 1 <= b <= 12:
        return a, b
    if b > 12 and 1 <= a <= 12:
        return b, a
    if _prefers_mdy(tz, lang):
        return b, a
    return a, b


def _normalize_year(raw: str | None) -> int | None:
    if raw is None:
        return None
    year = int(raw)
    return year + 2000 if year < 100 else year


_DAY_KEYWORDS_SORTED = tuple(sorted(DAY_KEYWORDS, key=len, reverse=True))


def _parse_time(s: str, lang: str = "en") -> tuple[int, int]:
    """Converts "21:00", "21h30", "9pm" or "9:30pm" into (hour, minute)."""
    m = _TIME_RE.match(s)
    # A bare number like "21" is ambiguous: require a separator or am/pm.
    if not m or (m.group(3) is None and "h" not in s and ":" not in s):
        raise ParseError(i18n.t("time.bad_time", lang))
    hour, minute, ampm = int(m.group(1)), int(m.group(2) or 0), m.group(3)
    if ampm:
        if not 1 <= hour <= 12:
            raise ParseError(i18n.t("time.invalid_time", lang, value=f"{hour}{ampm}"))
        if ampm == "pm" and hour != 12:
            hour += 12
        elif ampm == "am" and hour == 12:
            hour = 0
    if hour > 23 or minute > 59:
        raise ParseError(
            i18n.t("time.invalid_time", lang, value=f"{hour:02d}:{minute:02d}")
        )
    return hour, minute


def _extract_date_prefix(s: str, tz, lang: str):
    """Splits a leading date expression off `s`.

    Returns `(kind, payload, rest)` where `kind` is one of:
      - `"keyword"`: `payload` is day offset (0 or 1)
      - `"weekday"`: `payload` is `(target_weekday, force_next)`
      - `"date"`:    `payload` is `(day, month, year_or_none, raw_label)`
      - `None`:      no date prefix found (`rest == s`)
    """
    # Longest keyword first so "ce soir" beats single-word prefixes.
    for keyword in _DAY_KEYWORDS_SORTED:
        if s == keyword or s.startswith((keyword + " ", keyword + ",")):
            return "keyword", DAY_KEYWORDS[keyword], s[len(keyword) :].strip()

    m = _ISO_DATE_RE.match(s)
    if m:
        year, month, day = int(m.group(1)), int(m.group(2)), int(m.group(3))
        return "date", (day, month, year, m.group(0)), s[m.end() :].strip()

    m = _NUM_DATE_RE.match(s)
    if m:
        a, b = int(m.group(1)), int(m.group(2))
        day, month = _resolve_numeric_date(a, b, tz, lang)
        year = _normalize_year(m.group(3))
        return "date", (day, month, year, f"{a:02d}/{b:02d}"), s[m.end() :].strip()

    m = _MONTH_DAY_RE.match(s)
    if m:
        month = MONTH_NAMES[m.group(1)]
        day = int(m.group(2))
        year = _normalize_year(m.group(3))
        return "date", (day, month, year, m.group(0)), s[m.end() :].strip()

    m = _DAY_MONTH_RE.match(s)
    if m:
        day = int(m.group(1))
        month = MONTH_NAMES[m.group(2)]
        year = _normalize_year(m.group(3))
        return "date", (day, month, year, m.group(0)), s[m.end() :].strip()

    m = _WEEKDAY_RE.match(s)
    if m:
        prefix, word, suffix = m.group(1), m.group(2), m.group(3)
        force_next = prefix == "next" or suffix == "prochain"
        return "weekday", (WEEKDAY_NAMES[word], force_next), s[m.end() :].strip()

    return None, None, s


def _strip_connector(s: str) -> str:
    return _CONNECTOR_RE.sub("", s, count=1).strip()


def _extract_tz_suffix(s: str, default_tz):
    """Pops an optional trailing timezone abbreviation like `PST` or `UTC`."""
    m = _TRAILING_TZ_RE.search(s)
    if m:
        return s[: m.start()].strip(), _TZ_ABBREVS[m.group(1)]
    return s, default_tz


def format_when_for_edit(
    starts_at: int | None, tz, lang: str = "en", now: datetime | None = None
) -> str:
    """Renders a stored schedule as clear editable text, or "" if unset.

    English uses an unambiguous month name ("Dec 6 8:00pm" in Americas
    timezones, "Sep 15 21:00" elsewhere) so DD/MM vs MM/DD can never be
    misread; French keeps "06/12 20:00". Always round-trips through
    `parse_when` so submitting the field unchanged keeps the same instant.
    """
    if starts_at is None:
        return ""
    dt = datetime.fromtimestamp(starts_at, tz)
    ref = (now or datetime.now(tz)).astimezone(tz)
    include_year = dt.year != ref.year
    if lang == "fr":
        fmt = "%d/%m/%Y %H:%M" if include_year else "%d/%m %H:%M"
        return dt.strftime(fmt)
    month = _EN_MONTHS[dt.month - 1]
    date_str = f"{month} {dt.day} {dt.year}" if include_year else f"{month} {dt.day}"
    if _prefers_mdy(tz, lang):
        h12 = dt.hour % 12 or 12
        ampm = "am" if dt.hour < 12 else "pm"
        time_str = f"{h12}:{dt.minute:02d}{ampm}"
    else:
        time_str = f"{dt.hour:02d}:{dt.minute:02d}"
    return f"{date_str} {time_str}"


def should_rearm_after_reschedule(
    old_starts_at: int | None, new_starts_at: int | None, now_ts: int
) -> bool:
    """Whether an edited event must re-fire its reminder and RSVP prompt.

    True only when the schedule actually changed to a still-future instant:
    pulling an event forward or pushing it back both need the notifications
    recomputed, while an unchanged, cleared or already-past time does not.
    """
    if new_starts_at is None or new_starts_at == old_starts_at:
        return False
    return new_starts_at > now_ts


def _assemble_datetime(
    kind: str | None,
    payload,
    hour: int,
    minute: int,
    input_tz,
    now_in_tz: datetime,
    lang: str,
) -> datetime:
    if kind == "date":
        day, month, year, raw_label = payload
        try:
            dt = datetime(
                year or now_in_tz.year, month, day, hour, minute, tzinfo=input_tz
            )
        except ValueError:
            raise ParseError(
                i18n.t("time.invalid_date", lang, value=raw_label)
            ) from None
        if dt <= now_in_tz:
            if year is None:
                # "30/08 21:00" typed in September -> next year.
                try:
                    dt = dt.replace(year=now_in_tz.year + 1)
                except ValueError:
                    raise ParseError(
                        i18n.t("time.invalid_date", lang, value=raw_label)
                    ) from None
            else:
                raise ParseError(i18n.t("time.date_past", lang))
        return dt

    if kind == "weekday":
        target_wd, force_next = payload
        delta = (target_wd - now_in_tz.weekday()) % 7
        if force_next and delta == 0:
            delta = 7
        base = now_in_tz.date() + timedelta(days=delta)
        dt = datetime(base.year, base.month, base.day, hour, minute, tzinfo=input_tz)
        if dt <= now_in_tz:
            dt += timedelta(days=7)
        return dt

    offset = payload if kind == "keyword" else None
    base = now_in_tz.date() + timedelta(days=offset or 0)
    dt = datetime(base.year, base.month, base.day, hour, minute, tzinfo=input_tz)
    if dt <= now_in_tz:
        if offset is None:
            # "21:00" when it's 22:00 -> tomorrow at 21:00.
            dt += timedelta(days=1)
        else:
            raise ParseError(i18n.t("time.time_past", lang))
    return dt


def parse_when(
    text: str, tz, now: datetime | None = None, lang: str = "en"
) -> datetime:
    """Converts text like "tomorrow 9pm" or "Dec 6 8pm PST" into a tz-aware datetime."""
    now_ref = (now or datetime.now(tz)).astimezone(tz)
    s = " ".join(text.strip().lower().split())
    if not s:
        raise ParseError(i18n.t("time.empty", lang))

    s, input_tz = _extract_tz_suffix(s, tz)
    now_in_tz = now_ref.astimezone(input_tz)

    # 1) The date part: keyword, weekday, month-name, numeric, ISO, or nothing.
    kind, payload, rest = _extract_date_prefix(s, tz, lang)
    if kind is not None:
        rest = _strip_connector(rest)

    # 2) The time part, required.
    hour, minute = _parse_time(rest, lang)

    # 3) Assembly in input_tz, converted back to the server's tz.
    dt = _assemble_datetime(kind, payload, hour, minute, input_tz, now_in_tz, lang)
    return dt.astimezone(tz)


def parse_date(text: str, tz, now: datetime | None = None, lang: str = "en") -> date:
    """Converts "30/08", "12/6", "Dec 6", "Sunday", "today"/"tomorrow" to a date."""
    now_ref = (now or datetime.now(tz)).astimezone(tz)
    s = " ".join(text.strip().lower().split())
    if not s:
        raise ParseError(i18n.t("time.bad_date", lang))

    kind, payload, rest = _extract_date_prefix(s, tz, lang)
    if kind is None or rest:
        raise ParseError(i18n.t("time.bad_date", lang))

    if kind == "keyword":
        return now_ref.date() + timedelta(days=payload)

    if kind == "weekday":
        target_wd, force_next = payload
        delta = (target_wd - now_ref.weekday()) % 7
        if force_next and delta == 0:
            delta = 7
        return now_ref.date() + timedelta(days=delta)

    day, month, year, raw_label = payload
    try:
        d = date(year or now_ref.year, month, day)
        if d < now_ref.date() and year is None:
            # "01/01" typed in August -> next year.
            d = date(now_ref.year + 1, month, day)
    except ValueError:
        raise ParseError(i18n.t("time.invalid_date", lang, value=raw_label)) from None
    if d < now_ref.date():
        raise ParseError(i18n.t("time.date_past", lang))
    return d


def parse_when_or_date(
    text: str, tz, now: datetime | None = None, lang: str = "en"
) -> tuple[datetime, bool]:
    """Accepts a whole day ("30/08", "tomorrow", "Sunday", "Dec 6") or an exact
    moment ("30/08 14:00", "tomorrow 18h"). Returns (datetime, has_time); a whole
    day comes back at 00:00 with has_time=False."""
    s = " ".join(text.strip().lower().split())
    if not s:
        raise ParseError(i18n.t("time.empty", lang))
    kind, _payload, rest = _extract_date_prefix(s, tz, lang)
    if kind is not None and not rest:
        d = parse_date(s, tz, now, lang)
        return datetime(d.year, d.month, d.day, tzinfo=tz), False
    return parse_when(text, tz, now, lang), True


def parse_when_for_edit(
    text: str,
    tz,
    *,
    existing_starts_at: int | None = None,
    now: datetime | None = None,
    lang: str = "en",
) -> datetime:
    """Parses the Edit modal's `When` field, preserving the untouched half.

    When editing a scheduled event:
      * typing just a date ("tomorrow", "Sunday", "Dec 6", "12/6") keeps the
        event's existing hour & minute on that new date;
      * typing just a time ("6pm", "20:30", "6pm PST") keeps the event's
        existing date if that date + new time is still in the future;
      * typing both date and time works exactly like `parse_when`.
    """
    if existing_starts_at is None:
        return parse_when(text, tz, now=now, lang=lang)

    now_ref = (now or datetime.now(tz)).astimezone(tz)
    existing_dt = datetime.fromtimestamp(existing_starts_at, tz)
    s = " ".join(text.strip().lower().split())
    if not s:
        raise ParseError(i18n.t("time.empty", lang))

    # Date-only edit: e.g. "tomorrow", "Sunday", "Dec 6", "12/6".
    kind, _payload, rest = _extract_date_prefix(s, tz, lang)
    if kind is not None and not rest:
        new_date = parse_date(s, tz, now=now_ref, lang=lang)
        combined = datetime(
            new_date.year,
            new_date.month,
            new_date.day,
            existing_dt.hour,
            existing_dt.minute,
            tzinfo=tz,
        )
        if combined <= now_ref:
            if kind == "weekday":
                combined += timedelta(days=7)
            else:
                raise ParseError(i18n.t("time.time_past", lang))
        return combined

    # Time-only edit: e.g. "6pm" or "9pm EST" on an upcoming Saturday raid
    # keeps Saturday (the event's date in the server timezone) instead of
    # pulling the raid to today.
    if kind is None:
        s_no_tz, input_tz = _extract_tz_suffix(s, tz)
        hour, minute = _parse_time(s_no_tz, lang)
        candidate = datetime(
            existing_dt.year,
            existing_dt.month,
            existing_dt.day,
            hour,
            minute,
            tzinfo=input_tz,
        ).astimezone(tz)
        if candidate > now_ref:
            return candidate
        return parse_when(text, tz, now=now_ref, lang=lang)

    return parse_when(text, tz, now=now_ref, lang=lang)
