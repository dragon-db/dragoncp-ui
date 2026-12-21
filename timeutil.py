#!/usr/bin/env python3
"""
The one place a time is read, converted or put into words.

The database holds times in four shapes, sometimes in one column:

    A  2026-10-06T18:31:03.827791    server local time, no zone
    B  2026-10-06 13:01:00           UTC, no zone (SQLite CURRENT_TIMESTAMP)
    C  2026-10-06T13:01:05+00:00     UTC, zone marked
    D  1791291690.49                 epoch seconds

Storage is free to stay that way. What is fixed is how a time is read and how
it is shown:

* `parse` is the only reader. The shape of a zone-less value says which of A
  and B it is: a `T` means it was written by `datetime.now().isoformat()`
  (server local), a space means SQLite wrote it (UTC). Nothing else in the
  code guesses a zone.
* Everything leaving `/api` or Socket.IO passes through `normalise_payload`,
  so a zone-less time never reaches the browser.
* `clock`, `day`, `date_time` and `ago` are the only writers of text a person
  reads. They follow `DISPLAY_RULE`, which is also what the React app is
  handed (`display_rule()`), so both halves print the same thing.

Log files are the exception: they stay in server local 24-hour time
(`logging_setup.py`), because they are read beside other system logs.
"""

import json as _json
import re
from datetime import datetime, timezone
from typing import Any, Dict, Optional, Union
from zoneinfo import ZoneInfo

# The display rule, declared once. Patterns use only these tokens:
#   YYYY  MMM  DD  D  HH  H  hh  h  mm  ss  A
# and punctuation between them. `frontend/src/lib/time.ts` reads the same
# patterns with the same tokens; change them here and nowhere else.
DISPLAY_RULE: Dict[str, Any] = {
    'zone': 'Asia/Kolkata',
    'zone_label': 'IST',
    'patterns': {
        'clock': 'h:mm A',
        'clock_seconds': 'h:mm:ss A',
        'day': 'D MMM YYYY',
        'day_short': 'D MMM',
        'date_time': 'D MMM YYYY, h:mm A',
        'date_time_short': 'D MMM, h:mm A',
    },
}

MONTHS = ('Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun',
          'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec')

DISPLAY_ZONE = ZoneInfo(DISPLAY_RULE['zone'])

Moment = Union[datetime, str, int, float, None]

_ZONELESS = re.compile(r'^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(?::\d{2}(?:\.\d{1,6})?)?$')
_NUMERIC = re.compile(r'^-?\d+(?:\.\d+)?$')
_TOKEN = re.compile(r'YYYY|MMM|DD|D|HH|H|hh|h|mm|ss|A')

# Epoch values above this are milliseconds (seconds reach it in the year 5138).
_MILLISECONDS_FROM = 1e11


# ---------------------------------------------------------------------------
# Now
# ---------------------------------------------------------------------------

def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def utc_now_iso() -> str:
    """The current moment as `2026-12-06T07:29:00Z`."""
    return to_wire(utc_now())


# ---------------------------------------------------------------------------
# Reading
# ---------------------------------------------------------------------------

def parse(value: Moment, *, assume: Optional[str] = None) -> Optional[datetime]:
    """Any stored or received time as one unambiguous moment (aware, UTC).

    Accepts every shape in the module docstring, plus third-party ISO strings.
    Returns None for nothing, or for text that is not a time.

    `assume` settles a zone-less value by hand, `'utc'` or `'local'`, for the
    rare field whose writer does not follow the shape rule. Left out, the
    shape decides: a space means UTC, a `T` (or a bare date) means server
    local time.
    """
    if value is None or isinstance(value, bool):
        return None
    if isinstance(value, datetime):
        return _settle(value, assume or 'local')
    if isinstance(value, (int, float)):
        return _from_epoch(float(value))

    text = str(value).strip()
    if not text:
        return None
    if _NUMERIC.match(text):
        return _from_epoch(float(text))
    if text[-1] in 'Zz':
        text = f'{text[:-1]}+00:00'
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return _settle(moment, assume or ('utc' if ' ' in text else 'local'))


def _settle(moment: datetime, zoneless_means: str) -> datetime:
    if moment.tzinfo is None:
        if zoneless_means == 'utc':
            return moment.replace(tzinfo=timezone.utc)
        # astimezone() on a naive value reads it as system local time.
        return moment.astimezone(timezone.utc)
    return moment.astimezone(timezone.utc)


def _from_epoch(number: float) -> Optional[datetime]:
    if abs(number) >= _MILLISECONDS_FROM:
        number /= 1000.0
    try:
        return datetime.fromtimestamp(number, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None


def epoch(value: Moment, *, assume: Optional[str] = None) -> Optional[float]:
    """A time as epoch seconds, or None."""
    moment = parse(value, assume=assume)
    return moment.timestamp() if moment else None


# ---------------------------------------------------------------------------
# The wire: what /api and Socket.IO send
# ---------------------------------------------------------------------------

def to_wire(value: Moment, *, assume: Optional[str] = None) -> Optional[str]:
    """A time as UTC with the zone marked: `2026-10-06T13:01:05Z`."""
    moment = parse(value, assume=assume)
    if moment is None:
        return None
    text = moment.strftime('%Y-%m-%dT%H:%M:%S')
    if moment.microsecond:
        text += f'.{moment.microsecond:06d}'
    return f'{text}Z'


def _looks_zoneless(text: str) -> bool:
    # Cheap rejects first: this runs over every string in every response.
    return 16 <= len(text) <= 26 and text[4] == '-' and text[10] in 'T ' \
        and bool(_ZONELESS.match(text))


def normalise_payload(payload: Any) -> Any:
    """A copy of a response body with every zone-less time given its zone.

    Walks dicts, lists and tuples. A string is touched only when the whole of
    it is a zone-less date and time; it is then read by the shape rule and
    rewritten as UTC with a `Z`. Times that already carry a zone, bare dates
    (an air date), numbers and all other text pass through untouched. The
    input is never modified.
    """
    if isinstance(payload, str):
        if _looks_zoneless(payload):
            return to_wire(payload) or payload
        return payload
    if isinstance(payload, dict):
        changed = None
        for key, value in payload.items():
            fixed = normalise_payload(value)
            if fixed is not value:
                if changed is None:
                    changed = dict(payload)
                changed[key] = fixed
        return payload if changed is None else changed
    if isinstance(payload, (list, tuple)):
        changed = None
        for index, value in enumerate(payload):
            fixed = normalise_payload(value)
            if fixed is not value:
                if changed is None:
                    changed = list(payload)
                changed[index] = fixed
        return payload if changed is None else changed
    if isinstance(payload, datetime):
        return to_wire(payload)
    return payload


class SocketJSON:
    """The `json` module Socket.IO encodes packets with: normalise, then dump."""

    @staticmethod
    def dumps(obj, **kwargs):
        return _json.dumps(normalise_payload(obj), **kwargs)

    @staticmethod
    def loads(text, **kwargs):
        return _json.loads(text, **kwargs)


def install_json_boundary(app) -> None:
    """Make every `jsonify` response pass through `normalise_payload`."""
    from flask.json.provider import DefaultJSONProvider

    class TimeNormalisingJSONProvider(DefaultJSONProvider):
        def dumps(self, obj, **kwargs):
            return super().dumps(normalise_payload(obj), **kwargs)

    app.json_provider_class = TimeNormalisingJSONProvider
    app.json = TimeNormalisingJSONProvider(app)


# ---------------------------------------------------------------------------
# Words a person reads
# ---------------------------------------------------------------------------

def display_rule() -> Dict[str, Any]:
    """The rule the React app formats with. Served, never copied."""
    return {
        'zone': DISPLAY_RULE['zone'],
        'zone_label': DISPLAY_RULE['zone_label'],
        'patterns': dict(DISPLAY_RULE['patterns']),
        'months': list(MONTHS),
        # For a zone-less local time that reaches the browser some other way
        # than jsonify (which already fixes them): the server's own offset.
        'server_offset_minutes': int(
            datetime.now().astimezone().utcoffset().total_seconds() // 60),
    }


def in_display_zone(value: Moment, *, assume: Optional[str] = None) -> Optional[datetime]:
    """A time as a wall-clock moment in the display zone."""
    moment = parse(value, assume=assume)
    return moment.astimezone(DISPLAY_ZONE) if moment else None


def _render(local: datetime, pattern: str) -> str:
    hour12 = local.hour % 12 or 12
    parts = {
        'YYYY': f'{local.year:04d}',
        'MMM': MONTHS[local.month - 1],
        'DD': f'{local.day:02d}',
        'D': str(local.day),
        'HH': f'{local.hour:02d}',
        'H': str(local.hour),
        'hh': f'{hour12:02d}',
        'h': str(hour12),
        'mm': f'{local.minute:02d}',
        'ss': f'{local.second:02d}',
        'A': 'AM' if local.hour < 12 else 'PM',
    }
    return _TOKEN.sub(lambda match: parts[match.group(0)], pattern)


def _format(value: Moment, pattern_name: str, assume: Optional[str]) -> str:
    local = in_display_zone(value, assume=assume)
    return _render(local, DISPLAY_RULE['patterns'][pattern_name]) if local else ''


def clock(value: Moment, *, seconds: bool = False, assume: Optional[str] = None) -> str:
    """`12:59 PM`, or `12:59:07 PM` with seconds."""
    return _format(value, 'clock_seconds' if seconds else 'clock', assume)


def day(value: Moment, *, year: bool = True, assume: Optional[str] = None) -> str:
    """`6 Dec 2026`, or `6 Dec` without the year."""
    return _format(value, 'day' if year else 'day_short', assume)


def date_time(value: Moment, *, year: bool = True, assume: Optional[str] = None) -> str:
    """`6 Dec 2026, 12:59 PM`, or `6 Dec, 12:59 PM` without the year."""
    return _format(value, 'date_time' if year else 'date_time_short', assume)


def ago(value: Moment, *, now: Moment = None, assume: Optional[str] = None) -> str:
    """`just now`, `5 min ago`, `3 h ago`, `2 days ago`."""
    moment = parse(value, assume=assume)
    if moment is None:
        return ''
    reference = parse(now) if now is not None else utc_now()
    seconds = (reference - moment).total_seconds()
    if seconds < 45:
        return 'just now'
    if seconds < 3600:
        return f'{round(seconds / 60)} min ago'
    if seconds < 86400:
        return f'{round(seconds / 3600)} h ago'
    days = round(seconds / 86400)
    return f"{days} day{'' if days == 1 else 's'} ago"
