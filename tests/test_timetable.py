"""The fixed hours of the courses, what lecturers ask to change in them, and the personal day, week and month that are
built from them."""
import io
from datetime import date, datetime

import pytest
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.errors import Forbidden, NotFound, ValidationError
from moodleplus.services.assignments import AssignmentService
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.gradebook import ExamService
from moodleplus.services.meeting_requests import MeetingRequests
from moodleplus.services.timetable import Meetings, Timetable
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
    meetings.update(m.id, kind="lab", weekday=MONDAY, starts="08:30", ends="10:00", place="מעבדה 2")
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
        meetings.update(m.id, **fields)
    assert meetings.of_course(people["course"].id) == [m]


# ---------- what a user adds ----------
def test_what_a_user_adds_is_only_theirs(meetings, table, people):
    s1, s2, admin = people["s1"], people["s2"], people["admin"]
    m = meetings.add_own(s1, " אימון ", MONDAY, "18:00", "19:30", "הספורטק")
    assert _names(table.week(s1)) == {"שני": ["אימון 18:00-19:30"]}
    assert _names(table.week(s2)) == {} and _names(table.week(admin)) == {}
    assert meetings.editable(m.id, s1) == m
    for other in (s2, people["lecturer"], admin):
        with pytest.raises(NotFound):  # not "forbidden": nobody has to know that it exists
            meetings.editable(m.id, other)
    with pytest.raises(ValidationError):
        meetings.add_own(s1, "  ", MONDAY, "18:00", "19:30", "")
    meetings.update(m.id, title="ריצה", weekday=MONDAY, starts="18:00", ends="19:00", place="")
    assert _names(table.week(s1)) == {"שני": ["ריצה 18:00-19:00"]}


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
    own = meetings.add_own(people["s1"], "אימון", MONDAY, "18:00", "19:30", "")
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
    own = meetings.add_own(people["s1"], "אימון", MONDAY, "18:00", "19:30", "")
    with pytest.raises(NotFound):  # your own thing is deleted, not hidden
        meetings.set_hidden(people["s1"], own.id, True)


# ---------- the week ----------
def test_a_week_starts_on_sunday_and_can_be_moved(table, people):
    week = table.week(people["s1"])
    assert [d.date for d in week.days] == [date(2026, 11, n) for n in range(22, 29)]
    assert [d.name for d in week.days if d.is_today] == ["רביעי"]
    assert (week.is_current, week.previous, week.next) == (True, "2026-11-15", "2026-11-29")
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
    meetings.add_own(s1, "אימון", SATURDAY, "18:00", "19:30", "")
    meetings.add_own(s1, "עבודה", FRIDAY, "08:00", "12:00", "")
    asg.create(people["course"].id, "מטלה", "", "2026-11-28T23:59")
    page = table.day(s1, "2026-11-28")
    assert _names(page) == {"שבת": ["אימון 18:00-19:30"]} and len(page.days) == 1
    assert [x.assignment.title for x in page.days[0].dues] == ["מטלה"]
    assert (page.label, page.previous, page.next) == ("יום שבת, 28 בנובמבר", "2026-11-27", "2026-11-29")
    assert not page.is_current and table.day(s1).is_current and table.day(s1).label == "יום רביעי, 25 בנובמבר"
    assert table.day(s1).is_empty and table.day(s1, "2027-01-03").label == "יום ראשון, 3 בינואר 2027"


def test_a_month_is_made_of_whole_weeks(meetings, table, asg, people):
    s1 = people["s1"]
    meetings.add_own(s1, "אימון", MONDAY, "18:00", "19:30", "")
    asg.create(people["course"].id, "מטלה", "", "2026-11-28T23:59")
    page = table.month(s1, "2026-11-17")
    assert [len(w) for w in page.weeks] == [7] * 5
    assert page.days[0].date == date(2026, 11, 1) and page.days[-1].date == date(2026, 12, 5)
    assert [d.date.day for d in page.days if d.slots and d.date.month == 11] == [2, 9, 16, 23, 30]
    assert [d.date.day for d in page.days if d.dues] == [28]
    assert (page.label, page.previous, page.next) == ("נובמבר 2026", "2026-10-01", "2026-12-01")
    assert page.is_current and not table.month(s1, page.next).is_current
    assert table.month(s1, "2026-12-31").next == "2027-01-01" and table.month(s1, "2027-02-01").first == date(2027, 2, 1)


def test_the_hours_on_the_side_fit_what_is_in_the_week(meetings, table, people):
    s1 = people["s1"]
    assert table.week(s1).hours == list(range(8, 16))  # an ordinary day when there is nothing
    early = meetings.add_own(s1, "ריצה", MONDAY, "06:45", "07:30", "")
    late = meetings.add_own(s1, "מקהלה", TUESDAY, "20:00", "21:15", "")
    week = table.week(s1)
    assert week.hours == list(range(6, 22))
    slots = {s.meeting.id: s for d in week.days for s in d.slots}
    assert (slots[early.id].top, slots[early.id].length) == (45, 45)
    assert (slots[late.id].top, slots[late.id].length) == (14 * 60, 75)


def test_things_at_the_same_time_stand_side_by_side(meetings, table, people):
    s1 = people["s1"]
    for title, starts, ends in (("א", "10:00", "12:00"), ("ב", "11:00", "13:00"), ("ג", "12:00", "14:00"),
                                ("ד", "14:00", "15:00")):
        meetings.add_own(s1, title, SUNDAY, starts, ends, "")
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
    meetings.add_own(people["outsider"], "אימון", MONDAY, "18:00", "19:30", "")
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
    for view, label in (("day", "יום ראשון, 22 בנובמבר"), ("week", "22–28 בנובמבר"), ("month", "נובמבר 2026")):
        page = client.get(f"/timetable?view={view}&day=2026-11-22").get_data(as_text=True)
        assert label in page and "לוגיקה" in page and "view=month" in page and "view=day" in page
    assert client.get("/timetable?view=strange&day=x").status_code == 200


def test_a_student_arranges_their_own_week(client, site):
    c, meetings = site["course"].id, site["meetings"]
    m = meetings.add_to_course(c, **HOURS)
    _as(client, site["student"])
    answer = client.post("/timetable/meetings", data={"title": "חוג שחמט", "weekday": MONDAY, "starts": "18:00",
                                                      "ends": "19:00", "place": "", "view": "day", "day": "2026-11-23"})
    assert answer.headers["Location"] == "/timetable?view=day&day=2026-11-23"  # back to the same page
    page = client.get("/timetable").get_data(as_text=True)
    own = next(s.meeting for d in Timetable(connect(client.application.config["DATABASE"]), _NoAssignments())
               .week(site["student"]).days for s in d.slots if s.meeting.is_own)
    assert "חוג שחמט" in page and f"/meetings/{own.id}/delete" in page
    assert f"/meetings/{m.id}/delete" not in page and f"/meetings/{m.id}/hide" in page

    client.post(f"/meetings/{m.id}/hide", data={"hidden": "1"})
    page = client.get("/timetable").get_data(as_text=True)
    assert "מוסתר" in page and "10:00–12:00" in page  # in the list of what is hidden
    client.post(f"/meetings/{m.id}/hide", data={"hidden": "0"})
    assert "מוסתר" not in client.get("/timetable").get_data(as_text=True)

    assert "חוג שחמט" not in _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)
    client.post(f"/meetings/{own.id}/delete")
    assert "חוג שחמט" in _as(client, site["student"]).get("/timetable").get_data(as_text=True)
    client.post(f"/meetings/{own.id}/delete")
    assert "חוג שחמט" not in client.get("/timetable").get_data(as_text=True)


class _NoAssignments:
    def list(self, _course_id):
        return []

    def my_submissions(self, *_):
        return {}

    def my_zeros(self, *_):
        return set()


def test_an_empty_timetable_explains_itself_to_each_role(client, site):
    assert "כשיתווספו שעות" in _as(client, site["student"]).get("/timetable").get_data(as_text=True)
    page = _as(client, site["lecturer"]).get("/timetable").get_data(as_text=True)
    assert f"/courses/{site['course'].id}/meetings" in page
    client.get("/logout")
    with client.session_transaction() as s:
        s.clear()
    assert client.get("/timetable").status_code == 302
