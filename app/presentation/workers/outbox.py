"""Outbox worker: ``python -m app.presentation.workers.outbox``.

Also reconciles pending online payments and sweeps tutoring bookings (expiring unanswered
requests, reminding a day ahead) every five minutes. Hourly it deletes expired PDF files and
records past each school's retention, and charges late fees where a school has turned them on.
It submits timed-out exam attempts every minute and runs platform billing every fifteen minutes
(every step of it is safe to run on several replicas at once). Every minute it queues push
notifications for announcements that went live, and every fifteen minutes it checks push receipts.

Run as many replicas as needed; each claims different rows. Stops cleanly on SIGTERM.
"""

from __future__ import annotations

import asyncio
import contextlib
import signal
from dataclasses import asdict

import structlog

from app.infrastructure.config.settings import get_settings
from app.infrastructure.container import build_container
from app.infrastructure.observability.logging import configure_logging
from app.use_cases.subscriptions.billing import report_fields

_log = structlog.get_logger(__name__)
IDLE_SLEEP_SECONDS = 0.5
PURGE_EVERY_SECONDS = 3600
#: Check pending online payments with their provider (catches missed webhooks).
RECONCILE_EVERY_SECONDS = 300
#: Platform billing: issue invoices, send reminders, suspend for non-payment, confirm payments.
BILLING_EVERY_SECONDS = 900
#: Submit exam attempts whose time ran out while the student was away. Announcements that went
#: live are queued for push on the same beat.
CBT_SWEEP_EVERY_SECONDS = 60
#: Check Expo's delivery receipts and drop phones the app is gone from.
PUSH_RECEIPTS_EVERY_SECONDS = 900


async def run() -> None:
    settings = get_settings()
    configure_logging(settings.log_level, json=settings.log_json)
    container = build_container(settings, role="worker")
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop.set)

    _log.info("outbox_worker.started")
    last_purge = loop.time()
    last_reconcile = loop.time()
    last_billing = loop.time() - BILLING_EVERY_SECONDS  # first run soon after start
    last_cbt = loop.time()
    last_receipts = loop.time()
    try:
        while not stop.is_set():
            try:
                handled = await container.outbox.run_once()
            except Exception:
                _log.exception("outbox_worker.batch_failed")
                handled = 0
            if loop.time() - last_purge > PURGE_EVERY_SECONDS:
                purged = await container.outbox.purge_dispatched()
                _log.info("outbox_worker.purged", rows=purged)
                last_purge = loop.time()
                try:
                    files = await container.use_cases.documents.purge_expired()
                    if files:
                        _log.info("documents.purged", files=files)
                except Exception:
                    _log.exception("documents.purge_failed")
                try:
                    reminded = await container.use_cases.library.remind_overdue()
                    if reminded:
                        _log.info("library.overdue_reminded", loans=reminded)
                except Exception:
                    _log.exception("library.reminders_failed")
                try:
                    sessions, notices = await container.use_cases.retention.purge()
                    if sessions or notices:
                        _log.info("retention.purged", sessions=sessions, notifications=notices)
                except Exception:
                    _log.exception("retention.purge_failed")
                try:
                    late_fees = await container.use_cases.late_fees.run()
                    if late_fees:
                        _log.info("finance.late_fees_charged", invoices=late_fees)
                except Exception:
                    _log.exception("finance.late_fees_failed")
            if loop.time() - last_reconcile > RECONCILE_EVERY_SECONDS:
                last_reconcile = loop.time()
                try:
                    report = await container.use_cases.online_payments.reconcile()
                    if report.checked:
                        _log.info("payments.reconciled", **asdict(report))
                except Exception:
                    _log.exception("payments.reconcile_batch_failed")
                try:
                    expired, reminded = await container.use_cases.teacher_tutoring.sweep()
                    if expired or reminded:
                        _log.info("tutoring.swept", expired=expired, reminded=reminded)
                except Exception:
                    _log.exception("tutoring.sweep_failed")
            if loop.time() - last_billing > BILLING_EVERY_SECONDS:
                last_billing = loop.time()
                try:
                    cycle = await container.use_cases.platform_billing.run_cycle()
                    fields = report_fields(cycle)
                    if any(fields.values()):
                        _log.info("billing.cycle", **fields)
                except Exception:
                    _log.exception("billing.cycle_failed")
            if loop.time() - last_cbt > CBT_SWEEP_EVERY_SECONDS:
                last_cbt = loop.time()
                try:
                    finished = await container.use_cases.cbt_taking.finish_overdue()
                    if finished:
                        _log.info("cbt.attempts_finished", attempts=finished)
                except Exception:
                    _log.exception("cbt.sweep_failed")
                try:
                    queued = await container.use_cases.push_maintenance.queue_due_announcements()
                    if queued:
                        _log.info("push.announcements_queued", announcements=queued)
                except Exception:
                    _log.exception("push.announcements_failed")
            if loop.time() - last_receipts > PUSH_RECEIPTS_EVERY_SECONDS:
                last_receipts = loop.time()
                try:
                    receipts = await container.use_cases.push_maintenance.check_receipts()
                    if receipts.checked or receipts.purged:
                        _log.info("push.receipts_checked", **asdict(receipts))
                except Exception:
                    _log.exception("push.receipts_failed")
            if handled == 0:
                with contextlib.suppress(TimeoutError):
                    await asyncio.wait_for(stop.wait(), timeout=IDLE_SLEEP_SECONDS)
    finally:
        await container.aclose()
        _log.info("outbox_worker.stopped")


def main() -> None:
    asyncio.run(run())


if __name__ == "__main__":
    main()
