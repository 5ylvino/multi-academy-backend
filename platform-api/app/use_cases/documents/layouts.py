"""Turns a document's snapshot into a page layout. Pure functions, so they're easy to test.

Amounts are kept in minor units in the snapshot and formatted here, with the currency's symbol
and thousands separators. Times are shown in the school's own time zone.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import date, datetime
from typing import Any
from zoneinfo import ZoneInfo

from app.domain.documents.document import DocumentKind
from app.use_cases.shared.printable import (
    Align,
    Block,
    Column,
    Facts,
    Note,
    Printable,
    PrintHeader,
    Signatures,
    Table,
)

_SYMBOLS = {"NGN": "₦", "GHS": "GH₵", "KES": "KSh ", "ZAR": "R ", "USD": "$", "GBP": "£"}
_METHODS = {
    "cash": "Cash",
    "bank_transfer": "Bank transfer",
    "pos": "Card (POS)",
    "cheque": "Cheque",
    "online": "Online",
    "opening_balance": "Brought forward",
}


def money(minor: int, currency: str) -> str:
    sign = "-" if minor < 0 else ""
    whole, cents = divmod(abs(minor), 100)
    symbol = _SYMBOLS.get(currency, f"{currency} ")
    return f"{sign}{symbol}{whole:,}.{cents:02d}"


def _day(value: str | None) -> str:
    if not value:
        return "-"
    return date.fromisoformat(value[:10]).strftime("%d %b %Y")


def _local(value: str, tz: str) -> datetime:
    return datetime.fromisoformat(value).astimezone(ZoneInfo(tz))


def _when(value: str, tz: str) -> str:
    return _local(value, tz).strftime("%d %b %Y, %H:%M")


def _ordinal(n: int) -> str:
    suffix = "th" if 10 <= n % 100 <= 20 else {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def build(
    kind: DocumentKind, content: Mapping[str, Any], header: PrintHeader, *, reference: str
) -> Printable:
    if kind is DocumentKind.REPORT_CARD:
        return report_card(content, header, reference=reference)
    if kind is DocumentKind.FEE_STATEMENT:
        return fee_statement(content, header, reference=reference)
    return receipt(content, header, reference=reference)


def _footer(content: Mapping[str, Any], header: PrintHeader, reference: str) -> str:
    made = _when(str(content["generated_at"]), str(content["timezone"]))
    return f"{header.school_name} · Ref {reference} · Made {made}"


# ---- report card ------------------------------------------------------------------------------


def report_card(content: Mapping[str, Any], header: PrintHeader, *, reference: str) -> Printable:
    card: Mapping[str, Any] = content["card"]
    student, cls, term = card["student"], card["class"], card["term"]
    components: list[Mapping[str, Any]] = card.get("components", [])
    position = card.get("position")
    out_of = card.get("out_of")
    attendance: Mapping[str, Any] = card.get("attendance", {})
    days = int(attendance.get("days", 0) or 0)
    present = int(attendance.get("present", 0) or 0) + int(attendance.get("late", 0) or 0)
    facts = Facts(
        pairs=(
            ("Student", str(student["name"])),
            ("Class", str(cls["name"])),
            ("Session", str(term.get("session_name") or "-")),
            ("Term", str(term["name"])),
            ("Average", f"{card['average']}%" if card.get("average") is not None else "-"),
            ("Position", f"{_ordinal(int(position))} of {out_of}" if position else "-"),
            ("Overall grade", str(card.get("grade") or "-")),
            ("Class average", f"{card['class_average']}%" if card.get("class_average") else "-"),
            ("Attendance", f"Present {present} of {days} days" if days else "-"),
            ("Next term begins", _day(card.get("next_term_starts_on"))),
        )
    )
    has_earlier = any(line.get("earlier_totals") for line in card.get("subjects", []))
    columns = [Column("Subject", weight=2.4)]
    columns += [
        Column(
            f"{c['name']} ({c['max_score']})" if c.get("max_score") else str(c["name"]),
            Align.RIGHT,
            1.0,
        )
        for c in components
    ]
    columns += [Column("Total", Align.RIGHT, 0.9)]
    if has_earlier:
        columns += [Column("Cumulative", Align.RIGHT, 1.1)]
    columns += [
        Column("Grade", Align.CENTRE, 1.0),
        Column("Pos.", Align.RIGHT, 1.1),
        Column("Class avg", Align.RIGHT, 1.0),
        Column("Remark", weight=1.5),
    ]
    rows: list[tuple[str, ...]] = []
    for line in card.get("subjects", []):
        parts: Mapping[str, str] = line.get("parts", {})
        row = [str(line["subject_name"])]
        row += [str(parts.get(str(c["code"]), "-")) for c in components]
        row += [str(line["total"])]
        if has_earlier:
            row += [str(line.get("cumulative") or "-")]
        pos = line.get("position")
        row += [
            str(line.get("grade") or "-"),
            f"{_ordinal(int(pos))}/{line.get('out_of')}" if pos else "-",
            str(line.get("class_average") or "-"),
            str(line.get("remark") or ""),
        ]
        rows.append(tuple(row))
    blocks: list[Block] = [
        facts,
        Table(
            columns=tuple(columns),
            rows=tuple(rows),
            heading="Subjects",
            empty_text="No subject results yet.",
        ),
    ]
    scale: list[Mapping[str, Any]] = card.get("scale", [])
    if scale:
        blocks.append(
            Table(
                heading="Grading",
                columns=(
                    Column("Grade", Align.CENTRE, 0.6),
                    Column("Score", Align.CENTRE, 1.0),
                    Column("Meaning", weight=2.0),
                ),
                rows=tuple(
                    (str(b["grade"]), f"{b['min_score']} - {b['max_score']}", str(b["remark"]))
                    for b in scale
                ),
            )
        )
    ratings: Mapping[str, list[Mapping[str, Any]]] = card.get("ratings") or {}
    for key, heading in (("affective", "Character (affective)"), ("psychomotor", "Skills")):
        rated = [r for r in ratings.get(key, []) if r.get("rating")]
        if rated:
            blocks.append(
                Table(
                    heading=heading,
                    columns=(
                        Column("Trait", weight=2.0),
                        Column("Rating", Align.CENTRE, 0.7),
                        Column("", weight=1.2),
                    ),
                    rows=tuple(
                        (str(r["trait"]), str(r["rating"]), str(r.get("label") or ""))
                        for r in rated
                    ),
                )
            )
    comments: Mapping[str, Any] = card.get("comments", {})
    if comments.get("class_teacher"):
        blocks.append(Note("Class teacher's comment", str(comments["class_teacher"])))
    if comments.get("head"):
        blocks.append(Note("Head's comment", str(comments["head"])))
    if card.get("imported"):
        blocks.append(
            Note("Record", "Brought over from the school's previous system as released there.")
        )
    blocks.append(
        Signatures(
            lines=(
                ("Class teacher", cls.get("class_teacher")),
                ("Head of school", None),
                ("Parent or guardian", None),
            )
        )
    )
    released = bool(card.get("released"))
    return Printable(
        header=header,
        title="Report card",
        subtitle=f"{term['name']} · {term.get('session_name') or ''}".strip(" ·"),
        blocks=tuple(blocks),
        footer=_footer(content, header, reference),
        watermark=None if released else "PREVIEW - NOT RELEASED",
        metadata={"title": f"Report card - {student['name']} - {term['name']}"},
    )


# ---- fee statement ----------------------------------------------------------------------------


def fee_statement(content: Mapping[str, Any], header: PrintHeader, *, reference: str) -> Printable:
    cur = str(content["currency"])
    tz = str(content["timezone"])
    totals: Mapping[str, int] = content["totals"]
    facts = Facts(
        pairs=(
            ("Student", str(content["student_name"])),
            ("Class", str(content.get("class_name") or "-")),
            ("Statement date", _local(str(content["generated_at"]), tz).strftime("%d %b %Y")),
            ("Currency", cur),
            ("Total billed", money(totals["invoiced"], cur)),
            ("Total paid", money(totals["paid"], cur)),
            ("Refunded", money(totals["refunded"], cur)),
            ("Balance due", money(totals["net_due"], cur)),
        )
    )
    rows = tuple(
        (
            _local(str(line["at"]), tz).strftime("%d %b %Y"),
            str(line["description"]),
            str(line["reference"]),
            money(int(line["charge_minor"]), cur) if line["charge_minor"] else "",
            money(int(line["credit_minor"]), cur) if line["credit_minor"] else "",
            money(int(line["balance_minor"]), cur),
        )
        for line in content["lines"]
    )
    blocks: list[Block] = [
        facts,
        Table(
            heading="Account activity",
            columns=(
                Column("Date", weight=1.1),
                Column("Details", weight=2.2),
                Column("Reference", weight=1.4),
                Column("Charges", Align.RIGHT, 1.3),
                Column("Payments", Align.RIGHT, 1.3),
                Column("Balance", Align.RIGHT, 1.3),
            ),
            rows=rows,
            total=("", "Balance due", "", "", "", money(totals["net_due"], cur)),
            empty_text="No bills or payments yet.",
        ),
    ]
    if totals.get("credit"):
        blocks.append(
            Note(
                "Credit on account",
                f"{money(totals['credit'], cur)} is held as credit and will be used against "
                "the next bill.",
            )
        )
    return Printable(
        header=header,
        title="Fee statement",
        subtitle=str(content["student_name"]),
        blocks=tuple(blocks),
        footer=_footer(content, header, reference),
        metadata={"title": f"Fee statement - {content['student_name']}"},
    )


# ---- receipt ------------------------------------------------------------------------------------


def receipt(content: Mapping[str, Any], header: PrintHeader, *, reference: str) -> Printable:
    cur = str(content["currency"])
    tz = str(content["timezone"])
    method = _METHODS.get(str(content["method"]), str(content["method"]).replace("_", " "))
    pairs = [
        ("Receipt number", str(content["receipt_number"])),
        ("Date received", _day(str(content["received_on"]))),
        ("Received from", f"For {content['student_name']}"),
        ("Class", str(content.get("class_name") or "-")),
        ("Amount", money(int(content["amount_minor"]), cur)),
        ("Paid by", method),
    ]
    if content.get("reference"):
        pairs.append(("Payment reference", str(content["reference"])))
    pairs.append(("Recorded by", str(content.get("recorded_by_name") or "-")))
    blocks: list[Block] = [Facts(pairs=tuple(pairs))]
    allocations: list[Mapping[str, Any]] = content.get("allocations", [])
    blocks.append(
        Table(
            heading="Applied to",
            columns=(Column("Invoice", weight=2.0), Column("Amount", Align.RIGHT, 1.0)),
            rows=tuple(
                (str(a["invoice_number"]), money(int(a["amount_minor"]), cur)) for a in allocations
            ),
            empty_text="Held as credit for the next bill.",
        )
    )
    if int(content.get("unused_credit_minor", 0)):
        blocks.append(
            Note(
                "Credit",
                f"{money(int(content['unused_credit_minor']), cur)} of this payment is held as "
                "credit for the next bill.",
            )
        )
    reversed_at = content.get("reversed_at")
    if reversed_at:
        blocks.append(
            Note(
                "This payment was reversed",
                f"On {_when(str(reversed_at), tz)}. "
                f"Reason: {content.get('reversal_reason') or '-'}",
            )
        )
    blocks.append(Signatures(lines=(("Bursar", content.get("recorded_by_name")),)))
    return Printable(
        header=header,
        title="Payment receipt",
        subtitle=str(content["receipt_number"]),
        blocks=tuple(blocks),
        footer=_footer(content, header, reference),
        watermark="REVERSED" if reversed_at else None,
        metadata={"title": f"Receipt {content['receipt_number']}"},
    )
