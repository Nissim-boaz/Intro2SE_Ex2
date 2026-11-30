import json

import pytest

from moodleplus.db import connect
from moodleplus.errors import ValidationError
from moodleplus.services.chat import ANONYMOUS_NAME, ChatService, ReactionService
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.polls import PollService
from moodleplus.services.users import UserService
from tests.conftest import login


@pytest.fixture
def chat(db):
    return ChatService(db, poll_reader=PollService(db))


def _only(messages, mid):
    return next(m for m in messages if m["id"] == mid)


# ---------- messages ----------
def test_send_and_list(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "שלום 👋")
    view = _only(chat.list_messages(c, people["s2"]), mid)
    assert view["body"] == "שלום 👋" and view["sender_name"] == "סטודנט אחד" and not view["mine"]
    assert _only(chat.list_messages(c, people["s1"]), mid)["mine"]


def test_empty_and_too_long_rejected(chat, people):
    c = people["course"].id
    with pytest.raises(ValidationError):
        chat.send(c, people["s1"], "   ")
    with pytest.raises(ValidationError):
        chat.send(c, people["s1"], "א" * 2001)


def test_reply_shows_quote(chat, people):
    c = people["course"].id
    q = chat.send(c, people["s1"], "מתי המבחן?")
    a = chat.send(c, people["lecturer"], "ב-3 בפברואר", reply_to_id=q)
    view = _only(chat.list_messages(c, people["s2"]), a)
    assert view["reply_to"] == {"id": q, "sender_name": "סטודנט אחד", "body": "מתי המבחן?"}
    assert view["sender_is_lecturer"]


def test_reply_to_other_course_rejected(db, chat, people):
    other = CourseService(db).create("אחר")
    mid = chat.send(other.id, people["admin"], "x")
    with pytest.raises(ValidationError):
        chat.send(people["course"].id, people["s1"], "y", reply_to_id=mid)


def test_since_returns_only_changed(chat, people, db):
    c = people["course"].id
    a = chat.send(c, people["s1"], "ראשונה")
    db.execute("UPDATE messages SET updated_at = 100 WHERE id = ?", (a,))
    b = chat.send(c, people["s1"], "שנייה")
    ids = [m["id"] for m in chat.list_messages(c, people["s2"], since=200)]
    assert ids == [b]


# ---------- anonymity ----------
def test_anonymous_hidden_from_student_and_lecturer(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "שאלה מביכה", anonymous=True)
    for viewer in (people["s2"], people["lecturer"]):
        view = _only(chat.list_messages(c, viewer), mid)
        assert view["sender_name"] == ANONYMOUS_NAME
        assert "sender_id" not in view
        assert not view["sender_is_lecturer"]
        # no field in the answer contains the name or the email
        dump = json.dumps(view, ensure_ascii=False)
        assert "סטודנט אחד" not in dump and "s1@" not in dump


def test_only_admin_sees_anonymous_sender(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "שאלה", anonymous=True)
    view = _only(chat.list_messages(c, people["admin"]), mid)
    assert "סטודנט אחד" in view["sender_name"]
    assert view["sender_id"] == people["s1"].id


def test_sender_still_sees_own_anonymous_message_as_mine(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "שאלה", anonymous=True)
    view = _only(chat.list_messages(c, people["s1"]), mid)
    assert view["mine"] and view["sender_name"] == ANONYMOUS_NAME


def test_reply_quote_keeps_anonymity(chat, people):
    c = people["course"].id
    q = chat.send(c, people["s1"], "שאלה", anonymous=True)
    a = chat.send(c, people["lecturer"], "תשובה", reply_to_id=q)
    assert _only(chat.list_messages(c, people["s2"]), a)["reply_to"]["sender_name"] == ANONYMOUS_NAME
    assert "סטודנט אחד" in _only(chat.list_messages(c, people["admin"]), a)["reply_to"]["sender_name"]


# ---------- reactions ----------
def test_reaction_add_replace_remove(db, chat, people):
    c = people["course"].id
    mid = chat.send(c, people["lecturer"], "הודעה")
    r = ReactionService(db)
    assert r.toggle(mid, people["s1"], "👍") == "👍"
    assert r.toggle(mid, people["s1"], "❤️") == "❤️"  # replace
    rows = db.execute("SELECT emoji FROM message_reactions WHERE message_id = ?", (mid,)).fetchall()
    assert [x["emoji"] for x in rows] == ["❤️"]
    assert r.toggle(mid, people["s1"], "❤️") is None  # remove
    assert db.execute("SELECT COUNT(*) FROM message_reactions").fetchone()[0] == 0


def test_reaction_summary_and_who(db, chat, people):
    c = people["course"].id
    mid = chat.send(c, people["lecturer"], "הודעה")
    r = ReactionService(db)
    r.toggle(mid, people["s1"], "👍")
    r.toggle(mid, people["s2"], "👍")
    r.toggle(mid, people["admin"], "😂")
    view = _only(chat.list_messages(c, people["s1"]), mid)
    assert view["reactions"] == {"summary": [["👍", 2], ["😂", 1]], "mine": "👍"}
    assert {w["name"] for w in r.who(mid)} == {"סטודנט אחד", "סטודנט שתיים", "אדמין"}


def test_any_single_emoji_is_allowed_but_not_text(db, chat, people):
    mid = chat.send(people["course"].id, people["s1"], "x")
    r = ReactionService(db)
    assert r.toggle(mid, people["s1"], "🔥") == "🔥"          # not only the six defaults
    assert r.toggle(mid, people["s1"], "👍🏽") == "👍🏽"        # a skin tone replaces the previous one
    for bad in ("hi", "🔥🔥", "", "<b>", "1"):
        with pytest.raises(ValidationError):
            r.toggle(mid, people["s2"], bad)


def test_summary_sorted_by_count(db, chat, people):
    c = people["course"].id
    mid = chat.send(c, people["lecturer"], "הודעה")
    r = ReactionService(db)
    r.toggle(mid, people["s1"], "🔥")
    r.toggle(mid, people["s2"], "🔥")
    r.toggle(mid, people["admin"], "👍")
    view = _only(chat.list_messages(c, people["s1"]), mid)
    assert view["reactions"]["summary"] == [["🔥", 2], ["👍", 1]]


def test_db_enforces_one_reaction_per_user(db, chat, people):
    import sqlite3

    mid = chat.send(people["course"].id, people["s1"], "x")
    db.execute("INSERT INTO message_reactions VALUES (?, ?, ?)", (mid, people["s2"].id, "👍"))
    with pytest.raises(sqlite3.IntegrityError):
        db.execute("INSERT INTO message_reactions VALUES (?, ?, ?)", (mid, people["s2"].id, "😂"))


# ---------- HTTP ----------
def test_outsider_cannot_read_chat(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    member = users.create("m@test.ac.il", "חבר", "student")
    outsider = users.create("o@test.ac.il", "זר", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll(course.id, member)
    conn.close()
    login(client, member.id)
    assert client.post(f"/api/courses/{course.id}/chat", json={"body": "היי"}).status_code == 200
    login(client, outsider.id)
    assert client.get(f"/api/courses/{course.id}/chat").status_code == 403
    assert client.post("/api/messages/1/reactions", json={"emoji": "👍"}).status_code == 403


# ---------- delete ----------
def test_sender_deletes_own_message(db, chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "טעיתי")
    ReactionService(db).toggle(mid, people["s2"], "👍")
    chat.delete(mid, people["s1"])
    view = _only(chat.list_messages(c, people["s2"]), mid)
    assert view["deleted"] and view["body"] == "" and view["reactions"]["summary"] == []
    assert not view["can_delete"]


def test_cannot_delete_others_message_but_admin_can(chat, people):
    from moodleplus.errors import Forbidden

    c = people["course"].id
    mid = chat.send(c, people["s1"], "הודעה")
    with pytest.raises(Forbidden):
        chat.delete(mid, people["s2"])
    with pytest.raises(Forbidden):
        chat.delete(mid, people["lecturer"])
    chat.delete(mid, people["admin"])
    assert _only(chat.list_messages(c, people["s1"]), mid)["deleted"]


def test_can_delete_flag(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "הודעה")
    assert _only(chat.list_messages(c, people["s1"]), mid)["can_delete"]
    assert not _only(chat.list_messages(c, people["s2"]), mid)["can_delete"]
    assert _only(chat.list_messages(c, people["admin"]), mid)["can_delete"]


def test_reply_to_deleted_message_shows_placeholder(chat, people):
    c = people["course"].id
    q = chat.send(c, people["s1"], "שאלה")
    a = chat.send(c, people["s2"], "תשובה", reply_to_id=q)
    chat.delete(q, people["s1"])
    assert _only(chat.list_messages(c, people["s2"]), a)["reply_to"]["body"] == "ההודעה נמחקה"


def test_no_reactions_on_deleted_message(db, chat, people):
    mid = chat.send(people["course"].id, people["s1"], "x")
    chat.delete(mid, people["s1"])
    with pytest.raises(ValidationError):
        ReactionService(db).toggle(mid, people["s2"], "👍")


def test_deleted_poll_hides_results(db, people):
    polls = PollService(db)
    chat = ChatService(db, poll_reader=polls)
    mid = polls.create(people["course"].id, people["lecturer"], "ש", ["א", "ב"])
    chat.delete(mid, people["lecturer"])
    assert _only(chat.list_messages(people["course"].id, people["s1"]), mid)["poll"] is None


# ---------- read receipts ----------
def test_read_receipts_counts_and_blue_ticks(db, chat, people):
    from moodleplus.services.chat import ReadReceiptService

    c = people["course"].id
    reads = ReadReceiptService(db)
    mid = chat.send(c, people["lecturer"], "שלום")
    r = reads.receipts_for(c, people["lecturer"])
    assert r["audience"] == 2 and r["read"][mid] == 0  # s1 and s2
    reads.mark_read(c, people["s1"], mid)
    assert reads.receipts_for(c, people["lecturer"])["read"][mid] == 1
    reads.mark_read(c, people["s2"], mid)
    reads.mark_read(c, people["s2"], mid)  # twice isn't counted twice
    assert reads.receipts_for(c, people["lecturer"])["read"][mid] == 2  # everyone read it: blue ticks


def test_mark_read_skips_own_and_future_messages(db, chat, people):
    from moodleplus.services.chat import ReadReceiptService

    c = people["course"].id
    reads = ReadReceiptService(db)
    own = chat.send(c, people["s1"], "שלי")
    first = chat.send(c, people["s2"], "1")
    later = chat.send(c, people["s2"], "2")
    reads.mark_read(c, people["s1"], first)
    rows = {r[0] for r in db.execute("SELECT message_id FROM message_reads WHERE user_id = ?", (people["s1"].id,))}
    assert rows == {first}
    assert own not in rows and later not in rows


def test_non_member_reads_are_not_counted(db, chat, people):
    from moodleplus.services.chat import ReadReceiptService

    c = people["course"].id
    reads = ReadReceiptService(db)
    mid = chat.send(c, people["s1"], "x")
    reads.mark_read(c, people["admin"], mid)  # an admin isn't a course member
    assert reads.receipts_for(c, people["s1"])["read"][mid] == 0


def test_message_info_only_for_sender(db, chat, people):
    from moodleplus.errors import Forbidden
    from moodleplus.services.chat import ReadReceiptService

    c = people["course"].id
    reads = ReadReceiptService(db)
    mid = chat.send(c, people["s1"], "שאלה", anonymous=True)
    reads.mark_read(c, people["s2"], mid)
    info = reads.info(mid, people["s1"])
    assert [r["name"] for r in info["read_by"]] == ["סטודנט שתיים"]
    assert info["unread"] == 1 and info["audience"] == 2
    for other in (people["s2"], people["lecturer"]):
        with pytest.raises(Forbidden):
            reads.info(mid, other)


def test_migration_adds_deleted_column(tmp_path):
    import sqlite3

    from moodleplus.db import connect, init_schema

    path = str(tmp_path / "old.db")
    old = sqlite3.connect(path)
    old.execute("CREATE TABLE messages (id INTEGER PRIMARY KEY, course_id INT, sender_id INT, body TEXT, "
                "reply_to_id INT, is_anonymous INT, poll_id INT, created_at REAL, updated_at REAL)")
    old.commit()
    old.close()
    conn = connect(path)
    init_schema(conn)
    assert "deleted" in {r[1] for r in conn.execute("PRAGMA table_info(messages)")}


def test_chat_page_full_screen_for_members_only(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    member = users.create("m2@test.ac.il", "חבר", "student")
    outsider = users.create("o2@test.ac.il", "זר", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll(course.id, member)
    conn.close()
    login(client, member.id)
    page = client.get(f"/courses/{course.id}/chat").get_data(as_text=True)
    assert 'id="chat-root"' in page and "chat-back" in page
    course_page = client.get(f"/courses/{course.id}").get_data(as_text=True)
    assert f'href="/courses/{course.id}/chat"' in course_page
    assert 'id="chat-root"' not in course_page  # the course page has only a card, not the chat itself
    login(client, outsider.id)
    assert client.get(f"/courses/{course.id}/chat").status_code == 302


def test_course_card_preview_keeps_anonymity(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    a = users.create("a3@test.ac.il", "שולח סודי", "student")
    b = users.create("b3@test.ac.il", "קורא", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [a, b])
    ChatService(conn).send(course.id, a, "שאלה", anonymous=True)
    conn.close()
    login(client, b.id)
    html = client.get(f"/courses/{course.id}").get_data(as_text=True)
    assert "שולח סודי" not in html and "אנונימי" in html


# ---------- mute students ----------
def test_locked_chat_blocks_students_only(chat, people):
    from moodleplus.errors import Forbidden

    c = people["course"].id
    chat.set_locked(c, True)
    assert chat.is_locked(c)
    with pytest.raises(Forbidden):
        chat.send(c, people["s1"], "היי")
    assert chat.send(c, people["lecturer"], "הודעה מהמרצה")
    assert chat.send(c, people["admin"], "הודעה מהמנהל")
    chat.set_locked(c, False)
    assert chat.send(c, people["s1"], "עכשיו מותר")


def test_locked_chat_still_allows_reactions_and_votes(db, chat, people):
    polls = PollService(db)
    c = people["course"].id
    mid = polls.create(c, people["lecturer"], "ש", ["א", "ב"])
    chat.set_locked(c, True)
    ReactionService(db).toggle(mid, people["s1"], "👍")
    pid = db.execute("SELECT poll_id FROM messages WHERE id = ?", (mid,)).fetchone()[0]
    polls.vote(pid, people["s1"], polls.results(pid, people["s1"])["options"][0]["id"])
    assert polls.results(pid, people["s1"])["total"] == 1


def test_only_managers_can_lock_via_api(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    lect = users.create("l4@test.ac.il", "מרצה", "lecturer")
    stud = users.create("s4@test.ac.il", "סטודנט", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, stud])
    conn.close()
    login(client, stud.id)
    assert client.post(f"/api/courses/{course.id}/chat/lock", json={"locked": True}).status_code == 403
    login(client, lect.id)
    assert client.post(f"/api/courses/{course.id}/chat/lock", json={"locked": True}).get_json()["locked"] is True
    assert client.get(f"/api/courses/{course.id}/chat").get_json()["locked"] is True
    login(client, stud.id)
    res = client.post(f"/api/courses/{course.id}/chat", json={"body": "היי"})
    assert res.status_code == 403 and "מושתק" in res.get_json()["error"]


# ---------- search ----------
def test_search_finds_text_and_poll_questions(db, chat, people):
    c = people["course"].id
    chat.send(c, people["s1"], "מתי המבחן ב-UML?")
    chat.send(c, people["s2"], "משהו אחר לגמרי")
    PollService(db).create(c, people["lecturer"], "לחזור על UML בשיעור הבא?", ["כן", "לא"])
    hits = chat.search(c, people["s2"], "uml")
    assert [h["is_poll"] for h in hits] == [True, False]  # newest first
    assert "המבחן" in hits[1]["text"]


def test_search_ignores_deleted_short_and_wildcards(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "הודעה שתימחק")
    chat.delete(mid, people["s1"])
    chat.send(c, people["s1"], "100% בטוח")
    assert chat.search(c, people["s2"], "תימחק") == []
    assert chat.search(c, people["s2"], "ב") == []          # fewer than two letters
    assert len(chat.search(c, people["s2"], "%")) == 0      # % is a normal character, not a wildcard
    assert len(chat.search(c, people["s2"], "0%")) == 1


def test_search_keeps_anonymity_and_never_matches_names(chat, people):
    c = people["course"].id
    chat.send(c, people["s1"], "שאלה על ירושה", anonymous=True)
    hit = chat.search(c, people["s2"], "ירושה")[0]
    assert hit["sender_name"] == ANONYMOUS_NAME
    # searching by the sender's name doesn't return their anonymous message
    assert chat.search(c, people["s2"], "סטודנט אחד") == []
    assert "סטודנט אחד" in chat.search(c, people["admin"], "ירושה")[0]["sender_name"]


def test_list_from_id_loads_older_messages(chat, people):
    c = people["course"].id
    ids = [chat.send(c, people["s1"], f"הודעה {i}") for i in range(5)]
    got = [m["id"] for m in chat.list_messages(c, people["s2"], from_id=ids[2], limit=2000)]
    assert got == ids[2:]


# ---------- pinned messages ----------
def test_pin_up_to_three_and_oldest_is_replaced(chat, people):
    import time as _t

    c = people["course"].id
    ids = [chat.send(c, people["lecturer"], f"חשוב {i}") for i in range(4)]
    for mid in ids[:3]:
        assert chat.set_pinned(mid, True) is None
        _t.sleep(0.01)
    assert [p["id"] for p in chat.pinned(c, people["s1"])] == [ids[2], ids[1], ids[0]]  # newest first
    assert chat.set_pinned(ids[3], True) == ids[0]  # the fourth replaces the oldest
    assert [p["id"] for p in chat.pinned(c, people["s1"])] == [ids[3], ids[2], ids[1]]
    chat.set_pinned(ids[2], False)
    assert ids[2] not in [p["id"] for p in chat.pinned(c, people["s1"])]
    assert _only(chat.list_messages(c, people["s1"]), ids[3])["pinned"] is True


def test_deleting_a_pinned_message_unpins_it(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["lecturer"], "נעוצה")
    chat.set_pinned(mid, True)
    chat.delete(mid, people["lecturer"])
    assert chat.pinned(c, people["s1"]) == []
    with pytest.raises(ValidationError):
        chat.set_pinned(mid, True)


def test_pinned_bar_keeps_anonymity(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "שאלה טובה", anonymous=True)
    chat.set_pinned(mid, True)
    assert chat.pinned(c, people["s2"])[0]["sender_name"] == ANONYMOUS_NAME
    assert chat.pinned(c, people["lecturer"])[0]["sender_name"] == ANONYMOUS_NAME


def test_lecturer_and_admin_pin_students_do_not(app, client):
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    admin = users.find_by_email("admin@test.ac.il")
    lect = users.create("l5@test.ac.il", "מרצה", "lecturer")
    stud = users.create("s5@test.ac.il", "סטודנט", "student")
    course = CourseService(conn).create("קורס")
    EnrollmentService(conn).enroll_many(course.id, [lect, stud])
    mid = ChatService(conn).send(course.id, lect, "הודעה")
    conn.close()
    login(client, stud.id)
    assert client.post(f"/api/messages/{mid}/pin", json={"pinned": True}).status_code == 403
    assert 'data-can-pin="0"' in client.get(f"/courses/{course.id}/chat").get_data(as_text=True)
    login(client, admin.id)
    assert 'data-can-pin="1"' in client.get(f"/courses/{course.id}/chat").get_data(as_text=True)
    assert client.post(f"/api/messages/{mid}/pin", json={"pinned": True}).get_json()["pinned"] is True
    assert client.post(f"/api/messages/{mid}/pin", json={"pinned": False}).get_json()["pinned"] is False
    login(client, lect.id)
    assert client.post(f"/api/messages/{mid}/pin", json={"pinned": True}).get_json()["pinned"] is True
    login(client, stud.id)
    assert [p["id"] for p in client.get(f"/api/courses/{course.id}/chat").get_json()["pinned"]] == [mid]


def test_unread_count_for_the_chat_tab(db, chat, people):
    from moodleplus.services.chat import ReadReceiptService

    reads = ReadReceiptService(db)
    c = people["course"].id
    s1, s2 = people["s1"], people["s2"]
    chat.send(c, s1, "first")
    last = chat.send(c, s1, "second")
    gone = chat.send(c, s1, "oops")
    chat.delete(gone, s1)
    chat.send(c, s2, "my own")  # my own messages never count
    assert reads.unread_count(c, s2) == 2
    assert reads.unread_count(c, s1) == 1
    reads.mark_read(c, s2, last)
    assert reads.unread_count(c, s2) == 0
