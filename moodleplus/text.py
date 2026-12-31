"""Showing text that mixes Hebrew with formulas, code and English."""
import re

from markupsafe import Markup, escape

# everything between two Hebrew letters on the same line may hold a formula
_NOT_HEBREW = re.compile(r"[^\u0590-\u05FF\n]+")
_SENTENCE_MARKS = " \t.,;:!?…\"'“”‘’–—"
# one word or number, or a list of numbers: the browser already shows these correctly
_PLAIN = re.compile(r"[A-Za-z0-9_]+|[\d\s.,:%–-]+")
_FACTORIAL = re.compile(r"(?:(?:^|[^A-Za-z])[A-Za-z0-9]|\))!$")
_ONE_LINE = 30  # a formula up to this length isn't broken between two lines. It fits on a phone


def isolate_formulas(text: str | None) -> Markup:
    """The text as HTML, with every formula or piece of code marked as left to right.

    In a Hebrew sentence the browser orders the signs from right to left, so "1+x <= e^x" is shown as "x <= e^x+1",
    and C++ as ++C. The text itself doesn't change, only the way it is shown.
    """
    text = str(text or "")
    html, end = [], 0
    for run in _NOT_HEBREW.finditer(text):
        start, stop = _trim(text, run.start(), run.end())
        if start < stop and not _PLAIN.fullmatch(text, start, stop):
            tag = '<bdi dir="ltr" class="one-line">' if stop - start <= _ONE_LINE else '<bdi dir="ltr">'
            html += [escape(text[end:start]), Markup(tag), escape(text[start:stop]), Markup("</bdi>")]
            end = stop
    html.append(escape(text[end:]))
    return Markup("").join(html)


def _trim(text: str, start: int, stop: int) -> tuple[int, int]:
    """Leave out what belongs to the Hebrew sentence and not to the formula: spaces, punctuation,
    the hyphen of a prefix (as in ב-x) and the sentence's own brackets."""
    if text[start] == "-" and start > 0:
        start += 1  # right after a Hebrew letter: a hyphen, not a minus
    while start < stop:
        part = text[start:stop]
        if part[0] in _SENTENCE_MARKS and not re.match(r"\.\w", part):  # but .env keeps its dot
            start += 1
        elif part[-1] in _SENTENCE_MARKS and not _FACTORIAL.search(part):
            stop -= 1
        elif part[0] in "()[]" and not _closes_inside(part):
            start += 1
        elif part[-1] in "()[]" and not _closes_inside(part[::-1].translate(_FLIP)):
            stop -= 1
        elif part[0] in "([" and _closes_inside(part) == len(part) - 1:
            start, stop = start + 1, stop - 1  # (union bound): the brackets are around it, not part of it
        elif part[-1] == "-":
            stop -= 1
        else:
            break
    return start, stop


_FLIP = str.maketrans("()[]", ")(][")


def _closes_inside(part: str) -> int:
    """Where the bracket that opens the part is closed, or 0 if it isn't."""
    depth = 0
    for i, char in enumerate(part):
        depth += (char in "([") - (char in ")]")
        if depth <= 0:
            return i
    return 0
