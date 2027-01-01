"""The fixed hours of the courses, what lecturers ask to change in them, and the personal calendar that is built from them:
a day, a week, a month, a year, a list and a search."""
import io
from datetime import date, datetime, timedelta

import pytest
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.errors import Forbidden, NotFound, ValidationError
from moodleplus.services.assignments import AssignmentService
from moodleplus.services.calendar_settings import CalendarSettings
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.gradebook import ExamService
from moodleplus.services.meeting_requests import MeetingRequests
from moodleplus.services.meetings import Meetings
from moodleplus.services.timetable import Timetable
from moodleplus.services.users import UserService
from tests.conftest import login

WEDNESDAY = datetime(2026, 11, 25, 12, 0)  # the week of 22 to 28 November
SUNDAY, MONDAY, TUESDAY, FRIDAY, SATURDAY = "0", "1", "2", "5", "6"


class Clock:
    def __init__(self, at: datetime):
        self.at = at

    def __call__(self):
        return self.at.timestamp()


@pytest.fixture
def clock():
    return Clock(WEDNESDAY)


@pytest.fixture
def meetings(db):
    return Meetings(db)


@pytest.fixture
def asg(db, tmp_path, clock):
    return AssignmentService(db, FileStore(str(tmp_path / "files")), clock=clock)


@pytest.fixture
def table(db, asg, clock):
    return Timetable(db, asg, clock=clock)


def _names(week) -> dict:
    """What is written on each day: {'ראשון': ['מבוא להנדסת תוכנה 10:00-13:00']}."""
    return {d.name: [f"{s.meeting.title} {s.meeting.starts}-{s.meeting.ends}" for s in d.slots]
            for d in week.days if d.slots}


def weekly(meetings, user, title, weekday, starts, ends, place=""):
    """An event of the user's own, every week since September."""
    on = date(2026, 9, 6) + timedelta(days=int(weekday))  # the 6th is a Sunday
    return meetings.add_own(user, title=title, on=on.isoformat(), starts=starts, ends=ends, place=place, repeat="week")


# ---------- the hours of a course ----------
def test_the_hours_of_a_course_are_in_the_week_of_everyone_in_it(meetings, table, people):
    m = meetings.add_to_course(people["course"].id, "lecture", SUNDAY, "10:00", "13:00", " בניין 3 ")
    assert (m.kind_label, m.day_name, m.hours, m.place) == ("הרצאה", "ראשון", "10:00–13:00", "בניין 3")
    expected = {"ראשון": ["מבוא להנדסת תוכנה 10:00-13:00"]}
    for user in ("s1", "s2", "lecturer", "admin"):
        assert _names(table.week(people[user])) == expected
    assert _names(table.week(people["outsider"])) == {}


def test_changes_show_at_once(db, meetings, table, people):
    c, s1 = people["course"], people["s1"]
    m = meetings.add_to_course(c.id, "lecture", SUNDAY, "10:00", "13:00", "")
    meetings.update_hours(m.id, kind="lab", weekday=MONDAY, starts="08:30", ends="10:00", place="מעבדה 2")
    assert _names(table.week(s1)) == {"שני": ["מבוא להנדסת תוכנה 08:30-10:00"]}
    CourseService(db).update(c.id, "הנדסת תוכנה", "", "")
    assert _names(table.week(s1)) == {"שני": ["הנדסת תוכנה 08:30-10:00"]}
    EnrollmentService(db).unenroll(c.id, s1.id)
    assert _names(table.week(s1)) == {} and _names(table.week(people["s2"])) != {}
    meetings.delete(m.id)
    assert _names(table.week(people["s2"])) == {}


def test_the_hours_of_a_course_are_in_the_order_of_the_week(meetings, people):
    c = people["course"].id
    meetings.add_to_course(c, "practice", TUESDAY, "09:00", "10:00", "")
    meetings.add_to_course(c, "office", SUNDAY, "14:00", "15:00", "")
    meetings.add_to_course(c, "lecture", SUNDAY, "9:00", "12:00", "")  # a browser writes 09:00, a person may not
    assert [(m.weekday, m.starts) for m in meetings.of_course(c)] == [(0, "09:00"), (0, "14:00"), (2, "09:00")]


@pytest.mark.parametrize("change, message", [
    ({"ends": "10:00"}, "שעת הסיום"), ({"ends": "09:00"}, "שעת הסיום"),
    ({"starts": ""}, "שעת התחלה"), ({"ends": "25:00"}, "שעת התחלה"), ({"starts": "בבוקר"}, "שעת התחלה"),
    ({"weekday": "7"}, "יום"), ({"weekday": ""}, "יום"), ({"weekday": "-1"}, "יום"), ({"kind": "party"}, "סוג"),
])
def test_wrong_hours_are_refused(meetings, people, change, message):
    fields = {"kind": "lecture", "weekday": SUNDAY, "starts": "10:00", "ends": "13:00", "place": ""} | change
    with pytest.raises(ValidationError, match=message):
        meetings.add_to_course(people["course"].id, **fields)
    m = meetings.add_to_course(people["course"].id, "lecture", SUNDAY, "10:00", "13:00", "")
    with pytest.raises(ValidationError, match=message):
        meetings.update_hours(m.id, **fields)
    assert meetings.of_course(people["course"].id) == [m]


# ---------- what a user adds ----------
def test_what_a_user_adds_is_only_theirs(meetings, table, people):
    s1, s2, admin = people["s1"], people["s2"], people["admin"]
    m = weekly(meetings, s1, " אימון ", MONDAY, "18:00", "19:30", "הספורטק")
    assert _names(table.week(s1)) == {"שני": ["אימון 18:00-19:30"]}
    assert _names(table.week(s2)) == {} and _names(table.week(admin)) == {}
    assert meetings.editable(m.id, s1) == m
    for other in (s2, people["lecturer"], admin):
        with pytest.raises(NotFound):  # not "forbidden": nobody has to know that it exists
            meetings.editable(m.id, other)
    with pytest.raises(ValidationError):
        weekly(meetings, s1, "  ", MONDAY, "18:00", "19:30")
    meetings.update_own(m.id, title="ריצה", on="2026-11-23", starts="18:00", ends="19:00", repeat="week", notes="נעליים")
    assert _names(table.week(s1)) == {"שני": ["ריצה 18:00-19:00"]} and meetings.get(m.id).notes == "נעליים"
    assert _names(table.week(s1, "2026-11-16")) == {}  # it starts on the day that was written


def test_only_an_admin_changes_the_hours_of_a_course(meetings, people):
    m = meetings.add_to_course(people["course"].id, "lecture", SUNDAY, "10:00", "13:00", "")
    assert meetings.editable(m.id, people["admin"]) == m
    for user in ("lecturer", "s1", "outsider"):
        with pytest.raises(Forbidden):
            meetings.editable(m.id, people[user])


# ---------- what a lecturer asks for ----------
NEW = {"kind": "lab", "weekday": TUESDAY, "starts": "14:00", "ends": "16:00", "place": "מעבדה 2"}


@pytest.fixture
def asks(db):
    return MeetingRequests(db)


def test_nothing_changes_until_an_admin_approves(asks, meetings, table, people):
    c, lecturer = people["course"].id, people["lecturer"]
    m = meetings.add_to_course(c, "lecture", SUNDAY, "10:00", "13:00", "")
    other = meetings.add_to_course(c, "office", MONDAY, "10:00", "11:00", "")
    new = asks.ask(c, lecturer, "add", **NEW)
    change = asks.ask(c, lecturer, "change", m.id, **NEW | {"kind": "lecture"})
    gone = asks.ask(c, lecturer, "delete", other.id)
    assert meetings.of_course(c) == [m, other] and len(_names(table.week(people["s1"]))) == 2
    assert [r.id for r in asks.pending()] == [new.id, change.id, gone.id] and asks.count() == 3
    assert change.meeting == m and change.by_name == lecturer.name and change.course_name == people["course"].name
    assert (new.wanted.day_name, new.wanted.hours, new.wanted.kind_label) == ("שלישי", "14:00–16:00", "מעבדה")
    for r in (new, change, gone):
        asks.approve(r.id)
    assert [(x.kind, x.weekday, x.starts) for x in meetings.of_course(c)] == [("lecture", 2, "14:00"), ("lab", 2, "14:00")]
    assert meetings.get(m.id).place == "מעבדה 2"  # the same meeting, so who hid it still doesn't see it
    assert asks.of_course(c) == [] and asks.count() == 0


def test_an_admin_can_correct_a_request_while_approving_it(asks, meetings, people):
    c = people["course"].id
    r = asks.ask(c, people["lecturer"], "add", **NEW)
    with pytest.raises(ValidationError):
        asks.approve(r.id, **NEW | {"ends": "13:00"})
    assert asks.count() == 1 and meetings.of_course(c) == []
    asks.approve(r.id, **NEW | {"place": "מעבדה 5"})
    assert [m.place for m in meetings.of_course(c)] == ["מעבדה 5"]
    with pytest.raises(NotFound):  # a second click doesn't add it twice
        asks.approve(r.id)


def test_a_refusal_waits_for_the_lecturer_with_its_reason(asks, meetings, people):
    c = people["course"].id
    r = asks.ask(c, people["lecturer"], "add", **NEW)
    asks.reject(r.id, " החדר תפוס ")
    assert asks.count() == 0 and meetings.of_course(c) == []
    left = asks.of_course(c)[0]
    assert left.rejected and left.answer == "החדר תפוס"
    with pytest.raises(NotFound):
        asks.approve(r.id)
    asks.remove(r.id)
    assert asks.of_course(c) == []


def test_a_new_request_takes_the_place_of_the_earlier_one(asks, meetings, people):
    c, lecturer = people["course"].id, people["lecturer"]
    m = meetings.add_to_course(c, "lecture", SUNDAY, "10:00", "13:00", "")
    asks.ask(c, lecturer, "change", m.id, **NEW)
    last = asks.ask(c, lecturer, "delete", m.id)
    assert [r.id for r in asks.pending()] == [last.id]
    meetings.delete(m.id)  # an admin deleted it meanwhile, so there is nothing left to ask
    assert asks.pending() == []


def test_wrong_requests_are_refused(asks, meetings, people):
    c, lecturer = people["course"].id, people["lecturer"]
    m = meetings.add_to_course(c, **NEW)
    for user in ("s1", "outsider"):
        with pytest.raises(Forbidden):
            asks.ask(c, people[user], "add", **NEW)
    with pytest.raises(ValidationError, match="שעת הסיום"):
        asks.ask(c, lecturer, "add", **NEW | {"ends": "10:00"})
    with pytest.raises(ValidationError, match="לא שינית"):
        asks.ask(c, lecturer, "change", m.id, **NEW)
    own = weekly(meetings, people["s1"], "אימון", MONDAY, "18:00", "19:30", "")
    with pytest.raises(NotFound):  # not hours of this course
        asks.ask(c, lecturer, "delete", own.id)
    assert asks.pending() == []


# ---------- a group that isn't mine ----------
def test_hiding_a_group_is_personal_and_can_be_undone(meetings, table, people):
    c, s1, s2 = people["course"].id, people["s1"], people["s2"]
    mine = meetings.add_to_course(c, "practice", MONDAY, "10:00", "11:00", "")
    other = meetings.add_to_course(c, "practice", TUESDAY, "10:00", "11:00", "")
    meetings.set_hidden(s1, other.id, True)
    meetings.set_hidden(s1, other.id, True)  # a double click changes nothing
    week = table.week(s1)
    assert [s.meeting for d in week.days for s in d.slots] == [mine] and week.hidden == [other]
    assert len(_names(table.week(s2))) == 2 and table.week(s2).hidden == []
    assert meetings.of_course(c) == [mine, other]  # the course page still lists all the groups
    meetings.set_hidden(s1, other.id, False)
    assert len(_names(table.week(s1))) == 2 and table.week(s1).hidden == []


def test_only_hours_of_my_courses_can_be_hidden(meetings, people):
    m = meetings.add_to_course(people["course"].id, "lecture", SUNDAY, "10:00", "13:00", "")
    with pytest.raises(Forbidden):
        meetings.set_hidden(people["outsider"], m.id, True)
    own = weekly(meetings, people["s1"], "אימון", MONDAY, "18:00", "19:30", "")
    with pytest.raises(NotFound):  # your own thing is deleted, not hidden
        meetings.set_hidden(people["s1"], own.id, True)


# ---------- the week ----------
def test_a_week_starts_on_sunday_and_can_be_moved(table, people):
    week = table.week(people["s1"])
    assert [d.date for d in week.days] == [date(2026, 11, n) for n in range(22, 29)]
    assert [d.name for d in week.days if d.is_today] == ["רביעי"]
    assert (week.is_current, week.previous, week.next) == (True, "2026-11-18", "2026-12-02")  # the same day in the week
    assert week.label == "22–28 בנובמבר"
    later = table.week(people["s1"], "2026-12-29")  # any day of the week
    assert later.days[0].date == date(2026, 12, 27) and not later.is_current
    assert not any(d.is_today for d in later.days)
    assert later.label == "27 בדצמבר עד 2 בינואר 2027"
    for strange in ("", "מחר", "2026-13-45", None, "0001-01-01", "9999-12-31"):
        assert table.week(people["s1"], strange).days[0].date == date(2026, 11, 22)


@pytest.mark.parametrize("day, sunday", [(22, 22), (28, 22), (29, 29)])
def test_the_first_and_the_last_day_of_the_week(table, clock, people, day, sunday):
    clock.at = datetime(2026, 11, day, 0, 5)
    week = table.week(people["s1"])
    assert week.days[0].date == date(2026, 11, sunday)
    assert [d.date.day for d in week.days if d.is_today] == [day]


def test_the_week_has_all_seven_days(table, people):
    assert [d.name for d in table.week(people["s1"]).days] == ["ראשון", "שני", "שלישי", "רביעי", "חמישי", "שישי", "שבת"]


def test_one_day(meetings, table, asg, people):
    s1 = people["s1"]
    weekly(meetings, s1, "אימון", SATURDAY, "18:00", "19:30", "")
    weekly(meetings, s1, "עבודה", FRIDAY, "08:00", "12:00", "")
    asg.create(people["course"].id, "מטלה", "", "2026-11-28T23:59")
    page = table.day(s1, "2026-11-28")
    assert _names(page) == {"שבת": ["אימון 18:00-19:30"]} and len(page.days) == 1
    assert [x.assignment.title for x in page.days[0].dues] == ["מטלה"]
    assert (page.label, page.previous, page.next) == ("יום שבת, 28 בנובמבר", "2026-11-27", "2026-11-29")
    assert not page.is_current and table.day(s1).is_current and table.day(s1).label == "יום רביעי, 25 בנובמבר"
    assert table.day(s1).is_empty and table.day(s1, "2027-01-03").label == "יום ראשון, 3 בינואר 2027"


def test_a_month_is_made_of_whole_weeks(meetings, table, asg, people):
    s1 = people["s1"]
    weekly(meetings, s1, "אימון", MONDAY, "18:00", "19:30", "")
    asg.create(people["course"].id, "מטלה", "", "2026-11-28T23:59")
    page = table.month(s1, "2026-11-17")
    assert [len(w.days) for w in page.rows] == [7] * 5
    assert page.days[0].date == date(2026, 11, 1) and page.days[-1].date == date(2026, 12, 5)
    assert [d.date.day for d in page.days if d.slots and d.date.month == 11] == [2, 9, 16, 23, 30]
    assert [d.date.day for d in page.days if d.dues] == [28]
    assert (page.label, page.previous, page.next) == ("נובמבר 2026", "2026-10-01", "2026-12-01")
    assert page.is_current and not table.month(s1, page.next).is_current
    assert table.month(s1, "2026-12-31").next == "2027-01-01" and table.month(s1, "2027-02-01").first == date(2027, 2, 1)
    assert page.focus == date(2026, 11, 17) and table.month(s1).focus == date(2026, 11, 25)  # the chosen day is today, or what was asked
    assert table.month(s1, "2026-12-01").previous == "2026-11-25"  # back in this month, so on today


def test_a_year_is_twelve_small_months(table, people):
    page = table.year(people["s1"], "2026-07-20")
    assert (page.label, page.previous, page.next) == ("2026", "2025-07-20", "2027-07-20")
    assert [m.name for m in page.months][:3] == ["ינואר", "פברואר", "מרץ"] and len(page.months) == 12
    february = page.months[1]
    assert february.first == date(2026, 2, 1) and february.blanks == 0 and february.length == 28  # it starts on a Sunday
    assert (page.months[10].blanks, page.months[10].length) == (0, 30) and page.months[0].blanks == 4
    assert page.is_current and not table.year(people["s1"], "2027-01-01").is_current


def test_a_list_has_only_days_with_something(meetings, table, asg, people):
    s1 = people["s1"]
    weekly(meetings, s1, "אימון", MONDAY, "18:00", "19:30")
    asg.create(people["course"].id, "מטלה", "", "2026-12-01T23:59")
    page = table.upcoming(s1)
    assert [d.date for d in page.days][:3] == [date(2026, 11, 30), date(2026, 12, 1), date(2026, 12, 7)]  # from today on
    assert page.next == "2026-12-25" and table.upcoming(s1, page.next).days[0].date == date(2026, 12, 28)


# ---------- searching ----------
def test_searching_finds_each_thing_once(db, meetings, table, asg, people):
    c, s1 = people["course"].id, people["s1"]
    meetings.add_to_course(c, "practice", TUESDAY, "10:00", "11:00", "מעבדה 2")
    meetings.add_own(s1, title="רופא", on="2026-11-02", starts="09:00", ends="10:00", notes="להביא מעבדה")
    meetings.add_own(people["s2"], title="מעבדה של מישהו אחר", on="2026-12-02", starts="09:00", ends="10:00")
    asg.create(c, "דוח מעבדה", "", "2026-11-27T23:59")
    ExamService(db).create(c, "מבחן", "exam", "2026-12-20")

    def found(text):
        return [(d.date.isoformat(), [x.assignment.title if x.assignment else x.exam.title for x in d.dues]
                 or [s.meeting.title for s in d.slots]) for d in table.search(s1, text).days]

    assert found("מעבדה") == [("2026-11-27", ["דוח מעבדה"]), ("2026-12-01", ["מבוא להנדסת תוכנה"]),
                              ("2026-11-02", ["רופא"])]  # what comes, and after it what was
    assert found(" מבוא  מבחן ") == [("2026-12-20", ["מבחן"])]  # every word, also in the name of the course
    assert found("תרגול") == [("2026-12-01", ["מבוא להנדסת תוכנה"])]
    assert found("אין כזה") == [] and found("  ") == []


# ---------- calendars: what is shown, and in what colour ----------
def test_calendars_that_a_user_turned_off_are_left_out(db, meetings, table, asg, people):
    c, s1, settings = people["course"].id, people["s1"], CalendarSettings(db)
    meetings.add_to_course(c, "lecture", SUNDAY, "10:00", "13:00", "")
    weekly(meetings, s1, "אימון", MONDAY, "18:00", "19:30")
    asg.create(c, "מטלה", "", "2026-11-26T23:59")
    settings.show(s1, f"course-{c}", False)
    week = table.week(s1)
    assert _names(week) == {"שני": ["אימון 18:00-19:30"]} and not any(d.dues for d in week.days)
    assert table.search(s1, "מטלה").days == [] and len(_names(table.week(people["s2"]))) == 1
    settings.show(s1, "mine", False)
    settings.show(s1, f"course-{c}", True)
    week = table.week(s1)
    assert list(_names(week)) == ["ראשון"] and sum(len(d.dues) for d in week.days) == 1


def test_every_user_chooses_their_own_colours(db, people):
    c, s1, settings = people["course"].id, people["s1"], CalendarSettings(db)
    assert settings.colors(s1) == {} and settings.hidden(s1) == set()  # calm until someone chooses
    settings.paint(s1, f"course-{c}", "blue")
    settings.show(s1, f"course-{c}", False)
    settings.paint(s1, "mine", "green")
    settings.paint(s1, "mine", "")
    assert settings.colors(s1) == {f"course-{c}": "blue"} and settings.hidden(s1) == {f"course-{c}"}
    assert settings.colors(people["s2"]) == {}
    for user, calendar, color in ((s1, "mine", "pink; x"), (s1, "strange", "blue"), (s1, "course-x", "blue")):
        with pytest.raises(ValidationError):
            settings.paint(user, calendar, color)
    with pytest.raises(Forbidden):
        settings.paint(people["outsider"], f"course-{c}", "blue")


def test_a_page_opens_near_the_first_thing_on_it(meetings, table, people):
    s1 = people["s1"]
    assert table.week(s1).opens_at == 8  # when there is nothing earlier
    early = weekly(meetings, s1, "ריצה", MONDAY, "06:45", "07:30", "")
    late = weekly(meetings, s1, "מקהלה", TUESDAY, "20:00", "21:15", "")
    week = table.week(s1)
    assert week.opens_at == 6
    slots = {s.meeting.id: s for d in week.days for s in d.slots}
    assert (slots[early.id].top, slots[early.id].length) == (6 * 60 + 45, 45)  # minutes from midnight
    assert (slots[late.id].top, slots[late.id].length) == (20 * 60, 75)


def test_things_at_the_same_time_stand_side_by_side(meetings, table, people):
    s1 = people["s1"]
    for title, starts, ends in (("א", "10:00", "12:00"), ("ב", "11:00", "13:00"), ("ג", "12:00", "14:00"),
                                ("ד", "14:00", "15:00")):
        weekly(meetings, s1, title, SUNDAY, starts, ends, "")
    slots = {s.meeting.title: (s.lane, s.lanes) for s in table.week(s1).days[0].slots}
    # א ends when ג starts, so they share a side. ד starts after all of them and gets the whole width
    assert slots == {"א": (0, 2), "ב": (1, 2), "ג": (0, 2), "ד": (0, 1)}


# ---------- due dates and exams ----------
def test_due_dates_and_exams_of_the_week(db, table, asg, people):
    c, s1, s2 = people["course"].id, people["s1"], people["s2"]
    due = asg.create(c, "מטלה 1", "", "2026-11-26T23:59")
    asg.create(c, "מטלה 2", "", "2026-12-03T23:59")  # next week
    quiz = ExamService(db).create(c, "בוחן אמצע", "quiz", "2026-11-24")
    ExamService(db).create(c, "מבחן בלי תאריך", "exam")
    asg.submit(due.id, s1, "hw.pdf", FileStorage(io.BytesIO(b"x"), "hw.pdf"))

    days = {d.name: d.dues for d in table.week(s1).days if d.dues}
    assert [(x.assignment, x.exam) for x in days["חמישי"]] == [(due, None)]
    assert [(x.assignment, x.exam) for x in days["שלישי"]] == [(None, quiz)] and len(days) == 2
    assert days["חמישי"][0].course == people["course"] and days["חמישי"][0].submission is not None
    assert [x.submission for d in table.week(s2).days for x in d.dues if x.assignment] == [None]
    assert [x.assignment.title for d in table.week(s1, "2026-12-01").days for x in d.dues] == ["מטלה 2"]
    assert not any(d.dues for d in table.week(people["outsider"]).days)


def test_a_week_with_nothing_in_it(meetings, table, asg, people):
    assert table.week(people["s1"]).is_empty
    asg.create(people["course"].id, "מטלה 1", "", "2026-11-26T23:59")
    assert not table.week(people["s1"]).is_empty
    weekly(meetings, people["outsider"], "אימון", MONDAY, "18:00", "19:30", "")
    assert not table.week(people["outsider"]).is_empty


# ---------- pages ----------
@pytest.fixture
def site(app):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    people = {"admin": users.find_by_email("admin@test.ac.il"), "lecturer": users.create("l@t.il", "מרצה", "lecturer"),
              "student": users.create("a@t.il", "אביב", "student"), "outsider": users.create("b@t.il", "בר", "student")}
    people["course"] = CourseService(conn).create("לוגיקה")
    EnrollmentService(conn).enroll_many(people["course"].id, [people["lecturer"], people["student"]])
    people["meetings"] = Meetings(conn)
    yield people
    conn.close()


def _as(client, user):
    login(client, user.id)
    return client


HOURS = {"kind": "lecture", "weekday": SUNDAY, "starts": "10:00", "ends": "12:00", "place": "בניין 3"}


def test_a_lecturer_asks_an_admin_approves_and_the_student_sees(client, site):
    c, meetings = site["course"].id, site["meetings"]
    page = _as(client, site["lecturer"]).get(f"/courses/{c}").get_data(as_text=True)
    assert f"/courses/{c}/meetings" in page
    client.post(f"/courses/{c}/meetings", data=HOURS)
    assert meetings.of_course(c) == []
    page = client.get(f"/courses/{c}/meetings").get_data(as_text=True)
    assert "ממתין לאישור" in page and "10:00–12:00" in page
    assert "ממתין לאישור" in client.get(f"/courses/{c}").get_data(as_text=True)
    assert client.get("/admin/hours").status_code == 403
    client.post("/admin/hours/1/approve")
    assert meetings.of_course(c) == []  # a lecturer can't approve

    page = _as(client, site["admin"]).get("/admin/hours").get_data(as_text=True)
    assert "לוגיקה" in page and "מרצה" in page and "10:00–12:00" in page
    assert "1 מחכים לך" in client.get("/").get_data(as_text=True)
    client.post("/admin/hours/1/approve", data=HOURS | {"edited": "1", "place": "בניין 8"})
    assert [m.place for m in meetings.of_course(c)] == ["בניין 8"]
    assert "אין בקשות" in client.get("/admin/hours").get_data(as_text=True)

    page = _as(client, site["student"]).get(f"/courses/{c}").get_data(as_text=True)
    assert "10:00–12:00" in page and "בניין 8" in page and f"/courses/{c}/meetings" not in page
    page = client.get("/timetable").get_data(as_text=True)
    assert "לוגיקה" in page and "10:00–12:00" in page and "הרצאה" in page and "בניין 8" in page
    assert 'href="/timetable"' in client.get("/").get_data(as_text=True)


def test_a_lecturer_sees_a_refusal_and_can_take_a_request_back(client, site):
    c, meetings = site["course"].id, site["meetings"]
    m = meetings.add_to_course(c, **HOURS)
    _as(client, site["lecturer"])
    client.post(f"/meetings/{m.id}", data=HOURS | {"place": "אחר"})
    client.post(f"/meetings/{m.id}/delete")
    assert meetings.of_course(c) == [m]
    asks = MeetingRequests(connect(client.application.config["DATABASE"]))
    request_id = asks.pending()[0].id
    _as(client, site["student"]).post(f"/meeting-requests/{request_id}/remove")
    assert asks.count() == 1
    _as(client, site["admin"]).post(f"/admin/hours/{request_id}/reject", data={"answer": "החדר תפוס"})
    page = _as(client, site["lecturer"]).get(f"/courses/{c}/meetings").get_data(as_text=True)
    assert "לא אושר" in page and "החדר תפוס" in page
    client.post(f"/meeting-requests/{request_id}/remove")
    assert asks.of_course(c) == []


def test_who_can_change_the_hours(client, site):
    c, meetings = site["course"].id, site["meetings"]
    m = meetings.add_to_course(c, **HOURS)
    for user in ("student", "outsider"):
        _as(client, site[user])
        assert client.get(f"/courses/{c}/meetings").status_code == 302
        client.post(f"/courses/{c}/meetings", data=HOURS)
        client.post(f"/meetings/{m.id}", data=HOURS | {"place": "אחר"})
        client.post(f"/meetings/{m.id}/delete")
        assert meetings.of_course(c) == [m]
    assert MeetingRequests(connect(client.application.config["DATABASE"])).count() == 0
    _as(client, site["admin"])
    client.post(f"/courses/{c}/meetings", data=HOURS | {"weekday": SATURDAY})
    client.post(f"/meetings/{m.id}", data=HOURS | {"place": "בניין 8"})
    assert [(x.weekday, x.place) for x in meetings.of_course(c)] == [(0, "בניין 8"), (6, "בניין 3")]
    for x in meetings.of_course(c):
        client.post(f"/meetings/{x.id}/delete")
    assert meetings.of_course(c) == []


def test_day_week_and_month_pages(client, site):
    site["meetings"].add_to_course(site["course"].id, **HOURS)
    _as(client, site["student"])
    for view, label in (("day", "יום ראשון, 22 בנובמבר"), ("week", "22–28 בנובמבר"), ("month", "נובמבר 2026"), ("list", "לוגיקה")):
        page = client.get(f"/timetable?view={view}&day=2026-11-22").get_data(as_text=True)
        assert label in page and "לוגיקה" in page and "view=month" in page and "view=day" in page
    page = client.get("/timetable?view=year&day=2026-11-22").get_data(as_text=True)
    assert "נובמבר" in page and "view=month&amp;day=2026-11-01" in page
    assert "לוגיקה" in client.get("/timetable?view=list&q=לוגיקה").get_data(as_text=True)
    assert "לא נמצא" in client.get("/timetable?view=list&q=אין כזה").get_data(as_text=True)
    assert client.get("/timetable?view=strange&day=x").status_code == 200


def test_only_the_calendar_itself_comes_when_moving_between_pages(client, site):
    _as(client, site["student"])
    for view in ("day", "week", "month", "year", "list"):
        part = client.get(f"/timetable?view={view}&day=2026-11-22&part=1")
        text = part.get_data(as_text=True)
        assert text.lstrip().startswith("<div") and "<html" not in text and f'data-view="{view}"' in text
        assert "no-store" in part.headers["Cache-Control"]


def test_the_hours_are_there_also_when_nothing_is(client, site):
    for user in ("student", "lecturer", "admin", "outsider"):
        page = _as(client, site[user]).get("/timetable").get_data(as_text=True)
        assert page.count('class="cal-col') == 7 and "23:00" in page


def test_a_student_arranges_their_own_week(client, site):
    c, meetings = site["course"].id, site["meetings"]
    m = meetings.add_to_course(c, **HOURS)
    _as(client, site["student"])
    answer = client.post("/timetable/meetings", data={"title": "חוג שחמט", "on": "2026-11-23", "starts": "18:00",
                                                      "ends": "19:00", "repeat": "week", "view": "day"})
    assert answer.headers["Location"] == "/timetable?view=day&day=2026-11-23"  # to the day it is on
    page = client.get("/timetable").get_data(as_text=True)
    own = next(s.meeting for d in Timetable(connect(client.application.config["DATABASE"]), _NoAssignments())
               .week(site["student"]).days for s in d.slots if s.meeting.is_own)
    assert "חוג שחמט" in page and f"/meetings/{own.id}/delete" in page
    assert f"/meetings/{m.id}/delete" not in page and f"/meetings/{m.id}/hide" in page

    client.post(f"/meetings/{m.id}/hide", data={"hidden": "1"})
    page = client.get("/timetable").get_data(as_text=True)
    assert "קבוצות שהסתרת" in page and "10:00–12:00" in page  # in the list of what is hidden
    client.post(f"/meetings/{m.id}/hide", data={"hidden": "0"})
    assert "קבוצות שהסתרת" not in client.get("/timetable").get_data(as_text=True)

    assert "חוג שחמט" not in _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)
    client.post(f"/meetings/{own.id}/delete")
    assert "חוג שחמט" in _as(client, site["student"]).get("/timetable").get_data(as_text=True)
    client.post(f"/meetings/{own.id}/delete")
    assert "״חוג שחמט״ נמחק" in client.get("/timetable").get_data(as_text=True)
    assert "חוג שחמט" not in client.get("/timetable").get_data(as_text=True)


class _NoAssignments:
    def list(self, _course_id):
        return []

    def my_submissions(self, *_):
        return {}

    def my_zeros(self, *_):
        return set()


def test_an_admin_and_a_lecturer_add_the_hours_of_a_course_from_the_calendar(client, site):
    c, meetings = site["course"].id, site["meetings"]
    hours = {"kind": "lecture", "on": "2026-11-24", "starts": "10:00", "ends": "12:00", "place": "", "view": "week"}  # a Tuesday
    assert f'value="course-{c}"' not in _as(client, site["student"]).get("/timetable").get_data(as_text=True)
    assert client.post(f"/courses/{c}/meetings", json=hours).status_code == 403

    assert f'value="course-{c}"' in _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)
    answer = client.post(f"/courses/{c}/meetings", json=hours).get_json()
    assert answer["ok"] and "מנהל המערכת" in answer["message"] and meetings.of_course(c) == []

    _as(client, site["admin"])
    answer = client.post(f"/courses/{c}/meetings", json=hours).get_json()
    assert answer == {"ok": True, "message": "השעות נוספו. הן מופיעות עכשיו אצל כל מי שבקורס", "url": "/timetable?view=week&day=2026-11-24"}
    m = meetings.of_course(c)[0]
    assert (m.day_name, m.hours, m.repeat) == ("שלישי", "10:00–12:00", "week")
    client.post(f"/meetings/{m.id}", json=hours | {"on": "2026-11-25", "place": "בניין 8"})
    assert [(m.day_name, m.place) for m in meetings.of_course(c)] == [("רביעי", "בניין 8")]


def test_moving_and_changing_without_leaving_the_page(client, site):
    """The calendar's own script sends JSON, and gets what to say and where to go."""
    _as(client, site["student"])
    fields = {"title": "אימון", "on": "2026-11-23", "starts": "18:00", "ends": "19:00", "repeat": "week", "view": "week"}
    answer = client.post("/timetable/meetings", json=fields).get_json()
    assert answer["ok"] and answer["url"] == "/timetable?view=week&day=2026-11-23"
    m = site["meetings"].of_user(site["student"])[0][0]
    wrong = client.post(f"/meetings/{m.id}", json=fields | {"ends": "17:00"})
    assert wrong.status_code == 400 and "שעת הסיום" in wrong.get_json()["error"]
    answer = client.post(f"/meetings/{m.id}/move", json={"was": "2026-11-23", "on": "2026-11-24", "starts": "18:30", "ends": "19:30"})
    assert answer.get_json()["ok"] and "בכל השבועות" in answer.get_json()["message"]
    m = site["meetings"].get(m.id)
    assert (m.day_name, m.hours) == ("שלישי", "18:30–19:30")

    course = site["meetings"].add_to_course(site["course"].id, **HOURS)
    move = {"was": "2026-11-22", "on": "2026-11-23", "starts": "10:00", "ends": "12:00"}
    assert client.post(f"/meetings/{course.id}/move", json=move).status_code == 403
    for user, moved in (("lecturer", m), ("admin", m), ("admin", course)):  # the hours of a course aren't dragged by mistake
        assert _as(client, site[user]).post(f"/meetings/{moved.id}/move", json=move).status_code in (403, 404)
    assert site["meetings"].get(m.id) == m and site["meetings"].get(course.id) == course
    assert _as(client, site["student"]).post(f"/meetings/{m.id}/delete", json={}).get_json()["ok"]
    assert site["meetings"].of_user(site["student"])[0] == [course]


def test_the_last_view_comes_back(client, site):
    phone = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 26_0 like Mac OS X) Mobile/15E148 Safari/604.1"}
    _as(client, site["student"])
    assert 'data-view="week"' in client.get("/timetable").get_data(as_text=True)
    assert 'data-view="day"' in client.get("/timetable", headers=phone).get_data(as_text=True)  # seven days are narrow there
    client.set_cookie("calendar_view", "month")
    for headers in ({}, phone):
        assert 'data-view="month"' in client.get("/timetable", headers=headers).get_data(as_text=True)
    assert 'data-view="day"' in client.get("/timetable?view=day").get_data(as_text=True)


def test_choosing_which_calendars_to_see(client, site):
    c = site["course"].id
    site["meetings"].add_to_course(c, **HOURS)
    _as(client, site["student"])
    assert client.post("/timetable/calendars/settings", json={"calendar": f"course-{c}", "shown": False}).get_json()["ok"]
    page = client.get("/timetable").get_data(as_text=True)
    assert "10:00–12:00" not in page and f'data-calendar="course-{c}" aria-checked="false"' in page
    client.post("/timetable/calendars/settings", json={"calendar": f"course-{c}", "shown": True})
    client.post("/timetable/calendars/settings", json={"calendar": f"course-{c}", "color": "green"})
    page = client.get("/timetable").get_data(as_text=True)
    assert "10:00–12:00" in page and "cal-event is-green" in page
    bad = client.post("/timetable/calendars/settings", json={"calendar": "x", "color": "green"})
    assert bad.status_code == 400 and bad.get_json()["error"]
    assert "cal-event is-green" not in _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)


def test_an_empty_timetable_explains_itself_to_each_role(client, site):
    hint = "עוד אין שעות לקורסים"
    assert hint in _as(client, site["student"]).get("/timetable").get_data(as_text=True)
    assert hint in _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)
    site["meetings"].add_to_course(site["course"].id, **HOURS)
    assert hint not in client.get("/timetable").get_data(as_text=True)
    client.get("/logout")
    with client.session_transaction() as s:
        s.clear()
    assert client.get("/timetable").status_code == 302
