"""Everything kept: messages, contacts, settings, and what Telegram still has to be told."""

from __future__ import annotations

import secrets
import sqlite3
import threading
import time
from collections.abc import Iterator
from contextlib import contextmanager

from .modem import Sms_, now
from .text import normalize

SCHEMA = """
CREATE TABLE IF NOT EXISTS contacts (
    id INTEGER PRIMARY KEY,
    phone TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    topic_id INTEGER,             -- Telegram topic
    topic_name TEXT               -- the name it was last given
);
CREATE TABLE IF NOT EXISTS messages (
    id INTEGER PRIMARY KEY,
    contact_id INTEGER NOT NULL REFERENCES contacts(id),
    direction TEXT NOT NULL,      -- in, out
    text TEXT NOT NULL,
    date TEXT NOT NULL,           -- local time, as the modem gives it
    created REAL NOT NULL,        -- when we got it, or were asked to send it
    state TEXT NOT NULL,          -- received; queued, sending, sent, failed, unknown
    error TEXT,
    source TEXT NOT NULL,         -- modem, web, telegram
    read INTEGER NOT NULL DEFAULT 1,
    modem_index INTEGER,
    on_modem INTEGER NOT NULL DEFAULT 0,
    telegram_id INTEGER UNIQUE    -- the Telegram message asking for it
);
-- The modem reuses an index once its message is deleted, so it needs the date.
CREATE UNIQUE INDEX IF NOT EXISTS message_identity
    ON messages (direction, modem_index, contact_id, date) WHERE modem_index IS NOT NULL;
CREATE INDEX IF NOT EXISTS message_thread ON messages (contact_id, date);
CREATE TABLE IF NOT EXISTS deliveries (
    id INTEGER PRIMARY KEY,
    message_id INTEGER REFERENCES messages(id),
    alert TEXT,                   -- instead of a message
    attempts INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
"""


class Db:
    def __init__(self, path: str, country_code: str = "44"):
        self.path = path
        self.country_code = country_code
        self.local = threading.local()
        self.changed = threading.Event()  # something to send
        self.to_deliver = threading.Event()  # something for Telegram
        with self.write() as c:
            c.executescript(SCHEMA)

    @property
    def conn(self) -> sqlite3.Connection:
        """One per thread."""
        if not hasattr(self.local, "conn"):
            c = sqlite3.connect(self.path, timeout=30, isolation_level=None)
            c.row_factory = sqlite3.Row
            c.execute("PRAGMA journal_mode = WAL")
            c.execute("PRAGMA synchronous = FULL")  # the modem's copy gets deleted
            c.execute("PRAGMA foreign_keys = ON")
            self.local.conn = c
        return self.local.conn

    @contextmanager
    def write(self) -> Iterator[sqlite3.Connection]:
        c = self.conn
        if c.in_transaction:
            yield c
            return
        c.execute("BEGIN IMMEDIATE")
        try:
            yield c
        except BaseException:
            c.execute("ROLLBACK")
            raise
        if c.in_transaction:  # executescript commits by itself
            c.execute("COMMIT")

    def all(self, sql: str, *args) -> list[sqlite3.Row]:
        return self.conn.execute(sql, args).fetchall()

    def one(self, sql: str, *args) -> sqlite3.Row | None:
        return self.conn.execute(sql, args).fetchone()

    # settings

    def get(self, key: str) -> str | None:
        row = self.one("SELECT value FROM settings WHERE key = ?", key)
        return row["value"] if row else None

    def set(self, key: str, value: str | int | None) -> None:
        with self.write() as c:
            if value is None:
                c.execute("DELETE FROM settings WHERE key = ?", (key,))
            else:
                c.execute("INSERT OR REPLACE INTO settings VALUES (?, ?)", (key, str(value)))

    @property
    def telegram_linked(self) -> bool:
        return bool(self.get("telegram_token") and self.get("telegram_chat"))

    # contacts

    def contact(self, phone: str) -> sqlite3.Row:
        phone = normalize(phone, self.country_code) or "unknown"
        with self.write() as c:
            c.execute("INSERT OR IGNORE INTO contacts (phone) VALUES (?)", (phone,))
        row = self.one("SELECT * FROM contacts WHERE phone = ?", phone)
        assert row
        return row

    # messages

    def knows(self, sms: Sms_) -> bool:
        return bool(
            self.one(
                "SELECT 1 FROM messages WHERE direction = ? AND modem_index = ? AND date = ? AND text = ? AND on_modem = 1",
                sms.direction, sms.index, sms.date, sms.text,
            )  # fmt: skip
        )

    def import_sms(self, sms: Sms_, history: bool = False) -> bool:
        """Store a message found on the modem. True if it is new."""
        contact = self.contact(sms.phone)["id"]
        with self.write() as c:
            known = c.execute(
                "SELECT id, text FROM messages"
                " WHERE direction = ? AND modem_index = ? AND contact_id = ? AND date = ?",
                (sms.direction, sms.index, contact, sms.date),
            ).fetchone()
            if known:
                # The rest of a long message can arrive later.
                c.execute(
                    "UPDATE messages SET text = ?, on_modem = 1 WHERE id = ? AND (text != ? OR on_modem = 0)",
                    (sms.text, known["id"], sms.text),
                )
                return False
            if sms.direction == "out" and (mine := self._sent_by_us(c, sms, contact)):
                c.execute(
                    "UPDATE messages SET modem_index = ?, date = ?, on_modem = 1 WHERE id = ?",
                    (sms.index, sms.date, mine["id"]),
                )
                if mine["state"] == "unknown":
                    self.finish(mine["id"], "failed" if sms.failed else "sent", None)
                return False
            incoming = sms.direction == "in"
            state = "received" if incoming else "failed" if sms.failed else "sent"
            new = c.execute(
                "INSERT INTO messages (contact_id, direction, text, date, created, state, source, read,"
                " modem_index, on_modem) VALUES (?, ?, ?, ?, ?, ?, 'modem', ?, ?, 1)",
                (contact, sms.direction, sms.text, sms.date, time.time(), state, history or not incoming, sms.index),
            ).lastrowid
            if not history:
                self._deliver(c, message_id=new)
        return True

    @staticmethod
    def _sent_by_us(c: sqlite3.Connection, sms: Sms_, contact: int) -> sqlite3.Row | None:
        """The modem keeps what we send in its sent box; find which one it is."""
        return c.execute(
            "SELECT id, state FROM messages WHERE direction = 'out' AND contact_id = ? AND modem_index IS NULL"
            " AND state IN ('sending', 'sent', 'unknown', 'failed') AND trim(text) = trim(?)"
            " AND abs(julianday(date) - julianday(?)) * 1440 < 10 ORDER BY id LIMIT 1",
            (contact, sms.text, sms.date),
        ).fetchone()

    def queue(self, contact_id: int, text: str, source: str, telegram_id: int | None = None) -> int | None:
        """None if that Telegram message was queued before."""
        with self.write() as c:
            row = c.execute(
                "INSERT INTO messages (contact_id, direction, text, date, created, state, source, telegram_id)"
                " VALUES (?, 'out', ?, ?, ?, 'queued', ?, ?) ON CONFLICT (telegram_id) DO NOTHING RETURNING id",
                (contact_id, text, now(), time.time(), source, telegram_id),
            ).fetchone()
        self.changed.set()
        return row["id"] if row else None

    def finish(self, message_id: int, state: str, error: str | None) -> None:
        with self.write() as c:
            c.execute("UPDATE messages SET state = ?, error = ? WHERE id = ?", (state, error, message_id))
            self._deliver(c, message_id=message_id)

    def _deliver(self, c: sqlite3.Connection, message_id: int | None = None, alert: str | None = None) -> None:
        if self.telegram_linked:
            c.execute("INSERT INTO deliveries (message_id, alert) VALUES (?, ?)", (message_id, alert))
            self.to_deliver.set()

    def alert(self, text: str) -> None:
        with self.write() as c:
            self._deliver(c, alert=text)

    def secret_key(self) -> str:
        key = self.get("secret_key")
        if not key:
            key = secrets.token_urlsafe(48)
            self.set("secret_key", key)
        return key
