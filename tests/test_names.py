"""The home page greeting and the avatar letter skip titles like ד״ר."""
import pytest

from moodleplus.models import greeting_name, name_initial


@pytest.mark.parametrize("name, greeting, initial", [
    ("נועה לוי", "נועה", "נ"),
    ("ד״ר נועה לוי", "ד״ר לוי", "נ"),
    ('ד"ר נועה לוי', 'ד"ר לוי', "נ"),
    ("פרופ׳ יוסי כהן", "פרופ׳ כהן", "י"),
    ("פרופסור ד״ר יוסי כהן", "פרופסור כהן", "י"),
    ("מר דני רון", "מר רון", "ד"),
    ("גברת רות בר", "גברת בר", "ר"),
    ("Dr. Dana Levi", "Dr. Levi", "D"),
    ("ד״ר", "ד״ר", "ד"),
    ("", "", ""),
])
def test_titles_are_skipped(name, greeting, initial):
    assert greeting_name(name) == greeting
    assert name_initial(name) == initial
