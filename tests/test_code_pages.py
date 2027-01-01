"""Reading a submission on the site: which files are shown, one file with line numbers, and the AI's notes in place."""
import io

import pytest
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.services.ai_grading import AIGradingService
from moodleplus.services.assignments import Code
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.github import GitHub, Repo
from moodleplus.services.submitted_files import SubmittedFiles
from moodleplus.services.users import UserService
from moodleplus.services.work_history import Commit, Issue, WorkHistory
from tests.conftest import login
from tests.test_ai_review import SERVER, Model, off
from tests.test_assignments import DUE
from tests.test_projects import PNG, pdf, zipped


def saved(tmp_path, name, data):
    (tmp_path / name).write_bytes(data)
    return name, tmp_path / name


def test_the_submitted_file_and_the_code_are_one_list(tmp_path):
    code = zipped({"shop-a/src/b10.py": "x", "shop-a/src/b2.py": "y", "shop-a/README.md": "# Shop", "shop-a/app.py": "z",
                   "shop-a/node_modules/lib.js": "l"})
    files = SubmittedFiles([saved(tmp_path, "report.docx", b"PK"), saved(tmp_path, "code.zip", code)])
    assert files.names == ["src/b2.py", "src/b10.py", "app.py", "README.md", "report.docx"]  # folders first, as on GitHub
    assert files.read("src/b2.py") == b"y" and files.read("report.docx") == b"PK"
    assert files.read("node_modules/lib.js") is None and files.read("../secret") is None
    assert files.first == "README.md"


def test_a_single_file_and_a_broken_zip(tmp_path):
    files = SubmittedFiles([saved(tmp_path, "hw.py", b"print(1)")])
    assert files.names == ["hw.py"] and files.first == "hw.py" and files.read("hw.py") == b"print(1)"
    files = SubmittedFiles([saved(tmp_path, "broken.zip", b"PK nothing")])
    assert files.names == ["broken.zip"] and files.read("broken.zip") == b"PK nothing"


def test_a_file_that_is_too_big_is_not_opened_and_never_cut(tmp_path, monkeypatch):
    monkeypatch.setattr("moodleplus.services.submitted_files.MOST_BYTES", 5)
    files = SubmittedFiles([saved(tmp_path, "cover.txt", b"123456"), saved(tmp_path, "code.zip", zipped({"a.bin": b"123456", "b.py": "12345"}))])
    assert files.read("cover.txt") is None and files.read("a.bin") is None and files.read("b.py") == b"12345"


@pytest.fixture
def site(app, client):
    """A course with a lecturer and two students, and one submission of a project, with code from GitHub."""
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    lect = users.create("l@test.ac.il", "מרצה", "lecturer")
    dana, noa = users.create("d@test.ac.il", "דנה כהן", "student"), users.create("n@test.ac.il", "נועה בר", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, dana, noa])
    ai = AIGradingService(conn, FileStore(app.config["UPLOAD_DIR"]))
    a = ai.assignments.create(course.id, "שרת", "", DUE)
    data = zipped({"src/server.py": SERVER, "page.html": "<script>alert(1)</script>", "docs/report.pdf": pdf(), "docs/a.png": PNG,
                   "docs/plan.docx": b"PK", "big.bin": b"\x00" * 50})
    code = Code("https://github.com/dana/shop", (Repo("dana/shop", "a" * 40, 1_790_000_000.0),), data)
    sub = ai.assignments.submit(a.id, dana, "cover.txt", FileStorage(io.BytesIO("דנה כהן".encode()), "cover.txt"), code=code)
    yield client, conn, ai, a, sub, lect, dana, noa
    conn.close()


def test_a_file_is_shown_with_line_numbers_and_is_never_run(site):
    client, _, _, _, sub, _, dana, noa = site
    login(client, dana.id)
    page = client.get(f"/submissions/{sub.id}/code?file=src/server.py").get_data(as_text=True)
    assert 'id="L4"' in page and "conn.recv(1024)" in page and "cover.txt" in page and f"/tree/{'a' * 40}" in page
    html = client.get(f"/submissions/{sub.id}/code?file=page.html")
    assert "&lt;script&gt;alert(1)" in html.get_data(as_text=True) and "<script>alert(1)" not in html.get_data(as_text=True)
    # a report and a picture open in the browser, and what can't be shown is downloaded
    report = client.get(f"/submissions/{sub.id}/code?file=docs/report.pdf")
    assert report.mimetype == "application/pdf" and "attachment" not in report.headers.get("Content-Disposition", "")
    assert client.get(f"/submissions/{sub.id}/code?file=docs/a.png").data == PNG
    assert "attachment" in client.get(f"/submissions/{sub.id}/code?file=docs/plan.docx").headers["Content-Disposition"]
    assert client.get(f"/submissions/{sub.id}/code?file=nothing.py").status_code == 302  # with a message, back to the list
    login(client, noa.id)
    for address in ("code", "code?file=src/server.py", "code.zip", "file"):
        assert client.get(f"/submissions/{sub.id}/{address}").status_code == 302


def test_a_very_long_file_is_shown_only_in_part(site, monkeypatch):
    client, _, _, _, sub, _, dana, _ = site
    login(client, dana.id)
    address = f"/submissions/{sub.id}/code?file=src/server.py"
    assert "מוצגת כאן רק ההתחלה" not in client.get(address).get_data(as_text=True)
    monkeypatch.setattr("moodleplus.blueprints.assignments.MOST_TEXT", 40)  # characters: one line can be very long too
    page = client.get(address).get_data(as_text=True)
    assert "מוצגת כאן רק ההתחלה" in page and "conn.recv(1024)" not in page


def test_the_ais_notes_are_next_to_the_lines_and_only_for_the_lecturer(site):
    client, _, ai, a, sub, lect, dana, _ = site
    model = Model(deductions=[{**off(20, file="server.py", quote="def main():"), "reason": "הפונקציה ארוכה מדי"}])
    ai.run(a.id, ai.request(a.id), model)
    login(client, lect.id)
    page = client.get(f"/assignments/{a.id}").get_data(as_text=True)
    assert f"/submissions/{sub.id}/code?file=src/server.py#L7" in page
    assert '<bdi dir="ltr">src/server.py</bdi>, שורה 7' in page  # in Hebrew order, whatever the name begins with
    page = client.get(f"/submissions/{sub.id}/code?file=src/server.py").get_data(as_text=True)
    assert page.index('id="L7"') < page.index("הפונקציה ארוכה מדי") < page.index('id="L8"')
    login(client, dana.id)
    assert "הפונקציה ארוכה מדי" not in client.get(f"/submissions/{sub.id}/code?file=src/server.py").get_data(as_text=True)


def test_only_the_lecturer_sees_how_the_project_was_built(site, monkeypatch):
    client, _, ai, a, sub, lect, dana, _ = site
    work = WorkHistory("shop", (Commit(1_790_000_000.0, ("dana",), "Fix <b>login</b>", 300), Commit(1_789_000_000.0, ("yoav", "dana"), "First version", 1200)),
                       issues=(Issue(7, "Login fails", 1_789_500_000.0, True),), knows_issues=True)
    monkeypatch.setattr(GitHub, "history", lambda *_: work)
    code, again = f"/submissions/{sub.id}/code", f"/submissions/{sub.id}/history"
    login(client, dana.id)
    client.post(again)
    assert ai.assignments.get_submission(sub.id).history == ()  # a student can't ask for it

    login(client, lect.id)
    page = client.get(code).get_data(as_text=True)
    assert "איך נבנה הפרויקט" in page and "קרא מ־GitHub" in page  # from before this was saved
    assert f"{code}#work" in client.get(f"/assignments/{a.id}").get_data(as_text=True)
    page = client.post(again, follow_redirects=True).get_data(as_text=True)
    assert "קרא מ־GitHub" not in page and "Fix &lt;b&gt;login&lt;/b&gt;" in page and "Login fails" in page and "yoav" in page
    assert "יש כאן commits מ־2 חשבונות, וההגשה היא של סטודנט אחד" in page
    assert "1,200 שורות" in page and "60%" in page and "40%" in page and "80% מהשורות עלו ב־commit אחד" in page
    page = client.get(f"/assignments/{a.id}").get_data(as_text=True)
    assert "2 commits" in page and "יש כאן commits מ־2 חשבונות" in page and f"{code}#work" in page

    ai.assignments.update(a.id, "שרת", "", DUE, allow_github=True)  # so the student's page has the field for a link
    login(client, dana.id)
    for address in (code, f"/assignments/{a.id}", "/privacy"):  # the students aren't told that the lecturer sees it
        page = client.get(address).get_data(as_text=True)
        assert "איך נבנה הפרויקט" not in page and "First version" not in page
        assert "commits" not in page and "issues" not in page and "pull requests" not in page
    assert 'name="link"' in client.get(f"/assignments/{a.id}").get_data(as_text=True)


def test_the_buttons_of_the_ai_panel_fit_what_is_left_to_do(site):
    client, _, ai, a, _, lect, _, noa = site
    login(client, lect.id)

    def buttons():
        page = client.get(f"/assignments/{a.id}").get_data(as_text=True)
        return [text for text in ("בדוק את כל ההגשות עם AI", "בדוק את ההגשות שעוד לא נבדקו", "בדוק מחדש את כולן") if text in page]

    assert buttons() == ["בדוק את כל ההגשות עם AI"]
    ai.run(a.id, ai.request(a.id), Model())
    assert buttons() == ["בדוק מחדש את כולן"]  # nothing new, so there is no button that would only give an error
    ai.assignments.submit(a.id, noa, "new.txt", FileStorage(io.BytesIO(b"x"), "new.txt"))
    assert buttons() == ["בדוק את ההגשות שעוד לא נבדקו", "בדוק מחדש את כולן"]


def test_the_list_says_in_words_which_assignments_are_still_open(site):
    client, conn, ai, a, _, _, dana, _ = site
    ai.assignments.update(a.id, a.title, "", "2020-01-01T10:00")
    ai.assignments.create(a.course_id, "עוד מטלה", "", "2099-01-01T10:00")
    login(client, dana.id)
    page = client.get(f"/courses/{a.course_id}").get_data(as_text=True)
    assert page.count("המועד היה") == 1 and page.count("להגשה עד") == 1


def test_the_lecturer_sees_what_was_checked(site):
    client, _, ai, a, _, lect, dana, _ = site
    checks = [{"what": f"סעיף {i}", "found": "src/server.py", "missing": ""} for i in (1, 2)]
    ai.run(a.id, ai.request(a.id), Model(checks=[*checks, {"what": "צילומי מסך", "found": "", "missing": "אין בדוח"}]))
    login(client, lect.id)
    page = client.get(f"/assignments/{a.id}").get_data(as_text=True)
    assert "נבדקו 3 דרישות. אחת מהן לא מולאה במלואה" in page and "סעיף 2" in page and "אין בדוח" in page
    assert '<bdi dir="ltr" class="one-line">src/server.py</bdi>' in page  # readable inside Hebrew text
    login(client, dana.id)
    assert "אין בדוח" not in client.get(f"/assignments/{a.id}").get_data(as_text=True)


def test_the_lecturer_sees_what_was_not_read_and_which_model_wrote(site):
    client, _, ai, a, sub, lect, dana, _ = site
    ai.run(a.id, ai.request(a.id), Model(weak=True))
    login(client, lect.id)
    page = client.get(f"/assignments/{a.id}").get_data(as_text=True)
    assert "docs/plan.docx" in page and "bin" in page
    assert all(text in page for text in ("הצעה אחת לאישור", "ה-AI בדק הגשה אחת.", "הגשה אחת נבדקה במודל פשוט יותר", "במודל טוב יותר (1)"))
    client.post(f"/assignments/{a.id}/ai/run", data={"weak": "1"})
    assert ai.assignments.get(a.id).ai_status == "running"
    login(client, dana.id)
    assert "docs/plan.docx" not in client.get(f"/assignments/{a.id}").get_data(as_text=True)


def test_a_file_that_is_not_code_has_no_code_page(site):
    client, _, ai, a, _, lect, _, noa = site
    sub = ai.assignments.submit(a.id, noa, "ex.pdf", FileStorage(io.BytesIO(pdf()), "ex.pdf"))
    assert not sub.has_files_to_show
    for name in ("main.py", "project.ZIP", "answers.txt"):
        assert ai.assignments.submit(a.id, noa, name, FileStorage(io.BytesIO(b"x"), name)).has_files_to_show
