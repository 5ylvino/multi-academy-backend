from __future__ import annotations

from app.domain.documents.document import DocumentKind
from app.use_cases.documents.layouts import build, money
from app.use_cases.shared.printable import Facts, Note, PrintHeader, Signatures, Table

HEADER = PrintHeader(school_name="Ọlá Grammar School")
BASE = {"generated_at": "2026-11-30T23:30:00+00:00", "timezone": "Africa/Lagos"}


def test_money_formats_minor_units() -> None:
    assert money(6_000_000, "NGN") == "₦60,000.00"
    assert money(-150, "USD") == "-$1.50"
    assert money(5, "XOF") == "XOF 0.05"


def test_receipt_reversed_is_watermarked_and_lists_allocations() -> None:
    page = build(
        DocumentKind.PAYMENT_RECEIPT,
        {
            **BASE,
            "student_name": "Ada Obi",
            "class_name": None,
            "receipt_number": "RCT/1",
            "currency": "NGN",
            "amount_minor": 4_000_000,
            "method": "bank_transfer",
            "reference": "FT123",
            "received_on": "2026-11-29",
            "recorded_by_name": "Bisi Bursar",
            "allocations": [{"invoice_number": "INV/1", "amount_minor": 3_000_000}],
            "unused_credit_minor": 1_000_000,
            "reversed_at": "2026-11-30T10:00:00+00:00",
            "reversal_reason": "Bounced",
        },
        HEADER,
        reference="ABCD",
    )
    assert page.watermark == "REVERSED"
    facts = page.blocks[0]
    assert isinstance(facts, Facts)
    assert ("Paid by", "Bank transfer") in facts.pairs
    assert ("Payment reference", "FT123") in facts.pairs
    table = page.blocks[1]
    assert isinstance(table, Table)
    assert table.rows == (("INV/1", "₦30,000.00"),)
    notes = [b for b in page.blocks if isinstance(b, Note)]
    assert [n.heading for n in notes] == ["Credit", "This payment was reversed"]
    assert isinstance(page.blocks[-1], Signatures)
    # Made just after midnight in Lagos, so the local date is the next day.
    assert page.footer.endswith("Made 01 Dec 2026, 00:30")


def test_statement_shows_credit_note_and_balance_row() -> None:
    page = build(
        DocumentKind.FEE_STATEMENT,
        {
            **BASE,
            "student_name": "Ada Obi",
            "class_name": "P3",
            "currency": "NGN",
            "totals": {
                "invoiced": 0,
                "paid": 500,
                "refunded": 0,
                "owed": 0,
                "credit": 500,
                "net_due": 0,
            },
            "lines": [],
        },
        HEADER,
        reference="X",
    )
    table = page.blocks[1]
    assert isinstance(table, Table)
    assert table.rows == ()
    assert table.total is not None
    assert table.total[-1] == "₦0.00"
    assert isinstance(page.blocks[2], Note)


def test_report_card_with_earlier_terms_adds_cumulative() -> None:
    line = {
        "subject_name": "Mathematics",
        "parts": {"exam": "50"},
        "total": "50.00",
        "earlier_totals": ["60.00"],
        "cumulative": "55.00",
        "grade": "C",
        "remark": "Credit",
        "position": 11,
        "out_of": 30,
        "class_average": "52.00",
    }
    card = {
        "student": {"name": "Ada Obi"},
        "class": {"name": "P3", "class_teacher": None},
        "term": {"name": "Second Term", "session_name": "2026/2027"},
        "components": [{"code": "exam", "name": "Exam", "max_score": 100}],
        "subjects": [line],
        "average": None,
        "position": None,
        "attendance": {},
        "comments": {},
        "scale": [],
        "released": True,
    }
    page = build(DocumentKind.REPORT_CARD, {**BASE, "card": card}, HEADER, reference="R")
    assert page.watermark is None
    table = page.blocks[1]
    assert isinstance(table, Table)
    assert "Cumulative" in [c.label for c in table.columns]
    assert table.rows[0][3] == "55.00"
    assert table.rows[0][5] == "11th/30"
