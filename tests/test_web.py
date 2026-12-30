import logging

import pytest
from fastapi.testclient import TestClient
from test_telegram import FakeTelegram

from hilink_inbox.telegram import Bot
from hilink_inbox.web import create_app

ME = "+447700900001"
PASSWORD = "correct horse"


@pytest.fixture
def tg():
    fake = FakeTelegram()
    yield fake
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def anyone(db, running, tg):
    return TestClient(create_app(db, running, Bot(db, tg.url), background=False), follow_redirects=False)


@pytest.fixture
def me(anyone):
    assert anyone.post("/setup", data={"password": PASSWORD, "confirm": PASSWORD}).status_code == 303
    return anyone


def test_first_visit_then_password(anyone, db):
    assert anyone.get("/").headers["location"] == "/setup"
    assert anyone.post("/setup", data={"password": "short", "confirm": "short"}).status_code == 400
    anyone.post("/setup", data={"password": PASSWORD, "confirm": PASSWORD})
    assert anyone.get("/").status_code == 200
    anyone.cookies.clear()
    # Nobody can set it again.
    anyone.post("/setup", data={"password": "another one", "confirm": "another one"})
    assert anyone.get("/").headers["location"] == "/login?next=%2F"
    assert PASSWORD not in (db.get("password") or "")


@pytest.mark.parametrize("path", ["/", "/new", "/settings", "/c/1", "/c/1/part", "/list/part"])
def test_nothing_without_signing_in(me, db, path):
    db.contact(ME)
    me.cookies.clear()
    assert me.get(path).status_code in (303, 401)
    assert me.post("/new", data={"phone": ME, "text": "x"}).status_code == 303
    assert db.all("SELECT * FROM messages") == []


def test_sign_in(me):
    me.cookies.clear()
    for next, goes in (("/c/1", "/c/1"), ("//evil.example", "/"), ("https://evil.example", "/")):
        assert me.post("/login", data={"password": PASSWORD, "next": next}).headers["location"] == goes
    for _ in range(5):
        assert me.post("/login", data={"password": "wrong"}).status_code == 401
    assert me.post("/login", data={"password": PASSWORD}).status_code == 429


def test_other_sites_cannot_send(me, db):
    for headers in ({"origin": "http://evil.example"}, {"sec-fetch-site": "cross-site"}, {"origin": "null"}):
        assert me.post("/new", data={"phone": ME, "text": "x"}, headers=headers).status_code == 403
    assert db.all("SELECT * FROM messages") == []
    assert me.post("/new", data={"phone": ME, "text": "x"}, headers={"origin": "http://testserver"}).status_code == 303


def test_conversation(me, db, running, fake):
    fake.add(ME, "hi <script>", "2026-01-01 10:00:00")
    running.poll()
    contact = db.contact(ME)["id"]
    assert '1 unread' in me.get("/").text
    page = me.get(f"/c/{contact}").text
    assert "hi &lt;script&gt;" in page
    assert '1 unread' not in me.get("/").text
    me.post(f"/c/{contact}/send", data={"text": "two\r\nlines"})
    running.send_queued()
    assert fake.sent[0]["Content"] == "two\nlines"
    me.post(f"/c/{contact}/name", data={"name": "Mum"})
    assert "Mum" in me.get("/").text


def test_new_message(me, db):
    assert me.post("/new", data={"phone": "nobody", "text": "x"}).status_code == 400
    refused = me.post("/new", data={"phone": ME, "text": "я" * 3000})
    assert refused.status_code == 400 and "я" * 3000 in refused.text
    assert me.post("/new", data={"phone": "07700 900001", "text": "x"}).status_code == 303
    assert db.contact(ME)["id"] == 1


def test_long_text_needs_a_second_yes(me, db):
    text = "я" * 600
    asked = me.post("/new", data={"phone": ME, "text": text})
    assert asked.status_code == 200 and "count as 9 SMS" in asked.text and text in asked.text
    # The go-ahead is for that many, not for whatever is sent next.
    assert "count as 9 SMS" in me.post("/new", data={"phone": ME, "text": text, "confirmed": "6"}).text
    assert db.all("SELECT * FROM messages") == []
    assert me.post("/new", data={"phone": ME, "text": text, "confirmed": "9"}).status_code == 303
    assert len(db.all("SELECT * FROM messages")) == 3
    assert "count as 9 SMS" in me.post("/c/1/send", data={"text": text}).text
    assert me.post("/count", data={"text": text}).text == "600 characters, 9 SMS"
    assert me.post("/count", data={"text": "“hi”"}).text == "4 characters, 1 SMS"


def test_names_cannot_be_answered(me, db, running, fake):
    fake.add("GOV.UK", "code", "2026-01-01 10:00:00")
    running.poll()
    assert "can't be answered" in me.get("/c/1").text and "<textarea" not in me.get("/c/1").text
    assert me.post("/c/1/send", data={"text": "x"}).status_code == 400


def test_telegram_settings(me, db, tg, monkeypatch):
    normal = tg.answer
    monkeypatch.setattr(
        tg, "answer", lambda m, p: {"ok": True, "result": {"username": "sms_bot"}} if m == "getMe" else normal(m, p)
    )
    me.post("/settings/token", data={"token": "123:secret"})
    page = me.get("/settings").text
    assert "@sms_bot" in page and f"/link {db.get('link_code')}" in page and "123:secret" not in page
    me.post("/settings/unlink")
    assert db.get("telegram_token") is None


def test_password_change_signs_out_others(me, db):
    old = dict(me.cookies)
    me.post("/settings/password", data={"old": PASSWORD, "password": "new password", "confirm": "new password"})
    assert me.get("/").status_code == 200
    me.cookies.clear()
    me.cookies.update(old)
    assert me.get("/").status_code == 303


def test_token_is_not_logged(db, tg, caplog, monkeypatch):
    import sys

    from hilink_inbox import __main__

    monkeypatch.setattr(sys, "argv", ["x", "--data", "/nonexistent"])
    with pytest.raises(Exception):
        __main__.main()  # sets up logging, then cannot open the database
    db.set("telegram_token", "123:secret")
    with caplog.at_level(logging.INFO):
        Bot(db, tg.url).call("sendMessage", text="x")
    assert "secret" not in caplog.text
