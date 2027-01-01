import tempfile
import unittest
from pathlib import Path

from gradebook import Gradebook


class GradebookTest(unittest.TestCase):
    def setUp(self):
        self.book = Gradebook()
        self.book.add_grade("דנה", 80)
        self.book.add_grade("דנה", 100)
        self.book.add_grade("יואב", 70)

    def test_averages(self):
        self.assertEqual(self.book.average("דנה"), 90)
        self.assertEqual(self.book.course_average(), 80)

    def test_an_empty_course_has_no_average(self):
        self.assertIsNone(Gradebook().course_average())

    def test_a_grade_out_of_range_is_refused(self):
        for grade in (-1, 101):
            with self.assertRaises(ValueError):
                self.book.add_grade("דנה", grade)

    def test_what_is_saved_can_be_loaded(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "grades.json"
            self.book.save(path)
            self.assertEqual(Gradebook.load(path).grades, self.book.grades)


if __name__ == "__main__":
    unittest.main()
