import re

from tests.conftest import login


def test_privacy_and_terms_are_open_to_everyone(client):
    for path, title in (("/privacy", "Privacy Policy"), ("/terms", "Terms of Service")):
        r = client.get(path)  # not signed in
        assert r.status_code == 200
        page = r.get_data(as_text=True)
        assert title in page and 'lang="en" dir="ltr"' in page
        assert "admin@test.ac.il" in page  # the contact comes from ADMIN_EMAIL


def test_login_page_links_to_them(client):
    page = client.get("/login").get_data(as_text=True)
    assert 'href="/privacy"' in page and 'href="/terms"' in page


def test_signed_in_users_see_them_too(app, client):
    from moodleplus.db import connect
    from moodleplus.services.users import UserService

    conn = connect(app.config["DATABASE"])
    stud = UserService(conn).create("p@test.ac.il", "סטודנטית", "student")
    conn.close()
    login(client, stud.id)
    assert client.get("/privacy").status_code == 200 and "Back to Moodle+" in client.get("/terms").get_data(as_text=True)
    assert 'lang="he" dir="rtl"' in client.get("/").get_data(as_text=True)  # the rest of the site stays Hebrew


def test_the_course_tab_bar_can_become_glass(app, client):
    """glass_tabs.js draws the tabs by itself, so it needs each icon as lines and as a filled shape, both as plain paths."""
    from moodleplus.db import connect
    from moodleplus.services.courses import CourseService
    from moodleplus.services.users import UserService

    conn = connect(app.config["DATABASE"])
    admin = UserService(conn).create("boss@test.ac.il", "מנהל", "admin")
    course = CourseService(conn).create("קורס", "1")
    conn.close()
    login(client, admin.id)
    page = client.get(f"/courses/{course.id}").get_data(as_text=True)
    bar = page.split("data-tabbar", 1)[1].split("</nav>", 1)[0]
    tabs = bar.split("<a ")[1:]
    assert len(tabs) == 5 and "js/glass_tabs.js" in page
    for tab in tabs:
        lines = re.search(r'<g class="line">(.*?)</g>', tab, re.S).group(1)
        assert set(re.findall(r"<(\w+)", lines)) == {"path"}  # no <rect> or <circle>: the script reads only paths
        assert tab.count('<path class="solid"') == 1 and tab.count('class="tab-label"') == 1
