"""A neutral page layout that use cases fill in and a renderer turns into a PDF.

Use cases decide what a document says; the renderer decides how it looks. Neither knows about the
other's library.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from typing import Protocol


class Align(StrEnum):
    LEFT = "left"
    RIGHT = "right"
    CENTRE = "centre"


@dataclass(frozen=True, slots=True)
class PrintHeader:
    school_name: str
    lines: tuple[str, ...] = ()
    motto: str | None = None
    crest: bytes | None = None


@dataclass(frozen=True, slots=True)
class Facts:
    """Label and value pairs, laid out in columns."""

    pairs: tuple[tuple[str, str], ...]
    columns: int = 2


@dataclass(frozen=True, slots=True)
class Column:
    label: str
    align: Align = Align.LEFT
    #: Relative width.
    weight: float = 1.0


@dataclass(frozen=True, slots=True)
class Table:
    columns: tuple[Column, ...]
    rows: tuple[tuple[str, ...], ...]
    heading: str | None = None
    total: tuple[str, ...] | None = None
    empty_text: str = "Nothing to show."


@dataclass(frozen=True, slots=True)
class Note:
    heading: str
    text: str


@dataclass(frozen=True, slots=True)
class Signatures:
    """Signature lines with the signer's role and, where known, name."""

    lines: tuple[tuple[str, str | None], ...]


Block = Facts | Table | Note | Signatures


@dataclass(frozen=True, slots=True)
class Printable:
    header: PrintHeader
    title: str
    subtitle: str | None
    blocks: tuple[Block, ...]
    #: Printed small at the foot of every page, with the page number.
    footer: str
    #: Printed faintly across every page, e.g. "PREVIEW" or "REVERSED".
    watermark: str | None = None
    metadata: dict[str, str] = field(default_factory=dict)


class PdfRenderer(Protocol):
    def render(self, page: Printable) -> bytes:
        """CPU-bound; call it off the event loop."""
        ...
