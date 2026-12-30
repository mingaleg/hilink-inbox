import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from hilink_inbox.telegram import Bot, BotError, Deliverer, Receiver, new_link_code

ME = "+447700900001"
CHAT, USER = -100500, 42


class FakeTelegram:
    def __init__(self):
        self.calls, self.updates, self.topics, self.refuse = [], [], set(), {}
        self.next_id = 100
        self.member = {"status": "administrator", "can_manage_topics": True}
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                p = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                body = json.dumps(fake.answer(self.path.rsplit("/", 1)[1], p)).encode()
                self.send_response(200)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def answer(self, method, p):
        if method in self.refuse:
            code, text = self.refuse[method]
            return {"ok": False, "error_code": code, "description": text}
        if method == "getUpdates":
            return {"ok": True, "result": [u for u in self.updates if u["update_id"] >= p["offset"]]}
        if method == "getChatMember":
            assert p["user_id"] == 123
            return {"ok": True, "result": self.member}
        if p.get("message_thread_id") and p["message_thread_id"] not in self.topics:
            return {"ok": False, "error_code": 400, "description": "Bad Request: message thread not found"}
        self.calls.append((method, p))
        self.next_id += 1
        if method == "createForumTopic":
            self.topics.add(self.next_id)
            return {"ok": True, "result": {"message_thread_id": self.next_id}}
        return {"ok": True, "result": {"message_id": self.next_id}}

    def write(self, text, topic=None, user=USER, chat=CHAT, age=0, **extra):
        self.next_id += 1
        m = {"message_id": self.next_id, "date": time.time() - age, "from": {"id": user}}
        m["chat"] = {"id": chat, "is_forum": True, "title": "SMS"}
        if text is not None:
            m["text"] = text
        if topic:
            m |= {"message_thread_id": topic, "is_topic_message": True}
        self.updates.append({"update_id": len(self.updates) + 1, "message": m | extra})
        return self.next_id

    def said(self):
        return [(p["text"], p.get("message_thread_id")) for m, p in self.calls if m == "sendMessage"]


@pytest.fixture
def tg():
    fake = FakeTelegram()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def bot(db, tg):
    db.set("telegram_token", "123:secret-token")
    return Bot(db, tg.url)


@pytest.fixture
def linked(db, bot):
    db.set("telegram_chat", CHAT)
    db.set("telegram_user", USER)


@pytest.fixture
def receiver(bot, running):
    return Receiver(bot, running)


@pytest.fixture
def deliverer(bot):
    return Deliverer(bot)


def outgoing(db):
    return [(m["phone"], m["text"], m["state"]) for m in db.all(
        "SELECT m.*, c.phone FROM messages m JOIN contacts c ON c.id = m.contact_id WHERE direction = 'out' ORDER BY m.id"
    )]


def test_link_needs_the_code(db, tg, receiver):
    code = new_link_code(db)
    tg.write("/link wrong", user=666)
    receiver.fetch()
    assert db.get("telegram_chat") is None and tg.calls == []
    tg.write(f"/link@some_bot {code}")
    receiver.fetch()
    assert (db.get("telegram_chat"), db.get("telegram_user")) == (str(CHAT), str(USER))
    # Once only.
    tg.write(f"/link {code}", user=666, chat=-1)
    receiver.fetch()
    assert db.get("telegram_user") == str(USER)


@pytest.mark.parametrize("member", [{"status": "member"}, {"status": "administrator", "can_manage_topics": False}])
def test_link_needs_the_right_to_manage_topics(db, tg, receiver, member):
    tg.member = member
    code = new_link_code(db)
    tg.write(f"/link {code}")
    receiver.fetch()
    assert db.get("telegram_chat") is None and "Manage topics" in tg.said()[0][0]
    tg.member = {"status": "administrator", "can_manage_topics": True}
    tg.write(f"/link {code}")
    receiver.fetch()
    assert db.get("telegram_chat") == str(CHAT)


def test_waits_without_rights(db, tg, linked, running, fake, deliverer):
    tg.refuse["createForumTopic"] = (400, "Bad Request: not enough rights to create a topic")
    fake.add(ME, "hi", "2026-01-01 10:00:00")
    running.poll()
    thread = threading.Thread(target=deliverer.run, daemon=True)
    thread.start()
    for _ in range(100):
        if db.get("telegram_blocked"):
            break
        time.sleep(0.05)
    deliverer.stop()
    thread.join(5)
    deliverer.stopping.clear()
    assert "Manage topics" in (db.get("telegram_blocked") or "")
    for _ in range(6):  # however often it is tried
        with pytest.raises(BotError):
            deliverer.deliver()
    tg.refuse.clear()
    deliverer.deliver()
    assert [t for t, _ in tg.said()] == ["hi"]


def test_link_code_expires(db, tg, receiver):
    code = new_link_code(db)
    db.set("link_expires", int(time.time() - 1))
    tg.write(f"/link {code}")
    receiver.fetch()
    assert db.get("telegram_chat") is None


def test_incoming_goes_to_its_topic(db, tg, linked, running, fake, deliverer):
    fake.add(ME, "one", "2026-01-01 10:00:00")
    fake.add("GOV.UK", "Your code is 1", "2026-01-01 10:01:00")
    running.poll()
    fake.add(ME, "two <b>", "2026-01-01 10:02:00")
    running.poll()
    deliverer.deliver()
    names = {p["name"]: None for m, p in tg.calls if m == "createForumTopic"}
    assert set(names) == {ME, "GOV.UK"}
    said = dict((t, topic) for t, topic in tg.said())
    assert said["one"] == said["two <b>"] != said["Your code is 1"]
    assert db.all("SELECT * FROM deliveries") == []


def test_write_in_topic(db, tg, linked, receiver, deliverer, running, fake):
    fake.add(ME, "hi", "2026-01-01 10:00:00")
    running.poll()
    deliverer.deliver()
    topic = db.contact(ME)["topic_id"]
    asked = tg.write("hello back", topic)
    receiver.fetch()
    db.set("telegram_offset", 0)  # as if stopped before noting it was handled
    receiver.fetch()
    running.send_queued()
    assert [r["Content"] for r in fake.sent] == ["hello back"]
    deliverer.deliver()
    [(_, reaction)] = [c for c in tg.calls if c[0] == "setMessageReaction"]
    assert reaction["message_id"] == asked
    fake.send_mode = "fail"
    tg.write("again", topic)
    receiver.fetch()
    running.send_queued()
    deliverer.deliver()
    assert tg.said()[-1] == ("⚠️ Not sent: the network did not accept it.", topic)


def test_strangers_are_ignored(db, tg, linked, receiver):
    tg.write("/send +447700900002 hi", user=666)
    tg.write("/send +447700900002 hi", chat=-7)
    receiver.fetch()
    assert outgoing(db) == [] and tg.calls == []


@pytest.mark.parametrize(
    "command, phone, text",
    [
        ("/send +447700900002 hi there", "+447700900002", "hi there"),
        ("/send 07700900002 2 pints", "+447700900002", "2 pints"),
        ("/send +447700900002 2 pints\nplease", "+447700900002", "2 pints\nplease"),
        ("/send +44 7700 900002 hi", "+447700900002", "hi"),
    ],
)
def test_send_to_any_number(db, tg, linked, receiver, command, phone, text):
    tg.write(command)
    receiver.fetch()
    assert outgoing(db) == [(phone, text, "queued")]


def test_new_topic(db, tg, linked, receiver):
    tg.write("/new 07700 900002 Mum")
    receiver.fetch()
    assert tg.calls[0][1]["name"] == "Mum (+447700900002)"
    topic = db.contact("+447700900002")["topic_id"]
    tg.write("hello", topic)
    receiver.fetch()
    assert outgoing(db) == [("+447700900002", "hello", "queued")]


def test_what_cannot_be_sent(db, tg, linked, receiver, bot):
    with db.write() as c:
        c.execute("UPDATE contacts SET topic_id = 7 WHERE id = ?", (db.contact("GOV.UK")["id"],))
        c.execute("UPDATE contacts SET topic_id = 8 WHERE id = ?", (db.contact(ME)["id"],))
    tg.topics |= {7, 8}
    tg.write("hello?", 7)
    tg.write("old", 8, age=3600)
    tg.write("x" * 7000, 8)
    tg.write(None, 8, photo=[{}])
    tg.write(None, 8, forum_topic_edited={})
    tg.write("/send nobody hi")
    tg.write("just talking")
    receiver.fetch()
    assert outgoing(db) == []
    said = [t for t, _ in tg.said()]
    assert len(said) == 6
    for text, part in zip(said, ["can't be answered", "not running", "too long", "Only text", "Which number", "/new"]):
        assert part in text


@pytest.fixture
def topic(db, tg):
    with db.write() as c:
        c.execute("UPDATE contacts SET topic_id = 8 WHERE id = ?", (db.contact(ME)["id"],))
    tg.topics.add(8)
    return 8


def press(tg, data, user=USER, chat=CHAT):
    q = {"id": "q", "from": {"id": user}, "data": data, "message": {"message_id": 5, "chat": {"id": chat}}}
    tg.updates.append({"update_id": len(tg.updates) + 1, "callback_query": q})


def buttons(tg):
    [markup] = [p["reply_markup"] for m, p in tg.calls if "reply_markup" in p]
    return {b["text"]: b["callback_data"] for b in markup["inline_keyboard"][0]}


def test_long_text_is_asked_about(db, tg, linked, receiver, deliverer, running, fake, topic):
    text = "a" * 1500
    asked = tg.write(text, topic)
    receiver.fetch()
    assert outgoing(db) == [] and "10 SMS" in tg.said()[0][0]
    yes = buttons(tg)["Send 10 SMS"]
    press(tg, yes, user=666)
    press(tg, yes, chat=-7)
    receiver.fetch()
    assert outgoing(db) == []
    press(tg, yes)
    press(tg, yes)
    receiver.fetch()
    running.send_queued()
    assert "".join(r["Content"] for r in fake.sent) == text and len(fake.sent) == 3
    deliverer.deliver()
    # One answer for the whole text, and it is not repeated in the topic.
    assert [p["message_id"] for m, p in tg.calls if m == "setMessageReaction"] == [asked]
    assert len(tg.said()) == 1


def test_long_text_cancelled_or_too_late(db, tg, linked, receiver, topic):
    first, second = tg.write("a" * 1500, topic), tg.write("b" * 1500, topic)
    receiver.fetch()
    press(tg, f"cancel:{first}")
    with db.write() as c:
        c.execute("UPDATE asks SET created = 0 WHERE telegram_id = ?", (second,))
    press(tg, f"send:{second}")
    press(tg, "nonsense")
    receiver.fetch()
    assert outgoing(db) == [] and db.all("SELECT * FROM asks") == []
    assert [p["text"][:9] for m, p in tg.calls if m == "editMessageText"] == ["Cancelled", "Not sent:"]


def test_five_sms_are_not_asked_about(db, tg, linked, receiver, topic):
    tg.write("“" + "a" * 700 + "”", topic)
    receiver.fetch()
    assert tg.said() == [] and [len(t) for _, t, _ in outgoing(db)] == [612, 90]


def test_failed_part_is_reported_once(db, tg, linked, receiver, deliverer, running, fake, topic):
    tg.write("a" * 700, topic)
    receiver.fetch()
    fake.send_mode = "reject"
    running.send_queued()
    deliverer.deliver()
    assert [t for t, _ in tg.said()] == ["⚠️ Not sent: an earlier part of this text was not sent."]


def test_deleted_topic_is_made_again(db, tg, linked, running, fake, deliverer):
    fake.add(ME, "one", "2026-01-01 10:00:00")
    running.poll()
    deliverer.deliver()
    tg.topics.clear()
    fake.add(ME, "two", "2026-01-01 10:01:00")
    running.poll()
    deliverer.deliver()
    assert [t for t, _ in tg.said()] == ["one", "two"] and len(tg.topics) == 1


def test_waits_while_telegram_is_down(db, tg, linked, running, fake, deliverer):
    tg.refuse["sendMessage"] = (502, "Bad Gateway")
    for i in range(2):
        fake.add(ME, f"m{i}", f"2026-01-01 10:0{i}:00")
    running.poll()
    with pytest.raises(BotError):
        deliverer.deliver()
    tg.refuse.clear()
    deliverer.deliver()
    assert [t for t, _ in tg.said()] == ["m0", "m1"]  # oldest first


def test_refused_message_does_not_hold_up_the_rest(db, tg, linked, deliverer):
    tg.refuse["setMessageReaction"] = (400, "Bad Request: message to react not found")
    id = db.queue(db.contact(ME)["id"], "x", "telegram", 5)
    db.finish(id, "sent", None)
    db.alert("next")
    deliverer.deliver()
    assert [t for t, _ in tg.said()] == ["next"]


def test_errors_do_not_show_the_token(db):
    db.set("telegram_token", "secret-token")
    with pytest.raises(BotError) as e:
        Bot(db, "http://127.0.0.1:1").call("getMe")
    assert "secret" not in str(e.value)


def test_sent_from_the_page_shows_in_the_topic(db, tg, linked, running, deliverer):
    db.queue(db.contact(ME)["id"], "from the page", "web")
    running.send_queued()
    deliverer.deliver()
    assert tg.said()[0][0] == "You: from the page"
