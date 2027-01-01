"""Reading a whole project (a ZIP that was uploaded, or downloaded from GitHub) for the AI.

A project holds far more than what the student wrote, so its files are sorted first. What the student wrote is read in
full, in the order that explains the project: README, documents, code, settings, pages, tests, styles. Libraries and
generated files are only counted, and long logs are sampled. A very big project doesn't fit in one request, and then its
last files give only the names of their classes and functions. Whatever was left out is listed in words, both for the
lecturer and for the AI, which must not take points off for something it wasn't shown."""
from __future__ import annotations

import re
import zipfile
import zlib
from collections import Counter
from io import BytesIO
from pathlib import Path, PurePosixPath
from typing import NamedTuple
from urllib.parse import unquote

from .documents import (CODE, DOCUMENT, IMAGE_MIME, MAX_BLOBS, MAX_DOCUMENT, MAX_PICTURES, MAX_TOKENS, OUTLINE,
                        PAGE_TOKENS, PICTURE_TOKENS, SMALLEST_PICTURE, Document, Note, Part, decode_text, is_text,
                        read_bytes, tokens)

MAX_FILE = 2 * 1024 * 1024       # a bigger text file is data, not something that a student wrote
MAX_UNPACKED = 80 * 1024 * 1024  # all the text together, so a ZIP that blows up can't fill the memory
DATA_SAMPLE = 3_000              # characters from the beginning of a data file

# folders of code that somebody else wrote, or that a program keeps for itself
LIBRARIES = {"node_modules", "bower_components", "site-packages", "vendor", "third_party", "pods", "venv", ".venv",
             "__pycache__", ".git", ".svn", ".idea", ".vs", ".vscode", ".gradle", ".next", ".dart_tool",
             ".pytest_cache", ".mypy_cache", ".ruff_cache", ".ipynb_checkpoints"}
# folders that a build makes. They are read only when there is no code anywhere else
BUILT = {"dist", "build", "out", "target", "bin", "obj", "coverage", "htmlcov"}
GENERATED = re.compile(r"\.min\.(js|css)$|\.map$|(^|/)(package-lock\.json|yarn\.lock|pnpm-lock\.yaml|poetry\.lock|"
                       r"pipfile\.lock|uv\.lock|composer\.lock|cargo\.lock|gemfile\.lock|go\.sum|gradlew(\.bat)?|"
                       r"mvnw(\.cmd)?|licen[sc]e(\.\w+)?)$", re.IGNORECASE)
# a well-known library that was copied into the project. Only a big file: a student may have a chart.js too
KNOWN_LIBRARY = re.compile(r"(^|/)(jquery|bootstrap|react|vue|angular|d3|chart|three|lodash|moment|popper|tailwind|"
                           r"leaflet|socket\.io)[\w.-]*\.(js|css)$", re.IGNORECASE)
KNOWN_LIBRARY_BYTES = 60_000
SECRET = re.compile(r"(^|/)(\.env(?!\.(example|sample|template))[^/]*|id_rsa|id_ed25519|credentials\.json|"
                    r"secrets\.(json|toml|ya?ml)|[^/]+\.(pem|key|p12|pfx|jks|keystore))$", re.IGNORECASE)
NOISE = re.compile(r"(^|/)(__MACOSX/.*|\.DS_Store|Thumbs\.db|desktop\.ini|\._[^/]*)$", re.IGNORECASE)

ARCHIVES = {".zip", ".rar", ".7z", ".tar", ".gz", ".tgz", ".bz2", ".xz"}
UNREADABLE_WORK = {".doc", ".odt", ".rtf", ".pages", ".xls", ".xlsx", ".ods", ".ppt", ".vsdx"}  # a student's documents
OFFICE = {".docx", ".pptx", ".ipynb"}
WRITING = {".md", ".txt", ".rst", ".tex", ".puml", ".plantuml", ".mmd", ".mermaid", ".adoc", ".docx", ".pptx"}
SETTINGS = {"", ".json", ".toml", ".yaml", ".yml", ".ini", ".cfg", ".conf", ".properties", ".xml", ".gradle",
            ".example", ".sln", ".csproj"}
PAGES = {".html", ".htm", ".jinja", ".ejs", ".hbs", ".cshtml"}
STYLES = {".css", ".scss", ".sass", ".less"}
DATA = {".csv", ".tsv", ".jsonl", ".log", ".svg"}
# a text file longer than this many characters is data too, and only its beginning is read
LONG = {".csv": 20_000, ".tsv": 20_000, ".jsonl": 20_000, ".log": 20_000, ".svg": 20_000, ".json": 20_000,
        ".txt": 20_000, ".xml": 40_000, ".sql": 80_000, ".html": 200_000}
README, WRITINGS, CODES, SETTING, PAGE, TEST, STYLE, SAMPLE = range(8)  # the order of reading
STARTS = {"main", "__main__", "app", "index", "server", "client", "run", "program", "manage", "game"}

# a line that names a class or a function, in the common languages
NAMES = re.compile(r"\s*(?:(?:export|default|public|private|protected|internal|static|abstract|final|async|override|"
                   r"virtual|sealed|suspend|pub)\s+)*(?:(?:class|def|function|interface|enum|struct|trait|record|func|"
                   r"fun|fn|impl|describe|it|test)\b|(?:const|let|var)\s+\w+\s*=\s*(?:async\s*)?(?:\(|function)|"
                   r"(?:public|private|protected|static)\b[^=;]*\()")
SITE_PICTURES = {"static", "assets", "public", "res", "icons", "wwwroot", "sprites", "textures", "fonts"}
WORK_PICTURES = {"docs", "doc", "design", "diagram", "diagrams", "uml", "report", "screenshots"}


class File(NamedTuple):
    """One file of the archive, with its name inside the project."""

    path: str
    info: zipfile.ZipInfo

    @property
    def ext(self) -> str:
        return PurePosixPath(self.path).suffix.lower()

    @property
    def name(self) -> str:
        return PurePosixPath(self.path).name

    @property
    def folders(self) -> set[str]:
        return {p.lower() for p in PurePosixPath(self.path).parts[:-1]}


class Text(NamedTuple):
    """The text of one file, and how many tokens it takes."""

    file: File
    parts: list[Part]
    is_sample: bool  # a data file, and this is only its beginning
    size: int
    names: str       # only the lines that name a class or a function
    names_size: int


def read_archive(source: bytes | Path, budget: int = MAX_TOKENS, room: int = MAX_BLOBS) -> Document:
    """Read a ZIP, from the memory or from the disk: then only the files that are read are taken to the memory.
    budget: how many tokens it may take, and room: how many bytes of whole files (PDFs, pictures)."""
    with zipfile.ZipFile(BytesIO(source) if isinstance(source, bytes) else source) as archive:
        return ProjectReader(archive, budget, room).read()


class ProjectReader:
    """Reads one archive into one Document."""

    def __init__(self, archive: zipfile.ZipFile, budget: int, room: int):
        self.archive = archive
        self.budget = budget
        self.room = room
        self.broken: list[str] = []
        self.doc = Document("", files=0, is_project=True)

    def read(self) -> Document:
        """
            leave out what the student didn't write, and what can't be read
            the reports (PDF)
            the texts, by importance, as long as there is room. Some room is kept for the pictures
            the pictures that belong to the work
            all through, write down in words what was left out
        """
        files = project_files(self.archive)
        if any(f.info.flag_bits & 1 for f in files):
            self.doc.error = "ה-ZIP מוגן בסיסמה"
            return self.doc
        files = self._only_the_students_work(files)
        pictures = [f for f in files if f.ext in IMAGE_MIME and f.info.file_size >= SMALLEST_PICTURE]
        self._attach_pdfs([f for f in files if f.ext == ".pdf"])
        for_pictures = min(min(len(pictures), MAX_PICTURES) * PICTURE_TOKENS, self.budget // 4)
        self.budget -= for_pictures
        self._read_texts([f for f in files if f.ext != ".pdf" and f.ext not in IMAGE_MIME])
        self.budget += for_pictures
        self._attach_pictures(pictures)
        self._note(self.doc.missed, "קבצים שלא הצלחתי לפתוח", self.broken)
        return self.doc

    # ---------- what isn't read ----------
    def _only_the_students_work(self, files: list[File]) -> list[File]:
        """Take out libraries, generated files, files with passwords and types that can't be read, and write them down."""
        environments = tuple(f.path[:-len("pyvenv.cfg")] for f in files if f.path.endswith("/pyvenv.cfg"))
        has_source = any(is_code(f) and not f.folders & (LIBRARIES | BUILT) for f in files)
        kept, archives, documents, secrets, generated = [], [], [], [], []
        libraries, unreadable = Counter(), Counter()
        for f in files:
            if f.folders & LIBRARIES:
                libraries[min(f.folders & LIBRARIES)] += 1
            elif environments and f.path.startswith(environments):
                libraries[f.path.split("/")[0]] += 1
            elif (GENERATED.search(f.path) or (has_source and f.folders & BUILT)
                  or (f.info.file_size > KNOWN_LIBRARY_BYTES and KNOWN_LIBRARY.search(f.path))):
                generated.append(f.path)
            elif SECRET.search(f.path):
                secrets.append(f.path)
            elif f.ext in ARCHIVES:
                archives.append(f.path)
            elif f.ext in UNREADABLE_WORK:
                documents.append(f.path)
            elif f.ext == ".pdf" or f.ext in IMAGE_MIME or f.ext in OFFICE or is_text(f.ext, self._bytes(f, 8000)):
                kept.append(f)
            else:
                unreadable[f.ext.lstrip(".") or f.name] += 1

        kinds = [f"{n} קובצי {kind}" if n > 1 else f"קובץ {kind} אחד" for kind, n in unreadable.most_common()]
        self._note(self.doc.missed, "ארכיונים בתוך ה-ZIP שלא נפתחו", archives)
        self._note(self.doc.missed, "מסמכים מסוג שה-AI לא קורא", documents)
        self._note(self.doc.skipped, "קבצים שבדרך כלל יש בהם סיסמאות או מפתחות, ולכן לא נשלחו", secrets)
        self._note(self.doc.skipped, "ספריות וקבצי עזר", [f"{name} ({n})" for name, n in libraries.most_common()])
        self._note(self.doc.skipped, "קבצים שנוצרו אוטומטית, או של ספריות מוכנות", generated)
        self._note(self.doc.skipped, "קבצים מסוגים שה-AI לא קורא", kinds)
        return kept

    @staticmethod
    def _note(notes: list[Note], reason: str, names: list[str]) -> None:
        if names:
            notes.append(Note(reason, tuple(names)))

    # ---------- texts ----------
    def _read_texts(self, files: list[File]) -> None:
        """
            whole files in the order of _in_order, as long as they fit. If not everything fits, some room is kept for
            the names of the classes and functions in the other files
            the rest: only those names, if they fit
            the main file itself is too long: its beginning, which is better than nothing
        """
        texts = self._all_texts(files)
        everything_fits = sum(t.size for t in texts) <= self.budget
        most_for_names = 0 if everything_fits else self.budget // 5
        names = sum(t.names_size for t in texts)  # of the files that aren't read whole
        chosen, too_long = [], []
        for t in texts if everything_fits else self._in_order(texts):
            if t.size and t.size <= self.budget - min(names - t.names_size, most_for_names):
                chosen.append((t.file, t.parts))
                self.budget -= t.size
                names -= t.names_size
            elif t.size or t.file.info.file_size > MAX_FILE:
                too_long.append(t)
        has_code = any(is_code(f) for f, _ in chosen)
        outlined, begun, unread, unread_data = [], [], [], []
        for t in sorted(too_long, key=lambda t: not t.names):  # the files with names first
            f = t.file
            if t.names and t.names_size <= self.budget:
                part = Part(f.path, t.names, OUTLINE)
                outlined.append(f.path)
            elif t.parts and is_code(f) and not has_code:
                part = t.parts[0]._replace(text=t.parts[0].text[:len(t.parts[0].text) * self.budget // t.size])
                has_code = True
                begun.append(f.path)
            elif t.parts and t.size <= self.budget:
                part = t.parts[0]
            else:
                (unread_data if importance(f) == SAMPLE else unread).append(f.path)
                continue
            chosen.append((f, [part]))
            self.budget -= tokens(part.text)

        chosen.sort(key=lambda c: (importance(c[0]), natural(c[0].path)))
        self.doc.parts += [p for _, parts in chosen for p in parts]
        self.doc.files += len(chosen)
        samples = [t.file.path for t in texts if t.is_sample and t.file.path not in unread_data]
        self._note(self.doc.missed, "קבצים ארוכים מאוד שנקראה רק ההתחלה שלהם", begun)
        self._note(self.doc.missed, "ההגשה גדולה מדי לבקשה אחת. מהקבצים האלה נקראו רק שמות המחלקות והפונקציות", outlined)
        self._note(self.doc.missed, "ההגשה גדולה מדי לבקשה אחת, ולכן לא נקראו", unread)
        self._note(self.doc.skipped, "קובצי נתונים שנקראה רק ההתחלה שלהם", samples)
        self._note(self.doc.skipped, "קובצי נתונים שלא נקראו", unread_data)

    def _all_texts(self, files: list[File]) -> list[Text]:
        """The texts by importance, and in each kind the short ones first."""
        texts, unpacked = [], 0
        for f in sorted(files, key=lambda f: (importance(f), f.info.file_size)):
            unpacked += min(f.info.file_size, MAX_FILE)
            parts, is_sample = self._texts_of(f) if unpacked <= MAX_UNPACKED else ([], False)
            names = "\n".join(line.rstrip() for p in parts for line in p.text.split("\n") if NAMES.match(line))
            names = names if importance(f) in (CODES, PAGE, TEST) else ""
            texts.append(Text(f, parts, is_sample, sum(tokens(p.text) for p in parts), names, tokens(names)))
        return texts

    def _in_order(self, texts: list[Text]) -> list[Text]:
        """The order of reading when there isn't room for everything. The code matters more than the documents, so
        before it come only the README and documents that take up to a quarter of the room. The code is read from the
        center of the project: where the program starts, and then the files that the most other files mention."""
        mentions = Counter(word for t in texts if is_code(t.file) for p in t.parts
                           for word in set(re.findall(r"\w+(?:-\w+)*", p.text)))
        room = self.budget // 4
        order = {}
        for t in sorted(texts, key=lambda t: (t.file.path.count("/"), natural(t.file.path))):
            kind, stem = importance(t.file), PurePosixPath(t.file.path).stem
            if kind == CODES:
                order[t.file.path] = (CODES, stem.lower() not in STARTS, -mentions[stem])
            elif kind == WRITINGS and t.size > room:
                order[t.file.path] = (CODES + 1, 0, 0)
            else:
                order[t.file.path] = (kind, 0, 0)
                room -= t.size if kind == WRITINGS else 0
        return sorted(texts, key=lambda t: order[t.file.path])

    def _texts_of(self, f: File) -> tuple[list[Part], bool]:
        """The text of one file, and True if it is a data file and this is only its beginning."""
        if f.ext in OFFICE:
            inner = self._document(f)
            for blob in (inner.blobs[:MAX_PICTURES - len(self.doc.blobs)] if inner else []):
                self.doc.blobs.append(blob._replace(label=f"{f.path}, {blob.label}"))
                self.room -= len(blob.data)
                self.budget -= PICTURE_TOKENS
            return (inner.parts if inner else []), False
        text = decode_text(self._bytes(f, MAX_FILE))
        is_long = f.info.file_size > MAX_FILE or len(text) > LONG.get(f.ext, MAX_FILE)
        return [Part(f.path, text[:DATA_SAMPLE] if is_long else text)], is_long

    def _bytes(self, f: File, limit: int) -> bytes:
        """The file's content, or its first `limit` bytes. Empty if the archive is damaged there."""
        try:
            with self.archive.open(f.info) as stream:
                return stream.read(limit)
        except (zipfile.BadZipFile, zlib.error, NotImplementedError, EOFError):
            self.broken.append(f.path)
            return b""

    def _document(self, f: File) -> Document | None:
        """A Word file, a presentation, a notebook or a PDF inside the project. None if it is broken: one broken file
        doesn't stop the check of the project."""
        if f.info.file_size > MAX_DOCUMENT:
            self.doc.missed.append(Note("הקובץ גדול מדי, ולכן לא נקרא", (f.path,)))
            return None
        try:
            inner = read_bytes(f.path, self._bytes(f, MAX_DOCUMENT), self.room, max(self.budget, 0))
        except Exception:
            self.broken.append(f.path)
            return None
        if f.ext == ".pdf" and inner.blobs and not inner.blobs[0].pages:
            self.broken.append(f.path)  # Google would refuse the whole request because of it
            return None
        self.doc.missed += inner.missed
        self.doc.links += inner.links
        return inner

    # ---------- whole files ----------
    def _attach_pdfs(self, files: list[File]) -> None:
        """Reports, from the main folder inwards."""
        for f in sorted(files, key=lambda f: (f.path.count("/"), natural(f.path))):
            inner = self._document(f)
            if inner is None:
                continue
            self.doc.files += 1
            self.doc.blobs += inner.blobs
            self.doc.parts += inner.parts
            self.room -= sum(len(b.data) for b in inner.blobs)
            self.budget -= sum(b.pages * PAGE_TOKENS for b in inner.blobs)
            self.budget -= sum(tokens(p.text) for p in inner.parts if p.kind == DOCUMENT)  # too big to send as a file

    def _attach_pictures(self, files: list[File]) -> None:
        """Diagrams, screenshots and scanned pages. The pictures of the site or the app itself (icons, backgrounds) are
        left out, unless a document in the project shows them."""
        writing = "\n".join(p.text for p in self.doc.parts if PurePosixPath(p.name).suffix.lower() in WRITING)
        shown = {PurePosixPath(unquote(target)).name
                 for target in re.findall(r"\]\(\s*<?([^)>\"]+?)>?\s*(?:\"[^)]*)?\)|src=[\"']([^\"']+)", writing)
                 for target in target if target}
        is_project = any(p.kind == CODE for p in self.doc.parts)
        decoration = [f for f in files if is_project and f.folders & SITE_PICTURES
                      and not f.folders & WORK_PICTURES and f.name not in shown]
        left_out = []
        for f in sorted(files, key=lambda f: natural(f.path)):
            if f in decoration:
                continue
            if len(self.doc.blobs) >= MAX_PICTURES or f.info.file_size > self.room or self.budget < PICTURE_TOKENS:
                left_out.append(f.path)
                continue
            self.doc.blobs += read_bytes(f.path, self._bytes(f, self.room), self.room).blobs
            self.doc.files += 1
            self.room -= f.info.file_size
            self.budget -= PICTURE_TOKENS
        self._note(self.doc.missed, "תמונות שלא נכנסו לבקשה", left_out)
        if decoration:
            self.doc.skipped.append(Note(f"תמונות שהן חלק מהאתר או מהאפליקציה ({len(decoration)})"))


# ---------- helpers ----------
def project_files(archive: zipfile.ZipFile) -> list[File]:
    """The archive's files, without what a Mac or Windows adds. If everything is in one folder (GitHub wraps a project
    in "name-version/"), that folder is dropped from the names."""
    files = [File(entry_name(i), i) for i in archive.infolist() if not i.is_dir()]
    files = [f for f in files if not NOISE.search(f.path)]
    roots = {f.path.split("/", 1)[0] if "/" in f.path else "" for f in files}
    if len(roots) == 1 and "" not in roots:
        cut = len(roots.pop()) + 1
        files = [f._replace(path=f.path[cut:]) for f in files]
    return files


def entry_name(info: zipfile.ZipInfo) -> str:
    """A file's name inside a ZIP. Without the UTF-8 mark, Windows writes Hebrew in cp862 and a Mac in UTF-8,
    and zipfile reads both as cp437."""
    if info.flag_bits & 0x800 or info.filename.isascii():
        return info.filename
    raw = info.filename.encode("cp437", "replace")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return raw.decode("cp862")


def importance(f: File) -> int:
    """The place of a file in the order of reading. 0 (README) is first."""
    return kind_of(f.path, f.info.file_size)


def kind_of(path: str, size: int = 0) -> int:
    """What a file is, by its name. A long file of data is a SAMPLE."""
    *folders, name = PurePosixPath(path.lower()).parts or ("",)
    ext = PurePosixPath(name).suffix
    if name.startswith("readme"):
        return README
    if ext in DATA or size > LONG.get(ext, MAX_FILE):
        return SAMPLE
    if {"test", "tests", "spec", "__tests__"} & set(folders) or re.match(r"test_|.*(_test|\.test|\.spec)\.", name):
        return TEST
    if ext in WRITING:
        return WRITINGS
    if ext in STYLES:
        return STYLE
    if ext in PAGES:
        return PAGE
    return SETTING if ext in SETTINGS or name.startswith(".") else CODES


def is_code(f: File) -> bool:
    return importance(f) == CODES


def natural(path: str) -> list:
    """A sort key that puts page2 before page10."""
    return [(0, int(s), "") if s.isdigit() else (1, 0, s.lower()) for s in re.split(r"(\d+)", path) if s]

