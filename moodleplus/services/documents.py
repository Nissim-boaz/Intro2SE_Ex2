"""Reading a submission for the AI: text when possible, and the whole file (a PDF or a picture) when the model needs
to see it itself. This file reads one document; a ZIP with a project in it is read in projects.py."""
from __future__ import annotations

import codecs
import html
import json
import re
import zipfile
from base64 import b64decode
from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
from typing import Callable, Iterable, NamedTuple

IMAGE_MIME = {".png": "image/png", ".jpg": "image/jpeg", ".jpeg": "image/jpeg", ".webp": "image/webp",
              ".heic": "image/heic", ".heif": "image/heif"}
# The free tier of Gemini takes up to 250,000 tokens a minute, so this is the most that one submission can use. The rest
# is for the assignment itself, the sample solution and the instructions
MAX_TOKENS = 215_000
PAGE_TOKENS = 560             # of a PDF, as Gemini counts it
PICTURE_TOKENS = 1_150
MAX_BLOBS = 14 * 1024 * 1024  # all the files sent as they are. In base64 it is a third more, and 20MB is the limit
MAX_PICTURES = 40             # in one submission
SMALLEST_PICTURE = 1000       # bytes. Smaller ones are bullets and lines
# a small file can open to gigabytes, by mistake or on purpose, so no more than this is ever taken to the memory
MAX_DOCUMENT = 100 * 1024 * 1024  # one file
MAX_XML = 40 * 1024 * 1024        # the text inside a Word file or a presentation
MAX_TEXT = 2 * 1024 * 1024        # characters. A longer text doesn't fit in one request anyway

CODE, DOCUMENT, OUTLINE, ATTACHED = "code", "document", "outline", "attached"


class Blob(NamedTuple):
    """A whole file that the model looks at itself."""

    mime: str
    data: bytes
    label: str = ""   # what it is, so the prompt can point at it: "docs/classes.png", "תמונה 3"
    pages: int = 0    # of a PDF


class Part(NamedTuple):
    """The text of one file.

    kind: CODE is a plain text file, where a line number means something. DOCUMENT is text taken out of Word, a
    presentation or a notebook. OUTLINE is only the names of the classes and functions of a file that was too long.
    ATTACHED is the text of a PDF that the model gets whole: it isn't in the prompt, and is kept for the checks done
    here (copying, and hidden text).
    """

    name: str
    text: str
    kind: str = CODE


class Note(NamedTuple):
    """Something that wasn't read: why, in Hebrew, and which files."""

    reason: str
    names: tuple[str, ...] = ()

    def short(self, limit: int = 4) -> str:
        """'לא נקראו: a.py, b.py ועוד 5'. For people a few names are enough, and the model gets all of them."""
        names = self.names if len(self.names) <= limit + 1 else self.names[:limit]
        more = f" ועוד {len(self.names) - limit}" if len(names) < len(self.names) else ""
        return f"{self.reason}: {', '.join(names)}{more}" if names else self.reason


@dataclass
class Document:
    """What the AI gets from one submission, and what it doesn't get."""

    name: str
    parts: list[Part] = field(default_factory=list)
    blobs: list[Blob] = field(default_factory=list)
    links: list[str] = field(default_factory=list)    # web addresses the document links to
    missed: list[Note] = field(default_factory=list)   # work of the student that the AI didn't read
    skipped: list[Note] = field(default_factory=list)  # what isn't read on purpose (libraries, logs)
    files: int = 1    # how many files were read
    is_project: bool = False  # a ZIP or a project from GitHub, so every file is shown under its own name
    error: str = ""

    @property
    def text(self) -> str:
        """All the text, for comparing submissions."""
        return "\n\n".join(p.text for p in self.parts)

    @property
    def attached(self) -> bool:
        """The model gets whole files, and not only text."""
        return bool(self.blobs)

    @property
    def readable(self) -> bool:
        """There is something for the AI to read."""
        return bool(self.blobs or any(p.text.strip() for p in self.parts))

    @property
    def tokens(self) -> int:
        """About how much of the request it takes."""
        return (sum(tokens(p.text) for p in self.parts if p.kind != ATTACHED)
                + sum(max(b.pages, 5) * PAGE_TOKENS if b.mime == "application/pdf" else PICTURE_TOKENS for b in self.blobs))


def together(file: Document, code: Document) -> Document:
    """The submitted file (a report, or a page with names and a link) and the code from GitHub, as one submission."""
    if not (file.is_project or file.error):
        file.blobs = [b if b.label == file.name else b._replace(label=f"{file.name}, {b.label}") for b in file.blobs]
    problems = [Note(doc.error, (doc.name,)) for doc in (file, code) if doc.error]
    return Document(file.name, file.parts + code.parts, file.blobs + code.blobs, file.links + code.links,
                    problems + file.missed + code.missed, file.skipped + code.skipped,
                    sum(doc.files for doc in (file, code) if not doc.error), is_project=True)


def without_marks(text: str) -> str:
    """Without the invisible marks of text direction, which can hide in the middle of a word or of an address."""
    return re.sub(r"[\u200b-\u200f\u202a-\u202e\u2066-\u2069]", "", text)


def tokens(text: str) -> int:
    """About how many tokens a text is: close to one for each word or sign, and more for long words and for Hebrew.
    On our own project this was within 15% of Gemini's count for every kind of file, and within 2% in all."""
    return round(sum(1 + (len(m) - 1) // 7 if m.isascii() else (len(m) + 1) / 2.2
                     for m in re.findall(r"[A-Za-z_]+|\d|[^\x00-\x7f]+|[^\w\s]", text)))


def read_document(path: Path, name: str, room: int = MAX_BLOBS, budget: int = MAX_TOKENS) -> Document:
    """Read a submission file. Never raises: a problem is put in doc.error, in Hebrew, for the lecturer.
    What still fits in the request: room is in bytes of whole files, and budget is in tokens."""
    try:
        if Path(name).suffix.lower() == ".zip":
            from .projects import read_archive

            doc = read_archive(Path(path), budget, room)
            doc.name = name
        else:
            with open(path, "rb") as file:
                doc = read_bytes(name, file.read(MAX_DOCUMENT + 1), room, budget)
    except OSError:
        return Document(name, error="הקובץ לא נמצא")
    except Exception:  # a broken file doesn't stop the whole check
        return Document(name, error="לא הצלחתי לקרוא את הקובץ")
    if not doc.error and not doc.readable:
        doc.error = "הקובץ ריק או שאין בו טקסט"
    return doc


def read_bytes(name: str, data: bytes, room: int = MAX_BLOBS, budget: int = MAX_TOKENS) -> Document:
    """Read one file (not a ZIP) by its type. Raises if the file is broken."""
    ext = Path(name).suffix.lower()
    doc = Document(name)
    if len(data) > MAX_DOCUMENT and ext in (".pdf", ".docx", ".pptx", ".ipynb"):
        doc.error = "הקובץ גדול מדי"
    elif ext == ".pdf":
        _read_pdf(doc, data, room, budget)
    elif ext in (".docx", ".pptx"):
        _read_office(doc, data, ext, room)
    elif ext == ".ipynb":
        _read_notebook(doc, data, room)
    elif ext in IMAGE_MIME:
        if len(data) <= room:
            doc.blobs.append(Blob(IMAGE_MIME[ext], data, name))
        else:
            doc.error = "התמונה גדולה מדי"
    elif is_text(ext, data):
        doc.parts.append(Part(name, decode_text(data[:4 * MAX_TEXT + 4])))  # a character is up to 4 bytes
    else:
        doc.error = f"ה-AI לא יודע לקרוא קבצי {ext or 'מהסוג הזה'}"
    doc.parts = [_beginning(part, budget, doc) if part.kind != ATTACHED else part for part in doc.parts]
    return doc


def _beginning(part: Part, budget: int, doc: Document) -> Part:
    """The part, or only its beginning if it is too long, and then the lecturer is told."""
    text = part.text[:MAX_TEXT]
    size = tokens(text)
    if size > budget:
        text = text[:len(text) * max(budget, 0) // size]
    if len(text) == len(part.text):
        return part
    doc.missed.append(Note("קובץ ארוך מאוד, ולכן נקראה רק ההתחלה שלו", (part.name,)))
    return part._replace(text=text)


# ---------- plain text ----------
_NEVER_TEXT = {".exe", ".dll", ".class", ".jar", ".doc", ".xls", ".ppt", ".rar", ".7z", ".gif", ".bmp", ".mp3", ".mp4"}


def is_text(ext: str, data: bytes) -> bool:
    """Is this a text file? Decided by the content, so code in any language is read and not only a list of types."""
    if ext in _NEVER_TEXT:
        return False
    return data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" not in data[:8000]


def decode_text(data: bytes) -> str:
    """Text in the encodings that students' computers save: UTF-8, UTF-16, and the old one of Windows in Hebrew.
    The data may be only the beginning of a file, so half a letter at its end is dropped."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff"):
        text = data.decode("utf-16", "replace")
    else:
        try:
            text = codecs.getincrementaldecoder("utf-8-sig")().decode(data)
        except UnicodeDecodeError:
            text = data.decode("cp1255", "replace")
    return text.replace("\r\n", "\n").replace("\r", "\n")


# ---------- PDF ----------
def _read_pdf(doc: Document, data: bytes, room: int, budget: int) -> None:
    """The PDF itself goes to the model: text pulled out of a PDF breaks math (fractions, integrals, powers), and is
    junk for handwriting or scans. The text is used only when the file is too big to send."""
    fits = len(data) <= room
    try:
        pages, doc.links = pdf_pages(data)
        fits = fits and len(pages) * PAGE_TOKENS <= budget
    except Exception:  # pypdf can't read every PDF, and the model may still read the file itself
        if not fits or b"%%EOF" not in data[-2048:]:  # but not a file that is cut in the middle: Google refuses it
            raise
        pages = []
    if fits:
        doc.blobs.append(Blob("application/pdf", data, doc.name, len(pages)))
    else:
        doc.missed.append(Note("הקובץ גדול מדי, ולכן נקרא ממנו רק הטקסט, בלי התמונות", (doc.name,)))
    if any(pages):
        doc.parts.append(Part(doc.name, "\n\f".join(pages), ATTACHED if fits else DOCUMENT))  # \f: a new page


def pdf_pages(data: bytes, limit: int = 60) -> tuple[list[str], list[str]]:
    """The text of each page (up to `limit` pages), and the addresses that the document links to."""
    from pypdf import PdfReader

    pages, links = [], []
    for i, page in enumerate(PdfReader(BytesIO(data)).pages):
        pages.append((page.extract_text() or "") if i < limit else "")
        for note in page.get("/Annots") or []:
            action = note.get_object().get("/A") or {}
            if "/URI" in action:
                links.append(str(action["/URI"]))
    return pages, links


# ---------- Word and PowerPoint ----------
class _Pictures:
    """Collects the pictures of one document: each gets a number, and a mark in the text where it appears."""

    def __init__(self, doc: Document, room: int):
        self.doc = doc
        self.room = room
        self.marks: dict[str, str] = {}
        self.unread = 0

    def mark(self, key: str, ext: str, size: int, load: Callable[[], bytes]) -> str:
        """The mark to put in the text for this picture. The same picture twice (a logo) is sent once."""
        if key in self.marks:
            return self.marks[key]
        if size < SMALLEST_PICTURE:
            mark = ""
        elif ext not in IMAGE_MIME or size > self.room or len(self.doc.blobs) >= MAX_PICTURES:
            self.unread += 1
            mark = "[תמונה שלא נקראה]"
        else:
            label = f"תמונה {len(self.doc.blobs) + 1}"
            self.doc.blobs.append(Blob(IMAGE_MIME[ext], load(), label))
            self.room -= size
            mark = f"[{label}]"
        self.marks[key] = mark
        return mark

    def report(self) -> None:
        """Tell the lecturer about the pictures that weren't sent."""
        if self.unread:
            self.doc.missed.append(Note(f"תמונות מתוך המסמך שלא נקראו ({self.unread})", (self.doc.name,)))


def _read_office(doc: Document, data: bytes, ext: str, room: int) -> None:
    """The text of a .docx, or of a .pptx slide by slide. A diagram pasted into the document is often the main part of
    the work, so the pictures are sent too, and the text says where each one is: [תמונה 3]."""
    pictures = _Pictures(doc, room)
    with zipfile.ZipFile(BytesIO(data)) as z:
        if sum(i.file_size for i in z.infolist() if i.filename.endswith((".xml", ".rels"))) > MAX_XML:
            raise ValueError("too much text")
        if ext == ".docx":
            text = _page_text(z, "word/document.xml", "w:p", doc, pictures)
        else:
            slides = sorted((n for n in z.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)),
                            key=lambda n: int(re.search(r"\d+", n).group()))
            text = "\n\n".join(f"--- שקף {i + 1} ---\n" + _page_text(z, n, "a:p", doc, pictures)
                               for i, n in enumerate(slides))
    pictures.report()
    doc.parts.append(Part(doc.name, text, DOCUMENT))


def _entry(z: zipfile.ZipFile, name: str, most: int) -> bytes:
    """One of the files inside a Word file. With a limit, because the size that is written in the ZIP can be a lie."""
    with z.open(name) as stream:
        return stream.read(most)


def _page_text(z: zipfile.ZipFile, page: str, paragraph_tag: str, doc: Document, pictures: _Pictures) -> str:
    """The text of one XML page, with a mark for each picture. The addresses it links to are added to doc.links."""
    folder, _, file = page.rpartition("/")
    relations = {}
    listed = f"{folder}/_rels/{file}.rels"
    if listed in z.namelist():
        for tag in re.findall(r"<Relationship\b[^>]*>", _entry(z, listed, MAX_XML).decode("utf-8", "replace")):
            found = dict(re.findall(r'(\w+)="([^"]*)"', tag))
            relations[found.get("Id", "")] = html.unescape(found.get("Target", ""))
    doc.links += [target for target in relations.values() if target.startswith("http")]

    def picture(match: re.Match) -> str:
        target = str(Path(folder, relations.get(match.group(1), "")).as_posix())
        while "/../" in target:
            target = re.sub(r"[^/]+/\.\./", "", target, count=1)
        if target not in z.namelist():
            return ""
        size = z.getinfo(target).file_size
        return pictures.mark(target, Path(target).suffix.lower(), size, lambda: _entry(z, target, size))

    xml = _entry(z, page, MAX_XML).decode("utf-8", "replace")
    xml = re.sub(r"<mc:Fallback>.*?</mc:Fallback>", "", xml, flags=re.DOTALL)  # the same thing again, for old versions
    xml = re.sub(r'<(?:a:blip|v:imagedata)\b[^>]*?r:(?:embed|id)="([^"]+)"[^>]*>', picture, xml)
    xml = re.sub(rf"</{paragraph_tag}>|<w:br\b[^>]*>", "\n", xml)
    return html.unescape(re.sub(r"<[^>]+>", "", xml))


# ---------- Jupyter notebooks ----------
def _read_notebook(doc: Document, data: bytes, room: int) -> None:
    """The cells one after the other, with what they printed and the plots they drew."""
    pictures = _Pictures(doc, room)
    cells = []
    for i, cell in enumerate(json.loads(data.decode("utf-8", "replace")).get("cells", [])):
        lines = [f"[תא {i + 1}]", _joined(cell.get("source"))]
        for j, out in enumerate(cell.get("outputs") or []):
            shown = out.get("data") or {}
            printed = _joined(out.get("text") or shown.get("text/plain") or out.get("evalue"))[:1000]
            if printed.strip():
                lines.append("פלט: " + printed)
            if "image/png" in shown:
                plot = b64decode(_joined(shown["image/png"]))
                lines.append(pictures.mark(f"{i}-{j}", ".png", len(plot), lambda: plot))
        cells.append("\n".join(lines))
    pictures.report()
    doc.parts.append(Part(doc.name, "\n\n".join(cells), DOCUMENT))


def _joined(source: str | Iterable[str] | None) -> str:
    """Notebooks keep a text as one string, or as a list of lines."""
    return source if isinstance(source, str) else "".join(source or [])


# ---------- similarity between submissions (possible copying) ----------
_WORD = re.compile(r"[\w֐-׿]{2,}")


def shingles(text: str, size: int = 5) -> set[int]:
    """All runs of `size` words in a row (words of 2+ letters, Hebrew included). Used to compare submissions.
    Each run is kept as a number, because a class of whole projects would take gigabytes as text."""
    words = _WORD.findall(text.lower())
    return {hash(tuple(words[i:i + size])) for i in range(len(words) - size + 1)}


def similarity(a: set, b: set) -> float:
    """Jaccard: the share of 5-word runs that the two submissions have in common (0 to 1)."""
    if not a or not b:
        return 0.0
    return len(a & b) / len(a | b)
