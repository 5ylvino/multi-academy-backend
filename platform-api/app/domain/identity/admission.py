"""How a school's admission numbers look.

Schools number students their own way: ``GHS/2026/0042``, ``26-157``, ``00731``. A pattern
names a prefix, whether the year appears (four digits, two digits or not at all), the separator
and how many digits the sequence has. The sequence restarts each year or runs on for ever; it can
only restart yearly when the year is part of the number, or numbers would repeat.

The year is the start year of the current academic session (a student admitted in January 2027
for the 2026/2027 session gets 2026), or the calendar year when the school has no session yet.

Numbers a school types by hand are still accepted; the pattern only shapes the ones the system
issues.
"""

from __future__ import annotations

import re
from dataclasses import dataclass, replace
from enum import StrEnum

from app.domain.shared.errors import ValidationFailed

ADMISSION_MAX = 20
MIN_DIGITS = 3
MAX_DIGITS = 6
MAX_PREFIX = 8
SEPARATORS = ("/", "-", "")
_PREFIX = re.compile(r"^[A-Z0-9]{0,8}$")
#: Counter key for a sequence that never restarts.
CONTINUOUS = 0


class YearStyle(StrEnum):
    FULL = "full"  # 2026
    SHORT = "short"  # 26
    NONE = "none"


@dataclass(frozen=True, slots=True)
class AdmissionPattern:
    prefix: str = ""
    year: YearStyle = YearStyle.FULL
    separator: str = "/"
    digits: int = 4
    restart_yearly: bool = True

    def changed(
        self,
        *,
        prefix: str | None = None,
        year: YearStyle | None = None,
        separator: str | None = None,
        digits: int | None = None,
        restart_yearly: bool | None = None,
    ) -> AdmissionPattern:
        new = replace(
            self,
            prefix=self.prefix if prefix is None else prefix.strip().upper(),
            year=self.year if year is None else year,
            separator=self.separator if separator is None else separator,
            digits=self.digits if digits is None else digits,
            restart_yearly=self.restart_yearly if restart_yearly is None else restart_yearly,
        )
        new.check()
        return new

    def check(self) -> None:
        if not _PREFIX.match(self.prefix):
            raise ValidationFailed(
                f"A prefix is up to {MAX_PREFIX} letters or digits.", details={"field": "prefix"}
            )
        if self.separator not in SEPARATORS:
            raise ValidationFailed(
                "Separate the parts with /, - or nothing.", details={"field": "separator"}
            )
        if not MIN_DIGITS <= self.digits <= MAX_DIGITS:
            raise ValidationFailed(
                f"Use {MIN_DIGITS} to {MAX_DIGITS} digits.", details={"field": "digits"}
            )
        if self.restart_yearly and self.year is YearStyle.NONE:
            raise ValidationFailed(
                "Numbers can only restart each year when the year is part of the number.",
                code="restart_needs_year",
                details={"field": "restart_yearly"},
            )
        # "GHS0042" reads fine; it's a prefix run into the year that needs a boundary.
        if self.prefix and not self.separator and self.year is not YearStyle.NONE:
            raise ValidationFailed(
                "Separate the prefix and the year so numbers stay readable.",
                details={"field": "separator"},
            )
        if len(self.format(2026, 10**self.digits - 1)) > ADMISSION_MAX:
            raise ValidationFailed(
                f"Numbers would be longer than {ADMISSION_MAX} characters.",
                details={"field": "prefix"},
            )

    def counter_key(self, year: int) -> int:
        """Which sequence a number comes from: the year's, or the single running one."""
        return year if self.restart_yearly else CONTINUOUS

    def format(self, year: int, number: int) -> str:
        parts = [self.prefix] if self.prefix else []
        if self.year is YearStyle.FULL:
            parts.append(f"{year:04d}")
        elif self.year is YearStyle.SHORT:
            parts.append(f"{year % 100:02d}")
        parts.append(f"{number:0{self.digits}d}")
        return self.separator.join(parts)


__all__ = ["CONTINUOUS", "AdmissionPattern", "YearStyle"]
