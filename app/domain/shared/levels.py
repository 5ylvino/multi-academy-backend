"""The shape of a level code (``p4``, ``jss2``, ``ss3``), shared by every feature.

Each school keeps its own list of levels (see ``academics.grade_levels``). Features outside
academics store level codes and check only their shape here; use cases check that the code is
one of the school's levels.
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from app.domain.shared.errors import ValidationFailed

LEVEL_CODE = re.compile(r"^[a-z0-9][a-z0-9_-]{0,15}$")
MAX_LEVELS = 30


def level_code(value: str, field: str = "grade_level") -> str:
    code = value.strip().lower()
    if not LEVEL_CODE.match(code):
        raise ValidationFailed("Pick a level of your school.", details={"field": field})
    return code


def level_codes(values: Iterable[str], field: str = "levels") -> frozenset[str]:
    codes = frozenset(level_code(v, field) for v in values)
    if len(codes) > MAX_LEVELS:
        raise ValidationFailed("Pick fewer levels.", details={"field": field})
    return codes
