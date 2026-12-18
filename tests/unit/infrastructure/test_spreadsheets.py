"""Reading .xlsx and CSV files defensively, and writing templates."""

from __future__ import annotations

import io
import zipfile
from datetime import date, datetime

import pytest
from openpyxl import Workbook, load_workbook

from app.domain.shared.errors import ValidationFailed
from app.infrastructure.spreadsheets import OpenpyxlSpreadsheets

READER = OpenpyxlSpreadsheets()


def _xlsx(sheets: dict[str, list[list[object]]]) -> bytes:
    book = Workbook()
    first = True
    for title, rows in sheets.items():
        ws = book.active if first else book.create_sheet()
        assert ws is not None
        ws.title = title
        first = False
        for row in rows:
            ws.append(row)
    out = io.BytesIO()
    book.save(out)
    return out.getvalue()


def _read(data: bytes, name: str = "list.xlsx", sheet: str | None = None, max_rows: int = 100):  # type: ignore[no-untyped-def]
    return READER.read(data, filename=name, sheet=sheet, max_rows=max_rows, max_columns=10)


def test_xlsx_finds_the_header_and_keeps_values_as_text() -> None:
    data = _xlsx(
        {
            "Empty": [],
            "Students": [
                ["Student list"],
                ["Name", "DOB", "Adm", "Phone", "Fees", ""],
                ["Ada", datetime(2014, 3, 21), 42, 8031234567, 1500.5, None],
                [None, None, None, None, None],
                ["Bola", date(2013, 1, 2), "B-7", None, 0, None],
            ],
        }
    )
    table = _read(data)
    assert table.sheet == "Students"  # the empty first sheet is skipped
    assert table.sheets == ["Empty", "Students"]
    assert table.header_row == 2
    assert table.headers == ["Name", "DOB", "Adm", "Phone", "Fees"]
    assert [(r.number, r.cells) for r in table.rows] == [
        (3, ["Ada", "2014-03-21", "42", "8031234567", "1500.5"]),
        (5, ["Bola", "2013-01-02", "B-7", "", "0"]),
    ]
    assert not table.truncated
    assert _read(data, sheet="Students", max_rows=1).truncated
    with pytest.raises(ValidationFailed) as exc:
        _read(data, sheet="Nope")
    assert exc.value.code == "sheet_not_found"


def test_csv_any_delimiter_and_encoding() -> None:
    table = _read("Name;Email\nZoë Obi;z@x.ng\n".encode("cp1252"), "list.csv")
    assert table.headers == ["Name", "Email"]
    assert table.rows[0].cells == ["Zoë Obi", "z@x.ng"]
    table = _read("\ufeffName,Email\r\nAda,a@x.ng\r\n".encode(), "list.csv")
    assert table.headers == ["Name", "Email"]


def test_refuses_what_it_cannot_read_safely() -> None:
    with pytest.raises(ValidationFailed) as exc:
        _read(b"\xd0\xcf\x11\xe0" + b"\0" * 64, "old.xls")
    assert exc.value.code == "old_excel_format"
    with pytest.raises(ValidationFailed) as exc:
        _read(b"PK\x03\x04 not really a zip", "x.xlsx")
    assert exc.value.code == "file_unreadable"
    # A zip that would unpack to far more than it weighs.
    bomb = io.BytesIO()
    with zipfile.ZipFile(bomb, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("xl/big.xml", b"0" * (101 * 1024 * 1024))
    with pytest.raises(ValidationFailed) as exc:
        _read(bomb.getvalue(), "bomb.xlsx")
    assert exc.value.code == "file_too_large"
    with pytest.raises(ValidationFailed) as exc:
        _read(b"\n\n", "empty.csv")
    assert exc.value.code == "sheet_empty"


def test_written_cells_never_run_as_formulas() -> None:
    data = READER.write([("People", [["Name"], ["=HYPERLINK(1)"]])], fmt="xlsx", notes=["Hi"])
    book = load_workbook(io.BytesIO(data))
    assert book["People"]["A2"].value == "'=HYPERLINK(1)"
    assert book.sheetnames == ["People", "How to fill this in"]
    csv_data = READER.write([("People", [["Name"], ["@SUM(A1)"]])], fmt="csv")
    assert csv_data.decode("utf-8-sig") == "Name\r\n'@SUM(A1)\r\n"
