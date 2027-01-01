"""The SQLite connection. One connection per request, in WAL mode."""
import sqlite3
from pathlib import Path

from flask import Flask, current_app, g

SCHEMA = Path(__file__).with_name("schema.sql")


def connect(path: str) -> sqlite3.Connection:
    """Open the DB file (creating its folder if needed). Rows can be read by column name."""
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    conn.execute("PRAGMA busy_timeout=5000")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    """Create the tables, and bring a DB from an older version up to date."""
    _migrate(conn)
    legacy_records = _set_aside_legacy_attendance(conn)
    conn.executescript(SCHEMA.read_text(encoding="utf-8"))
    if legacy_records:
        _copy_legacy_attendance(conn)
    _align_enrollment_roles(conn)
    conn.commit()


# Columns added after DBs already existed. CREATE TABLE IF NOT EXISTS doesn't add columns to an existing table,
# so _migrate adds them. Each default keeps old rows behaving as they did before the column was added.
ADDED_COLUMNS = {
    ("messages", "deleted"): "INTEGER NOT NULL DEFAULT 0",
    ("messages", "pinned_at"): "REAL NOT NULL DEFAULT 0",
    ("polls", "anonymous"): "INTEGER NOT NULL DEFAULT 1",
    ("courses", "chat_locked"): "INTEGER NOT NULL DEFAULT 0",
    ("courses", "credits"): "REAL NOT NULL DEFAULT 0",
    # Recordings from before the draft step stay visible to students.
    # New recordings are saved as drafts, because RecordingService.create inserts published=0 explicitly
    ("recordings", "published"): "INTEGER NOT NULL DEFAULT 1",
    # Old recordings with no uploader: the feedback is open to all the course's lecturers, as it was
    ("recordings", "uploaded_by"): "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    ("recordings", "feedback_status"): "TEXT NOT NULL DEFAULT ''",
    ("recordings", "feedback_json"): "TEXT NOT NULL DEFAULT ''",
    ("recordings", "feedback_error"): "TEXT NOT NULL DEFAULT ''",
    ("recordings", "feedback_job"): "INTEGER NOT NULL DEFAULT 0",
    ("recordings", "feedback_at"): "REAL NOT NULL DEFAULT 0",
    ("recordings", "transcript_edited_at"): "REAL NOT NULL DEFAULT 0",
    ("recordings", "parts_total"): "INTEGER NOT NULL DEFAULT 0",
    ("recordings", "summary_weak"): "INTEGER NOT NULL DEFAULT 0",
    ("request_messages", "as_team"): "INTEGER NOT NULL DEFAULT 0",
    # Assignments from before the publish step keep their grades visible, as they were
    ("assignments", "grades_published"): "INTEGER NOT NULL DEFAULT 1",
    ("submissions", "appeal_status"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "appeal_text"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "appeal_reply"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "appeal_at"): "REAL NOT NULL DEFAULT 0",
    ("submissions", "original_grade"): "INTEGER",
    ("assignments", "ai_guidelines"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "ai_solution_path"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "ai_solution_name"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "ai_status"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "ai_error"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "ai_job"): "INTEGER NOT NULL DEFAULT 0",
    ("assignments", "ai_done"): "INTEGER NOT NULL DEFAULT 0",
    ("assignments", "ai_total"): "INTEGER NOT NULL DEFAULT 0",
    ("submissions", "ai_grade"): "INTEGER",
    ("submissions", "ai_reason"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_feedback"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_class_note"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_summary"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_off_topic"): "INTEGER NOT NULL DEFAULT 0",
    ("submissions", "ai_flag"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_error"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_at"): "REAL NOT NULL DEFAULT 0",
    ("submissions", "ai_deductions"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "weight"): "REAL NOT NULL DEFAULT 0",
    ("assignments", "solution_path"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "solution_name"): "TEXT NOT NULL DEFAULT ''",
    ("assignments", "solution_published"): "INTEGER NOT NULL DEFAULT 0",
    ("assignments", "allow_pairs"): "INTEGER NOT NULL DEFAULT 0",
    ("assignments", "allow_github"): "INTEGER NOT NULL DEFAULT 0",
    ("submissions", "link"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "repos"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "code_path"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "history"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "partner_id"): "INTEGER REFERENCES users(id) ON DELETE SET NULL",
    ("submissions", "ai_checks"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_read"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_alert"): "TEXT NOT NULL DEFAULT ''",
    ("submissions", "ai_weak"): "INTEGER NOT NULL DEFAULT 0",
    ("meetings", "repeat"): "TEXT NOT NULL DEFAULT 'week'",
    ("meetings", "notes"): "TEXT NOT NULL DEFAULT ''",
}
# What to fix in the old rows right after a column is added, when one default isn't right for all of them
AFTER_ADDING = {
    ("meetings", "repeat"): "UPDATE meetings SET repeat = 'none' WHERE starts = '' OR (first_on != '' AND first_on = last_on)",
}


def _migrate(conn: sqlite3.Connection) -> None:
    """Add every column in ADDED_COLUMNS that an existing table doesn't have yet."""
    for (table, column), ddl in ADDED_COLUMNS.items():
        cols = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        if cols and column not in cols:  # no cols = the table doesn't exist yet; the schema creates it whole
            conn.execute(f"ALTER TABLE {table} ADD COLUMN {column} {ddl}")
            if (table, column) in AFTER_ADDING:
                conn.execute(AFTER_ADDING[table, column])


def _align_enrollment_roles(conn: sqlite3.Connection) -> None:
    """Fix DBs from before a bug fix: a course role that doesn't match the user's role
    (because the role was changed after enrolling) is set to the user's role."""
    conn.execute(
        "UPDATE enrollments SET role = (SELECT role FROM users WHERE users.id = enrollments.user_id) "
        "WHERE role != (SELECT role FROM users WHERE users.id = enrollments.user_id) "
        "AND (SELECT role FROM users WHERE users.id = enrollments.user_id) IN ('lecturer', 'student')"
    )


_LEGACY_RECORDS = "attendance_records_legacy"


def _set_aside_legacy_attendance(conn: sqlite3.Connection) -> bool:
    """Move attendance records from the old version (with status and reasons) to a temporary table,
    so the schema can create the new table. Returns True if there was an old table.

    The CHECK on `method` changed, and SQLite can't change a CHECK on an existing table, so it is rebuilt.
    """
    cols = {r[1] for r in conn.execute("PRAGMA table_info(attendance_records)")}
    if "reasons" not in cols:
        return False
    conn.execute("DROP INDEX IF EXISTS ux_record_sample_student")  # the index would move with the renamed table
    conn.execute(f"ALTER TABLE attendance_records RENAME TO {_LEGACY_RECORDS}")
    return True


def _copy_legacy_attendance(conn: sqlite3.Connection) -> None:
    """Copy back only what counted as present: a sound check-in, or a suspicious one the lecturer approved
    (which now counts as a manual mark). Unhandled and rejected ones are dropped, since that state no longer exists."""
    conn.execute(
        f"INSERT INTO attendance_records (id, sample_id, student_id, at, method) "
        f"SELECT id, sample_id, student_id, at, CASE WHEN method = 'qr_audio' THEN 'audio' ELSE 'manual' END "
        f"FROM {_LEGACY_RECORDS} WHERE status IN ('ok', 'approved')"
    )
    conn.execute(f"DROP TABLE {_LEGACY_RECORDS}")


def get_db() -> sqlite3.Connection:
    """The connection for the current request. Opened on first use and closed when the request ends."""
    if "db" not in g:
        g.db = connect(current_app.config["DATABASE"])
    return g.db


def _close_db(_exc=None) -> None:
    conn = g.pop("db", None)
    if conn is not None:
        conn.close()


LEGACY_DB_NAME = "model" + "plus.db"  # the site's old name. Split so a search-and-replace won't change it


def move_legacy_db(path: str) -> bool:
    """Before the site was called Moodle+, the DB file had another name. If only the old file exists,
    rename it so no data is lost. Returns True if it was moved."""
    new = Path(path)
    old = new.with_name(LEGACY_DB_NAME)
    if new.exists() or not old.exists():
        return False
    for suffix in ("", "-wal", "-shm"):  # the WAL files move together with the DB
        src = Path(str(old) + suffix)
        if src.exists():
            src.rename(str(new) + suffix)
    return True


def init_app(app: Flask) -> None:
    """Prepare the DB when the app starts, and close each request's connection at its end."""
    move_legacy_db(app.config["DATABASE"])
    conn = connect(app.config["DATABASE"])
    try:
        init_schema(conn)
    finally:
        conn.close()
    app.teardown_appcontext(_close_db)
