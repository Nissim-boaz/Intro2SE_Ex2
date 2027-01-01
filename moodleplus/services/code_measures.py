"""What is measured in a submission. A model reads well but can't count, so it gets real numbers: the lengths of the
longest functions, and how much there is of everything (words in the README, lines of code) compared to the class.

A function ends where the lines under it stop being indented more than its first line. This works for every language that
people indent, with no parser for each one. Code that isn't indented well seems shorter than it is, never longer."""
from __future__ import annotations

import re
from pathlib import PurePosixPath
from statistics import median
from typing import NamedTuple

from .documents import ATTACHED, CODE, DOCUMENT, OUTLINE, Document
from .projects import CODES, README, TEST, WRITINGS, kind_of

LONG = 60         # lines, more than a screen
MOST = 5          # functions to name
WIDEST = 300      # characters. The first line of a function isn't longer

# what is compared to the class: the smallest difference that is worth saying, and the words for none, much less and much
# more than usual. There are no numbers in them on purpose: a number that students see becomes a target to reach
COMPARED = {
    "readme": (40, "אין README", "ה-README קצר בהרבה מהרגיל", "ה-README מפורט בהרבה מהרגיל"),
    "words": (100, "אין הסברים כתובים", "ההסברים הכתובים קצרים בהרבה מהרגיל", "ההסברים הכתובים ארוכים בהרבה מהרגיל"),
    "code": (50, "אין קוד", "הקוד קצר בהרבה מהרגיל", "הקוד ארוך בהרבה מהרגיל"),
    "tests": (1, "אין בדיקות אוטומטיות", "יש הרבה פחות בדיקות מהרגיל", "יש הרבה יותר בדיקות מהרגיל"),
}
SCANNED = 20      # words on a page. A PDF with fewer is a scan or pictures, and nobody can count its words

# def load(    function load(    export async function load(    func (s *Server) load(
_NAMED = re.compile(r"\s*(?:\w+\s+)*?(?:def|function|func|fun|fn)\b\*?\s*(?:\([^)]*\)\s*)?(\w+)\s*[(<\[]")
# const load = async (path) => {
_ARROW = re.compile(r"\s*(?:export\s+)?(?:const|let|var)\s+(\w+)[^=]*=\s*(?:async\s*)?(?:function\b|\w+\s*=>|\([^)]*$|\(.*=>)")
# public static List<String> load(String path) {    void Server::load(int fd)    load(path) {
_TYPED = re.compile(r"\s*(?:[\w:<>\[\],&*?.@]+\s+)*[*&]*((?:\w+::)*~?\w+)\s*\([^;=\"'`]*$")
_NOT_A_FUNCTION = re.compile(r"\s*(?:\}\s*)?(?:if|for|foreach|while|switch|catch|else|do|try|with|using|lock|return|throw|new|"
                             r"await|case|synchronized|export\s+default)\b")
_STILL_THE_HEAD = re.compile(r"[)\]{]|\}.*[({]$|#")  # ") -> int:", "{" on a line of its own, "}) {"; and # is a comment or an #ifdef

_BRACES = (_NAMED, _ARROW, _TYPED)
_PATTERNS = {**dict.fromkeys((".py", ".go", ".rs", ".kt", ".swift", ".php"), (_NAMED,)),
             **dict.fromkeys((".java", ".c", ".h", ".cc", ".cpp", ".hpp", ".cs", ".js", ".mjs", ".jsx", ".ts", ".tsx",
                              ".dart", ".scala"), _BRACES)}


class LongFunction(NamedTuple):
    name: str
    file: str
    line: int   # where it starts
    lines: int  # how many


def long_functions(doc: Document) -> list[LongFunction]:
    """The longest functions of a submission, if there are functions longer than LONG lines."""
    found = []
    for part in doc.parts:
        patterns = _PATTERNS.get(PurePosixPath(part.name).suffix.lower(), ())
        if part.kind != CODE or not patterns:
            continue
        lines = part.text.expandtabs(4).split("\n")
        for i, line in enumerate(lines):
            name = _function_name(line, patterns)
            length = _end(lines, i) - i + 1 if name else 0
            if length > LONG:
                found.append(LongFunction(name, part.name, i + 1, length))
    return sorted(found, key=lambda f: -f.lines)[:MOST]


def _function_name(line: str, patterns) -> str:
    """The name of the function that starts in this line, or empty."""
    if "(" not in line and "=>" not in line or len(line) > WIDEST or _NOT_A_FUNCTION.match(line):
        return ""
    return next((m.group(1) for pattern in patterns if (m := pattern.match(line))), "")


def _end(lines: list[str], start: int) -> int:
    """The last line of the function that starts here."""
    end = start
    for i in range(start + 1, len(lines)):
        text = lines[i].strip()
        if not text:
            continue
        if _indent(lines[i]) > _indent(lines[start]):
            end = i
        elif not _STILL_THE_HEAD.match(text):
            return i if text.startswith("}") else end
    return end


def _indent(line: str) -> int:
    return len(line) - len(line.lstrip())


# ---------- compared to the class ----------
def sizes(doc: Document) -> dict[str, int]:
    """How much there is of each kind in COMPARED. What isn't expected (a README next to a single file) or can't be counted
    (a scan, or code that was too long to read whole) isn't there."""
    kinds = [(kind_of(p.name), p) for p in doc.parts if not p.name.lower().endswith(".ipynb")]
    code = [p for kind, p in kinds if kind == CODES and p.kind in (CODE, OUTLINE)]
    words = sum(len(p.text.split()) for kind, p in kinds if kind != README and (kind == WRITINGS or p.kind in (DOCUMENT, ATTACHED)))
    found = {}
    if code and doc.is_project:
        found["readme"] = max((len(p.text.split()) for kind, p in kinds if kind == README), default=0)
        found["tests"] = sum(kind == TEST for kind, _ in kinds)
    if code and not any(p.kind == OUTLINE for p in code):
        found["code"] = sum(bool(line.strip()) for p in code for line in p.text.split("\n"))
    if words > SCANNED * sum(b.pages for b in doc.blobs):
        found["words"] = words
    return found


def unusual(works: list[dict[str, int]]) -> list[list[str]]:
    """For each work, what there is much less or much more of than in a typical one (the median of the class), in words."""
    found = [[] for _ in works]
    for kind, (least, none, less, more) in COMPARED.items():
        values = [work[kind] for work in works if kind in work]
        typical = round(median(values)) if len(values) > 2 else 0
        for work, notes in zip(works, found) if len(values) > 2 else ():
            value = work.get(kind, typical)
            if abs(value - typical) >= least and not typical / 2 <= value <= typical * 2:
                notes.append(more if value > typical else less if value else none)
    return found
