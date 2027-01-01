"""Assignments: publishing and editing (lecturer), submitting (student), and grading (lecturer)."""
import time
from collections import defaultdict
from io import BytesIO
from pathlib import PurePosixPath

from flask import Blueprint, current_app, flash, jsonify, redirect, render_template, request, send_file, url_for

from ..db import get_db
from ..errors import Forbidden, NotFound, ServiceError
from ..security import current_user, login_required
from ..services.ai_grading import AIGradingService
from ..services.assignments import AssignmentService
from ..services.content import FileStore
from ..services.courses import CourseService, EnrollmentService
from ..services.submitted_files import SubmittedFiles, text_of
from ..services.submitting import SubmittingService
from ..services.users import UserService

bp = Blueprint("assignments", __name__)

# Files that are safe to open in the browser. Everything else downloads as a file
INLINE = (".pdf", ".png", ".jpg", ".jpeg", ".gif", ".webp")
# of one file, on the page that shows code
MOST_LINES = 20_000
MOST_TEXT = 1_000_000  # characters


def _service() -> AssignmentService:
    return AssignmentService(get_db(), FileStore(current_app.config["UPLOAD_DIR"]))


def _page(assignment_id: int):
    """Back to the assignment's page."""
    return redirect(url_for("assignments.show", assignment_id=assignment_id))


def _send(service: AssignmentService, rel: str, name: str):
    """Send a stored file: open it in the browser if it is a safe type, otherwise download it."""
    return send_file(service.files.path(rel), download_name=name, as_attachment=not name.lower().endswith(INLINE))


@bp.post("/courses/<int:course_id>/assignments")
@login_required
def create(course_id: int):
    """Publish a new assignment, with an optional attached file."""
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    form, upload = request.form, request.files.get("file")
    assignment = _service().create(
        course_id, form.get("title", ""), form.get("description", ""), form.get("due", ""),
        upload.filename if upload else "", upload, allow_pairs=form.get("allow_pairs") == "1",
        allow_github=form.get("allow_github") == "1",
    )
    flash("המטלה פורסמה לסטודנטים", "success")
    return _page(assignment.id)


@bp.get("/assignments/<int:assignment_id>")
@login_required
def show(assignment_id: int):
    """The assignment page. A student sees their own submission; a lecturer sees everyone's, with grading and AI tools."""
    service = _service()
    assignment = service.get(assignment_id)
    role = EnrollmentService(get_db()).require_member(assignment.course_id, current_user())
    can_manage = role in ("admin", "lecturer")
    return render_template(
        "assignments/show.html",
        a=assignment,
        course=CourseService(get_db()).get(assignment.course_id),
        can_manage=can_manage,
        is_student=role == "student",
        mine=service.submission_of(assignment_id, current_user().id) if role == "student" else None,
        roster=service.roster(assignment_id) if can_manage else [],
        zeros=service.zeros(assignment_id) if can_manage else set(),
        my_zero=assignment_id in service.my_zeros(assignment.course_id, current_user().id),
        closed=service.closed_reason(assignment, current_user().id) if role == "student" else "",
        partners=service.possible_partners(assignment, current_user().id) if role == "student" else [],
        typed_link=request.args.get("link", ""), typed_partner=request.args.get("partner", type=int),  # after a mistake
        now=time.time(),
    )


@bp.post("/assignments/<int:assignment_id>/edit")
@login_required
def edit(assignment_id: int):
    """Change the assignment. The attached file can be replaced or removed."""
    service = _service()
    EnrollmentService(get_db()).require_manager(service.get(assignment_id).course_id, current_user())
    form, upload = request.form, request.files.get("file")
    service.update(
        assignment_id, form.get("title", ""), form.get("description", ""), form.get("due", ""),
        upload.filename if upload else "", upload, remove_file=form.get("remove_file") == "1",
        allow_pairs=form.get("allow_pairs") == "1", allow_github=form.get("allow_github") == "1",
    )
    flash("המטלה עודכנה", "success")
    return _page(assignment_id)


@bp.post("/assignments/<int:assignment_id>/delete")
@login_required
def delete(assignment_id: int):
    """Delete the assignment and go back to the assignments tab."""
    service = _service()
    course_id = service.get(assignment_id).course_id
    EnrollmentService(get_db()).require_manager(course_id, current_user())
    service.delete(assignment_id)
    flash("המטלה נמחקה", "success")
    return redirect(url_for("courses.show", course_id=course_id) + "#assignments")


@bp.get("/assignments/<int:assignment_id>/file")
@login_required
def attachment(assignment_id: int):
    """The file attached to the assignment, for course members."""
    service = _service()
    assignment = service.get(assignment_id)
    EnrollmentService(get_db()).require_member(assignment.course_id, current_user())
    if not assignment.file_path:
        raise Forbidden("למטלה הזו אין קובץ מצורף")
    return _send(service, assignment.file_path, assignment.file_name)


@bp.post("/assignments/<int:assignment_id>/submit")
@login_required
def submit(assignment_id: int):
    """A student submits (or resubmits) a file, a link to GitHub, or both, alone or with a partner.
    A submission after the due date is marked late."""
    service = _service()
    EnrollmentService(get_db()).require_student(service.get(assignment_id).course_id, current_user())
    form, upload = request.form, request.files.get("file")
    try:
        sub, notes = SubmittingService(service, current_app.extensions.get("github")).submit(
            assignment_id, current_user(), upload.filename if upload else "", upload, form.get("link", ""),
            form.get("partner", type=int), remove_file=form.get("remove_file") == "1")
    except ServiceError as err:  # back to the form with what was typed in it
        flash(err.message, "error")
        return redirect(url_for("assignments.show", assignment_id=assignment_id, link=form.get("link") or None,
                                partner=form.get("partner") or None, _anchor="my-submission"))
    flash("ההגשה נשלחה באיחור. המרצה יראה מתי הגשת" if sub.late else "ההגשה התקבלה", "success")
    for note in notes:
        flash(note, "note")  # shown on the page itself, and not for a few seconds like the others
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#my-submission")


def _submission_for_viewer(submission_id: int):
    """The submission, if the viewer is the student who submitted it or a lecturer/admin of the course.
    Another student can't see it. (A partner has a row of their own, with the same files.)
    """
    service = _service()
    sub = service.get_submission(submission_id)
    assignment = service.get(sub.assignment_id)
    if sub.student_id != current_user().id:
        EnrollmentService(get_db()).require_manager(assignment.course_id, current_user())
    return service, sub


@bp.get("/submissions/<int:submission_id>/file")
@login_required
def submission_file(submission_id: int):
    """The submitted file."""
    service, sub = _submission_for_viewer(submission_id)
    if not sub.file_path:
        raise NotFound("בהגשה הזו יש רק קוד מ-GitHub")
    return _send(service, sub.file_path, sub.file_name)


@bp.get("/submissions/<int:submission_id>/code")
@login_required
def code(submission_id: int):
    """The files of a submission, to read on the site. ?file= picks one: a text is shown with line numbers (#L12 goes to a
    line), a PDF or a picture opens in the browser, and any other file is downloaded."""
    service, sub = _submission_for_viewer(submission_id)
    files = SubmittedFiles(service.saved_files(sub))
    asked = request.args.get("file")
    name = asked or files.first
    data = files.read(name)
    text = text_of(name, data) if data is not None else None
    if asked and data is None:
        raise NotFound("הקובץ פגום או גדול מדי, ולכן הוא לא נפתח כאן. אפשר להוריד את כל ההגשה" if asked in files.names
                       else "הקובץ לא נמצא בהגשה")
    if asked and text is None:
        return send_file(BytesIO(data), download_name=PurePosixPath(name).name, as_attachment=not name.lower().endswith(INLINE))
    assignment = service.get(sub.assignment_id)
    can_manage = EnrollmentService(get_db()).can_manage(assignment.course_id, current_user())
    name = name if text is not None else ""  # nothing to show yet, only the list
    lines = text[:MOST_TEXT].split("\n") if name else []
    notes = defaultdict(list)  # line -> what the AI wrote about it. Only a suggestion, so students don't see it
    for d in sub.ai_deductions if can_manage and sub.ai_ready else ():
        if d.line and (d.file or name) == name:
            notes[d.line].append(d)
    return render_template(
        "assignments/code.html", a=assignment, sub=sub, files=files.names, name=name, can_manage=can_manage, notes=notes,
        lines=lines[:MOST_LINES], cut=len(text or "") > MOST_TEXT or len(lines) > MOST_LINES, is_prose=name.lower().endswith((".md", ".txt", ".rst")),
        student=UserService(get_db()).get(sub.student_id).name, now=time.time())


@bp.get("/submissions/<int:submission_id>/code.zip")
@login_required
def code_zip(submission_id: int):
    """The code from GitHub, exactly as it was when it was submitted."""
    service, sub = _submission_for_viewer(submission_id)
    if not sub.code_path:
        raise NotFound("בהגשה הזו אין קוד מ-GitHub")
    repo = sub.repos[0]
    return send_file(service.files.path(sub.code_path), as_attachment=True,
                     download_name=f"{repo.name.split('/')[-1]}-{repo.commit[:7]}.zip")


@bp.post("/submissions/<int:submission_id>/history")
@login_required
def read_history(submission_id: int):
    """Ask GitHub again how the project was built (lecturer)."""
    service = _service()
    sub = service.get_submission(submission_id)
    EnrollmentService(get_db()).require_manager(service.get(sub.assignment_id).course_id, current_user())
    sub = SubmittingService(service, current_app.extensions.get("github")).read_history(submission_id)
    if not all(h.complete for h in sub.history):
        flash("GitHub לא מסר עכשיו את כל המידע. אפשר לנסות שוב בעוד שעה", "error")
    return redirect(url_for("assignments.code", submission_id=submission_id) + "#work")


@bp.post("/assignments/<int:assignment_id>/publish-grades")
@login_required
def publish_grades(assignment_id: int):
    """Show the grades to the students, or hide them again."""
    service = _service()
    EnrollmentService(get_db()).require_manager(service.get(assignment_id).course_id, current_user())
    published = request.form.get("published") == "1"
    count = service.set_grades_published(assignment_id, published)
    flash(f"הציונים פורסמו. {count} סטודנטים רואים עכשיו את הציון שלהם" if published
          else "הציונים הוסתרו מהסטודנטים", "success")
    return _page(assignment_id)


@bp.post("/submissions/<int:submission_id>/appeal")
@login_required
def appeal(submission_id: int):
    """A student appeals their grade."""
    service = _service()
    sub = service.appeal(submission_id, current_user(), request.form.get("text", ""))
    flash("הערעור נשלח למרצה", "success")
    return redirect(url_for("assignments.show", assignment_id=sub.assignment_id) + "#my-submission")


@bp.post("/submissions/<int:submission_id>/appeal/resolve")
@login_required
def resolve_appeal(submission_id: int):
    """Accept an appeal (with a new grade) or reject it, with a reply."""
    service = _service()
    sub = service.get_submission(submission_id)
    EnrollmentService(get_db()).require_manager(service.get(sub.assignment_id).course_id, current_user())
    accept = request.form.get("decision") == "accept"
    service.resolve_appeal(submission_id, accept, request.form.get("reply", ""), request.form.get("grade", ""),
                           with_partner=request.form.get("with_partner") == "1")
    flash("הערעור התקבל והציון עודכן" if accept else "הערעור נדחה", "success")
    return redirect(url_for("assignments.show", assignment_id=sub.assignment_id) + f"#sub-{submission_id}")


@bp.post("/submissions/<int:submission_id>/grade")
@login_required
def grade(submission_id: int):
    """Save a grade and feedback for one submission, or for both partners."""
    service = _service()
    sub = service.get_submission(submission_id)
    EnrollmentService(get_db()).require_manager(service.get(sub.assignment_id).course_id, current_user())
    service.grade(submission_id, request.form.get("grade", ""), request.form.get("feedback", ""),
                  with_partner=request.form.get("with_partner") == "1")
    flash("הציון נשמר", "success")
    return redirect(url_for("assignments.show", assignment_id=sub.assignment_id) + f"#sub-{submission_id}")


# ---------- checking with AI (lecturer) ----------
def _ai(assignment_id: int) -> AIGradingService:
    """The AI grading service, after checking the user manages the assignment's course."""
    service = AIGradingService(get_db(), FileStore(current_app.config["UPLOAD_DIR"]))
    EnrollmentService(get_db()).require_manager(service.assignments.get(assignment_id).course_id, current_user())
    return service


def _ai_page(assignment_id: int):
    """Back to the AI section of the assignment page."""
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#ai")


@bp.post("/assignments/<int:assignment_id>/ai/settings")
@login_required
def ai_settings(assignment_id: int):
    """Save what the AI should focus on, and an optional sample solution."""
    upload = request.files.get("solution")
    _ai(assignment_id).save_settings(assignment_id, request.form.get("guidelines", ""),
                                     upload.filename if upload else "", upload,
                                     remove_solution=request.form.get("remove_solution") == "1")
    flash("הדגשים לבדיקה נשמרו", "success")
    return _ai_page(assignment_id)


@bp.post("/assignments/<int:assignment_id>/ai/run")
@login_required
def ai_run(assignment_id: int):
    """Start the AI check of the submissions. redo=1 checks again the ones already checked, and weak=1 only the ones
    that the simplest model checked."""
    service = _ai(assignment_id)
    already = service.assignments.get(assignment_id).ai_status == "running"
    job = service.request(assignment_id, redo=request.form.get("redo") == "1", weak_only=request.form.get("weak") == "1")
    runner = current_app.extensions.get("grading_runner")
    if runner and not already:  # a double click doesn't start a second check
        runner.enqueue(assignment_id, job)
    return _ai_page(assignment_id)


@bp.post("/assignments/<int:assignment_id>/ai/cancel")
@login_required
def ai_cancel(assignment_id: int):
    """Stop the AI check."""
    _ai(assignment_id).cancel(assignment_id)
    return _ai_page(assignment_id)


@bp.get("/api/assignments/<int:assignment_id>/ai-status")
@login_required
def ai_status(assignment_id: int):
    """The page polls here while the AI check runs: status and progress."""
    a = _ai(assignment_id).assignments.get(assignment_id)
    return jsonify(ok=True, status=a.ai_status, done=a.ai_done, total=a.ai_total)


@bp.get("/assignments/<int:assignment_id>/ai/solution")
@login_required
def ai_solution(assignment_id: int):
    """The sample solution given to the AI (lecturer only)."""
    service = _ai(assignment_id)
    a = service.assignments.get(assignment_id)
    if not a.ai_solution_path:
        raise Forbidden("אין פתרון לדוגמה")
    return _send(service.assignments, a.ai_solution_path, a.ai_solution_name)


@bp.post("/submissions/<int:submission_id>/ai/approve")
@login_required
def ai_approve(submission_id: int):
    """Approve the AI's suggestion for one submission: it becomes the grade and the feedback."""
    files = FileStore(current_app.config["UPLOAD_DIR"])
    sub = AssignmentService(get_db(), files).get_submission(submission_id)
    _ai(sub.assignment_id).approve(submission_id)
    flash("ההצעה אושרה", "success")
    return redirect(url_for("assignments.show", assignment_id=sub.assignment_id) + f"#sub-{submission_id}")


@bp.post("/assignments/<int:assignment_id>/ai/approve-all")
@login_required
def ai_approve_all(assignment_id: int):
    """Approve all the AI suggestions of the assignment."""
    count = _ai(assignment_id).approve_all(assignment_id)
    flash(f"אושרו {count} הצעות. הסטודנטים יראו אותן אחרי שתפרסם את הציונים", "success")
    return _page(assignment_id)


# ---------- solution for students, and 0 for missing submissions (lecturer) ----------
def _managed(assignment_id: int) -> AssignmentService:
    """The service, after checking the user manages the assignment's course."""
    service = _service()
    EnrollmentService(get_db()).require_manager(service.get(assignment_id).course_id, current_user())
    return service


@bp.post("/assignments/<int:assignment_id>/solution")
@login_required
def save_solution(assignment_id: int):
    """Upload the official solution. Students see it only after it is published."""
    service = _managed(assignment_id)
    upload = request.files.get("file")
    service.save_solution(assignment_id, upload.filename if upload else "", upload)
    flash("הפתרון הוחלף" if service.get(assignment_id).solution_published
          else "הפתרון נשמר. הסטודנטים עוד לא רואים אותו", "success")
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#solution")


@bp.post("/assignments/<int:assignment_id>/solution/publish")
@login_required
def publish_solution(assignment_id: int):
    """Publish the solution to students (this closes submission), or hide it again."""
    published = request.form.get("published") == "1"
    _managed(assignment_id).set_solution_published(assignment_id, published)
    flash("הפתרון פורסם לסטודנטים, וההגשה נסגרה" if published else "הפתרון הוסתר, וההגשה נפתחה שוב", "success")
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#solution")


@bp.post("/assignments/<int:assignment_id>/solution/delete")
@login_required
def delete_solution(assignment_id: int):
    """Delete the official solution."""
    _managed(assignment_id).remove_solution(assignment_id)
    flash("הפתרון נמחק", "success")
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#solution")


@bp.get("/assignments/<int:assignment_id>/solution")
@login_required
def solution(assignment_id: int):
    """The official solution: for students once published, for lecturers always."""
    service = _service()
    a = service.get(assignment_id)
    enrollments = EnrollmentService(get_db())
    enrollments.require_member(a.course_id, current_user())
    if not a.solution_path or not (a.solution_published or enrollments.can_manage(a.course_id, current_user())):
        raise Forbidden("הפתרון עוד לא פורסם")
    return _send(service, a.solution_path, a.solution_name)


@bp.post("/assignments/<int:assignment_id>/students/<int:student_id>/zero")
@login_required
def set_zero(assignment_id: int, student_id: int):
    """Give a student 0 for not submitting, or take it back."""
    _managed(assignment_id).set_zero(assignment_id, student_id, request.form.get("on") == "1")
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + f"#st-{student_id}")


@bp.post("/assignments/<int:assignment_id>/zero-missing")
@login_required
def zero_missing(assignment_id: int):
    """Give 0 to every student who didn't submit."""
    count = _managed(assignment_id).zero_all_missing(assignment_id)
    flash(f"נרשם 0 ל-{count} סטודנטים שלא הגישו", "success")
    return redirect(url_for("assignments.show", assignment_id=assignment_id) + "#submissions")
