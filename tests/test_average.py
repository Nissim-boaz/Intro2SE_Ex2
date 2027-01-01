"""The final grade of a course, and a student's average over the courses that already have one."""
import sqlite3

import pytest

from moodleplus.db import connect, init_schema
from moodleplus.errors import ValidationError
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.gradebook import ExamService, Gradebook
from moodleplus.services.users import UserService
from tests.conftest import login


def _graded(db, course_id, student, *parts):
    """Exams in a course, each given as (weight, grade). All of them are published."""
    exams = ExamService(db)
    for i, (weight, grade) in enumerate(parts):
        exam = exams.create(course_id, f"מבחן {i + 1}", "exam", weight=str(weight))
        exams.save_grades(exam.id, {student.id: str(grade)})
        exams.set_published(exam.id, True)


def _course(db, student, name, *parts, credits=""):
    """Another course that the student takes, with these grades."""
    course = CourseService(db).create(name, credits=credits)
    EnrollmentService(db).enroll(course.id, student)
    _graded(db, course.id, student, *parts)
    return course


def _average(db, student):
    return Gradebook(db).average(student, EnrollmentService(db).courses_for(student))


# ---------- the final grade of one course ----------
def test_a_grade_is_final_only_when_every_part_of_it_is_published(db, people):
    c, s1 = people["course"].id, people["s1"]
    exams, book = ExamService(db), Gradebook(db)
    quiz = exams.create(c, "בוחן", "quiz", weight="30")
    exam = exams.create(c, "מבחן", "exam", weight="70")
    exams.save_grades(quiz.id, {s1.id: "80"})
    exams.save_grades(exam.id, {s1.id: "90"})
    exams.set_published(quiz.id, True)
    row = book.for_student(c, s1.id)
    assert (row.weighted, row.final) == (80, None)
    exams.set_published(exam.id, True)
    assert book.for_student(c, s1.id).final == 87
    exams.set_published(exam.id, False)  # hidden again, so it isn't final any more
    assert book.for_student(c, s1.id).final is None


def test_a_missing_grade_or_a_part_with_no_weight(db, people):
    c, s1, s2 = people["course"].id, people["s1"], people["s2"]
    _graded(db, c, s1, (100, 75))
    ExamService(db).create(c, "בוחן תרגול", "quiz", weight="0")  # counts for nothing, so nobody waits for it
    assert Gradebook(db).for_student(c, s1.id).final == 75
    assert Gradebook(db).for_student(c, s2.id).final is None  # no grade in the exam


def test_a_course_whose_weights_are_not_complete_has_no_final_grade(db, people):
    c, s1 = people["course"].id, people["s1"]
    _graded(db, c, s1, (40, 100), (50, 100))
    assert Gradebook(db).for_student(c, s1.id).final is None


@pytest.mark.parametrize("third", ["33.3", "33.33"])
def test_three_equal_parts_are_a_whole(db, people, third):
    c, s1 = people["course"].id, people["s1"]
    _graded(db, c, s1, (third, 80), (third, 90), (third, 100))
    assert Gradebook(db).for_student(c, s1.id).final == 90


# ---------- the average ----------
def test_no_average_before_the_first_final_grade(db, people):
    s1 = people["s1"]
    assert _average(db, s1) is None
    _graded(db, people["course"].id, s1, (50, 95))  # half a grade
    assert _average(db, s1) is None


def test_the_average_counts_only_courses_with_a_final_grade(db, people):
    s1 = people["s1"]
    _graded(db, people["course"].id, s1, (50, 20))  # still in the middle
    algebra = _course(db, s1, "אלגברה", (100, 80))
    average = _average(db, s1)
    assert (average.value, average.finals) == (80, {algebra.id: 80})
    logic = _course(db, s1, "לוגיקה", (40, 100), (60, 85))
    average = _average(db, s1)
    assert (average.value, average.finals) == (85.5, {algebra.id: 80, logic.id: 91})
    assert _average(db, people["s2"]) is None  # somebody else's grades don't count


def test_a_failed_course_counts_too(db, people):
    s1 = people["s1"]
    _course(db, s1, "אלגברה", (100, 40))
    _course(db, s1, "לוגיקה", (100, 80))
    assert _average(db, s1).value == 60


def test_credits_decide_how_much_a_course_counts(db, people):
    s1 = people["s1"]
    _course(db, s1, "אלגברה", (100, 90), credits="6")
    _course(db, s1, "לוגיקה", (100, 70), credits="2")
    average = _average(db, s1)
    assert (average.value, average.by_credits) == (85, True)
    # a course with no credits written: nobody can tell how much it counts, so all of them count the same
    _course(db, s1, "ספורט", (100, 100))
    average = _average(db, s1)
    assert (average.value, average.by_credits) == (86.7, False)


def test_a_course_the_student_left_does_not_count(db, people):
    s1 = people["s1"]
    course = _course(db, s1, "אלגברה", (100, 90))
    EnrollmentService(db).unenroll(course.id, s1.id)
    assert _average(db, s1) is None


# ---------- credits of a course ----------
def test_credits_are_checked_and_optional(db):
    courses = CourseService(db)
    c = courses.create("אלגברה", credits="3,5")
    assert c.credits == 3.5 and courses.create("לוגיקה").credits == 0
    assert courses.update(c.id, "אלגברה 1", "", "").credits == 3.5  # not in the form: stays as it was
    assert courses.update(c.id, "אלגברה 1", "", "", credits="").credits == 0
    for bad in ("הרבה", "-1", "200", "nan"):
        with pytest.raises(ValidationError):
            courses.update(c.id, "אלגברה 1", "", "", credits=bad)
        with pytest.raises(ValidationError):
            courses.create("לוגיקה", credits=bad)


def test_a_database_from_before_the_credits_is_upgraded(tmp_path):
    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE courses (id INTEGER PRIMARY KEY, code TEXT NOT NULL DEFAULT '', name TEXT NOT NULL, "
                "description TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL DEFAULT '')")
    old.execute("INSERT INTO courses (name) VALUES ('אלגברה')")
    old.commit()
    old.close()
    conn = connect(path)
    init_schema(conn)
    assert [(c.name, c.credits) for c in CourseService(conn).list()] == [("אלגברה", 0)]
    conn.close()


# ---------- pages ----------
@pytest.fixture
def site(app):
    """A student with one finished course and one in the middle, a student with nothing finished, and their lecturer."""
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    people = {"admin": users.find_by_email("admin@test.ac.il"),
              "lecturer": users.create("l@t.il", "מרצה", "lecturer"),
              "done": users.create("a@t.il", "אביב", "student"), "new": users.create("b@t.il", "בר", "student")}
    people["finished"] = CourseService(conn).create("אלגברה")
    people["running"] = CourseService(conn).create("לוגיקה")
    for c in (people["finished"], people["running"]):
        EnrollmentService(conn).enroll_many(c.id, [people["lecturer"], people["done"], people["new"]])
    _graded(conn, people["finished"].id, people["done"], (100, 88))
    _graded(conn, people["running"].id, people["done"], (50, 55))
    yield people
    conn.close()


def _page(client, user, path="/"):
    login(client, user.id)
    return client.get(path).get_data(as_text=True)


def test_home_page_shows_the_average_only_to_a_student_who_has_one(client, site):
    page = _page(client, site["done"])
    assert "ממוצע ציונים" in page and "קורס אחד" in page
    assert page.count("ציון סופי 88") == 1  # on the tile of the finished course only
    for user in ("new", "lecturer", "admin"):
        page = _page(client, site[user])
        assert "ממוצע ציונים" not in page and "ציון סופי" not in page


def test_the_course_page_says_when_the_grade_is_final(client, site):
    assert "ציון סופי" in _page(client, site["done"], f"/courses/{site['finished'].id}")
    page = _page(client, site["done"], f"/courses/{site['running'].id}")
    assert "ציון משוקלל עד כה" in page and "<strong>ציון סופי</strong>" not in page


def test_an_admin_writes_the_credits_of_a_course(client, site):
    login(client, site["admin"].id)
    cid = site["finished"].id
    client.post(f"/admin/courses/{cid}/edit", data={"name": "אלגברה", "code": "", "description": "", "credits": "4.5"})
    page = client.get(f"/admin/courses/{cid}").get_data(as_text=True)
    assert 'name="credits"' in page and 'value="4.5"' in page
    client.post("/admin/courses", data={"name": "ספורט", "code": "", "credits": "1"})
    conn = connect(client.application.config["DATABASE"])
    assert {c.name: c.credits for c in CourseService(conn).list()} == {"אלגברה": 4.5, "לוגיקה": 0, "ספורט": 1}
    conn.close()
