"""The bot: one topic per contact in one private group, for one person."""

from __future__ import annotations

import logging
import secrets
import sqlite3
import threading
import time
from typing import Any

import httpx

from .db import Db
from .text import ASK_FROM, can_reply, cost, prepare, problem, split_number
from .worker import STALE, Worker

log = logging.getLogger(__name__)

LINK_VALID = 15 * 60
NEEDS = "The bot must be an admin of the group with the “Manage topics” right."
HELP = (
    "Write in a contact's topic to text them. Here:\n"
    "/new +447700900123 Name – open a topic for a number (the name is optional)\n"
    "/send +447700900123 text – send without opening a topic first\n"
    "/status – how the modem is doing"
)
SERVICE = ("forum_topic_", "new_chat_", "left_chat_", "general_forum_", "pinned_message", "delete_chat_", "group_chat_")


class BotError(Exception):
    def __init__(self, description: str, code: int = 0, retry_after: int = 0):
        super().__init__(description)
        self.code, self.retry_after = code, retry_after


class Bot:
    def __init__(self, db: Db, api: str = "https://api.telegram.org"):
        self.db, self.api = db, api.rstrip("/")
        self.client = httpx.Client(timeout=httpx.Timeout(20, read=40))

    def call(self, method: str, token: str | None = None, **params: Any) -> Any:
        token = token or self.db.get("telegram_token")
        if not token:
            raise BotError("no bot token is set")
        try:
            answer = self.client.post(f"{self.api}/bot{token}/{method}", json=params).json()
        except (httpx.HTTPError, ValueError) as e:
            # Not the exception's own text: it contains the address, and so the token.
            raise BotError(f"cannot reach Telegram ({type(e).__name__})") from None
        if not answer.get("ok"):
            raise BotError(
                str(answer.get("description")),
                int(answer.get("error_code") or 0),
                int((answer.get("parameters") or {}).get("retry_after") or 0),
            )
        return answer["result"]

    def say(self, text: str, topic: int | None = None, reply_to: int | None = None, **more: Any) -> None:
        params: dict[str, Any] = {
            **more,
            "chat_id": int(self.db.get("telegram_chat") or 0),
            "text": text[:4096],
            "link_preview_options": {"is_disabled": True},
        }
        if topic:
            params["message_thread_id"] = topic
        if reply_to:
            params["reply_parameters"] = {"message_id": reply_to, "allow_sending_without_reply": True}
        self.call("sendMessage", **params)


def new_link_code(db: Db) -> str:
    code = secrets.token_hex(4)
    db.set("link_code", code)
    db.set("link_expires", int(time.time() + LINK_VALID))
    return code


def unlink(db: Db) -> None:
    with db.write() as c:
        for key in ("telegram_chat", "telegram_user", "telegram_error", "telegram_blocked"):
            db.set(key, None)
        c.execute("UPDATE contacts SET topic_id = NULL, topic_name = NULL")
        c.execute("DELETE FROM deliveries")
        c.execute("DELETE FROM asks")


class Receiver(threading.Thread):
    def __init__(self, bot: Bot, worker: Worker):
        super().__init__(name="telegram-in", daemon=True)
        self.bot, self.db, self.worker = bot, bot.db, worker
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            if not self.db.get("telegram_token"):
                self.stopping.wait(2)
                continue
            try:
                self.fetch(25)
                self.db.set("telegram_error", None)
            except BotError as e:
                hint = " Is another program using this bot?" if e.code == 409 else ""
                self.db.set("telegram_error", f"{e}.{hint}")
                self.stopping.wait(max(e.retry_after, 10))
            except Exception:
                log.exception("telegram receiver")
                self.stopping.wait(10)

    def fetch(self, wait: int = 0) -> None:
        offset = int(self.db.get("telegram_offset") or 0)
        for update in self.bot.call("getUpdates", offset=offset, timeout=wait, allowed_updates=["message", "callback_query"]):
            try:
                if "message" in update:
                    self.handle(update["message"])
                elif "callback_query" in update:
                    self.pressed(update["callback_query"])
            except BotError as e:
                log.warning("telegram: could not answer: %s", e)
            self.db.set("telegram_offset", update["update_id"] + 1)

    def handle(self, m: dict) -> None:
        text = (m.get("text") or "").strip()
        command, _, rest = text.partition(" ")
        command = command.partition("@")[0].lower() if command.startswith("/") else ""
        if command == "/link":
            return self.link(m, rest.strip())
        chat, user = m["chat"]["id"], (m.get("from") or {}).get("id")
        if str(chat) != self.db.get("telegram_chat") or str(user) != self.db.get("telegram_user"):
            return
        if not text:
            if not any(k.startswith(SERVICE) for k in m):
                self.reply(m, "Only text can be sent by SMS.")
            return
        topic = m.get("message_thread_id") if m.get("is_topic_message") else None
        contact = self.db.one("SELECT * FROM contacts WHERE topic_id = ?", topic) if topic else None
        if command in ("/new", "/send"):
            self.to_number(m, command, rest)
        elif command == "/status":
            self.reply(m, self.status())
        elif command or not topic:
            self.reply(m, HELP)
        elif not contact:
            self.reply(m, "This topic does not belong to a number. Use /new to open one.")
        else:
            self.send(m, contact, text)

    def link(self, m: dict, code: str) -> None:
        wanted, expires = self.db.get("link_code"), int(self.db.get("link_expires") or 0)
        if not wanted or time.time() > expires or not secrets.compare_digest(code.encode(), wanted.encode()):
            return
        chat = m["chat"]
        if not chat.get("is_forum"):
            self.bot.call(
                "sendMessage", chat_id=chat["id"], text="Turn on Topics in this group's settings, then send /link again."
            )
            return
        if not self.may_manage_topics(chat["id"]):
            self.bot.call("sendMessage", chat_id=chat["id"], text=f"Not linked yet. {NEEDS} Then send /link again.")
            return
        with self.db.write():
            unlink(self.db)
            self.db.set("telegram_chat", chat["id"])
            self.db.set("telegram_user", m["from"]["id"])
            self.db.set("telegram_title", chat.get("title") or "")
            self.db.set("link_code", None)
        self.bot.say("Linked. New text messages will arrive here.\n\n" + HELP)

    def may_manage_topics(self, chat: int) -> bool:
        me = int((self.db.get("telegram_token") or "0").partition(":")[0])
        member = self.bot.call("getChatMember", chat_id=chat, user_id=me)
        return member.get("status") == "administrator" and bool(member.get("can_manage_topics"))

    def to_number(self, m: dict, command: str, rest: str) -> None:
        phone, text = split_number(rest, self.db.country_code)
        if not phone:
            return self.reply(m, f"Which number? For example: {command} +447700900123" + " text" * (command == "/send"))
        if command == "/send":
            return self.send(m, self.db.contact(phone), text)
        contact = self.db.contact(phone)
        if text:
            with self.db.write() as c:
                c.execute("UPDATE contacts SET name = ? WHERE id = ?", (text[:100], contact["id"]))
        topic = ensure_topic(self.bot, contact["id"])
        self.bot.say(f"Write here to text {phone}.", topic)

    def send(self, m: dict, contact: sqlite3.Row, text: str) -> None:
        if not can_reply(contact["phone"]):
            return self.reply(m, f"Not sent: {contact['phone']} is a name, not a number, so it can't be answered.")
        if wrong := problem(text):
            return self.reply(m, f"Not sent. {wrong}")
        if time.time() - m["date"] > STALE:
            return self.reply(m, "Not sent: this was written while the app was not running. Send it again if it still matters.")
        n = cost(prepare(text))
        if n >= ASK_FROM:
            return self.ask(m, contact, text, n)
        self.db.queue(contact["id"], text, "telegram", m["message_id"])

    def ask(self, m: dict, contact: sqlite3.Row, text: str, n: int) -> None:
        id = m["message_id"]
        with self.db.write() as c:
            c.execute("DELETE FROM asks WHERE created < ?", (time.time() - STALE,))
            c.execute("INSERT OR IGNORE INTO asks VALUES (?, ?, ?, ?)", (id, contact["id"], text, time.time()))
        self.reply(
            m,
            f"This is long: it will count as {n} SMS. Send it to {contact['name'] or contact['phone']}?",
            reply_markup={
                "inline_keyboard": [
                    [
                        {"text": f"Send {n} SMS", "callback_data": f"send:{id}"},
                        {"text": "Cancel", "callback_data": f"cancel:{id}"},
                    ]
                ]
            },
        )

    def pressed(self, q: dict) -> None:
        question = q.get("message") or {}
        chat = (question.get("chat") or {}).get("id")
        if str(chat) != self.db.get("telegram_chat") or str(q["from"]["id"]) != self.db.get("telegram_user"):
            return
        action, _, id = (q.get("data") or "").partition(":")
        with self.db.write() as c:
            asked = c.execute(
                "DELETE FROM asks WHERE telegram_id = ? RETURNING *", (int(id) if id.isdigit() else 0,)
            ).fetchone()
            if not asked:
                outcome = None  # pressed twice
            elif action != "send":
                outcome = "Cancelled. Nothing was sent."
            elif time.time() - asked["created"] > STALE:
                outcome = "Not sent: the question is more than 15 minutes old. Send the text again if it still matters."
            else:
                self.db.queue(asked["contact_id"], asked["text"], "telegram", asked["telegram_id"])
                outcome = f"Sending {cost(prepare(asked['text']))} SMS."
        self.bot.call("answerCallbackQuery", callback_query_id=q["id"])
        if outcome:
            self.bot.call("editMessageText", chat_id=chat, message_id=question["message_id"], text=outcome)

    def reply(self, m: dict, text: str, **more: Any) -> None:
        self.bot.say(text, m.get("message_thread_id") if m.get("is_topic_message") else None, m["message_id"], **more)

    def status(self) -> str:
        s = self.worker.status
        if s.error or not s.storage:
            return f"Modem: {s.error or 'not reached yet'}."
        waiting = self.db.one("SELECT count(*) AS n FROM deliveries")
        blocked = self.db.get("telegram_blocked")
        signal = f"{s.signal} of 5" if s.signal is not None else "unknown"
        return f"Modem: fine. Signal: {signal}. Stored on it: {s.storage.used} of {s.storage.limit} messages." + (
            f"\n{blocked} ({waiting['n']} waiting)" if blocked and waiting else ""
        )


def lacks_rights(e: BotError) -> bool:
    """Something only the group's owner can put right."""
    return e.code == 403 or "not enough rights" in str(e) or "CHAT_ADMIN_REQUIRED" in str(e)


def ensure_topic(bot: Bot, contact_id: int) -> int:
    contact = bot.db.one("SELECT * FROM contacts WHERE id = ?", contact_id)
    assert contact
    chat = int(bot.db.get("telegram_chat") or 0)
    name = (f"{contact['name']} ({contact['phone']})" if contact["name"] else contact["phone"])[:128]
    topic = contact["topic_id"]
    if topic is None:
        topic = bot.call("createForumTopic", chat_id=chat, name=name)["message_thread_id"]
    elif contact["topic_name"] != name:
        try:
            bot.call("editForumTopic", chat_id=chat, message_thread_id=topic, name=name)
        except BotError as e:
            if e.code != 400:
                raise  # a deleted topic shows when writing to it
    with bot.db.write() as c:
        c.execute("UPDATE contacts SET topic_id = ?, topic_name = ? WHERE id = ?", (topic, name, contact_id))
    return topic


class Deliverer(threading.Thread):
    def __init__(self, bot: Bot):
        super().__init__(name="telegram-out", daemon=True)
        self.bot, self.db = bot, bot.db
        self.stopping = threading.Event()

    def run(self) -> None:
        while not self.stopping.is_set():
            self.db.to_deliver.clear()
            pause = 60.0
            try:
                if self.db.telegram_linked:
                    self.deliver()
                    self.db.set("telegram_blocked", None)
            except BotError as e:
                log.warning("telegram: %s", e)
                if lacks_rights(e):
                    self.db.set("telegram_blocked", f"Messages are waiting: Telegram says “{e}”. {NEEDS}")
                pause = max(e.retry_after, 10)
                self.stopping.wait(pause)
            except Exception:
                log.exception("telegram deliverer")
                self.stopping.wait(10)
            self.db.to_deliver.wait(pause)

    def stop(self) -> None:
        self.stopping.set()
        self.db.to_deliver.set()

    def deliver(self) -> None:
        """In order. What Telegram refuses for good is dropped after a few tries, not to hold up the rest."""
        while not self.stopping.is_set():
            d = self.db.one("SELECT * FROM deliveries ORDER BY id LIMIT 1")
            if not d:
                return
            try:
                self.one(d)
            except BotError as e:
                if e.code != 400 or lacks_rights(e):
                    raise  # keep it, and try again later
                if d["attempts"] < 3:
                    with self.db.write() as c:
                        c.execute("UPDATE deliveries SET attempts = attempts + 1 WHERE id = ?", (d["id"],))
                    continue
                log.error("telegram refused a message, giving up on it: %s", e)
            with self.db.write() as c:
                c.execute("DELETE FROM deliveries WHERE id = ?", (d["id"],))

    def one(self, d: sqlite3.Row) -> None:
        if d["alert"]:
            return self.bot.say(d["alert"])
        m = self.db.one("SELECT * FROM messages WHERE id = ?", d["message_id"])
        assert m
        problem = {"failed": "Not sent", "unknown": "May not have been sent"}.get(m["state"])
        if m["telegram_id"]:
            if problem:
                topic = self.db.one("SELECT topic_id FROM contacts WHERE id = ?", m["contact_id"])
                return self.bot.say(f"⚠️ {problem}: {m['error']}.", topic and topic["topic_id"], m["telegram_id"])
            self.bot.call(
                "setMessageReaction",
                chat_id=int(self.db.get("telegram_chat") or 0),
                message_id=m["telegram_id"],
                reaction=[{"type": "emoji", "emoji": "👍"}],
            )
            return
        text = m["text"] or "(empty message)"
        if m["direction"] == "out":
            text = f"You: {text}" + (f"\n⚠️ {problem}: {m['error'] or 'no reason given'}." if problem else "")
        try:
            self.bot.say(text, ensure_topic(self.bot, m["contact_id"]))
        except BotError as e:
            if e.code == 400 and ("thread not found" in str(e) or "TOPIC" in str(e)):
                with self.db.write() as c:
                    c.execute("UPDATE contacts SET topic_id = NULL WHERE id = ?", (m["contact_id"],))
            raise
