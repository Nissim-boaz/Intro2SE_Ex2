"""What is measured in a submission: long functions in any common language, and how much there is of everything
compared to the class."""
import pytest

from moodleplus.services.code_measures import LONG, LongFunction, long_functions, sizes, unusual
from moodleplus.services.documents import ATTACHED, DOCUMENT, OUTLINE, Blob, Document, Part


def measure(name, text):
    return long_functions(Document(name, [Part(name, text)]))


def inside(spaces, line="total += 1"):
    """A long body, with empty lines and a deeper block in it."""
    rows = [" " * spaces + line] * (LONG // 2)
    return "\n".join([*rows, "", " " * (spaces + 4) + line, *rows])


BODY = LONG // 2 * 2 + 2  # its lines


@pytest.mark.parametrize("name, text, line, lines", [
    ("a.py", f"import os\n\ndef load(path):\n{inside(4)}\n\n\n# more\nx = 1\n", 3, BODY + 1),
    ("a.py", f"class A:\n    async def load(\n        self,\n    ) -> int:\n{inside(8)}\n\n    def other(self):\n        pass", 2, BODY + 3),
    ("A.java", f"class A {{\n    public static List<String> load(String p) throws IOException {{\n{inside(8)}\n    }}\n}}", 2, BODY + 2),
    ("a.cs", f"    private int load(string path)\n    {{\n{inside(8)}\n    }}\n    int x;", 1, BODY + 3),
    ("a.c", f"int *load(char *path, int n)\n{{\n{inside(4)}\n}}\n", 1, BODY + 3),
    ("a.cpp", f"void Server::load(int fd) {{\n{inside(2)}\n#ifdef DEBUG\n  log();\n#endif\n}}\n", 1, BODY + 5),
    ("a.js", f"export async function load(path) {{\n{inside(2)}\n}}\nload();", 1, BODY + 2),
    ("a.ts", f"export const load = async (path: string): Promise<void> => {{\n{inside(2)}\n}};\n", 1, BODY + 2),
    ("a.jsx", f"class A {{\n  load({{\n    a,\n  }}) {{\n{inside(4)}\n  }}\n}}", 2, BODY + 4),
    ("a.go", f"func (s *Server) load(fd int) error {{\n{inside(4)}\n}}\n", 1, BODY + 2),
    ("a.py", f"def load(path):\n{inside(4)}".replace("    ", "\t"), 1, BODY + 1),
])
def test_a_long_function_is_found_in_many_languages(name, text, line, lines):
    assert [(f.name.split("::")[-1], f.line, f.lines) for f in measure(name, text)] == [("load", line, lines)]


@pytest.mark.parametrize("name, text", [
    ("a.py", "def load(path):\n" + "    x = 1\n" * (LONG - 1)),                        # exactly as long as allowed
    ("a.py", "NAMES = [\n" + "    'a',\n" * 200 + "]\n"),
    ("a.py", "class A:\n" + "    def load(self):\n        pass\n\n" * 100),
    ("a.java", "class A {\n    if (x) {\n" + "        y();\n" * 200 + "    }\n}"),
    ("a.js", "describe('shop', () => {\n" + "  test();\n" * 200 + "});"),
    ("a.css", "a:not(.b) {\n" + "  color: red;\n" * 200 + "}"),
    ("notes.md", "def load(path):\n" + "    x = 1\n" * 200),
    ("a.js", "x" * 500_000),
])
def test_what_is_not_a_long_function(name, text):
    assert measure(name, text) == []


def test_the_longest_come_first_and_only_a_few():
    parts = [Part(f"f{i}.py", f"def f{i}():\n" + "    x = 1\n" * (LONG + i)) for i in range(9)]
    parts.append(Part("g.py", "def g():\n" + "    x = 1\n" * 500, OUTLINE))  # wasn't sent whole
    found = long_functions(Document("x.zip", parts, is_project=True))
    assert found[0] == LongFunction("f8", "f8.py", 1, LONG + 9) and [f.name for f in found] == ["f8", "f7", "f6", "f5", "f4"]


# ---------- compared to the class ----------
def project(*parts):
    return Document("x.zip", [Part(*p) for p in parts], is_project=True)


def test_how_much_there_is_of_each_kind():
    whole = project(("README.md", "# חנות\nהרצה: python app.py"), ("app.py", "import os\n\nprint(1)\n"), ("tests/test_app.py", "x = 1"),
                    ("docs/plan.md", "מילה " * 30), ("docs/report.docx", "עוד מילה", DOCUMENT), ("style.css", "a {}"))
    assert sizes(whole) == {"readme": 5, "code": 2, "tests": 1, "words": 32}
    assert sizes(project(("app.py", "x = 1"))) == {"readme": 0, "code": 1, "tests": 0}  # a project without a README
    assert sizes(Document("hw.py", [Part("hw.py", "a\nb")])) == {"code": 2}  # nobody expects a README next to one file
    assert sizes(Document("hw.docx", [Part("hw.docx", "שלוש מילים כאן", DOCUMENT)])) == {"words": 3}


def test_what_cannot_be_counted_is_not_compared():
    scan = Document("hw.pdf", [Part("hw.pdf", "3", ATTACHED)], [Blob("application/pdf", b"", "hw.pdf", 4)])
    assert sizes(scan) == {}  # four pages of handwriting are not a short report
    assert "code" not in sizes(project(("app.py", "x = 1"), ("big.py", "def a():", OUTLINE)))


def test_only_what_is_unusual_in_the_class_is_mentioned():
    usual = {"readme": 300, "code": 200, "tests": 2}
    works = [usual, {**usual, "readme": 40}, {**usual, "readme": 250, "tests": 0}, {"words": 900}, usual, {**usual, "code": 1900}]
    assert unusual(works) == [[], ["ה-README קצר בהרבה מהרגיל"], ["אין בדיקות אוטומטיות"], [], [], ["הקוד ארוך בהרבה מהרגיל"]]
    assert not any(c.isdigit() for notes in unusual(works) for note in notes for c in note)  # a number would become a target
    assert unusual([usual, {**usual, "readme": 0}]) == [[], []]  # two submissions are not a class
    short = {"readme": 12, "code": 9, "tests": 0}
    assert unusual([short, short, {**short, "readme": 2, "code": 30}]) == [[], [], []]  # small numbers say nothing
