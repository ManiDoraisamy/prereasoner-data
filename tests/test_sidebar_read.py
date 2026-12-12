"""The evaluation's Sheets sidebar read (regress/upload_sheets.js sidebar: the dev replay's, the frozen reads' and the
models' columns' --upload sidebar) is the add-on's own: sheets-addon/Code.js's plan of the visible tabs that hold rows
and its read of a tab past the worksheet limits, then the importer with the sidebar's leaveOut. It used to send the
tabs to the importer without leaveOut, so one tab past a limit refused the whole workbook where the add-on leaves that
tab out and sends the others; the never-read read of 2026-12-09 counted 80 such refusals as errors (2026-12-10). A
frozen read's count of its errors by kind (regress/run_frozen.py) is tested here beside the read: both import the
engine's model stack, which the public CI's hermetic job does not install (tests/run_all.py TORCH_SUITES)."""
import json
import tempfile
from pathlib import Path

import regress.run_dev_decisions as dev

WIDE = 1_010   # past the worksheet limit of 1,000 columns (web/public/lib/upload-limits.js, sheets-addon/Code.js GRID_LIMITS)


def _grid(name, rows, hidden=False):
    width = max(len(row) for row in rows)
    return {"name": name, "rows": rows, "columnFormats": [{"f": "General"} for _ in range(width)], "errorCells": [], "merges": [],
            "date1904": False, "hidden": hidden}


def _read(tabs, in_view):
    with tempfile.TemporaryDirectory() as folder:
        source = Path(folder) / "tabs.json"
        source.write_text(json.dumps({"tabs": tabs, "inView": in_view}), encoding="utf-8")
        return [(name, text) for name, text, _record in dev._imported.__wrapped__("sidebar", str(source))]


DATA = _grid("Data", [["region", "amount"], ["north", 10], ["south", 20]])
WIDE_TAB = _grid("Wide", [[f"c{i}" for i in range(WIDE)], list(range(WIDE))])


def test_a_tab_past_a_limit_is_left_out_and_the_others_are_read():
    assert [name for name, _ in _read([DATA, WIDE_TAB], "Data")] == ["Data"]
    assert [name for name, _ in _read([WIDE_TAB, DATA], "Wide")] == ["Data"], "the tab in view too, when it is the one past the limit"


def test_a_tab_past_a_limit_only_by_one_far_cell_is_read_trimmed_to_its_filled_columns():
    far = [["region", "amount"] + [""] * (WIDE - 3) + ["note"], ["north", 10] + [""] * (WIDE - 3) + ["x"], ["south", 20] + [""] * (WIDE - 2)]
    (name, text), = _read([_grid("Sparse", far)], "Sparse")
    assert name == "Sparse" and text.splitlines()[0].count(",") == 2, text.splitlines()[0]


def test_a_workbook_none_of_whose_tabs_is_read_is_refused_as_the_sidebar_says_it():
    try:
        _read([WIDE_TAB], "Wide")
    except dev.UploadRefused as error:
        assert str(error).startswith("Not read: “Wide” (it has more than 1,000 columns)"), str(error)
    else:
        raise AssertionError("a workbook of one tab past the limits is refused")


def test_a_hidden_tab_is_not_read():
    assert [name for name, _ in _read([DATA, _grid("Secret", [["key"], ["x"]], hidden=True)], "Data")] == ["Data"]


def test_a_csv_file_past_the_engines_limits_is_refused_as_the_engine_refuses_it():
    """A client sends a CSV file as its text, which no importer checks, so the engine's own limits are the ones a person
    meets (engine/server.py: validate_tables, then upload_row_limit_error once the table is read). The evaluation sent
    that text to the served entry unchecked: fresh dev's Seattle bicycle counter (122,675 rows), New York's maternity
    file (61,725) and the CDC's excess deaths (56,700 rows, 8.5 million characters) were answered, 14 questions a person
    uploading them is refused on (2026-12-10). The refusal names the limit, the table's name quoted, so a frozen read
    keeps the kind without the sheet's words."""
    import regress.run_frozen as frozen

    def uploaded(text, how):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "Bridge counts.csv"
            path.write_text(text, encoding="utf-8")
            held, dev.eval_sets.fresh_file = dev.eval_sets.fresh_file, lambda item: path
            try:
                return dev.uploaded_tables(None, {}, how)
            finally:
                dev.eval_sets.fresh_file = held

    within = "day,count\n" + "".join(f"d{i},{i}\n" for i in range(50_000))
    assert [table["name"] for table in uploaded(within, "file")] == ["bridge_counts"]
    past = [(within + "d50000,1\n", "has too many data rows; maximum is 50000"),
            (",".join(f"c{i}" for i in range(WIDE)) + "\n" + ",".join("1" for _ in range(WIDE)) + "\n", "has too many columns; maximum is 1000"),
            ("note\n" + "x" * 8_000_001 + "\n", "table is too large")]
    for how in ("file", "sidebar"):
        for text, said in past:
            try:
                uploaded(text, how)
            except dev.UploadRefused as error:
                assert said in str(error) and "bridge" not in frozen.error_class(error), (str(error), frozen.error_class(error))
            else:
                raise AssertionError(f"the engine refuses it ({how}): {said}")


def test_a_public_set_refuses_the_books_the_engine_refuses():
    """The public benchmark's sets counted a book within the upload limit by its rows, columns and cells alone, and
    missed the 8,000,000 characters a table may hold (engine/request_validation.py MAX_TABLE_CHARS): DataBench test's
    TripAdvisor reviews (20,000 rows, 29 questions) were scored within the limit, and the DataBench gate set's 10
    refused books (106 of its 368 questions) were answered (2026-12-10). A set's refused books are now the engine's own
    refusal of each book's table sent as its CSV text (regress/run_public.py refused_books)."""
    import regress.run_public as public

    class Book:
        def __init__(self, book, rows):
            self.id, self.book, self.rows = f"db/{book}/0", book, rows

        def load(self):
            raise dev._Payload({"tabs": [{"name": self.book, "rows": self.rows}]})

    reviews = Book("reviews", [["id", "review"]] + [[i, "word " * 180_000] for i in range(10)])     # 10 lines, 9 million characters
    small = Book("small", [["id", "amount"]] + [[i, i * 2] for i in range(10)])
    assert public.refused_books([small, reviews, reviews]) == {"reviews": "table is too large"}


def test_a_frozen_read_counts_its_errors_by_kind_without_the_sheets_words():
    """The never-read read of 2026-12-09 counted 80 errors on both trees and kept no kind for any (each row's kind was
    dropped before it was written), so what the person was refused could not be told without reading the walled set.
    A read now keeps each error's type and the limit a refused upload names, never the text naming the sheet, counts
    them in its totals, and asks an erred question again when resumed."""
    import regress.run_frozen as frozen

    class UploadRefused(Exception):
        pass

    refused = frozen.error_class(UploadRefused('Sheet "Payroll Smith": each worksheet may contain at most 256 columns'))
    assert refused == "UploadRefused: at most 256 columns", refused
    assert frozen.error_class(UploadRefused('Sheet "Payroll Smith": an expanded worksheet is too large')) == "UploadRefused: an expanded worksheet is too large"
    assert frozen.error_class(UploadRefused("This workbook has more than 8 data regions. Choose the sheets")) == "UploadRefused: more than 8 data regions"
    assert frozen.error_class(UploadRefused('Sheet "cases too large": an expanded worksheet is too large')) == "UploadRefused: an expanded worksheet is too large"
    sidebar = UploadRefused("Not read: “too large payroll” (it has more than 256 columns), “Notes” (it has more than 50,000 data rows).")
    assert frozen.error_class(sidebar) == "UploadRefused: more than 256 columns"
    assert frozen.error_class(KeyError("Smith")) == "KeyError"
    rows = [{"id": "a", "first": "answer", "first_right": True, "final": "answer", "final_right": True, "why": None},
            {"id": "b", "first": "error", "first_right": False, "final": "error", "final_right": False, "why": refused},
            {"id": "c", "first": "error", "first_right": False, "final": "answer", "final_right": True, "why": "no rows"}]
    assert frozen.totals(rows)["why"] == {"UploadRefused: at most 256 columns": 1, "no rows": 1}
    assert [row["id"] for row in frozen.asked_again(rows)] == ["a"]


TESTS = [test_a_tab_past_a_limit_is_left_out_and_the_others_are_read,
         test_a_tab_past_a_limit_only_by_one_far_cell_is_read_trimmed_to_its_filled_columns,
         test_a_workbook_none_of_whose_tabs_is_read_is_refused_as_the_sidebar_says_it, test_a_hidden_tab_is_not_read,
         test_a_csv_file_past_the_engines_limits_is_refused_as_the_engine_refuses_it,
         test_a_public_set_refuses_the_books_the_engine_refuses,
         test_a_frozen_read_counts_its_errors_by_kind_without_the_sheets_words]


def main():
    failed = 0
    for test in TESTS:
        try:
            test()
        except AssertionError as exc:
            failed += 1
            print(f"FAIL {test.__name__}: {exc}")
    print(f"sidebar read: {len(TESTS) - failed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    raise SystemExit(main())
