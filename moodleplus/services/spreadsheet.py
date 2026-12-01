"""CSV files that are safe to open in Excel.

Excel runs a cell that starts with =, +, -, @, a tab or a carriage return as a formula. Names come from
users (a sign-up request, an import), so a name like =HYPERLINK(...) could run on the lecturer's computer.
Such text cells get a leading apostrophe, which Excel shows as plain text.
"""
import csv

FORMULA_STARTS = ("=", "+", "-", "@", "\t", "\r")


def safe_cell(value):
    """The value, with an apostrophe in front if it is text that Excel would read as a formula."""
    if isinstance(value, str) and value.startswith(FORMULA_STARTS):
        return "'" + value
    return value


class SafeCsvWriter:
    """csv.writer that passes every cell through safe_cell."""

    def __init__(self, out):
        self._writer = csv.writer(out)

    def writerow(self, row) -> None:
        self._writer.writerow([safe_cell(v) for v in row])
