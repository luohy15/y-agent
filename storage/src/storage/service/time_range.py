from __future__ import annotations

import datetime
import re

from storage.util import local_today

# Grammar adapted from fava 1.30.12 (fava/util/date.py), with an explicit
# today and the default December 31 fiscal year end only.
# Copyright (c) 2015-2016 Dominik Aumayr <dominik@aumayr.name>
#
# Permission is hereby granted, free of charge, to any person obtaining a copy
# of this software and associated documentation files (the "Software"), to deal
# in the Software without restriction, including without limitation the rights
# to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
# copies of the Software, and to permit persons to whom the Software is
# furnished to do so, subject to the following conditions:
#
# The above copyright notice and this permission notice shall be included in all
# copies or substantial portions of the Software.
#
# THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
# IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
# FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
# AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
# LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
# OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
# SOFTWARE.

_RELATIVE_RE = re.compile(
    r"(fiscal_year|fiscal_quarter|year|quarter|month|week|day)(?:([-+])(\d+))?"
)
_RELATIVE_BASE = (
    r"(?:fiscal_year|fiscal_quarter|year|quarter|month|week|day)(?:[+-]\d+)?"
)
_RELATIVE_ATOM = rf"(?:\({_RELATIVE_BASE}\)|{_RELATIVE_BASE})"
_DATE_ATOM = r"\d{4}(?:-[wW]\d{2}|-q[1-4]|-\d{2}(?:-\d{2})?)?"
_FISCAL_ATOM = r"fy\d{4}(?:-q[1-4])?"
_ATOM = rf"(?:{_DATE_ATOM}|{_FISCAL_ATOM}|{_RELATIVE_ATOM})"
_ATOM_RE = re.compile(rf"^{_ATOM}$")
_SPAN_RE = re.compile(rf"^({_ATOM})\s*(?:to|-)\s*({_ATOM})$")
_OPEN_START_RE = re.compile(rf"^to\s+({_ATOM})$")
_OPEN_END_RE = re.compile(rf"^({_ATOM})\s+to$")

TIME_RANGE_ALIASES = {
    "ytd": "year to day",
    "mtd": "month to day",
    "qtd": "quarter to day",
    "wtd": "week to day",
    "today": "day",
    "last month": "month-1",
    "1m": "day-30 to day-1",
    "3m": "day-90 to day-1",
    "1y": "day-365 to day-1",
    "all": "",
}


def _period_end(start: datetime.date, months: int = 0, days: int = 0) -> datetime.date:
    try:
        if months:
            year_delta, month = divmod(start.month - 1 + months, 12)
            return start.replace(year=start.year + year_delta, month=month + 1)
        return start + datetime.timedelta(days=days)
    except (ValueError, OverflowError):
        return datetime.date.max


def _year_period(year: int) -> tuple[datetime.date, datetime.date]:
    start = datetime.date(year, 1, 1)
    return start, _period_end(start, months=12)


def _quarter_period(year: int, quarter: int) -> tuple[datetime.date, datetime.date]:
    start = datetime.date(year, (quarter - 1) * 3 + 1, 1)
    return start, _period_end(start, months=3)


def _month_period(year: int, month: int) -> tuple[datetime.date, datetime.date]:
    start = datetime.date(year, month, 1)
    return start, _period_end(start, months=1)


def _fiscal_period(
    year: int, quarter: int | None = None,
) -> tuple[datetime.date, datetime.date]:
    # Preserve fiscal boundary errors rather than clipping to date.max.
    start = datetime.date(year - 1, 12, 31) + datetime.timedelta(days=1)
    if quarter is None:
        return start, start.replace(year=year + 1)
    start = start.replace(month=(quarter - 1) * 3 + 1)
    end_year, end_month = divmod(start.month + 2, 12)
    return start, start.replace(year=year + end_year, month=end_month + 1)


def _parse_absolute(token: str) -> tuple[datetime.date, datetime.date]:
    match = re.fullmatch(r"fy(\d{4})(?:-q([1-4]))?", token)
    if match:
        return _fiscal_period(int(match[1]), int(match[2]) if match[2] else None)
    match = re.fullmatch(r"(\d{4})", token)
    if match:
        return _year_period(int(match[1]))
    match = re.fullmatch(r"(\d{4})-q([1-4])", token)
    if match:
        return _quarter_period(int(match[1]), int(match[2]))
    match = re.fullmatch(r"(\d{4})-w(\d{2})", token)
    if match:
        year, week = map(int, match.groups())
        start = datetime.date.fromisocalendar(year, week, 1)
        return start, _period_end(start, days=7)
    match = re.fullmatch(r"(\d{4})-(\d{2})-(\d{2})", token)
    if match:
        start = datetime.date(int(match[1]), int(match[2]), int(match[3]))
        return start, _period_end(start, days=1)
    match = re.fullmatch(r"(\d{4})-(\d{2})", token)
    if match:
        return _month_period(int(match[1]), int(match[2]))
    raise ValueError(f"unrecognized time token: {token!r}")


def _parse_endpoint(
    token: str, today: datetime.date,
) -> tuple[datetime.date, datetime.date]:
    """Parse one endpoint token into its inclusive start and exclusive end."""
    token = token.strip().lower()
    if token.startswith("(") and token.endswith(")"):
        token = token[1:-1]
    match = _RELATIVE_RE.fullmatch(token)
    if not match:
        return _parse_absolute(token)
    interval, sign, modifier = match.groups()
    offset = int(modifier or 0) * (1 if sign == "+" else -1)
    if interval in ("year", "fiscal_year"):
        year = today.year + offset
        if interval == "fiscal_year":
            return _fiscal_period(year)
        return _year_period(year)
    if interval in ("quarter", "fiscal_quarter"):
        quarter = (today.month - 1) // 3 + offset
        year = today.year + quarter // 4
        quarter_number = quarter % 4 + 1
        if interval == "fiscal_quarter":
            # The original fiscal path validates the shifted date first.
            datetime.date(year, (quarter % 4) * 3 + 1, 1)
            return _fiscal_period(year, quarter_number)
        return _quarter_period(year, quarter_number)
    if interval == "month":
        year = today.year + (today.month + offset - 1) // 12
        month = (today.month + offset - 1) % 12 + 1
        return _month_period(year, month)
    if interval == "week":
        week_token = (today + datetime.timedelta(weeks=offset)).strftime("%G-w%V")
        return _parse_absolute(week_token)
    day = today + datetime.timedelta(days=offset)
    return day, _period_end(day, days=1)


def _parse_grammar(
    value: str, today: datetime.date,
) -> tuple[datetime.date | None, datetime.date | None]:
    """Parse the shared grammar to inclusive start and exclusive end dates.

    Raises `ValueError` for an unrecognized token, an invalid calendar date,
    or a range whose start is not before its end.
    """
    value = value.strip().lower()
    if not value:
        return None, None
    if _ATOM_RE.fullmatch(value):
        return _parse_endpoint(value, today)
    match = _SPAN_RE.fullmatch(value)
    if match:
        start = _parse_endpoint(match[1], today)[0]
        end = _parse_endpoint(match[2], today)[1]
        if start >= end:
            raise ValueError("time range start must not be after end")
        return start, end
    match = _OPEN_START_RE.fullmatch(value)
    if match:
        return None, _parse_endpoint(match[1], today)[1]
    match = _OPEN_END_RE.fullmatch(value)
    if match:
        return _parse_endpoint(match[1], today)[0], None
    raise ValueError(f"unrecognized time range: {value!r}")


def parse_time_range(
    time_filter: str, default: str | None = None, tz: str | None = None,
) -> tuple[datetime.date | None, datetime.date | None]:
    """`tz` (an IANA name, e.g. a client's browser timezone) overrides the
    configured Y_AGENT_TIMEZONE when resolving relative tokens ("today" /
    "month" / "ytd" / ...) against "now". An unrecognized token, invalid
    calendar date or inverted range raises `ValueError` instead of falling
    back to an unbounded range."""
    value = (time_filter or default or "").strip()
    value = TIME_RANGE_ALIASES.get(value.lower(), value)
    if not value.strip():
        return None, None
    try:
        return _parse_grammar(value, local_today(tz))
    except OverflowError as exc:
        raise ValueError(f"time range out of range: {value!r}") from exc


def describe_time_range(
    time_filter: str | None,
    *,
    default: str | None = None,
    tz: str | None = None,
    effective: tuple[datetime.date | None, datetime.date | None] | None = None,
) -> dict:
    """Inclusive display bounds for a time-grammar input (todo 3580).

    Reuses `parse_time_range`. Returns
    `{input, recognized, from_date, to_date}` where the dates are inclusive
    ISO `YYYY-MM-DD` (`end_exclusive - 1 day`). `recognized` is false when a
    non-empty input (after aliases) is unrecognized, has an invalid calendar
    date, or is inverted; `all` / empty stay recognized with both bounds null.
    `effective` is an exclusive-end `(start, end)` pair that replaces the
    parsed window, for callers that substituted a fallback (finance history's
    trailing year).
    """
    raw = (time_filter or "").strip()
    value = (time_filter or default or "").strip()
    aliased = TIME_RANGE_ALIASES.get(value.lower(), value)

    recognized = True
    start: datetime.date | None = None
    end: datetime.date | None = None
    if aliased:
        try:
            start, end = parse_time_range(time_filter, default=default, tz=tz)
        except ValueError:
            recognized = False
            start, end = None, None
        else:
            if start is None and end is None:
                recognized = False

    if effective is not None:
        start, end = effective

    return {
        "input": raw,
        "recognized": recognized,
        "from_date": start.isoformat() if start else None,
        "to_date": (end - datetime.timedelta(days=1)).isoformat() if end else None,
    }
