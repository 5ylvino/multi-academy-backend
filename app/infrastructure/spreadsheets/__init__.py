"""Excel (.xlsx) and CSV files: reading a school's own lists, writing templates.

Reading is defensive: files come from anyone with ``users:create``. The size is capped before
this runs (5 MB); here an .xlsx is refused if it would unpack to more than ``MAX_UNPACKED``
(a zip bomb), XML is parsed with defusedxml (openpyxl uses it when installed), formulas are read
as their last saved values, and only ``max_rows`` rows and ``max_columns`` columns are kept.
"""

from __future__ import annotations

import csv
import io
import zipfile
from collections.abc import Iterator
from datetime import date, datetime, time
from decimal import Decimal
from typing import Any

from openpyxl import Workbook, load_workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter
from openpyxl.utils.exceptions import InvalidFileException

from app.domain.shared.errors import ValidationFailed
from app.use_cases.shared.ports import SheetRow, SheetTable

MAX_UNPACKED = 100 * 1024 * 1024
#: Rows looked at to find the header row (lists often start with a title or a blank line).
_HEADER_SCAN = 10
_OLE = b"\xd0\xcf\x11\xe0"  # old .xls (and other Office binary files)
_ZIP = b"PK\x03\x04"
_RISKY = ("=", "+", "-", "@", "\t", "\r")


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    if isinstance(value, datetime):
        if value.time() == time(0, 0):
            return value.date().isoformat()
        return value.isoformat(sep=" ", timespec="minutes")
    if isinstance(value, date):
        return value.isoformat()
    if isinstance(value, float | Decimal):
        if value == int(value) and abs(int(value)) < 10**15:
            return str(int(value))
        return format(value, "f").rstrip("0").rstrip(".")
    return " ".join(str(value).split())


def _pick_header(rows: list[SheetRow]) -> int:
    """Index (in ``rows``) of the header: the first of the opening rows that is about as wide
    as the widest of them, so a title line above the table is skipped."""
    opening = rows[:_HEADER_SCAN]
    widths = [sum(1 for c in r.cells if c) for r in opening]
    widest = max(widths, default=0)
    for i, width in enumerate(widths):
        if width >= max(2, (widest + 1) // 2):
            return i
    return 0


def _table(
    sheet: str, sheets: list[str], raw: Iterator[SheetRow], *, max_rows: int, max_columns: int
) -> SheetTable:
    rows: list[SheetRow] = []
    truncated = False
    for row in raw:
        cells = row.cells[:max_columns]
        if not any(cells):
            continue
        if len(rows) >= max_rows + _HEADER_SCAN:
            truncated = True
            break
        rows.append(SheetRow(number=row.number, cells=cells))
    if not rows:
        raise ValidationFailed(
            f"The sheet “{sheet}” is empty.", code="sheet_empty", details={"field": "file"}
        )
    head = _pick_header(rows)
    header = rows[head]
    body = rows[head + 1 :]
    if len(body) > max_rows:
        body, truncated = body[:max_rows], True
    width = max(
        (max((i + 1 for i, c in enumerate(r.cells) if c), default=0) for r in [header, *body]),
        default=0,
    )
    pad = [*header.cells, *[""] * width][:width]
    return SheetTable(
        sheet=sheet,
        sheets=sheets,
        header_row=header.number,
        headers=pad,
        rows=[SheetRow(r.number, [*r.cells, *[""] * width][:width]) for r in body],
        truncated=truncated,
    )


def _decode(data: bytes) -> str:
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("latin-1")


class OpenpyxlSpreadsheets:
    def read(
        self, data: bytes, *, filename: str, sheet: str | None, max_rows: int, max_columns: int
    ) -> SheetTable:
        name = filename.lower()
        if data.startswith(_OLE) or name.endswith(".xls"):
            raise ValidationFailed(
                "This is the old Excel format (.xls). Open it in Excel or Google Sheets and save "
                "it as .xlsx or CSV, then upload that.",
                code="old_excel_format",
                details={"field": "file"},
            )
        if name.endswith((".ods", ".numbers")):
            raise ValidationFailed(
                "Save the file as .xlsx or CSV, then upload that.",
                code="unsupported_file",
                details={"field": "file"},
            )
        if data.startswith(_ZIP):
            return self._read_xlsx(data, sheet, max_rows=max_rows, max_columns=max_columns)
        return self._read_csv(data, filename, max_rows=max_rows, max_columns=max_columns)

    @staticmethod
    def _read_xlsx(
        data: bytes, wanted: str | None, *, max_rows: int, max_columns: int
    ) -> SheetTable:
        unreadable = ValidationFailed(
            "We couldn't read this file. Check it opens in Excel, or save it as CSV.",
            code="file_unreadable",
            details={"field": "file"},
        )
        try:
            with zipfile.ZipFile(io.BytesIO(data)) as archive:
                if sum(i.file_size for i in archive.infolist()) > MAX_UNPACKED:
                    raise ValidationFailed(
                        "This file is too large to read. Remove other sheets or pictures, or "
                        "save it as CSV.",
                        code="file_too_large",
                        details={"field": "file"},
                    )
            book = load_workbook(io.BytesIO(data), read_only=True, data_only=True)
        except ValidationFailed:
            raise
        except (zipfile.BadZipFile, InvalidFileException, KeyError, OSError, ValueError) as exc:
            raise unreadable from exc
        try:
            names = list(book.sheetnames)
            if wanted is not None:
                if wanted not in names:
                    raise ValidationFailed(
                        f"There is no sheet called “{wanted}” in this file.",
                        code="sheet_not_found",
                        details={"field": "sheet"},
                    )
                order = [wanted]
            else:
                order = names
            for title in order:
                ws = book[title]

                def rows(ws: Any = ws) -> Iterator[SheetRow]:
                    for number, values in enumerate(
                        ws.iter_rows(values_only=True, max_col=max_columns), start=1
                    ):
                        yield SheetRow(number, [_text(v) for v in values])

                try:
                    return _table(title, names, rows(), max_rows=max_rows, max_columns=max_columns)
                except ValidationFailed as exc:
                    if exc.code != "sheet_empty" or wanted is not None:
                        raise
            raise ValidationFailed(
                "Every sheet in this file is empty.", code="sheet_empty", details={"field": "file"}
            )
        except (KeyError, ValueError, TypeError) as exc:
            raise unreadable from exc
        finally:
            book.close()

    @staticmethod
    def _read_csv(data: bytes, filename: str, *, max_rows: int, max_columns: int) -> SheetTable:
        text = _decode(data)
        if "\x00" in text[:4096]:
            raise ValidationFailed(
                "This doesn't look like a spreadsheet. Upload an .xlsx or CSV file.",
                code="unsupported_file",
                details={"field": "file"},
            )
        try:
            dialect: Any = csv.Sniffer().sniff(text[:8192], delimiters=",;\t|")
        except csv.Error:
            dialect = csv.excel
        reader = csv.reader(io.StringIO(text, newline=""), dialect)
        title = filename.rsplit("/", 1)[-1] or "Sheet1"

        def rows() -> Iterator[SheetRow]:
            try:
                for number, values in enumerate(reader, start=1):
                    yield SheetRow(number, [_text(v) for v in values[:max_columns]])
            except csv.Error as exc:
                raise ValidationFailed(
                    f"Row {reader.line_num} of this file can't be read: {exc}.",
                    code="file_unreadable",
                    details={"field": "file"},
                ) from exc

        return _table(title, [title], rows(), max_rows=max_rows, max_columns=max_columns)

    def write(
        self,
        sheets: list[tuple[str, list[list[str]]]],
        *,
        fmt: str,
        notes: list[str] | None = None,
    ) -> bytes:
        if fmt == "csv":
            out = io.StringIO()
            writer = csv.writer(out, lineterminator="\r\n")
            for row in sheets[0][1]:
                writer.writerow([_safe(c) for c in row])
            # A byte-order mark so Excel opens the file as UTF-8 (names with accents).
            return ("\ufeff" + out.getvalue()).encode("utf-8")
        book = Workbook()
        first = True
        for title, rows in sheets:
            ws = book.active if first else book.create_sheet()
            first = False
            assert ws is not None
            ws.title = title[:31]
            for row in rows:
                ws.append([_safe(c) for c in row])
            for cell in ws[1]:
                cell.font = Font(bold=True, color="FFFFFF")
                cell.fill = PatternFill("solid", fgColor="0F766E")
            ws.freeze_panes = "A2"
            for index, column in enumerate(ws.columns, start=1):
                widest = max((len(str(c.value or "")) for c in column), default=8)
                ws.column_dimensions[get_column_letter(index)].width = min(max(widest + 2, 12), 48)
            # Keep every cell as text, so numbers keep leading zeros and dates stay as typed.
            for row_cells in ws.iter_rows(min_row=1, max_row=len(rows) + 200):
                for cell in row_cells:
                    cell.number_format = "@"
        if notes:
            ws = book.create_sheet("How to fill this in")
            for line in notes:
                ws.append([line])
            ws.column_dimensions["A"].width = 110
            for row_cells in ws.iter_rows():
                for cell in row_cells:
                    cell.alignment = Alignment(wrap_text=True, vertical="top")
            ws["A1"].font = Font(bold=True, size=13)
        out_bytes = io.BytesIO()
        book.save(out_bytes)
        return out_bytes.getvalue()


def _safe(value: object) -> str:
    """Text that a spreadsheet won't run as a formula."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(_RISKY) else text
