"""Pictures, videos and documents in the course chat: who may send and open them, what is kept of them, and the quiet limits."""
import io
import json
import re
from types import SimpleNamespace

import av
import numpy
import pytest
from PIL import Image
from werkzeug.datastructures import FileStorage

from moodleplus.db import connect
from moodleplus.errors import Forbidden, NotFound, ValidationError
from moodleplus.services import chat_files
from moodleplus.services.chat import ChatService
from moodleplus.services.chat_files import ChatFiles
from moodleplus.services.content import FileStore
from moodleplus.services.courses import CourseService, EnrollmentService
from moodleplus.services.polls import PollService
from moodleplus.services.users import UserService
from tests.conftest import login

PDF = b"%PDF-1.4 a short document"


def picture(size=(40, 30), kind="JPEG", **options) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (20, 120, 200)).save(out, kind, **options)
    return out.getvalue()


def video(path, kind="mov", codec="h264", turned=0, sound=True) -> bytes:
    """One second, 64x48, with a red strip at the top of what the camera saw, and with what a phone writes inside."""
    with av.open(str(path / f"made.{kind}"), "w") as out:
        out.metadata.update(make="SecretPhone", location="+32.1000+034.8000/")
        stream = out.add_stream(codec, rate=10)
        stream.width, stream.height, stream.pix_fmt = 64, 48, "yuv420p"
        if turned:
            stream.set_display_rotation(turned)
        if sound:
            voice = out.add_stream("aac" if kind != "webm" else "libopus", rate=48000)
            frame = av.AudioFrame.from_ndarray(numpy.zeros((1, 960), numpy.float32), format="flt", layout="mono")
            frame.sample_rate = 48000
            out.mux(voice.encode(frame) + voice.encode(None))
        pixels = numpy.zeros((48, 64, 3), numpy.uint8)
        pixels[:10, :, 0] = 255
        for _ in range(10):
            out.mux(stream.encode(av.VideoFrame.from_ndarray(pixels, format="rgb24")))
        out.mux(stream.encode(None))
    return (path / f"made.{kind}").read_bytes()


def upload(name: str, data: bytes = PDF) -> FileStorage:
    return FileStorage(io.BytesIO(data), name)


@pytest.fixture
def store(tmp_path):
    return FileStore(str(tmp_path / "files"))


@pytest.fixture
def chat(db, store):
    return ChatService(db, poll_reader=PollService(db), files=ChatFiles(db, store))


@pytest.fixture
def on_disk(store):
    """The files that are on the disk right now."""
    return lambda: [p for p in store.root.rglob("*") if p.is_file()]


def view_of(chat, people, message_id, viewer="s2") -> dict:
    return next(m for m in chat.list_messages(people["course"].id, people[viewer]) if m["id"] == message_id)


# ---------- sending ----------
def test_a_message_carries_pictures_and_documents(chat, people, on_disk):
    mid = chat.send(people["course"].id, people["s1"], "הפתרון שלי",
                    uploads=[upload("board.png", picture(kind="PNG")), upload("סיכום שיעור 3.pdf")])
    view = view_of(chat, people, mid)
    photo, document = view["files"]
    assert view["body"] == "הפתרון שלי"
    assert photo["image"] and (photo["width"], photo["height"]) == (40, 30)
    assert not document["image"] and document["name"] == "סיכום שיעור 3.pdf" and document["size"] == len(PDF)
    assert len(on_disk()) == 2


def test_files_are_enough_without_text_but_an_empty_message_is_not(chat, people):
    mid = chat.send(people["course"].id, people["s1"], "", uploads=[upload("a.pdf")])
    assert view_of(chat, people, mid)["files"]
    with pytest.raises(ValidationError):
        chat.send(people["course"].id, people["s1"], "", uploads=[])


def test_a_regular_message_has_no_files(chat, people):
    assert view_of(chat, people, chat.send(people["course"].id, people["s1"], "שלום"))["files"] == []


def test_a_muted_chat_takes_no_files_from_students(chat, people, on_disk):
    c = people["course"].id
    chat.set_locked(c, True)
    with pytest.raises(Forbidden):
        chat.send(c, people["s1"], "", uploads=[upload("a.pdf")])
    assert on_disk() == []
    assert chat.send(c, people["lecturer"], "", uploads=[upload("a.pdf")])


# ---------- pictures ----------
def stored_picture(chat, people, store, name, data):
    mid = chat.send(people["course"].id, people["s1"], "", uploads=[upload(name, data)])
    file = chat.files.of([mid])[mid][0]
    return file, Image.open(store.path(file.path))


def test_a_phone_picture_is_made_smaller_turned_up_and_cleaned(chat, people, store):
    """A phone adds to each picture where and when it was taken, and on which device. None of it is kept."""
    exif = Image.Exif()
    exif[0x0112] = 6                       # the phone was held on its side
    exif[0x010F] = "SecretPhone"
    exif.get_ifd(0x8825)[2] = (32.0, 6.0, 1.0)  # the place
    data = picture((3000, 2000), exif=exif, comment=b"SecretPhone")
    file, image = stored_picture(chat, people, store, "IMG_1.JPG", data)
    assert image.size == (file.width, file.height) and max(image.size) == chat_files.SIDE
    assert image.height > image.width      # turned the right way up
    assert not image.getexif() and b"SecretPhone" not in store.path(file.path).read_bytes()
    assert file.size == store.path(file.path).stat().st_size


def test_a_screenshot_stays_sharp_and_an_animation_keeps_moving(chat, people, store):
    _, image = stored_picture(chat, people, store, "screen.png", picture((800, 400), "PNG"))
    assert image.format == "PNG" and image.size == (800, 400)
    frames = [Image.new("RGB", (20, 20), color) for color in ("red", "green", "blue")]
    out = io.BytesIO()
    frames[0].save(out, "GIF", save_all=True, append_images=frames[1:])
    _, image = stored_picture(chat, people, store, "fun.gif", out.getvalue())
    assert image.format == "GIF" and image.n_frames == 3


def test_a_heavy_screenshot_becomes_a_light_picture(chat, people, store, monkeypatch):
    monkeypatch.setattr(chat_files, "MAX_PNG", 100)
    out = io.BytesIO()
    Image.effect_noise((300, 300), 90).convert("RGBA").save(out, "PNG")
    file, image = stored_picture(chat, people, store, "noise.png", out.getvalue())
    assert image.format == "JPEG" and file.name == "noise.jpg"


def test_something_that_only_looks_like_a_picture_is_refused(chat, people, on_disk):
    for data in (b"<script>alert(1)</script>", b"", picture()[:60]):
        with pytest.raises(ValidationError):
            chat.send(people["course"].id, people["s1"], "", uploads=[upload("me.jpg", data)])
    assert on_disk() == []


# ---------- videos ----------
def test_a_phone_video_is_cleaned_and_stays_the_right_way_up(chat, people, store, tmp_path):
    mid = chat.send(people["course"].id, people["s1"], "", uploads=[upload("IMG_2.MOV", video(tmp_path, turned=90))])
    file = chat.files.of([mid])[mid][0]
    assert file.name == "IMG_2.mp4" and file.is_video and not file.is_image
    assert (file.width, file.height) == (48, 64) and 0.9 <= file.seconds <= 1.1
    kept = store.path(file.path).read_bytes()
    assert b"SecretPhone" not in kept and b"+32.1" not in kept and file.size == len(kept)
    with av.open(str(store.path(file.path))) as opened:
        assert [s.type for s in opened.streams] == ["video", "audio"]
        assert next(opened.decode(video=0)).rotation == 90
    cover = Image.open(store.path(file.poster))
    assert cover.size == (48, 64) and cover.getpixel((2, 32))[0] > 150 and cover.getpixel((45, 32))[0] < 60
    view = view_of(chat, people, mid)["files"][0]
    assert view["video"] and not view["image"] and view["seconds"] == 1 and "path" not in view and "poster" not in view


def test_a_video_of_an_iphone_also_plays_on_an_iphone(chat, people, store, tmp_path):
    """Safari plays HEVC only when the file marks it as hvc1."""
    mid = chat.send(people["course"].id, people["s1"], "",
                    uploads=[upload("a.mov", video(tmp_path, codec="libx265", sound=False))])
    assert b"hvc1" in store.path(chat.files.of([mid])[mid][0].path).read_bytes()


def test_a_video_recorded_in_the_browser_is_accepted(chat, people, tmp_path):
    mid = chat.send(people["course"].id, people["s1"], "",
                    uploads=[upload("screen.webm", video(tmp_path, "webm", "libvpx"))])
    file = chat.files.of([mid])[mid][0]
    assert file.name == "screen.webm" and file.is_video and file.seconds > 0.8


def test_something_that_only_looks_like_a_video_is_refused(chat, people, on_disk, tmp_path):
    whole = video(tmp_path)
    for data in (b"<script>alert(1)</script>", b"", whole[:200], picture()):
        with pytest.raises(ValidationError):
            chat.send(people["course"].id, people["s1"], "", uploads=[upload("me.mp4", data)])
    assert on_disk() == []


def test_a_video_may_be_larger_than_a_document_but_not_endless(chat, people, on_disk, monkeypatch, tmp_path):
    data = video(tmp_path)
    monkeypatch.setattr(chat_files, "MAX_BYTES", 100)
    assert chat.send(people["course"].id, people["s1"], "", uploads=[upload("a.mov", data)])
    monkeypatch.setattr(chat_files, "MAX_VIDEO", len(data) - 1)
    assert "לקצר" in refused(chat, people, on_disk, [upload("a.mov", data)])


def test_deleting_a_video_deletes_its_cover_too(chat, people, on_disk, tmp_path):
    mid = chat.send(people["course"].id, people["s1"], "", uploads=[upload("a.mov", video(tmp_path))])
    assert len(on_disk()) == 2
    chat.delete(mid, people["s1"])
    assert on_disk() == []


def test_videos_have_their_own_words(chat, people, tmp_path):
    data, c = video(tmp_path), people["course"].id
    def label(*files):
        return view_of(chat, people, chat.send(c, people["s1"], "", uploads=[upload(*f) for f in files]))["files_label"]
    assert label(("a.mov", data)) == "סרטון"
    assert label(("a.mov", data), ("b.mov", data)) == "2 סרטונים"
    assert label(("a.mov", data), ("b.png", picture(kind="PNG"))) == "2 תמונות וסרטונים"
    assert label(("a.mov", data), ("b.pdf", PDF)) == "2 קבצים"


# ---------- documents ----------
def test_only_documents_and_pictures_are_accepted(chat, people):
    c = people["course"].id
    for name in ("a.pdf", "a.DOCX", "a.pptx", "a.xlsx", "a.zip", "a.txt", "a.py"):
        assert chat.send(c, people["s1"], "", uploads=[upload(name, b"x")])
    for name in ("a.exe", "a.html", "a.svg", "a.js", "a.bat", "a.mkv", "a", "a.pdf.exe", ""):
        with pytest.raises(ValidationError):
            chat.send(c, people["s1"], "", uploads=[upload(name, b"x")])


def test_a_document_name_is_cleaned(chat, people):
    """No folders, and no hidden characters that turn the text around to hide the real ending."""
    mid = chat.send(people["course"].id, people["s1"], "",
                    uploads=[upload("C:\\Users\\me\\a\u202efdp.zip"), upload("x" * 300 + ".pdf")])
    first, second = view_of(chat, people, mid)["files"]
    assert first["name"] == "afdp.zip"
    assert len(second["name"]) <= 120 and second["name"].endswith(".pdf")


# ---------- anonymity ----------
def test_an_anonymous_message_does_not_reveal_the_name_of_the_file(db, chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "", anonymous=True,
                    uploads=[upload("Dana Levi 1.pdf"), upload("Dana Levi 2.docx", b"x"), upload("Dana.png", picture(kind="PNG"))])
    for viewer in ("s2", "lecturer"):
        view = view_of(chat, people, mid, viewer)
        assert [f["name"] for f in view["files"]] == ["קובץ 1.pdf", "קובץ 2.docx", "קובץ 3.png"]
        assert "Dana" not in json.dumps(view, ensure_ascii=False)
    assert chat.search(c, people["s2"], "Dana") == []
    assert "Dana" not in str([tuple(r) for r in db.execute("SELECT * FROM message_files")])


# ---------- what stands for the files where there is only room for a line ----------
def test_replies_pins_stars_and_search_describe_the_files(chat, people):
    c, s1, s2 = people["course"].id, people["s1"], people["s2"]
    two = chat.send(c, s1, "", uploads=[upload("a.png", picture(kind="PNG")), upload("b.jpg", picture())])
    one = chat.send(c, s1, "", uploads=[upload("תקציר.pdf")])
    mixed = chat.send(c, s1, "", uploads=[upload("a.png", picture(kind="PNG")), upload("b.pdf")])
    labels = [view_of(chat, people, mid)["files_label"] for mid in (two, one, mixed)]
    assert labels == ["2 תמונות", "תקציר.pdf", "2 קבצים"]
    single = chat.send(c, s1, "", uploads=[upload("a.png", picture(kind="PNG"))])
    answer = chat.send(c, s2, "תודה", reply_to_id=single)
    assert view_of(chat, people, answer)["reply_to"]["body"] == "תמונה"
    chat.set_star(two, s2, True)
    chat.set_pinned(one, True)
    assert chat.starred(c, s2)[0]["text"] == "2 תמונות"
    assert chat.pinned(c, s2)[0]["text"] == "תקציר.pdf"
    assert [(r["id"], r["text"]) for r in chat.search(c, s2, "תקציר")] == [(one, "תקציר.pdf")]


def test_search_finds_a_document_by_name_also_when_it_came_with_text(chat, people):
    c = people["course"].id
    mid = chat.send(c, people["s1"], "מצרף לכולם", uploads=[upload("homework.pdf")])
    assert [(r["id"], r["text"]) for r in chat.search(c, people["s2"], "homework")] == [(mid, "homework.pdf")]
    assert chat.search(c, people["s2"], "מצרף")[0]["text"] == "מצרף לכולם"


# ---------- deleting ----------
def test_deleting_a_message_deletes_its_files(db, chat, people, on_disk):
    mid = chat.send(people["course"].id, people["s1"], "", uploads=[upload("a.pdf"), upload("b.png", picture(kind="PNG"))])
    with pytest.raises(Forbidden):
        chat.delete(mid, people["s2"])
    assert len(on_disk()) == 2
    chat.delete(mid, people["s1"])
    view = view_of(chat, people, mid)
    assert view["deleted"] and view["files"] == [] and on_disk() == []
    assert db.execute("SELECT COUNT(*) FROM message_files").fetchone()[0] == 0


# ---------- the quiet limits ----------
def refused(chat, people, on_disk, uploads) -> str:
    """Sending is refused, nothing is left behind, and the answer doesn't tell where the limit is."""
    before = len(on_disk())
    messages = len(chat.list_messages(people["course"].id, people["s1"]))
    with pytest.raises(ValidationError) as err:
        chat.send(people["course"].id, people["s1"], "", uploads=uploads)
    assert len(on_disk()) == before and len(chat.list_messages(people["course"].id, people["s1"])) == messages
    assert not re.search(r"\d", err.value.message)
    return err.value.message


def test_too_many_files_at_once(chat, people, on_disk):
    enough = [upload(f"{i}.pdf") for i in range(chat_files.MAX_FILES)]
    assert chat.send(people["course"].id, people["s1"], "", uploads=enough)
    assert "בבת אחת" in refused(chat, people, on_disk, [upload(f"{i}.pdf") for i in range(50)])


def test_one_bad_file_stops_the_whole_message(chat, people, on_disk, monkeypatch):
    monkeypatch.setattr(chat_files, "MAX_BYTES", 1000)
    refused(chat, people, on_disk, [upload("a.pdf"), upload("b.pdf", b"x" * 1001)])
    refused(chat, people, on_disk, [upload("a.pdf"), upload("b.pdf", b"")])


def test_a_person_has_a_daily_amount(db, chat, people, on_disk, monkeypatch):
    monkeypatch.setattr(chat_files, "DAY_BYTES", 250)
    c = people["course"].id
    first = chat.send(c, people["s1"], "", uploads=[upload("a.pdf", b"x" * 200)])
    refused(chat, people, on_disk, [upload("b.pdf", b"x" * 100)])
    assert chat.send(c, people["s2"], "", uploads=[upload("b.pdf", b"x" * 100)])      # someone else still can
    db.execute("UPDATE messages SET created_at = created_at - 86400 WHERE id = ?", (first,))
    assert chat.send(c, people["s1"], "", uploads=[upload("b.pdf", b"x" * 100)])      # and so can they, a day later


def test_a_chat_has_a_total_amount(chat, people, on_disk, monkeypatch):
    monkeypatch.setattr(chat_files, "COURSE_BYTES", 250)
    c = people["course"].id
    first = chat.send(c, people["s2"], "", uploads=[upload("a.pdf", b"x" * 200)])
    refused(chat, people, on_disk, [upload("b.pdf", b"x" * 100)])
    chat.delete(first, people["s2"])                                                  # deleting makes room
    assert chat.send(c, people["s1"], "", uploads=[upload("b.pdf", b"x" * 100)])


def test_files_never_fill_the_disk(chat, people, on_disk, monkeypatch):
    monkeypatch.setattr(chat_files.shutil, "disk_usage", lambda path: SimpleNamespace(free=chat_files.FREE_SPACE))
    refused(chat, people, on_disk, [upload("a.pdf")])


# ---------- HTTP ----------
@pytest.fixture
def site(app):
    """A course with a lecturer and two students, a student from outside, and the addresses of the chat."""
    conn = connect(app.config["DATABASE"])
    users = UserService(conn)
    people = {"lecturer": users.create("l@test.ac.il", "ד״ר מרצה", "lecturer"),
              "student": users.create("s@test.ac.il", "סטודנט", "student"),
              "other": users.create("o@test.ac.il", "סטודנטית", "student"),
              "outsider": users.create("x@test.ac.il", "לא בקורס", "student"),
              "admin": users.find_by_email("admin@test.ac.il")}
    course = CourseService(conn).create("מבוא")
    EnrollmentService(conn).enroll_many(course.id, [people["lecturer"], people["student"], people["other"]])
    conn.close()
    return SimpleNamespace(course=course.id, chat=f"/api/courses/{course.id}/chat", page=f"/courses/{course.id}/chat",
                           **{name: user.id for name, user in people.items()})


def send(client, site, *files, **fields):
    return client.post(site.chat, data={"files": [(io.BytesIO(data), name) for name, data in files], **fields},
                       content_type="multipart/form-data")


def sent_files(client, site) -> list[str]:
    """The addresses of the files of the last message."""
    last = client.get(site.chat).get_json()["messages"][-1]
    return [f"/api/messages/{last['id']}/files/{f['id']}" for f in last["files"]]


def test_members_open_files_and_others_do_not(client, site):
    login(client, site.student)
    answer = send(client, site, ("a.pdf", PDF), ("b.png", picture(kind="PNG")), ("c.txt", b"text"), body="הנה")
    assert answer.status_code == 200 and answer.get_json()["ok"]
    login(client, site.other)
    pdf, png, txt = (client.get(url) for url in sent_files(client, site))
    assert pdf.data == PDF and pdf.mimetype == "application/pdf" and "attachment" not in pdf.headers["Content-Disposition"]
    assert png.mimetype == "image/png" and "private" in png.headers["Cache-Control"]
    assert "attachment" in txt.headers["Content-Disposition"]
    assert {r.headers["X-Content-Type-Options"] for r in (pdf, png, txt)} == {"nosniff"}
    urls = sent_files(client, site)
    login(client, site.outsider)
    assert client.get(urls[0]).status_code == 403
    assert send(client, site, ("a.pdf", PDF)).status_code == 403


def test_a_video_plays_in_parts_and_has_a_cover(client, site, tmp_path):
    """Safari asks for a video in parts, and doesn't play it when the server can't answer that."""
    login(client, site.student)
    assert send(client, site, ("a.mov", video(tmp_path)), ("b.pdf", PDF)).get_json()["ok"]
    url, document = sent_files(client, site)
    part = client.get(url, headers={"Range": "bytes=0-9"})
    assert part.status_code == 206 and len(part.data) == 10 and part.mimetype == "video/mp4"
    assert "attachment" not in part.headers["Content-Disposition"]
    assert client.get(url + "/poster").mimetype == "image/jpeg"
    assert client.get(document + "/poster").status_code == 404
    login(client, site.outsider)
    assert client.get(url + "/poster").status_code == 403


def test_a_file_is_opened_only_through_its_own_message(client, site):
    login(client, site.student)
    send(client, site, ("a.pdf", PDF))
    first = sent_files(client, site)[0]
    client.post(site.chat, json={"body": "בלי קובץ"})
    message_id = client.get(site.chat).get_json()["messages"][-1]["id"]
    assert client.get(f"/api/messages/{message_id}/files/{first.rsplit('/', 1)[1]}").status_code == 404
    client.delete(first.split("/files")[0])
    assert client.get(first).status_code == 404


def test_reply_and_anonymity_also_work_with_files(client, site):
    login(client, site.lecturer)
    client.post(site.chat, json={"body": "שאלה"})
    question = client.get(site.chat).get_json()["messages"][-1]["id"]
    login(client, site.student)
    send(client, site, ("my name.pdf", PDF), body="", reply_to=str(question), anonymous="1")
    login(client, site.other)
    last = client.get(site.chat).get_json()["messages"][-1]
    assert last["anonymous"] and last["reply_to"]["id"] == question and last["files"][0]["name"] == "קובץ.pdf"


def test_a_huge_upload_gets_a_short_answer_and_not_an_error_page(client, site, monkeypatch):
    monkeypatch.setattr(chat_files, "MAX_UPLOAD", 1000)
    login(client, site.student)
    answer = send(client, site, ("a.pdf", b"x" * 5000))
    assert answer.status_code == 400 and not re.search(r"\d", answer.get_json()["error"])


def test_everyone_gets_the_plus_and_only_managers_get_the_poll(client, site):
    for name, polls in (("student", False), ("lecturer", True), ("admin", True)):
        login(client, getattr(site, name))
        html = client.get(site.page).get_data(as_text=True)
        assert "תמונות וסרטונים" in html and 'accept="image/*,video/*"' in html
        assert 'id="camera-open"' in html and 'capture="environment"' in html and "js/chat_camera.js" in html
        assert 'id="plus-open"' in html and 'id="chat-photos"' in html and 'id="chat-documents"' in html
        assert ('data-open-dialog="poll-dialog"' in html) is polls


def test_the_course_page_describes_the_last_message_with_files(client, site):
    login(client, site.student)
    send(client, site, ("a.png", picture(kind="PNG")), ("b.png", picture(kind="PNG")))
    assert "2 תמונות" in client.get(f"/courses/{site.course}").get_data(as_text=True)
