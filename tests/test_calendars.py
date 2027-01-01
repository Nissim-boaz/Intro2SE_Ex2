"""The timetable and the calendars of Google and the iPhone: what goes out, what comes in, and who can see it."""
import io
from datetime import date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit

import pytest
from icalendar import Calendar

from moodleplus.db import connect, init_schema
from moodleplus.errors import NotFound, ValidationError
from moodleplus.services.assignments import AssignmentService
from moodleplus.services.calendar_export import CalendarExport
from moodleplus.services.calendar_import import CalendarImport, fetch
from moodleplus.services.calendar_settings import CalendarSettings
from moodleplus.services.content import FileStore
from moodleplus.services.gradebook import ExamService
from moodleplus.services.meetings import Meetings
from moodleplus.services.timetable import Timetable
from tests.test_timetable import HOURS, MONDAY, SUNDAY, TUESDAY, Clock, _as, _names, site, weekly  # noqa: F401 (a fixture)

NOW = datetime(2026, 11, 25, 12, 0)  # a Wednesday


@pytest.fixture
def clock():
    return Clock(NOW)


@pytest.fixture
def asg(db, tmp_path, clock):
    return AssignmentService(db, FileStore(str(tmp_path / "files")), clock=clock)


@pytest.fixture
def out(db, asg, clock):
    return CalendarExport(db, asg, clock=clock)


@pytest.fixture
def into(db, clock):
    return CalendarImport(db, clock=clock)


@pytest.fixture
def table(db, asg, clock):
    return Timetable(db, asg, clock=clock)


def events(data: bytes) -> dict:
    return {str(e["summary"]): e for e in Calendar.from_ical(data).walk("VEVENT")}


def ics(*items: str) -> bytes:
    body = "".join(f"BEGIN:VEVENT\r\n{item.strip()}\r\nEND:VEVENT\r\n" for item in items).replace("\n", "\r\n").replace("\r\r", "\r")
    return f"BEGIN:VCALENDAR\r\nVERSION:2.0\r\nPRODID:x\r\n{body}END:VCALENDAR\r\n".encode()


def event(uid="a", title="ישיבה", start="TZID=Asia/Jerusalem:20261130T100000", end="TZID=Asia/Jerusalem:20261130T110000", more="") -> str:
    return f"UID:{uid}\nSUMMARY:{title}\nDTSTART;{start}\nDTEND;{end}\n{more}"


# ---------- out ----------
def test_the_whole_timetable_as_a_calendar(db, out, asg, people):
    c, s1, meetings = people["course"].id, people["s1"], Meetings(db)
    meetings.add_to_course(c, "lecture", SUNDAY, "10:00", "13:00", "בניין 3")
    hidden = meetings.add_to_course(c, "practice", MONDAY, "10:00", "11:00", "")
    meetings.set_hidden(s1, hidden.id, True)
    weekly(meetings, s1, "אימון", TUESDAY, "18:00", "19:30")
    asg.create(c, "מטלה 1", "", "2026-11-28T23:59")
    ExamService(db).create(c, "מבחן", "exam", "2027-02-01")
    found = events(out.everything(s1))
    name = people["course"].name
    assert set(found) == {f"{name}, הרצאה", "אימון", f"להגשה: מטלה 1, {name}", f"מבחן, {name}"}
    lecture = found[f"{name}, הרצאה"]
    start = lecture["dtstart"].dt
    assert start.hour == 10 and start.weekday() == 6 and start.tzinfo and lecture["location"] == "בניין 3"
    assert lecture["rrule"]["FREQ"] == ["WEEKLY"]
    assert found[f"מבחן, {name}"]["dtstart"].dt == date(2027, 2, 1)
    assert found[f"להגשה: מטלה 1, {name}"]["dtend"].dt.strftime("%d %H:%M") == "28 23:59"
    assert "אימון" not in events(out.everything(people["s2"]))


def test_a_personal_link_can_be_replaced_and_closed(out, people):
    s1 = people["s1"]
    assert out.token(s1) is None
    first = out.new_token(s1)
    assert len(first) > 25 and out.user_of(first).id == s1.id and out.token(s1) == first
    second = out.new_token(s1)
    assert second != first and out.user_of(second).id == s1.id
    for wrong in (first, "", "x"):
        with pytest.raises(NotFound):
            out.user_of(wrong)
    out.close(s1)
    with pytest.raises(NotFound):
        out.user_of(second)


def test_what_came_from_another_calendar_or_is_not_shown_stays_here(db, out, into, asg, people):
    """A calendar that reads the personal link would otherwise get its own events back, and show each of them twice."""
    c, s1, settings = people["course"].id, people["s1"], CalendarSettings(db)
    into.add(s1, ics(event()))
    weekly(Meetings(db), s1, "אימון", TUESDAY, "18:00", "19:30")
    asg.create(c, "מטלה 1", "", "2026-11-28T23:59")
    assert set(events(out.everything(s1))) == {"אימון", f"להגשה: מטלה 1, {people['course'].name}"}
    settings.show(s1, f"course-{c}", False)
    assert set(events(out.everything(s1))) == {"אימון"}


@pytest.mark.parametrize("repeat, rule", [
    ("day", {"FREQ": ["DAILY"]}), ("week", {"FREQ": ["WEEKLY"]}), ("2weeks", {"FREQ": ["WEEKLY"], "INTERVAL": [2]}),
    ("month", {"FREQ": ["MONTHLY"]}), ("year", {"FREQ": ["YEARLY"]}), ("none", None),
])
def test_every_repetition_goes_out(db, out, people, repeat, rule):
    s1 = people["s1"]
    Meetings(db).add_own(s1, title="חוג", on="2026-11-16", starts="18:00", ends="19:00", repeat=repeat, notes="להביא כדור")
    found = events(out.everything(s1))["חוג"]
    assert dict(found["rrule"]) == rule if rule else "rrule" not in found
    assert found["dtstart"].dt.strftime("%Y-%m-%d %H:%M") == "2026-11-16 18:00" and found["description"] == "להביא כדור"


def test_a_repetition_goes_out_with_its_end(db, out, people):
    s1, meetings = people["s1"], Meetings(db)
    meetings.add_own(s1, title="חוג", on="2026-11-16", starts="18:00", ends="19:00", repeat="week", repeat_until="2026-12-14")
    meetings.add_own(s1, title="תורנות", on="2026-11-16", all_day=True, repeat="day", repeat_until="2026-11-30")
    meetings.add_own(s1, title="נגמר", on="2026-09-07", starts="18:00", ends="19:00", repeat="week", repeat_until="2026-10-05")
    found = events(out.everything(s1))
    assert set(found) == {"חוג", "תורנות"}
    assert found["חוג"]["rrule"]["UNTIL"][0].strftime("%Y-%m-%d %H:%M") == "2026-12-14 21:59"  # the end of that day in Israel
    assert found["תורנות"]["rrule"]["UNTIL"] == [date(2026, 11, 30)]


def test_one_event_for_google(db, out, people):
    m = Meetings(db).add_to_course(people["course"].id, "lecture", MONDAY, "10:00", "13:00", "בניין 3")
    link = out.one(people["s1"], "meeting", m.id).google_link()
    query = parse_qs(urlsplit(link).query)
    assert link.startswith("https://calendar.google.com/calendar/render?")
    assert query["dates"] == ["20261130T100000/20261130T130000"] and query["ctz"] == ["Asia/Jerusalem"]  # the coming Monday
    assert query["recur"] == ["RRULE:FREQ=WEEKLY"] and query["location"] == ["בניין 3"]


def test_what_is_not_mine_does_not_go_out(db, out, asg, people):
    from moodleplus.errors import Forbidden

    own = weekly(Meetings(db), people["s1"], "אימון", MONDAY, "18:00", "19:00")
    due = asg.create(people["course"].id, "מטלה", "", "2026-11-28T23:59")
    with pytest.raises(NotFound):
        out.one(people["s2"], "meeting", own.id)
    with pytest.raises(Forbidden):
        out.one(people["outsider"], "assignment", due.id)
    with pytest.raises(NotFound):
        out.one(people["s1"], "strange", 1)


# ---------- in ----------
def test_a_single_event_comes_in_on_its_date_only(into, table, people):
    s1 = people["s1"]
    report = into.add(s1, ics(event()))
    assert report == 1
    assert _names(table.week(s1, "2026-11-30")) == {"שני": ["ישיבה 10:00-11:00"]}
    assert _names(table.week(s1)) == {} and _names(table.week(s1, "2026-12-07")) == {}
    assert _names(table.week(people["s2"], "2026-11-30")) == {}


def test_hours_from_another_country_are_moved_to_israel(into, table, people):
    into.add(people["s1"], ics("UID:a\nSUMMARY:שיחה\nDTSTART:20261130T080000Z\nDURATION:PT45M"))
    assert _names(table.week(people["s1"], "2026-11-30")) == {"שני": ["שיחה 10:00-10:45"]}


def test_a_weekly_event_stays_weekly_until_its_end(into, table, people):
    s1 = people["s1"]
    into.add(s1, ics(event(title="קורס", more="RRULE:FREQ=WEEKLY;BYDAY=MO,WE;UNTIL=20261214T220000Z")))
    assert set(_names(table.week(s1, "2026-11-30"))) == {"שני", "רביעי"}
    assert set(_names(table.week(s1, "2026-12-14"))) == {"שני"} and _names(table.week(s1, "2026-12-21")) == {}
    assert _names(table.week(s1)) == {}  # it hasn't started yet


def test_other_repetitions_come_in_as_dates(into, table, people):
    s1 = people["s1"]
    into.add(s1, ics(event(title="כל שבועיים", more="RRULE:FREQ=WEEKLY;INTERVAL=2;COUNT=3\nEXDATE;TZID=Asia/Jerusalem:20261214T100000")))
    shown = [w for w in ("2026-11-30", "2026-12-07", "2026-12-14", "2026-12-28", "2027-01-11") if _names(table.week(s1, w))]
    assert shown == ["2026-11-30", "2026-12-28"]


def test_a_class_that_was_cancelled_or_moved_once(into, table, people):
    s1 = people["s1"]
    into.add(s1, ics(
        event(title="קורס", more="RRULE:FREQ=WEEKLY\nEXDATE;TZID=Asia/Jerusalem:20261207T100000"),
        event(title="קורס", start="TZID=Asia/Jerusalem:20261215T120000", end="TZID=Asia/Jerusalem:20261215T130000",
              more="RECURRENCE-ID;TZID=Asia/Jerusalem:20261214T100000")))
    assert _names(table.week(s1, "2026-11-30")) == {"שני": ["קורס 10:00-11:00"]}
    assert _names(table.week(s1, "2026-12-07")) == {}
    assert _names(table.week(s1, "2026-12-14")) == {"שלישי": ["קורס 12:00-13:00"]}


def test_what_cannot_come_in_is_counted(into, people):
    report = into.add(people["s1"], ics(
        event("1"), event("2", start="TZID=Asia/Jerusalem:20200101T100000", end="TZID=Asia/Jerusalem:20200101T110000"),
        event("3", start="TZID=Asia/Jerusalem:20290101T100000", end="TZID=Asia/Jerusalem:20290101T110000"), event("4", more="STATUS:CANCELLED"),
        event("meeting-5@moodleplus")))
    assert report == 1


def test_the_same_file_again_updates_and_does_not_double(into, db, people):
    s1, meetings = people["s1"], Meetings(db)
    own = weekly(meetings, s1, "אימון", MONDAY, "18:00", "19:00")
    into.add(s1, ics(event("a"), event("b")))
    into.add(s1, ics(event("a", title="ישיבה חדשה")))
    assert sorted(m.title for m in meetings.of_user(s1)[0]) == ["אימון", "ישיבה", "ישיבה חדשה"]
    assert into.count(s1) == 2
    into.clear(s1)
    assert meetings.of_user(s1)[0] == [own]


def test_wrong_files_are_refused(into, people, monkeypatch):
    for data in (b"", b"hello", b"\xff\xfe\x00", ics(), b"<html></html>"):
        with pytest.raises(ValidationError):
            into.add(people["s1"], data)
    monkeypatch.setattr("moodleplus.services.calendar_import.MOST_ITEMS", 2)
    with pytest.raises(ValidationError, match="יותר מדי"):
        into.add(people["s1"], ics(event("1"), event("2"), event("3")))
    assert into.count(people["s1"]) == 0


def test_only_known_calendars_are_opened():
    """The server must not open any address that a user writes, or it could be sent to places inside its own network."""
    opened = []

    def opener(url):
        opened.append(url)
        return ics(event())

    assert fetch("webcal://p12-caldav.icloud.com/published/2/abc", opener)
    assert fetch(" https://calendar.google.com/calendar/ical/x/private-1/basic.ics ", opener)
    assert opened == ["https://p12-caldav.icloud.com/published/2/abc", "https://calendar.google.com/calendar/ical/x/private-1/basic.ics"]
    for bad in ("http://localhost:5001/", "https://evil.com/calendar.google.com", "https://calendar.google.com.evil.com/a", "file:///etc/passwd",
                "https://calendar.google.com@evil.com/a", "https://eviicloud.com/a", "https://calendar.google.com:8080/a", "", "https://["):
        with pytest.raises(ValidationError):
            fetch(bad, opener)
    assert len(opened) == 2


# ---------- written by hand: once, again and again, or for whole days ----------
def _whole(week) -> dict:
    return {d.name: [m.title for m in d.all_day] for d in week.days if d.all_day}


def test_something_of_mine_can_happen_only_once(db, table, people):
    s1, meetings = people["s1"], Meetings(db)
    m = meetings.add_own(s1, title="רופא", on="2026-11-30", starts="09:00", ends="09:30")
    assert m.repeat == "none" and m.repeat_label == "" and m.day_name == "שני"
    assert _names(table.week(s1)) == {} and _names(table.week(s1, "2026-11-30")) == {"שני": ["רופא 09:00-09:30"]}
    assert _names(table.week(s1, "2026-12-07")) == {}
    for wrong in ({"on": ""}, {"on": "מחר"}, {"ends": "08:00"}, {"starts": ""}, {"title": " "}, {"repeat": "hour"}):
        with pytest.raises(ValidationError):
            meetings.add_own(s1, **{"title": "רופא", "on": "2026-11-30", "starts": "09:00", "ends": "09:30"} | wrong)
    m = meetings.update_own(m.id, title="רופא", on="2026-11-24", starts="09:00", ends="10:00", repeat="week")
    assert m.repeat_label == "כל שבוע" and _names(table.week(s1)) == {"שלישי": ["רופא 09:00-10:00"]}


@pytest.mark.parametrize("repeat, on, off", [
    ("none", [], ["2026-12-01", "2026-12-07"]),
    ("day", ["2026-12-01", "2026-12-06"], []),
    ("week", ["2026-12-07", "2027-11-29"], ["2026-12-01"]),
    ("2weeks", ["2026-12-14", "2027-01-11"], ["2026-12-07", "2026-12-21"]),
    ("month", ["2026-12-30", "2027-01-30", "2027-03-30"], ["2026-12-31", "2027-02-28"]),  # February has no 30th
    ("year", ["2027-11-30", "2028-11-30"], ["2026-12-30", "2027-11-29"]),
])
def test_how_often_something_repeats(db, people, repeat, on, off):
    add = Meetings(db).add_own
    for fields in ({"starts": "18:00", "ends": "19:00"}, {"all_day": True}):
        m = add(people["s1"], title="חוג", on="2026-11-30", repeat=repeat, **fields)
        assert m.is_on(date(2026, 11, 30)) and not m.is_on(date(2026, 11, 29)) and not m.is_on(date(2025, 11, 30))
        assert [d for d in on if not m.is_on(date.fromisoformat(d))] == [] and [d for d in off if m.is_on(date.fromisoformat(d))] == []


def test_a_repetition_can_have_an_end(db, people):
    s1, meetings = people["s1"], Meetings(db)
    fields = {"title": "חוג", "on": "2026-11-30", "starts": "18:00", "ends": "19:00"}
    m = meetings.add_own(s1, **fields, repeat="week", repeat_until="2026-12-14")
    assert [m.is_on(date(2026, 12, d)) for d in (7, 14, 21)] == [True, True, False]
    assert m.repeat_label == "כל שבוע, עד 14 בדצמבר 2026"
    assert meetings.add_own(s1, **fields, repeat_until="2026-12-14").last_on == "2026-11-30"  # once has no end to write
    with pytest.raises(ValidationError, match="סיום"):
        meetings.add_own(s1, **fields, repeat="week", repeat_until="2026-11-29")


def test_the_next_time_and_the_last_time(db, people):
    s1, meetings = people["s1"], Meetings(db)
    weekly_one = meetings.add_own(s1, title="חוג", on="2026-11-30", starts="18:00", ends="19:00", repeat="2weeks", repeat_until="2026-12-20")
    assert weekly_one.next_on(date(2026, 1, 1)) == date(2026, 11, 30) and weekly_one.next_on(date(2026, 12, 1)) == date(2026, 12, 14)
    assert weekly_one.next_on(date(2026, 12, 15)) is None and weekly_one.last_before(date(2027, 1, 1)) == date(2026, 12, 14)
    trip = meetings.add_own(s1, title="טיול", on="2026-11-27", until="2026-11-30", all_day=True)
    assert trip.next_on(date(2026, 11, 29)) == date(2026, 11, 29) and trip.next_on(date(2026, 12, 1)) is None
    birthday = meetings.add_own(s1, title="יום הולדת", on="2024-02-29", all_day=True, repeat="year")
    assert birthday.next_on(date(2026, 11, 25)) == date(2028, 2, 29)
    course = meetings.add_to_course(people["course"].id, "lecture", MONDAY, "10:00", "13:00")
    assert course.next_on(date(2026, 11, 25)) == date(2026, 11, 30)


def test_something_of_mine_can_take_whole_days(db, table, people):
    s1, meetings = people["s1"], Meetings(db)
    trip = meetings.add_own(s1, title="טיול", place="אילת", all_day=True, on="2026-11-27", until="2026-11-30")
    assert trip.all_day and trip.hours == "27–30 בנובמבר"
    assert _whole(table.week(s1)) == {"שישי": ["טיול"], "שבת": ["טיול"]}
    week = table.week(s1, "2026-11-30")
    assert _whole(week) == {"ראשון": ["טיול"], "שני": ["טיול"]} and _names(week) == {} and not week.is_empty
    assert _whole(table.week(people["s2"])) == {}
    one = meetings.add_own(s1, title="יום הולדת", all_day=True, on="2026-11-25")
    assert one.hours == "יום שלם" and _whole(table.day(s1)) == {"רביעי": ["יום הולדת"]}
    for on, until, repeat in (("", "", "none"), ("2026-11-27", "2026-11-26", "none"), ("2026-11-27", "x", "none"),
                              ("2026-11-27", "2026-11-28", "week")):  # a few days together don't repeat
        with pytest.raises(ValidationError):
            meetings.add_own(s1, title="טיול", all_day=True, on=on, until=until, repeat=repeat)


def test_something_of_a_few_days_is_one_bar(db, table, asg, people):
    s1, meetings = people["s1"], Meetings(db)
    meetings.add_own(s1, title="טיול", all_day=True, on="2026-11-27", until="2026-12-01")
    meetings.add_own(s1, title="צום", all_day=True, on="2026-11-30")
    meetings.add_own(s1, title="רופא", on="2026-11-30", starts="09:00", ends="10:00")
    asg.create(people["course"].id, "מטלה", "", "2026-12-02T23:59")
    assert [(b.item.title, b.column, b.span, b.lane, b.begins, b.ends) for b in table.week(s1).bars] == [("טיול", 6, 2, 0, True, False)]
    bars = {b.item.title: b for b in table.week(s1, "2026-11-30").bars}
    assert set(bars) == {"טיול", "צום", "מטלה"}  # what has an hour stands in the hours
    assert (bars["טיול"].column, bars["טיול"].span, bars["טיול"].begins, bars["טיול"].ends) == (1, 3, False, True)
    assert bars["צום"].lane == 1 and bars["מטלה"].lane == 0  # the trip has ended, so its place is free again

    last = table.month(s1, "2026-11-01").rows[4]  # from 29 November
    assert {b.item.title: (b.column, b.lane) for b in last.bars} == {"טיול": (1, 0), "צום": (2, 1), "רופא": (2, 2), "מטלה": (4, 0)}
    assert last.more == [0] * 7
    meetings.add_own(s1, title="עוד", on="2026-11-30", starts="11:00", ends="12:00")
    last = table.month(s1, "2026-11-01").rows[4]
    assert last.more == [0, 1, 0, 0, 0, 0, 0] and "עוד" not in {b.item.title for b in last.bars}


def test_whole_days_can_become_hours_and_back(db, table, people):
    s1, meetings = people["s1"], Meetings(db)
    m = meetings.add_own(s1, title="כנס", all_day=True, on="2026-11-24", until="2026-11-25")
    m = meetings.update_own(m.id, title="כנס", on="2026-11-24", starts="09:00", ends="10:00")
    assert (m.first_on, m.last_on, m.all_day) == ("2026-11-24", "2026-11-24", False)
    assert _names(table.week(s1)) == {"שלישי": ["כנס 09:00-10:00"]} and _whole(table.week(s1)) == {}
    m = meetings.update_own(m.id, title="כנס", all_day=True, on="2026-11-25")
    assert m.all_day and _whole(table.week(s1)) == {"רביעי": ["כנס"]} and _names(table.week(s1)) == {}


def test_moving_something_of_mine_to_another_time(db, people):
    s1, meetings = people["s1"], Meetings(db)
    once = meetings.add_own(s1, title="רופא", on="2026-11-30", starts="09:00", ends="09:30", notes="תוצאות")
    once = meetings.move(once.id, "2026-11-30", "2026-12-02", "11:15", "12:00")
    assert (once.first_on, once.last_on, once.hours, once.day_name, once.notes) == ("2026-12-02", "2026-12-02", "11:15–12:00", "רביעי", "תוצאות")
    every = meetings.add_own(s1, title="חוג", on="2026-11-02", starts="18:00", ends="19:00", repeat="week", repeat_until="2026-12-28")
    every = meetings.move(every.id, "2026-11-23", "2026-11-24", "18:30", "19:30")  # the fourth time was dragged, and all of them move
    assert (every.first_on, every.last_on, every.day_name, every.hours) == ("2026-11-03", "2026-12-28", "שלישי", "18:30–19:30")
    for was, on, starts, ends in (("x", "2026-11-24", "18:00", "19:00"), ("2026-11-24", "", "18:00", "19:00"),
                                  ("2026-11-24", "2026-11-25", "19:00", "18:00")):
        with pytest.raises(ValidationError):
            meetings.move(every.id, was, on, starts, ends)
    trip = meetings.add_own(s1, title="טיול", all_day=True, on="2026-11-27")
    with pytest.raises(ValidationError):
        meetings.move(trip.id, "2026-11-27", "2026-11-28", "10:00", "11:00")


def test_what_was_saved_before_there_were_repetitions(tmp_path, people):
    """The table on the site is older than these two columns. Every row has to stay when it was."""
    conn = connect(str(tmp_path / "old.db"))
    init_schema(conn)
    conn.execute("INSERT INTO users (id, email, name, role) VALUES (1, 'a@t.il', 'א', 'student')")
    for column in ("repeat", "notes"):
        conn.execute(f"ALTER TABLE meetings DROP COLUMN {column}")
    row = "INSERT INTO meetings (user_id, title, weekday, starts, ends, first_on, last_on) VALUES (1, ?, 1, ?, ?, ?, ?)"
    conn.executemany(row, [("כל שבוע", "10:00", "11:00", "", ""), ("פעם", "10:00", "11:00", "2026-11-30", "2026-11-30"),
                           ("טיול", "", "", "2026-11-30", "2026-12-02"), ("סמסטר", "10:00", "11:00", "2026-11-30", "2027-01-25")])
    init_schema(conn)
    init_schema(conn)  # the next start of the site changes nothing
    found = {r["title"]: r["repeat"] for r in conn.execute("SELECT title, repeat FROM meetings")}
    conn.close()
    assert found == {"כל שבוע": "week", "פעם": "none", "טיול": "none", "סמסטר": "week"}


def test_whole_days_go_out_as_whole_days(db, out, people):
    s1 = people["s1"]
    m = Meetings(db).add_own(s1, title="טיול", all_day=True, on="2026-11-27", until="2026-11-30")
    trip = events(out.everything(s1))["טיול"]
    assert (trip["dtstart"].dt, trip["dtend"].dt) == (date(2026, 11, 27), date(2026, 12, 1))  # the end isn't included
    assert "rrule" not in trip
    assert parse_qs(urlsplit(out.one(s1, "meeting", m.id).google_link()).query)["dates"] == ["20261127/20261201"]


def test_whole_days_come_in(into, table, people):
    s1 = people["s1"]
    assert into.add(s1, ics(
        event("1", "חופשה", "VALUE=DATE:20261123", "VALUE=DATE:20261128"),  # it has begun already
        "UID:2\nSUMMARY:יום הולדת\nDTSTART;VALUE=DATE:20001130\nRRULE:FREQ=YEARLY",
        event("3", "כנס", "TZID=Asia/Jerusalem:20261202T090000", "TZID=Asia/Jerusalem:20261204T120000"),
        event("4", "צום", "VALUE=DATE:20261201", "VALUE=DATE:20261202", "RRULE:FREQ=WEEKLY;COUNT=2\nEXDATE;VALUE=DATE:20261201"),
        event("5", "עבר", "VALUE=DATE:20261123", "VALUE=DATE:20261125"))) == 4
    assert set(_whole(table.week(s1))) == {"שני", "שלישי", "רביעי", "חמישי", "שישי"}
    assert _whole(table.week(s1, "2026-11-30")) == {"שני": ["יום הולדת"], "רביעי": ["כנס"], "חמישי": ["כנס"], "שישי": ["כנס"]}
    assert _whole(table.week(s1, "2026-12-08")) == {"שלישי": ["צום"]}


def test_whole_days_on_the_page(client, site):  # noqa: F811
    _as(client, site["student"])
    client.post("/timetable/meetings", data={"title": "טיול", "all_day": "1", "on": "2026-11-23", "until": "2026-11-25"})
    page = client.get("/timetable?view=week&day=2026-11-23").get_data(as_text=True)
    assert page.count('data-item="meeting-') == 1 and page.count('<template id="item-meeting-') == 1 and "23–25 בנובמבר" in page
    for view in ("day", "month"):
        assert "טיול" in client.get(f"/timetable?view={view}&day=2026-11-24").get_data(as_text=True)


# ---------- pages ----------
def test_the_calendar_pages(client, site):  # noqa: F811
    c = site["course"].id
    m = site["meetings"].add_to_course(c, **HOURS)
    _as(client, site["student"])
    assert "/timetable/calendars" in client.get("/timetable").get_data(as_text=True)
    assert "webcal://" not in client.get("/timetable/calendars").get_data(as_text=True)
    client.post("/timetable/calendars/link")
    page = client.get("/timetable/calendars").get_data(as_text=True)
    assert "webcal://" in page and "calendar.google.com/calendar/r?cid=" in page
    path = page.split("webcal://localhost")[1].split('"')[0]
    file = client.get("/timetable/mine.ics")
    assert file.mimetype == "text/calendar" and "attachment" in file.headers["Content-Disposition"]
    one = client.get(f"/timetable/event/meeting/{m.id}.ics")
    assert len(events(one.data)) == 1
    assert client.get(f"/timetable/event/meeting/{m.id}.ics?to=google").headers["Location"].startswith("https://calendar.google.com/")
    _as(client, site["outsider"])
    assert client.get(f"/timetable/event/meeting/{m.id}.ics").status_code in (302, 403)

    with client.session_transaction() as s:
        s.clear()
    feed = client.get(path)  # the calendar on the phone isn't signed in
    assert feed.status_code == 200 and "לוגיקה, הרצאה" in events(feed.data)
    assert client.get("/calendar/wrong.ics").status_code == 404
    assert client.get("/timetable/mine.ics").status_code == 302


def test_importing_from_the_page(client, site):  # noqa: F811
    _as(client, site["student"])
    soon = date.today() + timedelta(days=9)
    file = ics(event(start=f"TZID=Asia/Jerusalem:{soon:%Y%m%d}T100000", end=f"TZID=Asia/Jerusalem:{soon:%Y%m%d}T110000"))
    client.post("/timetable/calendars/import", data={"file": (io.BytesIO(file), "a.ics")}, content_type="multipart/form-data")
    assert "ישיבה" in client.get(f"/timetable?day={soon}").get_data(as_text=True)
    assert "הסר" in client.get("/timetable/calendars").get_data(as_text=True)
    client.post("/timetable/calendars/clear")
    assert "ישיבה" not in client.get(f"/timetable?day={soon}").get_data(as_text=True)
    client.post("/timetable/calendars/import", data={"link": "http://localhost:1/"})
    assert "הקישור צריך להיות" in client.get("/timetable/calendars").get_data(as_text=True)
