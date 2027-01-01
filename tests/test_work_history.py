"""How a project was built: the commits are read from real (small, local) git projects, and the issues from a fake web."""
import json
import shutil
import subprocess
from datetime import datetime, timezone

import pytest

from moodleplus.services import work_history
from moodleplus.services.github import GitHub, Repo
from moodleplus.services.work_history import Commit, Issue, WorkHistory, from_json, parse_log, read_commits, to_json
from tests.test_github import SHA, FakeWeb

DAY = 86400
START = datetime(2026, 11, 8, 10).timestamp()
DANA, YOAV = ("דנה כהן", "dana@home.co.il"), ("yoav", "yoav@gmail.com")
API = "https://api.github.com/repos/dana/shop/issues?state=all&per_page=100"


@pytest.fixture
def git(monkeypatch):
    """The other tests have no git (see conftest). Here it is the real one."""
    if not shutil.which("git"):
        pytest.skip("git isn't installed")
    monkeypatch.setattr(work_history, "GIT", "git")


def project(folder, *commits) -> list[str]:
    """Make a git project. Each commit is (who, when, message, file, what is in the file). Instead of a file there can be a
    command of fast-import, as bytes. Returns the numbers of the commits, the oldest first."""
    subprocess.run(["git", "init", "-q", "--bare", "--template=", str(folder)], check=True)
    with open(folder / "config", "a") as config:  # what GitHub allows too
        config.write("[uploadpack]\n\tallowFilter = true\n\tallowAnySHA1InWant = true\n")
    stream = b""
    for i, ((name, address), at, message, file, *content) in enumerate(commits):
        text, data = message.encode(), (content[0] if content else f"v{i}\n").encode()
        who = f"{name} <{address}> {int(at)} +0200".encode()
        change = file if isinstance(file, bytes) else b"M 100644 inline %s\ndata %d\n%s\n" % (file.encode(), len(data), data)
        stream += b"commit refs/heads/main\nmark :%d\nauthor %s\ncommitter %s\ndata %d\n%s\n%s\n" % (i + 1, who, who, len(text), text, change)
    subprocess.run(["git", "-C", str(folder), "fast-import", "--quiet", "--export-marks=marks"], input=stream, check=True)
    marks = dict(line.split() for line in (folder / "marks").read_text().splitlines())
    return [marks[f":{i + 1}"] for i in range(len(commits))]


# ---------- reading the commits ----------
def test_the_commits_of_a_project_up_to_the_submitted_version(git, tmp_path):
    ids = project(tmp_path, (DANA, START, "First version", "app.py"), (YOAV, START + DAY, "בדיקות\n\nעוד הסבר", "test_app.py"),
                  (DANA, START + DAY + 60, "Fix", "app.py"), (DANA, START + 9 * DAY, "After the submission", "app.py"))
    commits, more = read_commits(tmp_path.as_uri(), ids[2])
    assert [(c.who, c.text) for c in commits] == [(("דנה כהן",), "Fix"), (("yoav",), "בדיקות"), (("דנה כהן",), "First version")]
    assert commits[-1].at == START and not more
    h = WorkHistory("shop", commits)
    assert h.days == 2 and h.people == [("דנה כהן", 2), ("yoav", 1)] and (h.first, h.last) == (START, START + DAY + 60)


def test_of_a_folder_only_its_own_commits(git, tmp_path):
    ids = project(tmp_path, (DANA, START, "ex1", "ex1/a.py"), (DANA, START + 60, "ex2", "ex2/a.py"), (DANA, START + 120, "ex1 again", "ex1/a.py"))
    commits, more = read_commits(tmp_path.as_uri(), ids[-1], "ex2")
    assert [c.text for c in commits] == ["ex2"] and not more


def test_a_very_long_history_is_cut(git, tmp_path, monkeypatch):
    monkeypatch.setattr(work_history, "MOST_COMMITS", 3)
    ids = project(tmp_path, *[(DANA, START + i * DAY, f"v{i}", "app.py") for i in range(5)])
    commits, more = read_commits(tmp_path.as_uri(), ids[-1])
    assert [c.text for c in commits] == ["v4", "v3", "v2"] and more
    commits, more = read_commits(tmp_path.as_uri(), ids[2])  # exactly three: nothing was cut
    assert len(commits) == 3 and not more


def written(lines: int, end="\n") -> str:
    return "".join(f"x{i} = {i}{end}" for i in range(lines))


def test_how_many_lines_each_commit_added(git, tmp_path):
    changed = written(299) + "y = 1\n"
    ids = project(tmp_path, (DANA, START, "First version", "app.py", written(300)), (DANA, START + 60, "One line", "app.py", changed),
                  (DANA, START + 120, "Data", "data/grades.csv", written(5000)), (DANA, START + 180, "A library", "web/node_modules/x/index.js", written(4000)),
                  (DANA, START + 240, "jQuery", "static/jquery-3.js", written(9000)), (DANA, START + 300, "Made by a program", "web/app.min.js", written(700)),
                  (DANA, START + 360, "Only the ends of the lines", "app.py", changed.replace("\n", "\r\n")), (DANA, START + 420, "Moved", b"R app.py src/app.py\n"),
                  (DANA, START + 480, "Hebrew", "מסמכים/תיאור.MD", written(40)), (DANA, START + 540, "Again in src", "src/b.py", written(7)))
    commits, _ = read_commits(tmp_path.as_uri(), ids[-1])
    assert [c.lines for c in reversed(commits)] == [300, 1, 0, 0, 0, 0, 0, 0, 40, 7]
    commits, _ = read_commits(tmp_path.as_uri(), ids[-1], "src")
    assert [(c.text, c.lines) for c in commits] == [("Again in src", 7), ("Moved", 0)]


def test_the_oldest_commit_of_a_history_that_was_cut_is_not_the_whole_project(git, tmp_path, monkeypatch):
    monkeypatch.setattr(work_history, "MOST_COMMITS", 2)
    ids = project(tmp_path, *[(DANA, START + i * DAY, f"v{i}", f"f{i}.py", written(100 + i)) for i in range(5)])
    commits, more = read_commits(tmp_path.as_uri(), ids[-1])
    assert more and [(c.text, c.lines) for c in commits] == [("v4", 104), ("v3", 103)]


def test_of_a_folder_in_a_history_that_was_cut(git, tmp_path, monkeypatch):
    monkeypatch.setattr(work_history, "MOST_COMMITS", 2)
    ids = project(tmp_path, *[(DANA, START + i * DAY, file, f"{file}.py", written(100 + i)) for i, file in enumerate(("ex1/a", "ex2/a", "ex1/b", "ex2/b", "ex1/c"))])
    commits, more = read_commits(tmp_path.as_uri(), ids[-1], "ex2")
    assert more and [(c.text, c.lines) for c in commits] == [("ex2/b", 103)]  # ex1/b is where it was cut, so it looks as if it added all


def test_when_counting_the_lines_takes_too_long_the_commits_are_still_read(git, tmp_path, monkeypatch):
    ids = project(tmp_path, (DANA, START, "First version", "app.py", written(300)))
    monkeypatch.setattr(work_history, "COUNTING_SECONDS", 0)
    commits, more = read_commits(tmp_path.as_uri(), ids[0])
    assert [(c.text, c.lines) for c in commits] == [("First version", 0)] and not more


def test_no_project_no_such_version_and_no_git(git, tmp_path, monkeypatch):
    project(tmp_path, (DANA, START, "v", "app.py"))
    assert read_commits((tmp_path / "nothing").as_uri(), SHA) is None
    assert read_commits(tmp_path.as_uri(), SHA) is None
    monkeypatch.setattr(work_history, "GIT", "no-such-program")
    assert read_commits(tmp_path.as_uri(), SHA) is None


# ---------- who did it ----------
def log(*rows) -> str:
    """What git prints for these commits: (name, address, message, "Name <address>" of each co-author)."""
    return "\n".join("\x1f".join((SHA, name, address, str(int(START)), text, "\x1e".join(helpers))) + "\0" for name, address, text, *helpers in rows)


def test_one_person_with_several_addresses_is_one_person():
    commits = parse_log(log(("Dana Cohen", "dana@home.co.il", "a"), ("Dana Cohen", "5+danac@users.noreply.github.com", "b"),
                            ("danac", "dana@work.co.il", "c"), ("Dana Cohen", "dana@home.co.il", "d"), ("yoav", "yoav@gmail.com", "e")))
    assert WorkHistory("shop", commits).people == [("Dana Cohen", 4), ("yoav", 1)]


def test_working_together_counts_for_both_and_programs_are_not_people():
    commits = parse_log(log(("dana", "d@x.il", "a", "yoav <y@x.il>"), ("dana", "d@x.il", "b", "Claude Opus <noreply@anthropic.com>"),
                            ("github-classroom[bot]", "1+github-classroom[bot]@users.noreply.github.com", "Initial commit")))
    h = WorkHistory("shop", commits)
    assert len(h.commits) == 3 and h.people == [("dana", 2), ("yoav", 1)]


def test_a_strange_log_is_still_read():
    commits = parse_log(log(("", "ghost@x.il", "a\x1fb"), ("dana", "d@x.il", "x" * 500)) + "garbage\0")
    assert [c.who for c in commits] == [("ghost",), ("dana",)] and commits[0].text == "a b" and len(commits[1].text) <= work_history.TEXT
    assert parse_log("") == ()
    broken_clock = WorkHistory("shop", parse_log("".join(f"{SHA}\x1fdana\x1fd@x.il\x1f{t}\x1fx\x1f\0" for t in (0, 10 ** 15))))
    assert len(broken_clock.bars) <= work_history.MOST_BARS and broken_clock.days == 2


# ---------- what is special ----------
def history(*when, who=("dana",), **more) -> WorkHistory:
    return WorkHistory("shop", tuple(Commit(START + t, who, "x") for t in sorted(when, reverse=True)), **more)


def sized(*commits, **more) -> WorkHistory:
    """A history of (day, who, lines)."""
    return WorkHistory("shop", tuple(Commit(START + day * DAY, who, "x", lines) for day, who, lines in sorted(commits, reverse=True)), **more)


@pytest.mark.parametrize("work, students, said", [
    (sized((0, ("dana",), 2000), (3, ("dana",), 20), (6, ("dana",), 30), (9, ("dana",), 10)), 1, ["97% מהשורות עלו ב־commit אחד"]),
    (sized((0, ("dana",), 2000), (3, ("dana",), 3), (6, ("dana",), 2)), 1, ["99% מהשורות"]),  # not "100%": there is more
    (sized((0, ("dana",), 400), (3, ("dana",), 20)), 1, []),                       # a small exercise is often one commit
    (sized((0, ("dana",), 2000), (3, ("dana",), 1500), (6, ("dana",), 900)), 1, []),
    (sized((0, (), 2000), (3, ("dana",), 600), (6, ("dana",), 700), (9, ("dana",), 500)), 1, []),  # first came the lecturer's template
    (history(0), 1, ["commit אחד"]),
    (history(0, 3 * 3600 + 5), 1, ["בתוך 3 שעות"]),
    (history(0, 60), 1, ["בתוך פחות משעה"]),
    (history(0, 2 * DAY), 2, ["מחשבון אחד"]),
    (history(0, 2 * DAY, who=("dana", "yoav", "noa")), 2, ["3 חשבונות"]),
    (history(0, 2 * DAY, who=("dana", "yoav")), 1, ["2 חשבונות"]),
    (history(0), 2, ["commit אחד", "מחשבון אחד"]),
    (history(0, 2 * DAY), 1, []),
    (history(0, 2 * DAY, who=("dana", "yoav")), 2, []),
    (history(0, 60, more=True), 1, []),  # the older commits weren't read, so nobody knows when it began
    (WorkHistory("shop"), 2, []),        # nothing was read
])
def test_what_the_lecturer_should_notice(work, students, said):
    remarks = work.remarks(students)
    assert len(remarks) == len(said) and all(words in remark for words, remark in zip(said, remarks))


def test_the_student_waits_a_limited_time_for_all_the_steps_together(monkeypatch):
    clock, given = [100.0], []

    def slow(command, timeout, **_):
        given.append(round(timeout))
        clock[0] += 4
        if timeout < 4:
            raise subprocess.TimeoutExpired(command, timeout)
        return subprocess.CompletedProcess(command, 0, b"", b"")

    monkeypatch.setattr(work_history.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(work_history.subprocess, "run", slow)
    assert read_commits("https://github.com/dana/game", SHA) is None
    assert given == [10, 6, 2] * 2  # once with the lines and once without them, and then it gives up


def test_who_wrote_how_much():
    h = sized((0, ("dana",), 600), (1, ("yoav", "dana"), 400), (2, (), 5000), (3, ("noa",), 0))
    assert h.shares == {"dana": 80, "yoav": 20, "noa": 0} and h.people == [("dana", 2), ("noa", 1), ("yoav", 1)]
    assert sized((0, ("dana",), 30)).shares == history(0, DAY).shares == WorkHistory("shop").shares == {}  # too little to say anything


def test_the_bars_show_the_lines_when_they_are_known():
    bars = sized((0, ("dana",), 50), (0, ("dana",), 150), (1, ("dana",), 100), (3, ("dana",), 0)).bars
    assert [(b.commits, b.lines, b.height) for b in bars] == [(2, 200, 100), (1, 100, 50), (0, 0, 0), (1, 0, 0)]


def test_the_days_as_bars():
    bars = history(0, 60, 3 * DAY).bars
    assert [(b.commits, b.days) for b in bars] == [(2, 1), (0, 1), (0, 1), (1, 1)] and [b.height for b in bars] == [100, 0, 0, 50]
    assert datetime.fromtimestamp(bars[0].at).date() == datetime.fromtimestamp(START).date()
    weeks = history(0, 99 * DAY).bars
    assert len(weeks) == 15 and weeks[0].days == 7 and (weeks[0].commits, weeks[-1].commits) == (1, 1)
    assert len(history(0, 3000 * DAY).bars) <= 60


# ---------- issues ----------
def issue(number, title, created, closed=None, merged=None, pull=False):
    def text(t):
        return t and datetime.fromtimestamp(t, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    extra = {"pull_request": {"merged_at": text(merged)}} if pull else {}
    return {"number": number, "title": title, "created_at": text(created), "closed_at": text(closed), **extra}


@pytest.fixture
def one_commit(monkeypatch):
    monkeypatch.setattr("moodleplus.services.github.read_commits", lambda *_: ((Commit(START, ("dana",), "v1"),), False))


def test_issues_as_they_were_when_it_was_submitted(one_commit):
    found = [issue(4, "after", START + 5 * DAY), issue(3, "Tests", START, START + DAY, START + DAY, pull=True),
             issue(2, "Bug", START, START + 5 * DAY), issue(1, "Login", START, START + DAY)]
    h = GitHub(FakeWeb({API: json.dumps(found).encode()})).history(Repo("dana/shop", SHA), until=START + 2 * DAY)
    assert h.knows_issues and h.repo == "shop" and len(h.commits) == 1
    assert h.issues == (Issue(2, "Bug", START, False), Issue(1, "Login", START, True)) and h.pulls == (Issue(3, "Tests", START, True),)


def test_when_there_are_more_issues_than_were_read(one_commit, monkeypatch):
    for count, more in ((99, False), (100, True)):
        found = [issue(i, "x", START, pull=i % 2) for i in range(count)]
        h = GitHub(FakeWeb({API: json.dumps(found).encode()})).history(Repo("dana/shop", SHA), until=START)
        assert len(h.issues) + len(h.pulls) == count and h.more_issues == more == ("לפחות 50, נסגרו" in h.for_checker())


@pytest.mark.parametrize("answer, known", [(410, True), (403, False), (404, False), (OSError("no network"), False), (b"<html>", False), (b'{"a": 1}', False)])
def test_when_github_does_not_tell_about_the_issues(one_commit, answer, known):
    h = GitHub(FakeWeb({API: answer})).history(Repo("dana/shop", SHA), until=START)
    assert h.commits and h.issues == h.pulls == () and h.knows_issues == known  # 410: this project has no issues at all


def test_without_git_the_history_is_empty():
    h = GitHub(FakeWeb({API: b"[]"})).history(Repo("dana/shop", SHA), until=START)
    assert not h.commits and h.days == 0 and h.people == [] and h.bars == []


# ---------- saving, and the AI ----------
def test_saved_and_read_back():
    h = history(0, DAY, issues=(Issue(1, "באג", START, True),), pulls=(Issue(2, "x", START, False),), knows_issues=True, more_issues=True)
    assert from_json(to_json([h, WorkHistory("other"), sized((0, ("dana",), 600))])) == (h, WorkHistory("other"), sized((0, ("dana",), 600)))
    assert from_json("") == from_json("nonsense") == from_json('[{"repo": "x", "commits": [[1]]}]') == ()


def test_what_github_did_not_tell_now_stays_from_before():
    before = history(0, issues=(Issue(1, "באג", START, True),), knows_issues=True)
    only_commits = history(0, DAY)
    assert WorkHistory("shop").filled_from(before) == before and before.complete and not only_commits.complete
    assert only_commits.filled_from(before) == only_commits._replace(issues=before.issues, knows_issues=True)
    assert before.filled_from(only_commits) == before
    counted = sized((0, ("dana",), 600))
    assert history(0).filled_from(counted).commits == counted.commits == counted.filled_from(history(0)).commits


def test_the_checker_gets_the_facts_without_names():
    h = WorkHistory("shop", (Commit(START + 2 * DAY, (), "Merge pull request #1 from danacohen/login"),
                             Commit(START + DAY, ("דנה כהן",), "Fix login"), Commit(START, ("yoav", "דנה כהן"), "First")),
                    issues=(Issue(1, "Login fails", START, True), Issue(2, "Dark mode", START, False)), knows_issues=True)
    text = h.for_checker()
    assert all(words in text for words in ("3 commits", "3 ימים", "8.11.2026", "9.11.2026", "חשבון 1: 2", "חשבון 2: 1", "Fix login", "Login fails"))
    assert "דנה" not in text and "yoav" not in text and "danacohen" not in text  # git writes the message of a merge by itself
    assert "הגדול ביותר" not in text and "הגדול ביותר הביא 75%" in sized((0, ("דנה",), 600), (1, ("דנה",), 200)).for_checker()
    assert "(merge): 1" in text and "לא ידוע" in WorkHistory("shop").for_checker()
