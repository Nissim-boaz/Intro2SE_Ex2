"""Events from Google Calendar, the iPhone or Outlook into a user's own timetable: from a file, or from the link that
those calendars give. Only the user sees them, like anything else that a user adds."""
from __future__ import annotations

import itertools
import sqlite3
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Callable
from urllib.parse import urlsplit

import icalendar
from dateutil.rrule import rrulestr

from ..errors import ValidationError
from ..models import User
from .calendar_export import OUR_MARK, ZONE
from .meetings import weekday_of

MAX_BYTES = 3 * 1024 * 1024
MOST_ITEMS = 1000              # from one file
AHEAD = timedelta(days=366)    # later than this, only events of every week come in
HOSTS = ("calendar.google.com", "outlook.live.com", "outlook.office365.com", "outlook.office.com")
HOST_ENDING = ".icloud.com"
CODES = {"SU": 0, "MO": 1, "TU": 2, "WE": 3, "TH": 4, "FR": 5, "SA": 6}

BAD_FILE = "זה לא קובץ של יומן. צריך קובץ שנגמר ב־ics, כמו שגוגל יומן מייצא"
BAD_LINK = "הקישור צריך להיות של גוגל יומן, של iCloud או של Outlook"
NO_ANSWER = "היומן לא ענה. כדאי לבדוק שהקישור נכון ושהיומן משותף, ולנסות שוב"


@dataclass(frozen=True)
class _Item:
    uid: str
    title: str
    place: str
    weekday: int
    starts: str
    ends: str
    first_on: str
    last_on: str
    repeat: str  # 'none', or 'week'


class CalendarImport:
    def __init__(self, db: sqlite3.Connection, clock: Callable[[], float] = time.time):
        self.db = db
        self.clock = clock

    def add(self, user: User, data: bytes) -> int:
        """Add what is in the file from today on, and tell how many events came in. An event that came in before is replaced,
        and not doubled."""
        if len(data) > MAX_BYTES:
            raise ValidationError("היומן הזה גדול מדי")
        events = _read(data)
        today = datetime.fromtimestamp(self.clock()).date()
        items, seen, moved = [], set(), _moved(events)
        for event in events:
            uid = str(event.get("uid", ""))[:200]
            if uid.endswith(OUR_MARK) or str(event.get("status", "")).upper() == "CANCELLED":
                continue
            try:
                start = event.decoded("dtstart")
                found = _items(event, uid or f"{event.get('summary', '')}{start}", start, today, moved.get(uid, set()))
            except (KeyError, ValueError, TypeError, AttributeError, OverflowError):
                continue  # one broken event doesn't stop the others
            items += found
            seen.add(uid)
            if len(items) > MOST_ITEMS:
                raise ValidationError("יש ביומן הזה יותר מדי אירועים. אפשר לייצא יומן קטן יותר, או אירוע אחד")
        self.db.executemany("DELETE FROM meetings WHERE user_id = ? AND uid = ?", [(user.id, uid) for uid in seen if uid])
        self.db.executemany(
            "INSERT INTO meetings (user_id, uid, title, place, weekday, starts, ends, first_on, last_on, repeat) "
            "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [(user.id, i.uid, i.title, i.place, i.weekday, i.starts, i.ends, i.first_on, i.last_on, i.repeat) for i in items])
        self.db.commit()
        return len({i.uid for i in items})

    def count(self, user: User) -> int:
        """How many different events the user has from other calendars."""
        return self.db.execute("SELECT COUNT(DISTINCT uid) FROM meetings WHERE user_id = ? AND uid != ''", (user.id,)).fetchone()[0]

    def clear(self, user: User) -> None:
        """Remove everything that came from other calendars. What the user wrote here stays."""
        self.db.execute("DELETE FROM meetings WHERE user_id = ? AND uid != ''", (user.id,))
        self.db.commit()


# ---------- reading the events ----------
def _read(data: bytes) -> list:
    try:
        events = icalendar.Calendar.from_ical(data).walk("VEVENT")
    except (ValueError, IndexError, KeyError, TypeError, AttributeError):
        raise ValidationError(BAD_FILE) from None
    if not events:
        raise ValidationError(BAD_FILE)
    return events


def _local(moment) -> datetime:
    """In Israel's time, without a mark of the zone. A time without a zone stays as it is, and a date is its midnight."""
    if not isinstance(moment, datetime):
        return datetime.combine(moment, datetime.min.time())
    return moment.astimezone(ZONE).replace(tzinfo=None) if moment.tzinfo else moment


def _moved(events: list) -> dict[str, set[datetime]]:
    """Single times of a repeating event that were changed: each comes as an event of its own, with the time it replaces."""
    moved: dict[str, set[datetime]] = {}
    for event in events:
        if "recurrence-id" in event:
            moved.setdefault(str(event.get("uid", ""))[:200], set()).add(_local(event.decoded("recurrence-id")))
    return moved


def _items(event, uid: str, start: date, today: date, moved: set[datetime]) -> list[_Item]:
    """The rows of one event: one for a date, one for each day of a weekly event, or a few dates of another repetition."""
    dated = not isinstance(start, datetime)  # it has dates and no hours
    start = _local(start)
    if "dtend" in event:
        end = _local(event.decoded("dtend"))
    else:
        end = start + (event.decoded("duration") if "duration" in event else timedelta(days=1) if dated else timedelta(minutes=30))
    length = max(end - start, timedelta(days=1) if dated else timedelta(minutes=15))
    whole = length >= timedelta(days=1)  # something of a few days takes the whole of them, also when it has hours
    title = str(event.get("summary", "")).strip()[:100] or "אירוע"
    place = str(event.get("location", "")).strip()[:80]

    def once(on: date) -> _Item:
        return item(on, on, on, "none")

    def item(on: date, first: date, last: date | None, repeat: str) -> _Item:
        opens = datetime.combine(on, start.time())
        if whole:
            final = (opens + length - timedelta(seconds=1)).date()  # an end at midnight isn't on that day any more
            return _Item(uid, title, place, weekday_of(on), "", "", on.isoformat(), final.isoformat(), "none")
        closes = min(opens + length, datetime.combine(on, datetime.max.time()))  # one that goes on after midnight is cut there
        opens = min(opens, closes.replace(hour=23, minute=58))
        return _Item(uid, title, place, weekday_of(on), f"{opens:%H:%M}", f"{closes:%H:%M}",
                     first.isoformat(), last.isoformat() if last else "", repeat)

    rule = event.get("rrule")
    if not rule:
        on, latest = start.date(), (start + length - timedelta(seconds=1)).date()
        return [once(on)] if (latest if whole else on) >= today and on <= today + AHEAD else []
    if isinstance(rule, list):
        rule = rule[0]
    until = rule["UNTIL"][0] if rule.get("UNTIL") else None
    if until:  # a date without an hour is with the whole of that day
        until = _local(until) if isinstance(until, datetime) else datetime.combine(until, datetime.max.time())
    left_out = {t for t in _left_out(event) | moved if t.date() >= today}
    weekdays = _weekdays(rule, start)
    if weekdays is not None and not left_out and not whole:
        last = until.date() if until else _last_by_count(rule, start)
        if last and last < today:
            return []
        first_week = [start.date() + timedelta(days=n) for n in range(7)]
        return [item(on, start.date(), last, "week") for on in first_week if weekday_of(on) in weekdays]
    return [once(d) for d in _dates(rule, start, until, left_out, today)]


def _weekdays(rule, start: datetime) -> set[int] | None:
    """On which days it repeats every week, or None when it isn't a simple weekly event."""
    freq = str(rule.get("FREQ", [""])[0]).upper()
    extra = set(rule) - {"FREQ", "UNTIL", "COUNT", "BYDAY", "WKST", "INTERVAL"}
    if freq not in ("WEEKLY", "DAILY") or extra or int(rule.get("INTERVAL", [1])[0]) != 1:
        return None
    days = {CODES[str(d).upper()] for d in rule.get("BYDAY", [])}
    return days or (set(range(7)) if freq == "DAILY" else {weekday_of(start)})


def _rule_dates(rule, start: datetime):
    """All the times of the rule, without its end: the end may be written in another time zone."""
    if str(rule.get("FREQ", [""])[0]).upper() not in ("DAILY", "WEEKLY", "MONTHLY", "YEARLY"):
        return iter([start])
    text = ";".join(part for part in rule.to_ical().decode().split(";") if not part.startswith("UNTIL="))
    return iter(rrulestr(text, dtstart=start))


def _last_by_count(rule, start: datetime) -> date | None:
    if not rule.get("COUNT"):
        return None
    last = start
    for last in itertools.islice(_rule_dates(rule, start), 3000):
        pass
    return last.date()


def _left_out(event) -> set[datetime]:
    """The times that were cancelled in a repeating event."""
    lines = event.get("exdate", [])
    return {_local(d.dt) for line in (lines if isinstance(lines, list) else [lines]) for d in line.dts}


def _dates(rule, start: datetime, until: datetime | None, left_out: set, today: date) -> list[date]:
    horizon = datetime.combine(today, datetime.min.time()) + AHEAD
    end = min(until, horizon) if until else horizon
    times = itertools.islice(itertools.takewhile(lambda t: t <= end, _rule_dates(rule, start)), 20_000)
    return [t.date() for t in times if t.date() >= today and t not in left_out]


# ---------- a link to another calendar ----------
def _allowed(url: str) -> bool:
    """Only the addresses of known calendars. Otherwise the server could be sent to places inside its own network."""
    try:
        address = urlsplit(url)
        host, port = address.hostname or "", address.port
    except ValueError:
        return False
    return (address.scheme == "https" and port in (None, 443) and "@" not in address.netloc
            and (host in HOSTS or host.endswith(HOST_ENDING)))


class _OnlyCalendars(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        if not _allowed(newurl):
            raise urllib.error.URLError("redirected to another site")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str) -> bytes:
    request = urllib.request.Request(url, headers={"User-Agent": "calendar-import"})
    with urllib.request.build_opener(_OnlyCalendars()).open(request, timeout=12) as answer:
        return answer.read(MAX_BYTES + 1)


def fetch(link: str, opener: Callable[[str], bytes] = _open) -> bytes:
    """What is behind the link of a calendar."""
    url = (link or "").strip()
    if url.lower().startswith("webcal://"):
        url = "https://" + url[len("webcal://"):]
    if not _allowed(url):
        raise ValidationError(BAD_LINK)
    try:
        return opener(url)
    except (OSError, ValueError):
        raise ValidationError(NO_ANSWER) from None
