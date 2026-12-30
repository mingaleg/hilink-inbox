"""One thread does everything with the modem: send, import, clean up."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass

from .db import Db
from .modem import Modem, Rejected, Sms_, Storage, Unknown, Unreachable, now

log = logging.getLogger(__name__)

STALE = 15 * 60  # a text this late would only confuse
ALERT_AFTER = 15 * 60
FULL_EVERY = 60 * 60


@dataclass
class Status:
    storage: Storage | None = None
    signal: int | None = None
    last_ok: float | None = None
    error: str | None = None


class Worker(threading.Thread):
    def __init__(
        self,
        db: Db,
        modem: Modem,
        interval: float = 15,
        clean_at: int = 300,
        clean_to: int = 200,
        per_hour: int = 30,
    ):
        super().__init__(name="modem", daemon=True)
        self.db, self.modem = db, modem
        self.interval, self.clean_at, self.clean_to, self.per_hour = interval, clean_at, clean_to, per_hour
        self.status = Status()
        self.stopping = threading.Event()
        self.incomplete: dict[tuple[int, str, str], str] = {}
        self.next_full = 0.0
        self.down_since: float | None = None
        self.alerted: set[str] = set()

    # thread

    def run(self) -> None:
        self.recover()
        next_poll = 0.0
        while not self.stopping.is_set():
            self.db.changed.clear()
            try:
                self.send_queued()
                if time.monotonic() >= next_poll:
                    next_poll = time.monotonic() + self.interval
                    self.poll()
            except Exception:
                log.exception("modem worker")
            self.db.changed.wait(max(0.1, next_poll - time.monotonic()))

    def stop(self) -> None:
        self.stopping.set()
        self.db.changed.set()

    def recover(self) -> None:
        """What a previous run was in the middle of sending may or may not have gone."""
        for m in self.db.all("SELECT id FROM messages WHERE state = 'sending'"):
            self.db.finish(m["id"], "unknown", "the app was stopped while sending it")

    # sending

    def send_queued(self) -> None:
        while not self.stopping.is_set():
            m = self.db.one(
                "SELECT m.*, c.phone FROM messages m JOIN contacts c ON c.id = m.contact_id"
                " WHERE m.state = 'queued' ORDER BY m.id LIMIT 1"
            )
            if not m or not self._send(m):
                return

    def _send(self, m) -> bool:
        """False if the modem can't be asked now."""

        def failed(error: str) -> bool:
            self.db.finish(m["id"], "failed", error)
            if m["batch"]:
                self.db.drop_rest(m["batch"], "an earlier part of this text was not sent")
            return True

        if time.time() - m["created"] > STALE:
            return failed(m["error"] or "it waited too long and was not sent")
        if m["batch"] in (None, m["id"]):  # for a split text, make room for all of it before starting
            recent = self.db.one(
                "SELECT count(*) AS n FROM messages WHERE direction = 'out' AND source != 'modem'"
                " AND state != 'queued' AND created > ?",
                time.time() - 3600,
            )
            parts = self.db.one("SELECT count(*) AS n FROM messages WHERE batch = ?", m["id"])
            if recent["n"] + max(1, parts["n"]) > self.per_hour:
                return failed(f"more than {self.per_hour} messages in an hour")
        date = now()
        with self.db.write() as c:
            c.execute("UPDATE messages SET state = 'sending', date = ? WHERE id = ?", (date, m["id"]))
        try:
            self.modem.send(m["phone"], m["text"], date)
        except Unreachable as e:
            with self.db.write() as c:
                c.execute("UPDATE messages SET state = 'queued', error = ? WHERE id = ?", (str(e), m["id"]))
            return False  # the next poll comes back to it
        except Rejected as e:
            return failed(str(e))
        except Unknown as e:
            self.db.finish(m["id"], "unknown", str(e))
        else:
            self.db.finish(m["id"], "sent", None)
        return True

    # importing

    def poll(self) -> None:
        try:
            storage = self.modem.storage()
            full = time.monotonic() >= self.next_full or storage.used >= self.clean_at
            history = self.db.get("imported") is None
            on_modem = [m for d in ("in", "out") for m in self._import(d, full, history)]
            if history:
                self.db.set("imported", 1)
            if full:
                self.next_full = time.monotonic() + FULL_EVERY
                self._mark_present(on_modem)
            if storage.used >= self.clean_at:
                self._clean(on_modem, storage.used)
                storage = self.modem.storage()
            self.status = Status(storage, self.modem.signal(), time.time())
            self._came_back()
            self._watch_storage(storage)
        except Unreachable as e:
            self.status.error = str(e)
            self._went_away(str(e))

    def _import(self, direction: str, full: bool, history: bool) -> list[Sms_]:
        found = []
        for page in self.modem.pages(direction):
            found += page
            if not full and all(map(self.db.knows, page)):
                break  # newest first: the rest is known
        # Oldest first: the order they go to Telegram in, and if this is cut
        # short, the newest ones still look new next time.
        ready = [sms for sms in reversed(found) if history or not self._still_arriving(sms)]
        for sms in ready:
            self.db.import_sms(sms, history)
        return ready

    def _still_arriving(self, sms: Sms_) -> bool:
        """Parts of a long message come one by one: take it once it stops growing."""
        if not sms.multipart or sms.direction == "out":
            return False
        key = (sms.index, sms.phone, sms.date)
        if self.db.one("SELECT 1 FROM messages WHERE modem_index = ? AND date = ?", sms.index, sms.date):
            return False
        if self.incomplete.get(key) == sms.text:
            del self.incomplete[key]
            return False
        self.incomplete[key] = sms.text
        return True

    def _mark_present(self, found: list[Sms_]) -> None:
        present = {(m.direction, m.index, m.date) for m in found}
        with self.db.write() as c:
            for m in c.execute("SELECT id, direction, modem_index, date FROM messages WHERE on_modem = 1").fetchall():
                if (m["direction"], m["modem_index"], m["date"]) not in present:
                    c.execute("UPDATE messages SET on_modem = 0 WHERE id = ?", (m["id"],))

    # cleaning up

    def _clean(self, found: list[Sms_], used: int) -> None:
        """Delete the oldest, but only what is stored here exactly as it is there."""
        for sms in sorted(found, key=lambda m: (m.date, m.index)):
            if used <= self.clean_to or self.stopping.is_set():
                break
            stored = self.db.one(
                "SELECT id FROM messages WHERE direction = ? AND modem_index = ? AND date = ? AND text = ?"
                " AND contact_id = ?",
                sms.direction, sms.index, sms.date, sms.text, self.db.contact(sms.phone)["id"],
            )  # fmt: skip
            if not stored:
                continue
            self.modem.delete(sms.index)
            with self.db.write() as c:
                c.execute("UPDATE messages SET on_modem = 0 WHERE id = ?", (stored["id"],))
            used -= 1

    # alerts, once per problem

    def _alert(self, kind: str, text: str) -> None:
        if kind not in self.alerted:
            self.alerted.add(kind)
            self.db.alert(text)

    def _went_away(self, reason: str) -> None:
        self.down_since = self.down_since or time.monotonic()
        if time.monotonic() - self.down_since >= ALERT_AFTER:
            self._alert("down", f"⚠️ The modem has been out of reach for 15 minutes: {reason}.")

    def _came_back(self) -> None:
        self.down_since = None
        if "down" in self.alerted:
            self.alerted.discard("down")
            self.db.alert("✅ The modem is back.")

    def _watch_storage(self, storage: Storage) -> None:
        if storage.used >= storage.limit * 0.9:
            self._alert("full", f"⚠️ The modem's storage is almost full: {storage.used} of {storage.limit}.")
        elif storage.used < storage.limit * 0.8:
            self.alerted.discard("full")
