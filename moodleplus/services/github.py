"""A GitHub link that a student submits: finding it, also inside a Word or PDF file, and saving the exact version of the
project that is there now. What the student changes on GitHub later doesn't touch the submission.

Only public projects, without an account: one download gives all the files, and the version (commit) they belong to."""
from __future__ import annotations

import http.client
import io
import json
import re
import struct
import time
import urllib.error
import urllib.request
import zipfile
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import NamedTuple
from urllib.parse import quote, unquote, urlsplit

from ..errors import ValidationError
from .documents import pdf_pages, read_bytes, without_marks
from .work_history import TEXT, Issue, WorkHistory, read_commits

HOSTS = {"github.com", "codeload.github.com", "api.github.com"}  # nothing else is ever contacted, whatever the student wrote
MAX_BYTES = 100 * 1024 * 1024
MAX_UNPACKED = 500 * 1024 * 1024
SECONDS = 45            # for the whole download, while the student waits
MOST_ISSUES = 100       # with the pull requests. GitHub doesn't give more in one answer
MAX_ISSUES_ANSWER = 20 * 1024 * 1024
SHORT_TEXT = 1_500      # characters. A page with names and a link is only the envelope of the code

NO_ANSWER = "GitHub לא ענה כרגע. נסה שוב בעוד דקה, או הגש את הקוד כקובץ ZIP"
NOT_FOUND = ("לא מצאתי מאגר ציבורי בשם {name}. בדוק שהקישור נכון ושהמאגר מוגדר ציבורי (Public) ב-GitHub, "
             "או הגש את הקוד כקובץ ZIP")
TOO_BIG = "המאגר {name} גדול מדי. הגש ZIP עם הקוד, בלי קובצי נתונים גדולים"

_LINK = re.compile(
    r"(?:https?://(?:www\.)?github\.com/|(?<![\w.@/=-])(?:www\.)?github\.com/|git@github\.com:)"
    r"([a-z0-9][a-z0-9-]{0,38})/([\w.-]{1,100})(?:/(tree|blob|commits?)/([^\s?#\"'<>)\]]+))?", re.IGNORECASE | re.ASCII)
_SITE_PAGES = {"features", "topics", "orgs", "settings", "marketplace", "sponsors", "login", "about", "pricing", "apps",
               "search", "explore", "collections", "trending", "enterprise", "security", "customer-stories", "events",
               "notifications", "new", "join", "contact", "site", "user-attachments", "readme", "team"}


@dataclass(frozen=True)
class RepoLink:
    """A link to a project, as it was written. kind and rest are for a link to a branch, a folder, a file or a commit."""

    owner: str
    name: str
    rest: str = ""   # "main/ex2"
    kind: str = ""   # "" | tree | blob | commit

    def __str__(self) -> str:
        return f"{self.owner}/{self.name}"


@dataclass(frozen=True)
class Repo:
    """The exact version of a project that was submitted."""

    name: str                  # "owner/project"
    commit: str
    committed_at: float = 0.0  # when this version was made
    path: str = ""             # only this folder or file was submitted

    @property
    def title(self) -> str:
        return self.name.split("/")[-1] + (f"/{self.path}" if self.path else "")

    @property
    def url(self) -> str:
        """The page of this version on GitHub. It shows the same files forever, also after later changes."""
        return f"https://github.com/{self.name}/tree/{self.commit}" + (f"/{quote(self.path)}" if self.path else "")


class Snapshot(NamedTuple):
    """A downloaded version: what it is, and the ZIP itself."""

    repo: Repo
    data: bytes


# ---------- finding links ----------
def find_links(text: str) -> list[RepoLink]:
    """The GitHub projects that a text links to, each one once."""
    found: dict[str, list[RepoLink]] = {}
    for owner, name, kind, rest in _LINK.findall(without_marks(text)):
        name = name.rstrip(".").removesuffix(".git")
        if name and owner.lower() not in _SITE_PAGES:
            link = RepoLink(owner, name, unquote(rest).rstrip("/.,;:"), kind.lower().rstrip("s"))
            found.setdefault(str(link).lower(), []).append(link)
    # several links into one project (its page, and some files in it) mean the whole project
    return [links[0] if len(set(links)) == 1 else RepoLink(links[0].owner, links[0].name) for links in found.values()]


def links_in_document(name: str, data: bytes) -> tuple[list[RepoLink], bool]:
    """The projects that a submitted file links to, and whether the file is short."""
    ext = Path(name).suffix.lower()
    targets, text = "", ""
    try:
        if ext == ".pdf":
            pages, links = pdf_pages(data, limit=3)
            targets, text = "\n".join(links), "\n".join(pages)
            if len(pages) > 3:
                text += " " * SHORT_TEXT
        elif ext in (".docx", ".pptx", ".txt", ".md"):
            doc = read_bytes(name, data)
            targets, text = "\n".join(doc.links), doc.text
    except Exception:  # a file that can't be read is still a submission, just without a link
        return [], True
    # the address under the words is better than the words: a long address may be broken between two lines
    return find_links(targets) or find_links(text), len(text) <= SHORT_TEXT


# ---------- downloading ----------
class OnlyGitHub(urllib.request.HTTPRedirectHandler):
    """Follows GitHub's own redirects (to its download server, or to a project's new name), and no others."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        address = urlsplit(newurl)
        if address.scheme != "https" or address.hostname not in HOSTS:
            raise urllib.error.URLError(f"redirected to {address.hostname}")
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def _open(url: str, timeout: float):
    return urllib.request.build_opener(OnlyGitHub()).open(url, timeout=timeout)


class GitHub:
    """Downloads one version of a public project, and reads how it was built. The errors are in Hebrew, ready for the student."""

    def __init__(self, opener=None, max_bytes: int = MAX_BYTES, seconds: float = SECONDS, clock=time.monotonic):
        self.open = opener or _open
        self.max_bytes = max_bytes
        self.seconds = seconds
        self.clock = clock

    def fetch(self, link: RepoLink) -> Snapshot:
        """The project as it is now, or the branch, folder or commit that the link points to."""
        deadline = self.clock() + self.seconds
        for version, path in self._versions(link):
            data = self._download(link, version, deadline)
            if data is not None:
                return self._snapshot(link, path, data)
        raise ValidationError(NOT_FOUND.format(name=link))

    @staticmethod
    def _versions(link: RepoLink) -> list[tuple[str, str]]:
        """(version, folder) to try. In ".../tree/feature/login/ex2" nothing says where the branch's name ends, so
        "feature" is tried first, then "feature/login"."""
        parts = link.rest.split("/")
        if not link.rest:
            return [("HEAD", "")]
        if link.kind == "commit":
            return [(parts[0], "")]
        return [("/".join(parts[:i]), "/".join(parts[i:])) for i in range(1, min(len(parts), 4) + 1)]

    def history(self, repo: Repo, until: float) -> WorkHistory:
        """How the project was built, up to the submitted version and time. Empty if GitHub didn't answer: this is extra
        information, so a submission doesn't fail because of it."""
        commits, more = read_commits(f"https://github.com/{repo.name}.git", repo.commit, repo.path) or ((), False)
        return WorkHistory(repo.title, commits, more, **self._issues(repo.name, until))

    def _issues(self, name: str, until: float) -> dict:
        """The last issues and pull requests that were opened until then, as the fields of WorkHistory. Empty if GitHub
        didn't tell: without an account it answers 60 questions like this in an hour."""
        def passed(text: str | None) -> bool:
            return bool(text) and datetime.fromisoformat(text).timestamp() <= until

        try:
            with self.open(f"https://api.github.com/repos/{name}/issues?state=all&per_page={MOST_ISSUES}", timeout=10) as answer:
                items = json.loads(answer.read(MAX_ISSUES_ANSWER))
            issues, pulls = [], []
            for i in items:
                if passed(i["created_at"]):
                    pull = i.get("pull_request")
                    done = passed(pull.get("merged_at") if pull else i["closed_at"])
                    title = " ".join(str(i["title"]).split())[:TEXT]
                    (pulls if pull else issues).append(Issue(int(i["number"]), title, datetime.fromisoformat(i["created_at"]).timestamp(), done))
            return {"issues": tuple(issues), "pulls": tuple(pulls), "knows_issues": True, "more_issues": len(items) >= MOST_ISSUES}
        except urllib.error.HTTPError as err:
            return {"knows_issues": err.code == 410}  # 410: the issues of this project are turned off, so there are none
        except (OSError, http.client.HTTPException, ValueError, TypeError, KeyError, AttributeError):
            return {}

    def _download(self, link: RepoLink, version: str, deadline: float) -> bytes | None:
        """The ZIP of one version, or None if there is no such project or version."""
        chunks, size = [], 0
        try:
            with self.open(f"https://github.com/{link}/archive/{quote(version)}.zip", timeout=15) as answer:
                while chunk := answer.read(256 * 1024):
                    chunks.append(chunk)
                    size += len(chunk)
                    if size > self.max_bytes:
                        raise ValidationError(TOO_BIG.format(name=link))
                    if self.clock() > deadline:
                        raise ValidationError(NO_ANSWER)
        except urllib.error.HTTPError as err:
            if err.code == 404:
                return None
            raise ValidationError(NO_ANSWER) from err
        except (OSError, http.client.HTTPException) as err:  # no network, a timeout, or a dropped connection
            raise ValidationError(NO_ANSWER) from err
        return b"".join(chunks)

    @staticmethod
    def _snapshot(link: RepoLink, path: str, data: bytes) -> Snapshot:
        """Read which version came back. GitHub writes the commit in the ZIP's comment."""
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                commit, files = z.comment.decode("ascii", "replace"), z.infolist()
        except zipfile.BadZipFile:
            commit, files = "", []
        if not re.fullmatch(r"[0-9a-f]{40,64}", commit):
            raise ValidationError(NO_ANSWER)
        if path and not any(_inside(f.filename, path) for f in files):
            raise ValidationError(f"במאגר {link} אין תיקייה או קובץ בשם {path}")
        return Snapshot(Repo(str(link), commit, _written_at(files), path), data)


def _inside(entry: str, path: str) -> bool:
    """Is this entry of the ZIP (project-version/folder/file) in the folder, or the file itself?"""
    inner = entry.split("/", 1)[-1]
    return inner == path or inner.startswith(path + "/")


def _written_at(files: list[zipfile.ZipInfo]) -> float:
    """The commit's time, which GitHub puts on every file (in UTC, in the ZIP's "extended timestamp")."""
    for info in files:
        extra = info.extra
        while len(extra) >= 4:
            kind, size = struct.unpack("<HH", extra[:4])
            if kind == 0x5455 and size >= 5:
                return float(struct.unpack("<i", extra[5:9])[0])
            extra = extra[4 + size:]
    return 0.0


def pack(snapshots: list[Snapshot]) -> bytes:
    """One ZIP for the submission. One whole project is kept exactly as GitHub sent it. Of a link to a folder only the
    folder is kept, and several projects get a folder each."""
    if len(snapshots) == 1 and not snapshots[0].repo.path:
        return snapshots[0].data
    out = io.BytesIO()
    titles = [s.repo.name.split("/")[-1] for s in snapshots]
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target:
        for (repo, data), title in zip(snapshots, titles):
            if titles.count(title) > 1:
                title = repo.name.replace("/", "-")
            with zipfile.ZipFile(io.BytesIO(data)) as source:
                files = [i for i in source.infolist() if not i.is_dir() and (not repo.path or _inside(i.filename, repo.path))]
                if sum(i.file_size for i in files) > MAX_UNPACKED:
                    raise ValidationError(TOO_BIG.format(name=repo.name))
                for info in files:
                    name = info.filename if len(snapshots) == 1 else f"{title}/{info.filename.split('/', 1)[-1]}"
                    target.writestr(zipfile.ZipInfo(name, info.date_time), source.read(info), zipfile.ZIP_DEFLATED)
    return out.getvalue()
