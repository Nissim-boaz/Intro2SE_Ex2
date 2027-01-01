"""Submitting a GitHub link: finding it (also inside a Word or PDF file), and saving the exact version that is there now."""
import io
import struct
import urllib.error
import zipfile

import pytest

from moodleplus.errors import ValidationError
from moodleplus.services.github import GitHub, RepoLink, find_links, links_in_document, pack
from tests.test_projects import pdf, zipped

SHA = "a324ca1" + "0" * 33
OTHER = "b" * 40


def archive(files: dict, commit: str = SHA, root: str = "shop-a324ca1/", at: int = 1_766_412_660) -> bytes:
    """A repository as GitHub sends it: one folder, the commit in the ZIP's comment, and the commit's time on each file."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.comment = commit.encode()
        for name, body in files.items():
            info = zipfile.ZipInfo(root + name)
            info.extra = struct.pack("<HHBi", 0x5455, 5, 1, at)
            z.writestr(info, body)
    return out.getvalue()


class FakeWeb:
    """Stands in for the internet: address -> the answer, or the HTTP error code."""

    def __init__(self, pages: dict):
        self.pages = pages
        self.asked = []

    def __call__(self, url, timeout):
        self.asked.append(url)
        page = self.pages.get(url, 404)
        if isinstance(page, int):
            raise urllib.error.HTTPError(url, page, "error", {}, None)
        if isinstance(page, Exception):
            raise page
        return io.BytesIO(page)


# ---------- finding the links ----------
@pytest.mark.parametrize("text, expected", [
    ("https://github.com/dana/shop", ("dana", "shop", "", "")),
    ("הקוד שלנו: https://github.com/dana/shop.git.", ("dana", "shop", "", "")),
    ("github.com/dana/shop/", ("dana", "shop", "", "")),
    ("git@github.com:dana/shop.git", ("dana", "shop", "", "")),
    ("http://www.github.com/dana/my.shop-2?tab=readme-ov-file#run", ("dana", "my.shop-2", "", "")),
    ("https://github.com/dana/course/tree/main/ex%202", ("dana", "course", "main/ex 2", "tree")),
    ("https://github.com/dana/shop/commit/a324ca1", ("dana", "shop", "a324ca1", "commit")),
    ("https://github.com/dana/shop/blob/main/app.py#L20", ("dana", "shop", "main/app.py", "blob")),
    ("https://github.com/dana/shop/pull/7", ("dana", "shop", "", "")),
])
def test_all_the_ways_people_write_a_link(text, expected):
    [link] = find_links(text)
    assert (link.owner, link.name, link.rest, link.kind) == expected


def test_what_is_not_a_link_to_a_project():
    for text in ("", "https://gitlab.com/dana/shop", "https://github.com/dana", "https://github.com/features/copilot",
                 "https://github.com.evil.com/dana/shop", "https://evil.com/?x=github.com/dana/shop"):
        assert find_links(text) == [], text


def test_the_same_project_twice_is_one_link():
    links = find_links("https://github.com/dana/shop/blob/main/a.py https://github.com/Dana/Shop https://github.com/dana/api")
    assert [(k.name.lower(), k.rest) for k in links] == [("shop", ""), ("api", "")]  # the whole project wins over one file


def test_links_inside_the_document_that_was_submitted():
    body = '<w:p><w:t>דנה כהן ויואב לוי</w:t></w:p><w:p><w:t>https://github.com/dana/shop.git</w:t></w:p>'
    links, is_short = links_in_document("ex.docx", zipped({"word/document.xml": f"<w:document>{body}</w:document>"}))
    assert [k.name for k in links] == ["shop"] and is_short
    # in a PDF the address under the words counts, because the words may be broken between two lines
    links, is_short = links_in_document("ex.pdf", pdf(link="https://github.com/dana/shop"))
    assert [k.name for k in links] == ["shop"] and is_short
    assert links_in_document("report.txt", ("דוח ארוך " * 900 + "https://github.com/dana/shop").encode())[1] is False
    assert links_in_document("photo.png", b"\x89PNG") == ([], True)
    assert links_in_document("broken.pdf", b"%PDF nothing") == ([], True)


# ---------- downloading ----------
def test_the_exact_version_is_saved():
    data = archive({"app.py": "x"})
    web = FakeWeb({"https://github.com/dana/shop/archive/HEAD.zip": data})
    snapshot = GitHub(web).fetch(RepoLink("dana", "shop"))
    repo = snapshot.repo
    assert (repo.name, repo.commit, repo.committed_at) == ("dana/shop", SHA, 1_766_412_660)
    assert repo.url == f"https://github.com/dana/shop/tree/{SHA}"  # this address always shows the same files
    assert snapshot.data == data


def test_a_branch_a_folder_and_a_commit():
    data = archive({"ex1/a.py": "1", "ex 2/b.py": "2", "ex 2/sub/c.py": "3"})
    web = FakeWeb({"https://github.com/dana/course/archive/feature/login.zip": data,
                   "https://github.com/dana/course/archive/a324ca1.zip": data})
    # "feature" alone isn't a branch, so the next guess is "feature/login", with the folder "ex 2" in it
    snapshot = GitHub(web).fetch(find_links("https://github.com/dana/course/tree/feature/login/ex%202")[0])
    assert snapshot.repo.path == "ex 2" and snapshot.repo.url.endswith(f"/tree/{SHA}/ex%202")
    assert zipfile.ZipFile(io.BytesIO(pack([snapshot]))).namelist() == ["shop-a324ca1/ex 2/b.py", "shop-a324ca1/ex 2/sub/c.py"]
    assert GitHub(web).fetch(find_links("https://github.com/dana/course/commit/a324ca1")[0]).repo.path == ""
    with pytest.raises(ValidationError, match="תיקייה"):
        GitHub(web).fetch(find_links("https://github.com/dana/course/tree/feature/login/ex9")[0])


def test_several_projects_become_one_archive_with_a_folder_for_each():
    web = FakeWeb({"https://github.com/dana/shop/archive/HEAD.zip": archive({"app.py": "x"}),
                   "https://github.com/dana/api/archive/HEAD.zip": archive({"main.py": "y"}, OTHER, "api-b/")})
    both = [GitHub(web).fetch(link) for link in find_links("https://github.com/dana/shop https://github.com/dana/api")]
    assert zipfile.ZipFile(io.BytesIO(pack(both))).namelist() == ["shop/app.py", "api/main.py"]
    assert pack(both[:1]) == both[0].data  # one whole project is kept exactly as GitHub sent it


@pytest.mark.parametrize("answer, message", [
    (404, "ציבורי"), (429, "לא ענה"), (503, "לא ענה"), (TimeoutError("slow"), "לא ענה"),
    (urllib.error.URLError("no network"), "לא ענה"), (b"<html>not a zip", "לא ענה")])
def test_every_failure_has_a_clear_message(answer, message):
    web = FakeWeb({"https://github.com/dana/shop/archive/HEAD.zip": answer})
    with pytest.raises(ValidationError, match=message):
        GitHub(web).fetch(RepoLink("dana", "shop"))


def test_a_huge_project_is_refused_without_filling_the_disk():
    web = FakeWeb({"https://github.com/dana/shop/archive/HEAD.zip": archive({"data.bin": "x" * 5000})})
    with pytest.raises(ValidationError, match="גדול"):
        GitHub(web, max_bytes=2000).fetch(RepoLink("dana", "shop"))


def test_a_project_that_is_huge_when_it_is_opened_is_refused(monkeypatch):
    monkeypatch.setattr("moodleplus.services.github.MAX_UNPACKED", 5000)
    web = FakeWeb({"https://github.com/dana/shop/archive/main.zip": archive({"ex1/a.py": "x", "ex2/data.txt": "x" * 6000})})
    fetch = GitHub(web).fetch
    assert pack([fetch(find_links("https://github.com/dana/shop/tree/main/ex1")[0])])  # only the folder counts
    with pytest.raises(ValidationError, match="גדול"):
        pack([fetch(find_links("https://github.com/dana/shop/tree/main/ex2")[0])])


def test_a_download_that_never_ends_is_stopped():
    class Slow(io.BytesIO):
        def read(self, n=-1):
            now[0] += 20
            return b"x" * 10

    now = [0.0]
    github = GitHub(lambda url, timeout: Slow(), clock=lambda: now[0])
    with pytest.raises(ValidationError, match="לא ענה"):
        github.fetch(RepoLink("dana", "shop"))


def test_only_github_is_ever_contacted():
    from urllib.request import Request

    from moodleplus.services.github import OnlyGitHub

    follow = OnlyGitHub().redirect_request
    start = Request("https://github.com/dana/shop/archive/HEAD.zip")
    ok = follow(start, None, 302, "", {}, "https://codeload.github.com/dana/shop/zip/refs/heads/main")
    assert ok.full_url.startswith("https://codeload.github.com/")
    for bad in ("https://evil.com/x.zip", "http://codeload.github.com/x", "file:///etc/passwd", "http://169.254.169.254/"):
        with pytest.raises(urllib.error.URLError):
            follow(start, None, 302, "", {}, bad)
