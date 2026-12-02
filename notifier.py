"""
Standalone daily notifier for the NGO Notifier project.

Usage (manual):
    python notifier.py              # send emails for all due events
    python notifier.py --dry-run   # print what would be sent; nothing is emailed or logged

GitHub Actions runs this script every morning at 9:00 AM IST via a cron job.
The script is also importable: app.py imports send_event() for the "Send Now" button.
"""

import argparse
import os
import smtplib
import sys
import time
from datetime import date, datetime, timedelta
from email.mime.text import MIMEText
from zoneinfo import ZoneInfo

from dotenv import load_dotenv

from database import Donor, Event, NotificationLog, SessionLocal, Template
from utils import render_template

# ---------------------------------------------------------------------------
# Load secrets from .env (override=True so .env always wins over system env)
# ---------------------------------------------------------------------------
load_dotenv(override=True)

# IST timezone object — reused by all functions
_IST = ZoneInfo("Asia/Kolkata")


# ---------------------------------------------------------------------------
# 1. today_ist
# ---------------------------------------------------------------------------

def today_ist() -> date:
    """Return the current date in Asia/Kolkata (IST), regardless of server timezone."""
    return datetime.now(_IST).date()


# ---------------------------------------------------------------------------
# 2. get_due_events
# ---------------------------------------------------------------------------

def get_due_events(session, today: date) -> list[Event]:
    """
    Return events whose reminder window includes *today*.

    A reminder window is:  event_date - days_before  <=  today  <=  event_date

    Strategy: fetch events that haven't passed yet, then filter in Python.
    For a small NGO this is fast and keeps the query simple.
    """
    # Only look at events on or after today (past events are irrelevant)
    upcoming = (
        session.query(Event)
        .filter(Event.event_date >= datetime.combine(today, datetime.min.time()))
        .all()
    )

    due = []
    for ev in upcoming:
        reminder_start: date = ev.event_date.date() - timedelta(days=ev.days_before)
        if reminder_start <= today:          # reminder window has started
            due.append(ev)
    return due


# ---------------------------------------------------------------------------
# 3. get_pending_donors
# ---------------------------------------------------------------------------

def get_pending_donors(session, event: Event) -> list[Donor]:
    """
    Return active donors who have NOT yet received a 'Sent' log for *event*.

    Uses a NOT IN subquery so a Failed log (from a previous retry) does NOT
    block the donor — they will be retried on the next run.
    """
    # Donor IDs that already have a successful send for this event
    already_sent_ids = (
        session.query(NotificationLog.donor_id)
        .filter(NotificationLog.event_id == event.id)
        .filter(NotificationLog.status == "Sent")
        .subquery()
    )

    return (
        session.query(Donor)
        .filter(Donor.is_active == True)          # noqa: E712 — SQLAlchemy needs ==
        .filter(~Donor.id.in_(already_sent_ids))  # exclude already-sent donors
        .order_by(Donor.id)
        .all()
    )


# ---------------------------------------------------------------------------
# 4. send_email
# ---------------------------------------------------------------------------

UNSUBSCRIBE_FOOTER = (
    "\n\n---\n"
    "To stop receiving these emails, reply STOP to this message."
)


def send_email(to: str, subject: str, body: str) -> None:
    """
    Send a plain-text email via Gmail SMTP_SSL (port 465).

    Credentials are read from EMAIL_USER and EMAIL_PASS environment variables.
    EMAIL_PASS must be a Gmail App Password (not the account password).

    Raises
    ------
    EnvironmentError : if EMAIL_USER or EMAIL_PASS is not configured.
    smtplib.SMTPException : on any SMTP-level failure.
    """
    email_user = os.getenv("EMAIL_USER")
    email_pass = os.getenv("EMAIL_PASS")

    if not email_user or not email_pass:
        raise EnvironmentError(
            "EMAIL_USER and EMAIL_PASS must be set in your .env file. "
            "Use a Gmail App Password for EMAIL_PASS."
        )

    full_body = body + UNSUBSCRIBE_FOOTER

    msg = MIMEText(full_body, "plain", "utf-8")
    msg["Subject"] = subject
    msg["From"]    = email_user
    msg["To"]      = to

    # SMTP_SSL opens an encrypted connection immediately (no STARTTLS needed)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465) as smtp:
        smtp.login(email_user, email_pass)
        smtp.send_message(msg)


# ---------------------------------------------------------------------------
# 5. send_event
# ---------------------------------------------------------------------------

def send_event(event_id: int, dry_run: bool = False) -> dict[str, int]:
    """
    Send reminder emails for one event to all pending active donors.

    Each donor's email is processed in its own try/except so one bad address
    never stops the rest of the sends.

    Parameters
    ----------
    event_id : Primary key of the Event to process.
    dry_run  : If True, print what would be sent but skip the actual email
               and do NOT write any NotificationLog rows.

    Returns
    -------
    dict with keys: "sent", "failed", "skipped"
        sent    – emails successfully delivered and logged as 'Sent'
        failed  – emails that raised an exception, logged as 'Failed'
        skipped – donors printed but not contacted (dry_run mode only)
    """
    sent = failed = skipped = 0

    with SessionLocal() as session:
        # ── Load event and template ──────────────────────────────────────
        event = session.get(Event, event_id)
        if event is None:
            raise ValueError(f"Event ID {event_id} not found in database.")

        template = session.get(Template, event.template_id)
        if template is None:
            raise ValueError(
                f"Template ID {event.template_id} linked to event "
                f"'{event.event_name}' was not found."
            )

        # Format the event date once — reused for every donor's email
        event_date_str = event.event_date.strftime("%d %b %Y")

        # ── Get donors who still need to be notified ─────────────────────
        donors = get_pending_donors(session, event)

        if not donors:
            return {"sent": 0, "failed": 0, "skipped": 0}

        # ── Process each donor ────────────────────────────────────────────
        for donor in donors:
            # Render placeholders safely (unknown ones left untouched)
            subject = render_template(
                template.subject,
                name       = donor.name,
                event_name = event.event_name,
                event_date = event_date_str,
            )
            body = render_template(
                template.body,
                name       = donor.name,
                event_name = event.event_name,
                event_date = event_date_str,
            )

            # ── Dry-run: print only, no email, no log ────────────────────
            if dry_run:
                print(
                    f"  [DRY RUN] Would email: {donor.name} <{donor.email}>\n"
                    f"            Subject: {subject}"
                )
                skipped += 1
                continue

            # ── Live send ────────────────────────────────────────────────
            try:
                send_email(to=donor.email, subject=subject, body=body)

                session.add(NotificationLog(
                    event_id      = event.id,
                    donor_id      = donor.id,
                    status        = "Sent",
                    error_message = None,
                ))
                session.commit()
                sent += 1

            except Exception as exc:
                # Roll back any uncommitted state before logging the failure
                session.rollback()
                session.add(NotificationLog(
                    event_id      = event.id,
                    donor_id      = donor.id,
                    status        = "Failed",
                    error_message = str(exc)[:1000],   # cap length for safety
                ))
                session.commit()
                failed += 1

            # Be gentle with Gmail's rate limits between sends
            time.sleep(1)

    return {"sent": sent, "failed": failed, "skipped": skipped}


# ---------------------------------------------------------------------------
# 6. main
# ---------------------------------------------------------------------------

def main() -> None:
    """
    Entry point for the daily cron run.

    1. Find all events due today (IST).
    2. For each event, call send_event().
    3. Print a summary. Exit 0 on success (even if some sends failed).
    """
    parser = argparse.ArgumentParser(
        description="NGO Notifier — send event reminder emails."
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Print who would receive emails without actually sending or logging anything.",
    )
    args = parser.parse_args()

    today = today_ist()
    mode  = "DRY RUN" if args.dry_run else "LIVE"
    print(f"=== NGO Notifier [{mode}] — {today.isoformat()} (IST) ===\n")

    # ── Find due events ───────────────────────────────────────────────────
    with SessionLocal() as session:
        due_events = get_due_events(session, today)

    if not due_events:
        print("No events due today. Nothing to send. Exiting.")
        sys.exit(0)

    print(f"Found {len(due_events)} due event(s).\n")

    # ── Process each event ────────────────────────────────────────────────
    total_sent = total_failed = total_skipped = 0

    for ev in due_events:
        reminder_start = ev.event_date.date() - timedelta(days=ev.days_before)
        print(
            f"Event  : {ev.event_name}\n"
            f"Date   : {ev.event_date.strftime('%d %b %Y')}\n"
            f"Window : {reminder_start.isoformat()} → {ev.event_date.date().isoformat()}"
        )

        try:
            counts = send_event(ev.id, dry_run=args.dry_run)
        except Exception as exc:
            print(f"  ERROR processing event: {exc}")
            continue

        s = counts["sent"]
        f = counts["failed"]
        k = counts["skipped"]
        total_sent    += s
        total_failed  += f
        total_skipped += k

        if args.dry_run:
            print(f"  → Would email {k} donor(s).")
        else:
            print(f"  → Sent: {s}  |  Failed: {f}")
        print()

    # ── Final summary ─────────────────────────────────────────────────────
    print("=== Summary ===")
    if args.dry_run:
        print(f"Would have emailed {total_skipped} donor(s) across {len(due_events)} event(s).")
    else:
        print(
            f"Total sent  : {total_sent}\n"
            f"Total failed: {total_failed}\n"
            f"Events processed: {len(due_events)}"
        )


# ---------------------------------------------------------------------------
# 7. Entry point
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    main()
