"""How long a school keeps records that have served their purpose.

Data minimisation (NDPA 2023, section 24) means personal data is not kept longer than needed.
Each school chooses, within bounds, how long to keep:

- AI tutor conversations: ended sessions with their messages and practice questions. Mastery
  (a learner's progress per topic) is a summary, not a transcript, and is kept.
- Read notifications: in-app notices the person has already seen.

Records the law or the school's duty of care needs (results, attendance, fees, safeguarding,
clinic visits, the audit trail) are not on this list and are kept.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum

from app.domain.shared.errors import ValidationFailed


class RecordType(StrEnum):
    TUTOR_CONVERSATIONS = "tutor_conversations"
    READ_NOTIFICATIONS = "read_notifications"


#: (default, shortest, longest) in days.
BOUNDS: dict[RecordType, tuple[int, int, int]] = {
    RecordType.TUTOR_CONVERSATIONS: (365, 30, 2555),
    RecordType.READ_NOTIFICATIONS: (180, 30, 730),
}


@dataclass(frozen=True, slots=True)
class RetentionSettings:
    tutor_conversation_days: int = BOUNDS[RecordType.TUTOR_CONVERSATIONS][0]
    read_notification_days: int = BOUNDS[RecordType.READ_NOTIFICATIONS][0]

    def changed(
        self,
        *,
        tutor_conversation_days: int | None = None,
        read_notification_days: int | None = None,
    ) -> RetentionSettings:
        new = replace(
            self,
            tutor_conversation_days=(
                self.tutor_conversation_days
                if tutor_conversation_days is None
                else tutor_conversation_days
            ),
            read_notification_days=(
                self.read_notification_days
                if read_notification_days is None
                else read_notification_days
            ),
        )
        for kind, field, value in (
            (
                RecordType.TUTOR_CONVERSATIONS,
                "tutor_conversation_days",
                new.tutor_conversation_days,
            ),
            (RecordType.READ_NOTIFICATIONS, "read_notification_days", new.read_notification_days),
        ):
            _, low, high = BOUNDS[kind]
            if not low <= value <= high:
                raise ValidationFailed(
                    f"Keep these for {low} to {high} days.", details={"field": field}
                )
        return new


__all__ = ["BOUNDS", "RecordType", "RetentionSettings"]
