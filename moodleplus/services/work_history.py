"""How a project was built: its commits, issues and pull requests on GitHub, up to the version that was submitted.

Only facts for the lecturer to look at, and students don't see them. They aren't a grade: many small commits aren't
better work, and the commits of one account may be the work of two students at the same computer.

The commits are read with git, without an account. The names and the times in them are what the computers of the students
wrote. How many lines each one added is counted too, because a number of commits says little: one can be a whole project,
and another a fixed word."""
from __future__ import annotations

import json
import os
import re
import subprocess
import tempfile
import time
from collections import Counter
from collections.abc import Collection, Mapping
from datetime import date, datetime, timedelta
from pathlib import Path, PurePosixPath
from typing import NamedTuple

from .projects import BUILT, GENERATED, KNOWN_LIBRARY, LIBRARIES

GIT = "git"
# The student waits for these: once to read the commits and count their lines, and if the project is too big for that, once
# more to read only the commits
COUNTING_SECONDS = 10
GIT_SECONDS = 10
MOST_COMMITS = 500
TEXT = 120           # characters of a message or a title
MOST_BARS = 60
FOR_CHECKER = 60     # messages and titles that the AI gets
DAY = 86400
FEWEST_LINES = 50    # in a project with less, percents of the lines say nothing
BIG_COMMIT = 500     # lines. Most of a small exercise in one commit is nothing special
LIBRARY_LINES = 1000  # a file with the name of a library that is shorter than this may be the student's own
NOT_THEIRS = LIBRARIES | BUILT  # folders
# The files that lines are counted in: code, pages and documents. Not data, settings or notebooks, where running a program
# once can change thousands of lines
COUNTED = tuple(f":(icase)*.{ext}" for ext in (
    "py java kt kts scala groovy c h cc cpp cxx hpp hh cs vb fs js jsx mjs cjs ts tsx vue svelte php rb go rs swift m mm dart r jl lua pl pm "
    "sh bash bat cmd ps1 sql asm s v sv vhd vhdl hs ml clj ex exs erl lisp scm rkt sol proto graphql html htm jinja jinja2 j2 ejs hbs "
    "cshtml razor twig xml css scss sass less md rst tex adoc puml plantuml mmd mermaid").split())
EARLIEST, LATEST = 315_532_800.0, 4_102_444_800.0  # 1980 and 2100: the clock of a student's computer may be very wrong


class Commit(NamedTuple):
    at: float
    who: tuple[str, ...]  # who wrote it, and who is written in it as a partner. Empty for a program
    text: str
    lines: int = 0        # how many it added, in the files that people write


class Issue(NamedTuple):
    """An issue or a pull request, as it was when the project was submitted."""

    number: int
    title: str
    at: float
    done: bool  # an issue that was closed, or a pull request that was merged


class Bar(NamedTuple):
    """The commits of one day (or of a week or a month, in a long project)."""

    at: float
    days: int
    commits: int
    lines: int
    height: int  # percent of the highest bar. By the lines, or by the commits if the lines aren't known


class WorkHistory(NamedTuple):
    """The history of one project. Without commits: GitHub didn't answer, or it wasn't asked yet."""

    repo: str
    commits: tuple[Commit, ...] = ()  # the newest first
    more: bool = False                # there are older ones, that weren't read
    issues: tuple[Issue, ...] = ()
    pulls: tuple[Issue, ...] = ()
    knows_issues: bool = False        # False: GitHub didn't tell about them
    more_issues: bool = False         # there are older ones, that weren't read

    @property
    def complete(self) -> bool:
        """GitHub told everything, so there is nothing to ask again."""
        return bool(self.commits) and self.knows_issues

    def filled_from(self, before: WorkHistory) -> WorkHistory:
        """This history, and what GitHub didn't tell now, as it told before."""
        told = self.commits and (self.lines or not before.lines)
        h = self if told else self._replace(commits=before.commits, more=before.more)
        return h if h.knows_issues else h._replace(**{k: getattr(before, k) for k in ("issues", "pulls", "knows_issues", "more_issues")})

    @property
    def first(self) -> float:
        return min((c.at for c in self.commits), default=0)

    @property
    def last(self) -> float:
        return max((c.at for c in self.commits), default=0)

    @property
    def days(self) -> int:
        """On how many different days there was work."""
        return len({_day(c.at) for c in self.commits})

    @property
    def people(self) -> list[tuple[str, int]]:
        """Everyone who took part, and in how many commits."""
        return Counter(name for c in self.commits for name in c.who).most_common()

    @property
    def lines(self) -> int:
        """How many lines people added. 0 if they weren't counted, or if there are too few to say anything."""
        total = sum(c.lines for c in self.commits if c.who)
        return total if total >= FEWEST_LINES else 0

    @property
    def shares(self) -> dict[str, int]:
        """What percent of the lines each person added. Of a commit of two people, half is counted for each."""
        added = Counter()
        for c in self.commits:
            for name in c.who:
                added[name] += c.lines / len(c.who)
        return {name: round(100 * n / self.lines) for name, n in added.items()} if self.lines else {}

    @property
    def biggest(self) -> int:
        """How many lines the biggest commit added."""
        return max((c.lines for c in self.commits if c.who), default=0)

    @property
    def biggest_share(self) -> int:
        """What percent of all the lines that is. 100 only if there are no other lines."""
        return 100 * self.biggest // self.lines if self.lines else 0

    @property
    def bars(self) -> list[Bar]:
        """How the work was spread: a bar for every day from the first to the last, also for the days without work."""
        if not self.commits:
            return []
        start = _day(self.first)
        whole = (_day(self.last) - start).days + 1
        step = next((s for s in (1, 7, 30) if whole <= s * MOST_BARS), -(-whole // MOST_BARS))
        commits, lines = Counter(), Counter()
        for c in self.commits:
            place = (_day(c.at) - start).days // step
            commits[place] += 1
            lines[place] += c.lines if c.who else 0
        sizes = lines if self.lines else commits
        highest = max(sizes.values())
        return [Bar(datetime.combine(start + timedelta(days=i * step), datetime.min.time()).timestamp(), step, commits[i], lines[i],
                    round(100 * sizes[i] / highest)) for i in range(-(-whole // step))]

    def remarks(self, students: int) -> list[str]:
        """What is special in the way this was built, in words, for the work of one student or of a pair."""
        found = []
        if len(self.commits) == 1 and not self.more:
            found.append("הכול עלה ב־commit אחד, ולכן אי אפשר לראות איך העבודה התקדמה.")
        elif self.commits and self.last - self.first < DAY and not self.more:
            hours = int((self.last - self.first) // 3600)
            found.append(f"כל ה־commits נעשו בתוך {({0: 'פחות משעה', 1: 'שעה', 2: 'שעתיים'}).get(hours, f'{hours} שעות')}.")
        elif self.biggest >= BIG_COMMIT and self.biggest_share > 50 and not self.more:
            found.append(f"{self.biggest_share}% מהשורות עלו ב־commit אחד, ולכן קשה לראות איך העבודה התקדמה.")
        people = len(self.people)
        if people == 1 and students > 1:
            found.append("ההגשה היא של זוג, אבל כל ה־commits הם מחשבון אחד.")
        elif people > students:
            found.append(f"יש כאן commits מ־{people} חשבונות, וההגשה היא של {'זוג' if students > 1 else 'סטודנט אחד'}.")
        return found

    def for_checker(self) -> str:
        """The facts for the AI, without the names of people."""
        if not self.commits:
            return "לא ידוע איך הפרויקט נבנה, כי GitHub לא ענה"

        def day(at: float) -> str:
            return "{0.day}.{0.month}.{0.year}".format(_day(at))

        size = f"{'לפחות ' if self.more else ''}{len(self.commits)} commits"
        lines = [f"{size} ב-{self.days} ימים שונים, מ-{day(self.first)} עד {day(self.last)}",
                 "לפי חשבונות: " + ", ".join(f"חשבון {i + 1}: {n}" for i, (_, n) in enumerate(self.people))]
        if self.lines:
            lines.append(f"ה-commit הגדול ביותר הביא {self.biggest_share}% מהשורות")
        if self.knows_issues:
            least = "לפחות " if self.more_issues else ""
            lines.append(f"issues: {least}{len(self.issues)}, נסגרו {sum(i.done for i in self.issues)}. "
                         f"pull requests: {least}{len(self.pulls)}, מוזגו {sum(p.done for p in self.pulls)}")
        else:
            lines.append("לא ידוע אם יש issues ו-pull requests, כי GitHub לא ענה")
        written = [c for c in self.commits if not c.text.startswith("Merge ")]  # git writes those, with names of people
        if len(written) < len(self.commits):
            lines.append(f"מיזוגים של ענפים (merge): {len(self.commits) - len(written)}")
        lines += ["ההודעות של ה-commits, מהחדש לישן:", *(f"- {day(c.at)}: {c.text}" for c in written[:FOR_CHECKER])]
        for title, items in (("הכותרות של ה-issues:", self.issues), ("הכותרות של ה-pull requests:", self.pulls)):
            lines += [title, *(f"- {i.title}" for i in items[:FOR_CHECKER])] if items else []
        return "\n".join(lines)


def _day(at: float) -> date:
    return datetime.fromtimestamp(at).date()


# ---------- saving ----------
def to_json(histories) -> str:
    return json.dumps(list(histories), ensure_ascii=False, separators=(",", ":"))


def from_json(raw: str) -> tuple[WorkHistory, ...]:
    """What to_json wrote. Bad data gives nothing."""
    try:
        return tuple(WorkHistory(repo, tuple(Commit(at, tuple(who), text, lines) for at, who, text, lines in commits), more,
                                 tuple(Issue(*i) for i in issues), tuple(Issue(*p) for p in pulls), known, more_issues)
                     for repo, commits, more, issues, pulls, known, more_issues in json.loads(raw or "[]"))
    except (ValueError, TypeError):
        return ()


# ---------- reading the commits ----------
_FORMAT = "%H%x1f%an%x1f%ae%x1f%at%x1f%s%x1f%(trailers:key=Co-authored-by,valueonly,separator=%x1e)%x00"


def read_commits(address: str, version: str, path: str = "") -> tuple[tuple[Commit, ...], bool] | None:
    """The commits up to this version, the newest first, and whether there are older ones that weren't read.
    With a path: only the commits that touched it. None if git didn't get them."""
    try:
        try:
            return _read(address, version, path, count=True)
        except subprocess.TimeoutExpired:
            return _read(address, version, path, count=False)
    except (OSError, subprocess.SubprocessError):
        return None


def _read(address: str, version: str, path: str, count: bool) -> tuple[tuple[Commit, ...], bool]:
    """Get the history into an empty git project, and read it. To count the lines the files are needed too, without the very
    big ones. Otherwise only the commits are, and for a folder the lists of files, to know which commits touched it."""
    until = time.monotonic() + (COUNTING_SECONDS if count else GIT_SECONDS)
    with tempfile.TemporaryDirectory(prefix="moodleplus-git-", ignore_cleanup_errors=True) as folder:
        def git(*command: str) -> str:
            return _git(folder, max(0, until - time.monotonic()), *command)

        git("init", "-q", "--bare", "--template=")
        git("remote", "add", "origin", address)
        wanted = "blob:limit=1m" if count else "blob:none" if path else "tree:0"
        git("fetch", "-q", "--no-tags", f"--depth={MOST_COMMITS + 1}", f"--filter={wanted}", "origin", version)
        raw = git("--literal-pathspecs", "log", f"--format={_FORMAT}", version, "--", *([path] if path else []))
        lines = {}
        if count:  # -M: a file that was moved isn't new. -w: neither are lines in which only the spaces or the line endings changed
            lines = added_lines(git("log", "--no-merges", "--full-history", "--numstat", "-M", "-w", "--format=%x00%H",
                                    version, "--", *COUNTED), path)
        shallow = Path(folder) / "shallow"  # git writes here the commits where it cut the history. They look as if they added everything
        cut = shallow.read_text().split() if shallow.exists() else []
    commits = parse_log(raw, lines, cut)
    return commits[:MOST_COMMITS], bool(cut) or len(commits) > MOST_COMMITS


def _git(folder: str, seconds: float, *command: str) -> str:
    """Run git in this folder. It never asks for a password and doesn't use accounts that are saved on this computer."""
    clean = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")}
    done = subprocess.run(
        [GIT, "-C", folder, "-c", "credential.helper=", "-c", "core.quotePath=false", *command], capture_output=True, check=True,
        timeout=seconds, stdin=subprocess.DEVNULL, env={**clean, "GIT_TERMINAL_PROMPT": "0", "GCM_INTERACTIVE": "never"},
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    return done.stdout.decode("utf-8", "replace")


def added_lines(raw: str, folder: str = "") -> Counter:
    """How many lines each commit added, in this folder, from what `git log --numstat` printed. Libraries and files that a
    program made aren't counted."""
    added = Counter()
    for record in raw.split("\0"):
        number, *rows = record.strip("\n").split("\n")
        for row in rows:
            count, _, path = (row.split("\t") + ["", ""])[:3]
            path = re.sub(r"\{.* => (.*)\}", r"\1", path).split(" => ")[-1].replace("//", "/").strip('/"')  # "{old => new}/app.py"
            if count.isdecimal() and _is_written(path, int(count)) and (not folder or f"{path}/".startswith(f"{folder}/")):
                added[number] += int(count)
    return added


def _is_written(path: str, lines: int) -> bool:
    """Is it a file that a student wrote?"""
    folders = {p.lower() for p in PurePosixPath(path).parts[:-1]}
    return not (folders & NOT_THEIRS or GENERATED.search(path) or (lines > LIBRARY_LINES and KNOWN_LIBRARY.search(path)))


def parse_log(raw: str, lines: Mapping[str, int] | None = None, without: Collection[str] = ()) -> tuple[Commit, ...]:
    """The commits that git printed in _FORMAT, without these, and how many lines each one added."""
    rows = []
    for record in raw.split("\0"):
        number, name, address, at, rest = (record.strip("\n").split("\x1f", 4) + [""] * 4)[:5]
        text, _, helpers = rest.rpartition("\x1f")
        if at.isdecimal() and number not in without:
            people = [(name.strip(), address.strip())]
            people += [(m[1].strip(), m[2].strip()) for h in helpers.split("\x1e") if (m := re.match(r"([^<]*)<([^>]*)>", h))]
            rows.append((min(max(float(at), EARLIEST), LATEST), [p for p in people if not _PROGRAM.search(" ".join(p))], text,
                         (lines or {}).get(number, 0)))
    names = _names([p for _, people, *_ in rows for p in people])
    return tuple(Commit(at, tuple(dict.fromkeys(names[p] for p in people)), " ".join(text.replace("\x1f", " ").split())[:TEXT], added)
                 for at, people, text, added in rows)


_PROGRAM = re.compile(r"\[bot\]|\bnoreply@|\bcursoragent@|\+copilot@", re.IGNORECASE)
_LOGIN = re.compile(r"(?:\d+\+)?([^@+]+)@users\.noreply\.github\.com", re.IGNORECASE)


def _names(people: list[tuple[str, str]]) -> dict[tuple[str, str], str]:
    """(name, address) -> the name to show. One student often appears under several addresses (of the computer, and the
    one that GitHub gives), so whoever shares a name or an address is the same person, under the name used most."""
    groups: list[set[str]] = []
    marks = {}
    for name, address in set(people):
        login = _LOGIN.fullmatch(address)
        marks[name, address] = mine = {m.lower() for m in (name, address, login[1] if login else "") if m}
        groups = [g for g in groups if not g & mine] + [mine.union(*(g for g in groups if g & mine))]
    used = Counter(people)
    shown = {}
    for group in groups:
        same = sorted((p for p in marks if marks[p] & group), key=lambda p: (-used[p], p))
        best = next((name for name, _ in same if name), same[0][1].split("@")[0] if same else "")
        shown |= {p: best for p in same}
    return shown
