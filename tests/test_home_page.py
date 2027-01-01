"""The home page as each user arranged it: courses they hid, and grades that show only after a press."""
import re

import pytest

from moodleplus.errors import Forbidden
from moodleplus.services.courses import EnrollmentService
from tests.conftest import login
from tests.test_average import site  # noqa: F401 (a fixture)


def _home(client, user) -> tuple[str, str]:
    """The cards on the page, and the list of what is hidden."""
    login(client, user.id)
    page = client.get("/").get_data(as_text=True)
    cards, _, hidden = page.partition('id="hidden-courses"')
    return cards, hidden


def test_hiding_a_course_is_personal(db, people):
    enrollments, c = EnrollmentService(db), people["course"].id
    enrollments.set_hidden(c, people["s1"], True)
    enrollments.set_hidden(c, people["s1"], True)  # a double press
    assert enrollments.hidden(people["s1"]) == {c} and enrollments.hidden(people["s2"]) == set()
    assert [x.id for x in enrollments.courses_for(people["s1"])] == [c]  # still in the course
    enrollments.set_hidden(c, people["s1"], False)
    assert enrollments.hidden(people["s1"]) == set()
    with pytest.raises(Forbidden):
        enrollments.set_hidden(c, people["outsider"], True)


@pytest.mark.parametrize("who", ["done", "lecturer", "admin"])
def test_a_hidden_course_leaves_the_cards_and_can_come_back(client, site, who):  # noqa: F811
    cid, user = site["finished"].id, site[who]
    login(client, user.id)
    client.post(f"/courses/{cid}/hide", data={"hidden": "1"})
    cards, hidden = _home(client, user)
    assert "<h2>אלגברה</h2>" not in cards and "<h2>לוגיקה</h2>" in cards and "אלגברה" in hidden
    assert client.get(f"/courses/{cid}").status_code == 200
    assert "<h2>אלגברה</h2>" in _home(client, site["new"])[0]
    login(client, user.id)
    client.post(f"/courses/{cid}/hide", data={"hidden": "0"})
    cards, hidden = _home(client, user)
    assert "<h2>אלגברה</h2>" in cards and not hidden


def test_all_the_courses_can_be_hidden(client, site):  # noqa: F811
    login(client, site["new"].id)
    for c in ("finished", "running"):
        client.post(f"/courses/{site[c].id}/hide", data={"hidden": "1"})
    cards, hidden = _home(client, site["new"])
    assert "הסתרת את כל הקורסים" in cards and "עוד אין לך קורסים" not in cards and "אלגברה" in hidden and "לוגיקה" in hidden


def test_grades_are_covered_until_a_press(client, site):  # noqa: F811
    cards, _ = _home(client, site["done"])
    assert "data-show-grades" in cards
    grades = re.findall(r"<[^>]*data-grade(?!-)[^>]*>", cards)
    assert len(grades) == 3 and all(" hidden" in g for g in grades)  # the average, what it is made of, and the card
    client.post(f"/courses/{site['finished'].id}/hide", data={"hidden": "1"})
    cards, hidden = _home(client, site["done"])
    assert "ממוצע ציונים" in cards and "ציון סופי 88" not in cards + hidden  # the average still counts the hidden course
