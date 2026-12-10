"""Timestamps: always 'YYYY-MM-DDTHH:MM:SS+06:00' (Dhaka time, whole seconds)."""
import re
from datetime import date, datetime

_TS_RE = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}\+06:00$")
_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def parse_ts(s) -> int | None:
    """Epoch seconds, or None if not a valid timestamp in the contest format."""
    if not isinstance(s, str) or not _TS_RE.match(s):
        return None
    try:
        return int(datetime.fromisoformat(s).timestamp())
    except ValueError:
        return None


def parse_date(s) -> date | None:
    if not isinstance(s, str) or not _DATE_RE.match(s):
        return None
    try:
        return date.fromisoformat(s)
    except ValueError:
        return None


def dhaka_hour(ts: str) -> int:
    """Hour on a Dhaka clock. Timestamps are already +06:00, so read it off the string."""
    return int(ts[11:13])


def dhaka_hour_key(ts: str) -> str:
    """Identifies the Dhaka clock hour, e.g. '2026-12-10T23'."""
    return ts[:13]


def dhaka_date(ts: str) -> date:
    return date.fromisoformat(ts[:10])
