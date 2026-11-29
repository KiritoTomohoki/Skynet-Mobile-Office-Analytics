"""Durable deduplication and test SMTP delivery for daily reports."""

from contextlib import closing, suppress
from datetime import datetime, timezone
from email.headerregistry import Address
from email.message import EmailMessage
from email.utils import format_datetime
import hashlib
import json
from pathlib import Path
import smtplib
import sqlite3


class DailyDelivery:
    def __init__(self, db_path: str | Path):
        self.db_path = db_path
        with closing(sqlite3.connect(db_path)) as connection, connection:
            connection.execute(
                """
                CREATE TABLE IF NOT EXISTS daily_report_deliveries (
                    manager_id TEXT NOT NULL,
                    point_id TEXT NOT NULL,
                    shift_date TEXT NOT NULL,
                    state TEXT NOT NULL CHECK (state IN ('sending', 'sent', 'failed', 'unknown')),
                    visit_ids TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    error_type TEXT,
                    PRIMARY KEY (manager_id, point_id, shift_date)
                )
                """
            )

    def sent_visit_ids(
        self, manager_id: str, point_ids: list[str], date_from: str, date_to: str
    ) -> dict[tuple[str, str], set[str]]:
        """Read the membership of each delivered point/day snapshot."""
        if not point_ids:
            return {}
        placeholders = ", ".join("?" for _ in point_ids)
        with closing(sqlite3.connect(self.db_path)) as connection:
            snapshots = connection.execute(
                f"""
                SELECT point_id, shift_date, visit_ids FROM daily_report_deliveries
                WHERE manager_id = ? AND shift_date BETWEEN ? AND ?
                    AND point_id IN ({placeholders}) AND state = 'sent'
                """,
                (manager_id, date_from, date_to, *point_ids),
            )
            return {
                (point_id, shift_date): set(json.loads(visit_ids))
                for point_id, shift_date, visit_ids in snapshots
            }

    def send(
        self,
        *,
        manager_id: str,
        point_id: str,
        shift_date: str,
        visit_ids: list[str],
        subject: str,
        body: str,
        recipient: str,
        sender: str,
        host: str,
        port: int,
    ) -> str:
        """Send through a configured test SMTP server and return the journal state.

        A failed connection or explicit SMTP rejection permits a retry. A loss of
        connection after starting the SMTP transaction leaves an unknown delivery.
        A crash while sending preserves the claim for manual reconciliation.
        """
        key = (manager_id, point_id, shift_date)
        report_id = hashlib.sha256(json.dumps(key).encode()).hexdigest()
        message = EmailMessage()
        message['To'] = Address(addr_spec=recipient)
        message['From'] = Address(addr_spec=sender)
        message['Subject'] = subject
        message['Date'] = format_datetime(datetime.now(timezone.utc))
        message['Message-ID'] = f'<{report_id}@skynet.invalid>'
        message.set_content(body)

        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            claimed = connection.execute(
                """
                INSERT INTO daily_report_deliveries
                    (manager_id, point_id, shift_date, state, visit_ids, updated_at)
                VALUES (?, ?, ?, 'sending', ?, ?)
                ON CONFLICT (manager_id, point_id, shift_date) DO UPDATE SET
                    state = excluded.state, visit_ids = excluded.visit_ids,
                    updated_at = excluded.updated_at, error_type = NULL
                WHERE daily_report_deliveries.state = 'failed'
                """,
                (*key, json.dumps(sorted(set(visit_ids))), datetime.now(timezone.utc).isoformat()),
            ).rowcount
            if not claimed:
                return connection.execute(
                    """
                    SELECT state FROM daily_report_deliveries
                    WHERE manager_id = ? AND point_id = ? AND shift_date = ?
                    """,
                    key,
                ).fetchone()[0]

        state = 'failed'
        error_type = None
        smtp = smtplib.SMTP(timeout=10)
        try:
            code, reply = smtp.connect(host, port)
            if code != 220:
                raise smtplib.SMTPConnectError(code, reply)
            state = 'unknown'
            smtp.send_message(message)
            state = 'sent'
        except (
            smtplib.SMTPHeloError,
            smtplib.SMTPSenderRefused,
            smtplib.SMTPRecipientsRefused,
            smtplib.SMTPDataError,
            smtplib.SMTPNotSupportedError,
        ) as error:
            state = 'failed'
            error_type = type(error).__name__
        except (OSError, smtplib.SMTPException) as error:
            error_type = type(error).__name__
        finally:
            with suppress(OSError):
                smtp.close()

        with closing(sqlite3.connect(self.db_path)) as connection, connection:
            connection.execute(
                """
                UPDATE daily_report_deliveries SET state = ?, updated_at = ?, error_type = ?
                WHERE manager_id = ? AND point_id = ? AND shift_date = ?
                """,
                (state, datetime.now(timezone.utc).isoformat(), error_type, *key),
            )
        return state
