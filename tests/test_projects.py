"""Reading a whole submission for the AI: every code file of a project, the reports and diagrams next to it,
and an honest list of what wasn't read."""
import io
import struct
import tracemalloc
import zipfile

import pytest
from pypdf import PdfWriter

from moodleplus.services.documents import CODE, OUTLINE, read_document, tokens
from moodleplus.services.projects import read_archive

PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 6000


def pdf(link: str = "", padding: int = 0) -> bytes:
    """A real one-page PDF, with a link in it if asked for."""
    writer = PdfWriter()
    writer.add_blank_page(200, 200)
    if link:
        writer.add_uri(0, link, [0, 0, 100, 20])
    writer.add_metadata({"/Note": "x" * padding})
    out = io.BytesIO()
    writer.write(out)
    return out.getvalue()


def zipped(files: dict) -> bytes:
    """A ZIP with these files: {name: text or bytes}."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for name, body in files.items():
            z.writestr(name, body)
    return out.getvalue()


def names(doc) -> list[str]:
    return [p.name for p in doc.parts]


def said(notes) -> str:
    return "\n".join(note.short(99) for note in notes)


def notes(doc) -> str:
    return said(doc.missed + doc.skipped)


# ---------- all the code, in the order that matters ----------
def test_the_code_comes_before_the_tests_and_the_styles():
    doc = read_archive(zipped({
        "shop-main/static/style.css": "body {}", "shop-main/tests/test_app.py": "def test_x(): pass",
        "shop-main/src/app.py": "print('app')", "shop-main/docs/design.md": "# Design", "shop-main/README.md": "# Shop"}))
    # the folder GitHub wraps the project in is dropped from the names
    assert names(doc) == ["README.md", "docs/design.md", "src/app.py", "tests/test_app.py", "static/style.css"]
    assert "print('app')" in doc.text and doc.missed == []


def test_a_project_that_is_too_big_says_which_files_were_left_out():
    files = {"README.md": "# x", "app.py": "a = 1\n" * 100, "page.html": "<p>hello</p>\n" * 100, "a.css": "b { c: 1 }\n" * 900}
    doc = read_archive(zipped(files), budget=1500)
    assert names(doc) == ["README.md", "app.py", "page.html"]  # the code first, and the styles only if there is room
    assert [note.names for note in doc.missed] == [("a.css",)]
    assert sum(tokens(p.text) for p in doc.parts) <= 1500


def test_a_file_that_does_not_fit_still_shows_its_functions():
    big = "\n".join(f"def test_case_{i}():\n    assert add({i}, 1) == {i + 1}\n" for i in range(60))
    doc = read_archive(zipped({"app.py": "def add(a, b):\n    return a + b", "tests/test_app.py": big}), budget=900)
    app, tests = doc.parts
    assert app.kind == "code" and tests.kind == OUTLINE
    assert "def test_case_59" in tests.text and "assert" not in tests.text
    assert doc.missed[0].names == ("tests/test_app.py",) and "שמות" in doc.missed[0].reason
    # with a little more room it is read whole, and there is nothing to report
    assert read_archive(zipped({"app.py": "def add(a, b):\n    return a + b", "tests/test_app.py": big})).missed == []


def test_when_the_only_file_is_too_long_its_beginning_is_read():
    doc = read_archive(zipped({"app.py": "x = 1\n" * 1000}), budget=900)
    assert names(doc) == ["app.py"] and 500 < tokens(doc.text) <= 900
    assert doc.missed[0].names == ("app.py",) and "ההתחלה" in doc.missed[0].reason


def test_in_a_big_project_the_documents_leave_room_for_the_code():
    files = {f"docs/plan{i}.md": "הסבר על התכנון " * 100 for i in range(9)} | {f"src/part{i}.py": "x = 1\n" * 100 for i in range(3)}
    doc = read_archive(zipped(files), budget=2000)
    assert [n for n in names(doc) if n.endswith(".py")] == ["src/part0.py", "src/part1.py", "src/part2.py"]
    assert "docs/plan0.md" in names(doc) and "docs/plan8.md" in notes(doc)


def test_in_a_big_project_the_code_is_read_from_its_center():
    helper = "def helper():\n" + "    y = 2\n" * 150
    files = {f"tools/extra{i}.py": helper for i in range(6)}
    files |= {"board.py": "class Board:\n" + "    size = 8\n" * 200, "main.py": "from board import Board\n" + "Board()\n" * 100,
              "player.py": "import board\n", "view.py": "import board\n", "tests/test_board.py": helper * 2,
              "pages/a.html": "<p>hello</p>\n" * 60, "pages/b.html": "<p>hello</p>\n" * 200}
    doc = read_archive(zipped(files), budget=2200)
    kinds = {p.name: p.kind for p in doc.parts}
    # where the program starts and the file that all the others use are read whole, also when they are the longest
    assert kinds["main.py"] == kinds["board.py"] == CODE
    # and of every other file at least the names are known, also when the pages could fill the room
    assert len(kinds) == 11 and OUTLINE in kinds.values() and "tools/extra5.py" in notes(doc)
    assert kinds["tests/test_board.py"] == OUTLINE and sum(tokens(p.text) for p in doc.parts) <= 2200


def test_token_estimate_counts_words_signs_and_hebrew():
    # the formula was compared to Gemini's own count on this project: 330,764 tokens, and the estimate was 2% off
    assert 16 <= tokens("def add(first, second):\n    return first + second  # the sum of both numbers") <= 22
    assert 8 <= tokens("הסטודנט הגיש דיאגרמת רצף") <= 13
    assert tokens("") == 0


def test_a_long_single_document_is_cut_to_fit(tmp_path):
    path = tmp_path / "essay.txt"
    path.write_text("מילה " * 5000, encoding="utf-8")
    doc = read_document(path, "essay.txt", budget=2000)
    assert 1500 < tokens(doc.text) <= 2000 and "ההתחלה" in doc.missed[0].reason
    assert read_document(path, "essay.txt").missed == []


def test_libraries_and_generated_files_are_counted_and_not_read():
    doc = read_archive(zipped({
        "app.js": "run()", "node_modules/left-pad/index.js": "module.exports = 1", "node_modules/a/b.js": "2",
        "package-lock.json": "{}", "static/jquery.min.js": "!function(){}", ".git/config": "[core]",
        "js/bootstrap.bundle.js": "var a;\n" * 20_000, "myenv/pyvenv.cfg": "home=x", "myenv/Lib/six.py": "x",
        "__pycache__/app.cpython-313.pyc": b"\x00\x01", "__MACOSX/._app.js": b"\x00"}))
    assert names(doc) == ["app.js"] and doc.missed == []
    assert all(name in notes(doc) for name in ("node_modules (2)", "package-lock.json", "bootstrap.bundle.js", "myenv"))
    assert "__MACOSX" not in notes(doc)  # a Mac adds this by itself, nothing to say about it


def test_a_build_folder_is_read_only_when_there_is_no_other_code():
    built = {"build/index.html": "<p>", "build/app.js": "a()"}
    assert names(read_archive(zipped({"src/App.jsx": "x", **built}))) == ["src/App.jsx"]
    assert names(read_archive(zipped({"notes.txt": "x", **built}))) == ["notes.txt", "build/app.js", "build/index.html"]


def test_a_file_with_secrets_stays_on_the_server():
    doc = read_archive(zipped({"app.py": "x", ".env": "API_KEY=abc123", "keys/server.pem": "-----BEGIN",
                               ".env.example": "API_KEY="}))
    assert names(doc) == ["app.py", ".env.example"]
    assert "abc123" not in doc.text and ".env" in notes(doc) and "server.pem" in notes(doc)


def test_only_the_beginning_of_logs_and_data_is_read():
    rows = "\n".join(f"{i},packet,{i * 7}" for i in range(20_000))
    doc = read_archive(zipped({"analyze.py": "import csv", "captures/run.csv": rows, "small.csv": "a,b\n1,2",
                               "tests/test_a.py": "ok"}))
    assert names(doc)[:2] == ["analyze.py", "tests/test_a.py"]  # the data comes last
    part = next(p for p in doc.parts if p.name == "captures/run.csv")
    assert part.text.startswith("0,packet,0") and len(part.text) < 5000
    assert next(p for p in doc.parts if p.name == "small.csv").text == "a,b\n1,2"
    assert "captures/run.csv" in notes(doc) and doc.missed == []  # data isn't what the student wrote
    full = read_archive(zipped({"analyze.py": "import csv", "captures/run.csv": rows}), budget=300)
    assert "captures/run.csv" in said(full.skipped) and full.missed == []


def test_kinds_of_files_that_cannot_be_read_are_listed_by_type():
    doc = read_archive(zipped({"a.py": "x", "cap/1.pcapng": b"\x0a\x0d\x00\x00", "cap/2.pcapng": b"\x0a\x00",
                               "Main.class": b"\xca\xfe\x00", "strange.bin2": b"\x00\x01\x02"}))
    assert names(doc) == ["a.py"]
    assert "2 קובצי pcapng" in notes(doc) and "bin2" in notes(doc)


def test_a_text_file_of_any_type_is_read():
    doc = read_archive(zipped({"Dockerfile": "FROM python", "build.kts": "plugins {}", "schema.prisma": "model A"}))
    assert sorted(names(doc)) == ["Dockerfile", "build.kts", "schema.prisma"]


# ---------- reports and pictures ----------
def test_a_report_and_diagrams_are_sent_as_files():
    doc = read_archive(zipped({
        "code/app.py": "x", "report.pdf": pdf(), "docs/assets/classes.png": PNG, "sequence.png": PNG,
        "README.md": "![screen](static/home%20page.png)", "static/home page.png": PNG,
        **{f"static/icons/i{n}.png": PNG for n in range(50)}}))
    # not the icons, which are part of the site itself
    assert [b.label for b in doc.blobs] == ["report.pdf", "docs/assets/classes.png", "sequence.png", "static/home page.png"]
    assert [b.mime for b in doc.blobs] == ["application/pdf", "image/png", "image/png", "image/png"]
    assert doc.blobs[0].pages == 1 and "50" in notes(doc) and doc.files == 6


def test_a_zip_of_scanned_pages_sends_all_of_them():
    doc = read_archive(zipped({f"page{n}.jpg": PNG for n in (1, 2, 10)}))
    assert [b.label for b in doc.blobs] == ["page1.jpg", "page2.jpg", "page10.jpg"] and doc.readable


def test_files_that_do_not_fit_in_one_request_are_reported():
    doc = read_archive(zipped({"report.pdf": pdf(), "zz.pdf": pdf(padding=9000), "scan.png": PNG}), room=5000)
    assert [b.label for b in doc.blobs] == ["report.pdf"]
    assert "zz.pdf" in said(doc.missed) and "scan.png" in said(doc.missed)


def test_one_broken_file_does_not_stop_the_whole_project():
    # Google refuses a request with a broken PDF in it, so the project would not be checked at all
    doc = read_archive(zipped({"app.py": "x", "bad.pdf": b"%PDF-1.4 cut", "bad.docx": b"PK cut", "bad.ipynb": "{"}))
    assert names(doc) == ["app.py"] and doc.blobs == []
    assert all(name in said(doc.missed) for name in ("bad.pdf", "bad.docx", "bad.ipynb"))


def test_a_word_report_keeps_its_pictures_in_place(tmp_path):
    xml = ('<w:document xmlns:w="w" xmlns:a="a" xmlns:r="r"><w:p><w:t>דיאגרמת מחלקות:</w:t></w:p>'
           '<w:p><w:drawing><a:blip r:embed="rId7"/></w:drawing></w:p><w:p><w:t>סוף</w:t></w:p>'
           '<w:p><w:hyperlink r:id="rId9"><w:t>הקוד שלנו</w:t></w:hyperlink></w:p></w:document>')
    rels = ('<Relationships><Relationship Id="rId7" Target="media/image1.png"/>'
            '<Relationship Id="rId9" Target="https://github.com/dana/shop" TargetMode="External"/></Relationships>')
    data = zipped({"word/document.xml": xml, "word/_rels/document.xml.rels": rels, "word/media/image1.png": PNG})
    path = tmp_path / "report.docx"
    path.write_bytes(data)
    doc = read_document(path, "report.docx")
    assert doc.text.split("\n")[:3] == ["דיאגרמת מחלקות:", "[תמונה 1]", "סוף"]
    assert [(b.mime, b.data, b.label) for b in doc.blobs] == [("image/png", PNG, "תמונה 1")]
    assert doc.links == ["https://github.com/dana/shop"]
    # inside a project, the picture's label also says which document it is from
    inside = read_archive(zipped({"app.py": "x", "docs/report.docx": data}))
    assert [b.label for b in inside.blobs] == ["docs/report.docx, תמונה 1"]


# ---------- files from all kinds of computers ----------
def test_hebrew_names_and_old_encodings_are_readable():
    data = bytearray(zipped({"xxxxx 1.txt": "שלום".encode("cp1255"), "u16.txt": "עולם".encode("utf-16")}))
    data = bytes(data).replace(b"xxxxx 1.txt", "הקלטה 1.txt".encode("cp862"))  # how Windows writes a ZIP
    doc = read_archive(data)
    assert {p.name: p.text for p in doc.parts} == {"הקלטה 1.txt": "שלום", "u16.txt": "עולם"}


def test_a_zip_with_a_password_or_a_broken_one_gets_a_clear_message(tmp_path):
    data = bytearray(zipped({"app.py": "x"}))
    data[6] |= 1  # the "encrypted" bit, in the file's header and in the list at the end of the ZIP
    data[data.index(b"PK\x01\x02") + 8] |= 1
    assert "סיסמה" in read_archive(bytes(data)).error
    path = tmp_path / "broken.zip"
    path.write_bytes(b"PK\x03\x04 not really")
    assert read_document(path, "broken.zip").error


def test_hebrew_data_is_readable_also_when_it_is_cut_inside_a_letter():
    rows = "שם,ציון\n" + "נועה לוי,90\n" * 200_000  # over 2MB, so only the beginning is read. A Hebrew letter is two bytes
    doc = read_archive(zipped({"analyze.py": "x", "a.csv": rows, "b.csv": "#" + rows, "c.csv": "##" + rows}))
    assert [p.text.lstrip("#")[:19] for p in doc.parts[1:]] == ["שם,ציון\nנועה לוי,90"] * 3


HUGE = 15_000_000
PICTURE = '<w:document><w:p><a:blip r:embed="rId7"/></w:p></w:document>'
RELATION = '<Relationships><Relationship Id="rId7" Target="media/a.png"/></Relationships>'


def bomb(name: str, lie: bool = False, **others: str) -> bytes:
    """A ZIP that is small until it is opened. lie: it also says that the big file in it is small."""
    data = zipped({name: b" " * HUGE, **others})
    return data.replace(struct.pack("<I", HUGE), struct.pack("<I", 90)) if lie else data


@pytest.mark.parametrize("name, make, message", [
    ("code.zip", lambda: bomb("bomb.txt"), "bomb.txt"),
    ("code.zip", lambda: bomb("essay.docx"), "גדול מדי, ולכן לא נקרא: essay.docx"),
    ("essay.docx", lambda: bomb("word/document.xml"), "לא הצלחתי לקרוא"),
    ("essay.docx", lambda: bomb("word/document.xml", lie=True), "לא הצלחתי לקרוא"),
    ("essay.docx", lambda: bomb("word/media/a.png", **{"word/document.xml": PICTURE, "word/_rels/document.xml.rels": RELATION}),
     "תמונות מתוך המסמך שלא נקראו (1)"),
    ("notes.txt", lambda: b"a " * (HUGE // 2), "רק ההתחלה"),
], ids=["text", "word in a zip", "word", "word that lies", "picture", "one long text"])
def test_a_file_that_blows_up_does_not_fill_the_memory(name, make, message, tmp_path, monkeypatch):
    for module, limit, size in (("documents", "MAX_DOCUMENT", 10_000_000), ("projects", "MAX_DOCUMENT", 10_000_000),
                                ("documents", "MAX_XML", 4_000_000), ("documents", "MAX_TEXT", 200_000),
                                ("documents", "MAX_BLOBS", 1_400_000)):  # a tenth of the real limits, so the test is fast
        monkeypatch.setattr(f"moodleplus.services.{module}.{limit}", size)
    path = tmp_path / name
    path.write_bytes(make())
    tracemalloc.start()
    try:
        doc = read_document(path, name)
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert most < 14_000_000
    assert message in notes(doc) + doc.error


def test_a_big_zip_is_read_from_the_disk(tmp_path):
    path = tmp_path / "project.zip"
    with zipfile.ZipFile(path, "w") as z:  # not compressed: a project with a long recording next to the code
        z.writestr("app.py", "print(1)")
        z.writestr("call.pcapng", b"\x00" * HUGE)
    tracemalloc.start()
    try:
        doc = read_document(path, "project.zip")
        most = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert names(doc) == ["app.py"] and most < 2_000_000


def test_an_archive_inside_the_archive_is_reported():
    doc = read_archive(zipped({"readme.txt": "ראו את הקוד", "code.zip": zipped({"a.py": "x"}), "old.rar": b"Rar!\x00"}))
    assert "code.zip" in said(doc.missed) and "old.rar" in said(doc.missed)


@pytest.mark.parametrize("files", [{}, {"empty/": ""}, {"song.mp3": b"\x00\x01"}])
def test_nothing_to_read_is_an_error(files, tmp_path):
    path = tmp_path / "x.zip"
    path.write_bytes(zipped(files))
    assert read_document(path, "x.zip").error
