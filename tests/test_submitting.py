"""Handing in work: a file, a GitHub link (typed, or inside the document), and work of two students together."""
import io

import pytest
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.errors import ValidationError
from moodleplus.services.assignments import AssignmentService
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.github import GitHub
from moodleplus.services.submitting import SubmittingService
from moodleplus.services.users import UserService
from moodleplus.services.work_history import Commit
from tests.conftest import login
from tests.test_assignments import DUE, DUE_TS, Clock
from tests.test_github import SHA, FakeWeb, archive
from tests.test_projects import zipped

SHOP = "https://github.com/dana/shop"
ISSUES = "https://api.github.com/repos/dana/shop/issues?state=all&per_page=100"


def upload(name, data=b"x"):
    return FileStorage(io.BytesIO(data), name)


def word(text) -> bytes:
    """A Word file with this text."""
    return zipped({"word/document.xml": f"<w:document><w:p><w:t>{text}</w:t></w:p></w:document>"})


@pytest.fixture
def world(db, people, tmp_path):
    """The service that students hand work in to, an assignment for pairs, and three students."""
    clock = Clock(DUE_TS - 3600)
    asg = AssignmentService(db, FileStore(str(tmp_path / "files")), clock=clock)
    third = UserService(db).create("s3@test.ac.il", "סטודנט שלוש", "student")
    EnrollmentService(db).enroll(people["course"].id, third)
    web = FakeWeb({f"{SHOP}/archive/HEAD.zip": archive({"app.py": "v1"})})
    a = asg.create(people["course"].id, "מטלה", "", DUE, allow_pairs=True, allow_github=True)
    return SubmittingService(asg, GitHub(web)), asg, a, web, (people["s1"], people["s2"], third)


# ---------- GitHub ----------
def test_a_typed_link_saves_the_version_of_now(world):
    desk, asg, a, web, (dana, *_) = world
    sub, notes = desk.submit(a.id, dana, link=SHOP)
    assert notes == [] and sub.file_name == "" and sub.link == SHOP
    [repo] = sub.repos
    assert (repo.name, repo.commit) == ("dana/shop", SHA)
    assert asg.files.path(sub.code_path).read_bytes() == archive({"app.py": "v1"})
    # the student changes the project, and the submission stays as it was until they submit again
    web.pages[f"{SHOP}/archive/HEAD.zip"] = archive({"app.py": "v2"}, "c" * 40)
    assert asg.submission_of(a.id, dana.id).repos[0].commit == SHA
    again, _ = desk.submit(a.id, dana, link=SHOP)
    assert again.id == sub.id and again.repos[0].commit == "c" * 40
    assert not asg.files.path(sub.code_path).exists()


def test_a_bad_link_changes_nothing(world):
    desk, asg, a, _, (dana, *_) = world
    first, _ = desk.submit(a.id, dana, "a.pdf", upload("a.pdf"))
    for link in ("https://gitlab.com/dana/shop", "shop", "https://github.com/dana/private"):
        with pytest.raises(ValidationError):
            desk.submit(a.id, dana, "b.pdf", upload("b.pdf"), link=link)
    assert asg.submission_of(a.id, dana.id) == first
    with pytest.raises(ValidationError):
        desk.submit(a.id, dana, link=" ".join(f"https://github.com/dana/p{i}" for i in range(4)))


def test_an_assignment_without_code_takes_only_a_file(world, people):
    desk, asg, _, web, (dana, *_) = world
    summary = asg.create(people["course"].id, "סיכום מאמר", "", DUE)
    with pytest.raises(ValidationError) as with_link:
        desk.submit(summary.id, dana, "s.pdf", upload("s.pdf"), link=SHOP)
    assert "רק קובץ" in with_link.value.message and asg.submission_of(summary.id, dana.id) is None
    with pytest.raises(ValidationError) as empty:
        desk.submit(summary.id, dana)
    sub, notes = desk.submit(summary.id, dana, "s.docx", upload("s.docx", word(f"המאמר נמצא כאן {SHOP}")))
    assert sub.file_name == "s.docx" and sub.repos == () and notes == [] and web.asked == []  # a link in the text is only a link
    with pytest.raises(ValidationError) as same:
        desk.submit(summary.id, dana)
    assert "קישור" not in empty.value.message + same.value.message


def test_the_link_inside_a_word_file_is_found(world):
    desk, asg, a, _, (dana, *_) = world
    data = word(f"דנה כהן ויואב לוי {SHOP}.git")
    sub, notes = desk.submit(a.id, dana, "ex2.docx", upload("ex2.docx", data))
    assert sub.repos[0].name == "dana/shop" and sub.file_name == "ex2.docx" and sub.link == ""
    assert notes == []
    assert asg.files.path(sub.file_path).read_bytes() == data  # the file itself is saved too


def test_a_link_in_the_file_that_does_not_open_does_not_lose_the_file(world):
    desk, _, a, _, (dana, *_) = world
    sub, notes = desk.submit(a.id, dana, "ex2.docx", upload("ex2.docx", word("https://github.com/dana/private")))
    assert sub.file_name == "ex2.docx" and sub.repos == ()
    assert "ציבורי" in notes[0]


def test_which_links_in_a_long_report_are_the_students_own(world):
    desk, _, a, web, (dana, *_) = world
    web.pages["https://github.com/dana/api/archive/HEAD.zip"] = archive({"main.py": "y"}, "b" * 40, "api-b/")
    words = "דוח על הפרויקט שלנו " * 200
    sub, _ = desk.submit(a.id, dana, "r.docx", upload("r.docx", word(f"{words} {SHOP} https://github.com/dana/api")))
    assert [r.name for r in sub.repos] == ["dana/shop", "dana/api"]  # the same owner: a project in two parts
    sub, notes = desk.submit(a.id, dana, "r.docx", upload("r.docx", word(f"{words} {SHOP} https://github.com/pallets/flask")))
    assert sub.repos == () and "כמה קישורים" in notes[0]  # one of them is a library, and the student knows which


def test_the_lecturers_own_link_is_not_the_students_work(world, people):
    desk, asg, _, _, (dana, *_) = world
    a = asg.create(people["course"].id, "מטלה 2", f"קוד ההתחלה: {SHOP}", DUE)
    sub, notes = desk.submit(a.id, dana, "r.docx", upload("r.docx", word(f"התחלנו מ {SHOP}")))
    assert sub.repos == () and notes == []


def test_what_is_not_replaced_stays(world):
    desk, asg, a, web, (dana, *_) = world
    first, _ = desk.submit(a.id, dana, "report.pdf", upload("report.pdf", b"one"), link=SHOP)
    web.pages[f"{SHOP}/archive/HEAD.zip"] = archive({"app.py": "v2"}, "c" * 40)
    second, _ = desk.submit(a.id, dana, link=SHOP)  # only the code is newer
    assert second.file_name == "report.pdf" and second.repos[0].commit == "c" * 40
    assert asg.files.path(second.file_path).read_bytes() == b"one"
    third, _ = desk.submit(a.id, dana, link=SHOP, remove_file=True)
    assert third.file_name == "" and third.repos and not asg.files.path(second.file_path).exists()
    with pytest.raises(ValidationError):
        desk.submit(a.id, dana, link="", remove_file=True)  # nothing would be left


def test_submitting_again_with_nothing_new_is_a_mistake(world):
    desk, _, a, _, (dana, *_) = world
    with pytest.raises(ValidationError):
        desk.submit(a.id, dana)
    desk.submit(a.id, dana, "a.pdf", upload("a.pdf"))
    with pytest.raises(ValidationError):
        desk.submit(a.id, dana)


# ---------- pairs ----------
def test_one_submission_for_two(world):
    desk, asg, a, _, (dana, yoav, _) = world
    sub, _ = desk.submit(a.id, dana, "ex.pdf", upload("ex.pdf"), partner_id=yoav.id)
    other = asg.submission_of(a.id, yoav.id)
    assert sub.partner_name == yoav.name and other.partner_name == dana.name
    assert other.file_path == sub.file_path and other.submitted_at == sub.submitted_at
    # the partner hands in a newer version, for both
    newer, _ = desk.submit(a.id, yoav, "ex2.pdf", upload("ex2.pdf"), partner_id=dana.id)
    mine = asg.submission_of(a.id, dana.id)
    assert mine.file_name == "ex2.pdf" and mine.file_path == newer.file_path
    assert not asg.files.path(sub.file_path).exists() and asg.files.path(newer.file_path).exists()


def test_leaving_a_pair_does_not_take_the_work_from_the_partner(world):
    desk, asg, a, _, (dana, yoav, _) = world
    together, _ = desk.submit(a.id, dana, "ex.pdf", upload("ex.pdf"), partner_id=yoav.id)
    alone, _ = desk.submit(a.id, dana, "mine.pdf", upload("mine.pdf"))
    other = asg.submission_of(a.id, yoav.id)
    assert alone.partner_name == "" and other.partner_name == "" and other.file_name == "ex.pdf"
    assert asg.files.path(other.file_path).exists() and other.file_path == together.file_path


def test_nobody_can_replace_the_work_of_someone_who_already_submitted(world):
    desk, asg, a, _, (dana, yoav, third) = world
    desk.submit(a.id, yoav, "yoav.pdf", upload("yoav.pdf"))
    sub, notes = desk.submit(a.id, dana, "dana.pdf", upload("dana.pdf"), partner_id=yoav.id)
    assert sub.partner_name == "" and yoav.name in notes[0]  # saved only for the one who submitted
    assert asg.submission_of(a.id, yoav.id).file_name == "yoav.pdf"
    # once the partner chooses back, it is the work of both
    joined, notes = desk.submit(a.id, yoav, "both.pdf", upload("both.pdf"), partner_id=dana.id)
    assert joined.partner_name == dana.name and notes == []
    assert asg.submission_of(a.id, dana.id).file_name == "both.pdf"
    # and a third student can't join a pair
    sub, notes = desk.submit(a.id, third, "x.pdf", upload("x.pdf"), partner_id=dana.id)
    assert sub.partner_name == "" and notes and asg.submission_of(a.id, dana.id).partner_name == yoav.name


def test_who_can_be_a_partner(world, people):
    desk, asg, a, _, (dana, yoav, third) = world
    assert {u.id for u in asg.possible_partners(a, dana.id)} == {yoav.id, third.id}
    for wrong in (dana.id, people["outsider"].id, people["lecturer"].id, 999):
        with pytest.raises(ValidationError):
            desk.submit(a.id, dana, "x.pdf", upload("x.pdf"), partner_id=wrong)
    alone = asg.create(people["course"].id, "לבד", "", DUE)
    assert asg.possible_partners(alone, dana.id) == []
    with pytest.raises(ValidationError):
        desk.submit(alone.id, dana, "x.pdf", upload("x.pdf"), partner_id=yoav.id)


def test_a_grade_goes_to_both_unless_the_lecturer_separates(world):
    desk, asg, a, _, (dana, yoav, _) = world
    sub, _ = desk.submit(a.id, dana, "ex.pdf", upload("ex.pdf"), partner_id=yoav.id)
    asg.grade(sub.id, "90", "יפה", with_partner=True)
    other = asg.submission_of(a.id, yoav.id)
    assert (other.grade, other.feedback) == (90, "יפה")
    asg.grade(sub.id, "70", "לא הכיר את הקוד")
    assert asg.submission_of(a.id, yoav.id).grade == 90 and asg.get_submission(sub.id).grade == 70
    # an appeal is personal, and the new grade can go to both
    asg.set_grades_published(a.id, True)
    asg.appeal(sub.id, dana, "הסברתי את הקוד")
    asg.resolve_appeal(sub.id, True, "צודק", "95", with_partner=True)
    other = asg.submission_of(a.id, yoav.id)
    assert other.grade == 95 and other.appeal_status == ""


def test_a_zero_for_not_submitting_is_cancelled_for_both(world):
    desk, asg, a, _, (dana, yoav, _) = world
    asg.clock.t = DUE_TS + 60
    asg.zero_all_missing(a.id)
    desk.submit(a.id, dana, "late.pdf", upload("late.pdf"), partner_id=yoav.id)
    assert asg.zeros(a.id).isdisjoint({dana.id, yoav.id}) and asg.submission_of(a.id, yoav.id).late


def test_deleting_the_assignment_deletes_the_code_too(world):
    desk, asg, a, _, (dana, yoav, _) = world
    sub, _ = desk.submit(a.id, dana, "r.pdf", upload("r.pdf"), link=SHOP, partner_id=yoav.id)
    asg.delete(a.id)
    assert not asg.files.path(sub.file_path).exists() and not asg.files.path(sub.code_path).exists()


# ---------- how the project was built ----------
def test_the_history_of_the_project_is_saved_with_the_submission(world, monkeypatch):
    desk, asg, a, web, (dana, yoav, _) = world
    built = [Commit(DUE_TS - 86400, ("dana",), "First version")]
    monkeypatch.setattr("moodleplus.services.github.read_commits", lambda *_: (tuple(built), False) if built else None)
    sub, _ = desk.submit(a.id, dana, link=SHOP, partner_id=yoav.id)
    assert [c.text for c in sub.history[0].commits] == ["First version"] and asg.submission_of(a.id, yoav.id).history == sub.history
    built.clear()  # GitHub doesn't answer: the work is submitted anyway
    sub, notes = desk.submit(a.id, dana, link=SHOP, partner_id=yoav.id)
    assert notes == [] and sub.repos and not sub.history[0].commits and not desk.read_history(sub.id).history[0].commits
    built.append(Commit(DUE_TS - 60, ("dana",), "Second version"))  # the lecturer asks again, and it is saved for both
    desk.read_history(sub.id)
    assert [asg.submission_of(a.id, s.id).history[0].commits[0].text for s in (dana, yoav)] == ["Second version"] * 2
    web.pages[ISSUES] = b"[]"
    assert desk.read_history(sub.id).history[0].complete
    built.clear()
    del web.pages[ISSUES]
    assert desk.read_history(sub.id).history[0].complete  # GitHub doesn't answer, and what is known isn't lost
    sub, _ = desk.submit(a.id, dana, "a.pdf", upload("a.pdf"), partner_id=yoav.id)
    assert sub.repos == sub.history == ()  # other work, so the old history isn't about it


# ---------- the pages ----------
def test_the_lecturer_chooses_if_code_from_github_can_be_submitted(app, client):
    conn = connect(app.config["DATABASE"])
    lect = UserService(conn).create("l@test.ac.il", "מרצה", "lecturer")
    dana = UserService(conn).create("d@test.ac.il", "דנה כהן", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, dana])

    def page_of(user):
        login(client, user.id)
        return client.get("/assignments/1").get_data(as_text=True)

    login(client, lect.id)
    assert 'name="allow_github"' in client.get(f"/courses/{course.id}").get_data(as_text=True)  # in the form of a new assignment
    form = {"title": "סיכום מאמר", "due": DUE}
    client.post(f"/courses/{course.id}/assignments", data=form)
    page = page_of(dana)
    assert 'name="file"' in page and "GitHub" not in page and 'name="link"' not in page
    assert 'name="allow_github" value="1">' in page_of(lect)
    client.post("/assignments/1/edit", data=form | {"allow_github": "1"})  # it can also be turned on later
    assert 'name="allow_github" value="1" checked>' in page_of(lect)
    assert 'name="link"' in page_of(dana)
    conn.close()


def test_the_pages_of_a_pair(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    lect = users.create("l@test.ac.il", "מרצה", "lecturer")
    dana, yoav, noa = [users.create(f"p{i}@test.ac.il", n, "student") for i, n in enumerate(("דנה כהן", "יואב לוי", "נועה בר"))]
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, dana, yoav, noa])
    app.extensions["github"] = GitHub(FakeWeb({f"{SHOP}/archive/HEAD.zip": archive({"app.py": "print(1)\nprint(2)"})}))

    login(client, lect.id)
    client.post(f"/courses/{course.id}/assignments", data={"title": "פרויקט", "due": DUE, "allow_pairs": "1", "allow_github": "1"})
    login(client, dana.id)
    page = client.get("/assignments/1").get_data(as_text=True)
    assert "קישור ל־GitHub" in page and f'<option value="{yoav.id}"' in page and "יואב לוי" in page
    # a mistake in the link: what was typed is still there, to fix and send again
    wrong = {"link": f"{SHOP}-old", "partner": str(yoav.id)}
    page = client.post("/assignments/1/submit", data=wrong, follow_redirects=True).get_data(as_text=True)
    assert f'value="{SHOP}-old"' in page and f'<option value="{yoav.id}" selected' in page and "עוד לא הגשת" in page
    client.post("/assignments/1/submit", data={"link": SHOP, "partner": str(yoav.id)}, content_type="multipart/form-data")
    page = client.get("/assignments/1").get_data(as_text=True)
    assert "עם יואב לוי" in page and "הקוד שהוגש" in page

    login(client, yoav.id)  # the partner sees the same submission and the saved code
    page = client.get("/assignments/1").get_data(as_text=True)
    mine = conn.execute("SELECT id FROM submissions WHERE student_id = ?", (yoav.id,)).fetchone()[0]
    # one way to the code: the copy that will be checked. The link to GitHub is on that page
    assert "עם דנה כהן" in page and f"/submissions/{mine}/code" in page and "github.com/dana/shop/tree" not in page
    assert "שמר עותק של <bdi>shop</bdi>" in page and "עם כל מה שעודכן בו עד" in page
    assert f"/tree/{SHA}" in client.get(f"/submissions/{mine}/code").get_data(as_text=True)
    code = client.get(f"/submissions/{mine}/code?file=app.py").get_data(as_text=True)
    assert 'id="L2"' in code and "print(2)" in code
    assert client.get(f"/submissions/{mine}/code.zip").data == archive({"app.py": "print(1)\nprint(2)"})

    login(client, noa.id)  # another student sees nothing
    assert client.get(f"/submissions/{mine}/code").status_code != 200
    assert client.get(f"/submissions/{mine}/code.zip").status_code != 200
    assert "דנה כהן" not in client.get("/assignments/1").get_data(as_text=True).split("submit-form")[0]

    login(client, lect.id)
    page = client.get("/assignments/1").get_data(as_text=True)
    assert "עם יואב לוי" in page and f"/submissions/{mine}/code" in page
    client.post(f"/submissions/{mine}/grade", data={"grade": "91", "with_partner": "1"})
    assert [r[0] for r in conn.execute("SELECT grade FROM submissions ORDER BY id")] == [91, 91]
    client.post(f"/submissions/{mine}/grade", data={"grade": "80"})
    assert sorted(r[0] for r in conn.execute("SELECT grade FROM submissions")) == [80, 91]
    conn.close()
