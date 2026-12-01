"""Renders a ``Printable`` to an A4 PDF with ReportLab.

DejaVu Sans is embedded so names with Yoruba, Igbo and Hausa letters (Ọ, Ṣ, Ẹ, Ƙ) and the naira
sign print correctly everywhere. A crest that can't be read is left out rather than failing the
document.
"""

from __future__ import annotations

import io
import math
from pathlib import Path
from typing import Any, Literal
from xml.sax.saxutils import escape

import structlog
from PIL import Image as PilImage
from reportlab.lib import colors
from reportlab.lib.enums import TA_CENTER
from reportlab.lib.pagesizes import A4
from reportlab.lib.styles import ParagraphStyle
from reportlab.lib.units import mm
from reportlab.lib.utils import ImageReader
from reportlab.pdfbase import pdfmetrics
from reportlab.pdfbase.ttfonts import TTFont
from reportlab.pdfgen.canvas import Canvas
from reportlab.platypus import (
    Flowable,
    Image,
    KeepTogether,
    Paragraph,
    SimpleDocTemplate,
    Spacer,
    TableStyle,
)
from reportlab.platypus import Table as RlTable

from app.use_cases.shared.printable import (
    Align,
    Facts,
    Note,
    Printable,
    Signatures,
    Table,
)

_log = structlog.get_logger(__name__)
_FONTS = Path(__file__).parent / "fonts"
_REGULAR = "DejaVuSans"
_BOLD = "DejaVuSans-Bold"
#: Refuse absurd images before decoding them (decompression bombs).
_MAX_CREST_PIXELS = 4096 * 4096
_INK = colors.HexColor("#1F2933")
_MUTED = colors.HexColor("#52606D")
_RULE = colors.HexColor("#CBD2D9")
_BAND = colors.HexColor("#F0F4F8")
_MARGIN = 16 * mm
_WATERMARK_ANGLE = 35


def _register_fonts() -> None:
    if _REGULAR in pdfmetrics.getRegisteredFontNames():
        return
    pdfmetrics.registerFont(TTFont(_REGULAR, str(_FONTS / "DejaVuSans.ttf")))
    pdfmetrics.registerFont(TTFont(_BOLD, str(_FONTS / "DejaVuSans-Bold.ttf")))
    # No italic face is bundled; <i> falls back to the upright face.
    pdfmetrics.registerFontFamily(
        _REGULAR, normal=_REGULAR, bold=_BOLD, italic=_REGULAR, boldItalic=_BOLD
    )


def _style(name: str, size: float, *, bold: bool = False, **kw: Any) -> ParagraphStyle:
    return ParagraphStyle(
        name,
        fontName=_BOLD if bold else _REGULAR,
        fontSize=size,
        leading=size * 1.3,
        textColor=kw.pop("color", _INK),
        **kw,
    )


_ALIGN = {Align.LEFT: "LEFT", Align.RIGHT: "RIGHT", Align.CENTRE: "CENTER"}
_PARA_ALIGN: dict[Align, Literal[0, 1, 2]] = {Align.LEFT: 0, Align.CENTRE: 1, Align.RIGHT: 2}


def _text(value: str) -> str:
    return escape(value).replace("\n", "<br/>")


class _NumberedCanvas(Canvas):
    """Two passes, so every page can say "Page x of y"."""

    def __init__(self, *args: Any, footer: str, watermark: str | None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self._pages: list[dict[str, Any]] = []
        self._footer = footer
        self._watermark = watermark

    def showPage(self) -> None:  # noqa: N802 - ReportLab's name
        self._pages.append(dict(self.__dict__))
        self._startPage()  # type: ignore[attr-defined]  # ReportLab internal

    def save(self) -> None:
        total = len(self._pages)
        for state in self._pages:
            self.__dict__.update(state)
            self._decorate(total)
            super().showPage()
        super().save()

    def _decorate(self, total: int) -> None:
        width, _ = A4
        self.saveState()
        if self._watermark:
            # Sized so the slanted text stays inside the page's width, whatever it says.
            height = A4[1]
            room = 0.85 * width / math.cos(math.radians(_WATERMARK_ANGLE))
            size = min(54.0, room / max(1.0, pdfmetrics.stringWidth(self._watermark, _BOLD, 1)))
            self.setFont(_BOLD, size)
            self.setFillColor(colors.Color(0.8, 0.1, 0.1, alpha=0.10))
            self.translate(width / 2, height / 2)
            self.rotate(_WATERMARK_ANGLE)
            self.drawCentredString(0, -size / 3, self._watermark)
            self.restoreState()
            self.saveState()
        self.setStrokeColor(_RULE)
        self.line(_MARGIN, 12 * mm, width - _MARGIN, 12 * mm)
        self.setFont(_REGULAR, 7.5)
        self.setFillColor(_MUTED)
        self.drawString(_MARGIN, 8 * mm, self._footer[:150])
        self.drawRightString(width - _MARGIN, 8 * mm, f"Page {self.getPageNumber()} of {total}")
        self.restoreState()


class ReportLabRenderer:
    def __init__(self) -> None:
        _register_fonts()
        self._school = _style("school", 15, bold=True, alignment=TA_CENTER)
        self._line = _style("line", 8.5, alignment=TA_CENTER, color=_MUTED)
        self._motto = _style("motto", 8.5, alignment=TA_CENTER, color=_MUTED)
        self._title = _style("title", 13, bold=True, alignment=TA_CENTER, spaceBefore=4)
        self._subtitle = _style("subtitle", 9.5, alignment=TA_CENTER, color=_MUTED)
        self._label = _style("label", 7.5, color=_MUTED)
        self._value = _style("value", 9, bold=True)
        self._heading = _style("heading", 10, bold=True, spaceBefore=8, spaceAfter=3)
        self._cell = _style("cell", 8)
        self._cell_bold = _style("cellb", 8, bold=True)
        self._body = _style("body", 9)

    def render(self, page: Printable) -> bytes:
        buffer = io.BytesIO()
        doc = SimpleDocTemplate(
            buffer,
            pagesize=A4,
            leftMargin=_MARGIN,
            rightMargin=_MARGIN,
            topMargin=14 * mm,
            bottomMargin=18 * mm,
            title=page.metadata.get("title", page.title),
            author=page.header.school_name,
            creator="MA-SMS",
            subject=page.title,
        )
        story: list[Flowable] = [*self._header(page), Spacer(1, 4 * mm)]
        for block in page.blocks:
            if isinstance(block, Facts):
                story.append(self._facts(block, doc.width))
            elif isinstance(block, Table):
                story.extend(self._table(block, doc.width))
            elif isinstance(block, Note):
                story.append(
                    KeepTogether(
                        [
                            Paragraph(_text(block.heading), self._heading),
                            Paragraph(_text(block.text), self._body),
                        ]
                    )
                )
            elif isinstance(block, Signatures):
                story.append(self._signatures(block, doc.width))
            story.append(Spacer(1, 3 * mm))

        def canvas(*args: Any, **kwargs: Any) -> _NumberedCanvas:
            return _NumberedCanvas(*args, footer=page.footer, watermark=page.watermark, **kwargs)

        doc.build(story, canvasmaker=canvas)
        return buffer.getvalue()

    # ---- parts ---------------------------------------------------------------------------------

    def _header(self, page: Printable) -> list[Flowable]:
        out: list[Flowable] = []
        crest = self._crest(page.header.crest)
        if crest is not None:
            out.append(crest)
        out.append(Paragraph(_text(page.header.school_name), self._school))
        for line in page.header.lines:
            out.append(Paragraph(_text(line), self._line))
        if page.header.motto:
            out.append(Paragraph(f"<i>{_text(page.header.motto)}</i>", self._motto))
        out.append(Spacer(1, 2 * mm))
        rule = RlTable([[""]], colWidths=[A4[0] - 2 * _MARGIN], rowHeights=[1])
        rule.setStyle(TableStyle([("LINEABOVE", (0, 0), (-1, 0), 0.8, _INK)]))
        out.append(rule)
        out.append(Paragraph(_text(page.title), self._title))
        if page.subtitle:
            out.append(Paragraph(_text(page.subtitle), self._subtitle))
        return out

    @staticmethod
    def _crest(data: bytes | None) -> Image | None:
        if not data:
            return None
        try:
            with PilImage.open(io.BytesIO(data)) as probe:
                w, h = probe.size
                if w <= 0 or h <= 0 or w * h > _MAX_CREST_PIXELS:
                    raise ValueError("crest too large")
                probe.verify()
            reader = ImageReader(io.BytesIO(data))
            iw, ih = reader.getSize()
            height = 18 * mm
            width = min(height * iw / ih, 40 * mm)
            image = Image(io.BytesIO(data), width=width, height=width * ih / iw)
            image.hAlign = "CENTER"
            return image
        except Exception:
            _log.warning("documents.crest_unreadable")
            return None

    def _facts(self, block: Facts, width: float) -> Flowable:
        cols = max(1, block.columns)
        cells: list[list[Any]] = [
            [Paragraph(_text(label), self._label), Paragraph(_text(value), self._value)]
            for label, value in block.pairs
        ]
        rows: list[list[Any]] = []
        for i in range(0, len(cells), cols):
            chunk = cells[i : i + cols]
            chunk += [["", ""]] * (cols - len(chunk))
            rows.append([part for cell in chunk for part in cell])
        label_w = width / cols * 0.38
        value_w = width / cols - label_w
        table = RlTable(rows, colWidths=[label_w, value_w] * cols)
        table.setStyle(
            TableStyle(
                [
                    ("VALIGN", (0, 0), (-1, -1), "TOP"),
                    ("BOX", (0, 0), (-1, -1), 0.5, _RULE),
                    ("BACKGROUND", (0, 0), (-1, -1), _BAND),
                    ("TOPPADDING", (0, 0), (-1, -1), 3),
                    ("BOTTOMPADDING", (0, 0), (-1, -1), 3),
                ]
            )
        )
        return table

    def _table(self, block: Table, width: float) -> list[Flowable]:
        out: list[Flowable] = []
        if block.heading:
            out.append(Paragraph(_text(block.heading), self._heading))
        total_weight = sum(c.weight for c in block.columns) or 1.0
        widths = [width * c.weight / total_weight for c in block.columns]
        head = [Paragraph(_text(c.label), self._cell_bold) for c in block.columns]
        if not block.rows:
            out.append(Paragraph(_text(block.empty_text), self._body))
            return out
        body = [[Paragraph(_text(v), self._cell) for v in row] for row in block.rows]
        data: list[list[Any]] = [head, *body]
        if block.total:
            data.append([Paragraph(_text(v), self._cell_bold) for v in block.total])
        table = RlTable(data, colWidths=widths, repeatRows=1)
        style: list[tuple[Any, ...]] = [
            ("VALIGN", (0, 0), (-1, -1), "MIDDLE"),
            ("BACKGROUND", (0, 0), (-1, 0), _BAND),
            ("LINEBELOW", (0, 0), (-1, 0), 0.8, _INK),
            ("LINEBELOW", (0, 1), (-1, -1), 0.25, _RULE),
            ("TOPPADDING", (0, 0), (-1, -1), 2.5),
            ("BOTTOMPADDING", (0, 0), (-1, -1), 2.5),
        ]
        if block.total:
            style.append(("LINEABOVE", (0, -1), (-1, -1), 0.8, _INK))
        for i, column in enumerate(block.columns):
            for row in data:
                cell = row[i]
                if isinstance(cell, Paragraph):
                    cell.style = ParagraphStyle(
                        f"{cell.style.name}-{column.align.value}",
                        parent=cell.style,
                        alignment=_PARA_ALIGN[column.align],
                    )
            style.append(("ALIGN", (i, 0), (i, -1), _ALIGN[column.align]))
        table.setStyle(TableStyle(style))
        out.append(table)
        return out

    def _signatures(self, block: Signatures, width: float) -> Flowable:
        count = max(1, len(block.lines))
        gap = 10 * mm
        line_w = (width - gap * (count - 1)) / count
        names: list[Any] = []
        labels: list[Any] = []
        widths: list[float] = []
        for i, (label, name) in enumerate(block.lines):
            if i:
                names.append("")
                labels.append("")
                widths.append(gap)
            names.append(Paragraph(_text(name or ""), self._value))
            labels.append(Paragraph(_text(label), self._label))
            widths.append(line_w)
        table = RlTable([names, labels], colWidths=widths)
        style: list[tuple[Any, ...]] = [
            ("VALIGN", (0, 0), (-1, -1), "TOP"),
            ("LEFTPADDING", (0, 0), (-1, -1), 0),
            ("RIGHTPADDING", (0, 0), (-1, -1), 0),
        ]
        # A line to sign on above each name; the gap columns stay blank.
        style += [("LINEABOVE", (i, 0), (i, 0), 0.6, _INK) for i in range(0, len(widths), 2)]
        table.setStyle(TableStyle(style))
        return KeepTogether([Spacer(1, 14 * mm), table])
