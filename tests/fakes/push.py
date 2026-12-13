"""A push service that records what it was asked to send."""

from __future__ import annotations

from dataclasses import dataclass, field

from app.use_cases.shared.ports import PushMessage, PushResult


@dataclass
class FakePushSender:
    sent: list[PushMessage] = field(default_factory=list)
    #: Tokens Expo reports as gone, at send time or in a later receipt.
    gone_now: set[str] = field(default_factory=set)
    gone_later: set[str] = field(default_factory=set)
    tickets: dict[str, str] = field(default_factory=dict)  # ticket id -> token
    asked: list[str] = field(default_factory=list)

    @property
    def enabled(self) -> bool:
        return True

    async def send(self, messages: list[PushMessage]) -> list[PushResult]:
        results = []
        for m in messages:
            self.sent.append(m)
            if m.to in self.gone_now:
                results.append(
                    PushResult(ticket_id=None, device_gone=True, error="DeviceNotRegistered")
                )
                continue
            ticket = f"ticket-{len(self.tickets) + 1}"
            self.tickets[ticket] = m.to
            results.append(PushResult(ticket_id=ticket))
        return results

    async def receipts(self, ticket_ids: list[str]) -> dict[str, PushResult]:
        self.asked.extend(ticket_ids)
        out = {}
        for ticket in ticket_ids:
            gone = self.tickets.get(ticket) in self.gone_later
            out[ticket] = PushResult(
                ticket_id=ticket, device_gone=gone, error="DeviceNotRegistered" if gone else None
            )
        return out
