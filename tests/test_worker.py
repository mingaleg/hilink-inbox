import time

ME = "+447700900001"


def rows(db, sql="SELECT m.*, c.phone FROM messages m JOIN contacts c ON c.id = m.contact_id ORDER BY m.id"):
    return [dict(r) for r in db.all(sql)]


def link(db):
    db.set("telegram_token", "t")
    db.set("telegram_chat", "-1")


def send(db, text="hi", phone=ME, **kw):
    return db.queue(db.contact(phone)["id"], text, kw.pop("source", "web"), **kw)


def test_first_import_is_history(worker, db, fake):
    link(db)
    fake.add(ME, "old", "2026-01-01 10:00:00")
    fake.add(ME, "mine", "2026-01-01 11:00:00", box=2, status=3)
    worker.poll()
    assert [(m["direction"], m["text"], m["read"]) for m in rows(db)] == [("in", "old", 1), ("out", "mine", 1)]
    assert db.all("SELECT * FROM deliveries") == []
    fake.add("07700900001", "new & <b>", "2026-01-02 10:00:00")
    worker.poll()
    worker.poll()
    assert [(m["phone"], m["text"], m["read"]) for m in rows(db)][2:] == [(ME, "new & <b>", 0)]
    assert len(db.all("SELECT * FROM deliveries")) == 1


def test_many_pages(worker, db, fake):
    for i in range(120):
        fake.add(ME, f"m{i}", f"2026-01-01 10:{i // 60:02}:{i % 60:02}")
    worker.poll()
    assert len(rows(db)) == 120
    fake.add(ME, "one more")
    worker.poll()
    assert len(rows(db)) == 121


def test_reused_index_is_another_message(running, db, fake):
    i = fake.add(ME, "first", "2026-01-01 10:00:00")
    running.poll()
    fake.boxes[1].clear()
    fake.add(ME, "first", "2026-01-02 10:00:00", index=i)
    running.poll()
    assert len(rows(db)) == 2


def test_long_message_waits_until_complete(running, db, fake):
    fake.add(ME, "part one ", "2026-01-01 10:00:00", kind=2)
    running.poll()
    assert rows(db) == []
    fake.boxes[1][0]["Content"] = "part one part two"
    running.poll()
    assert rows(db) == []
    running.poll()
    assert [m["text"] for m in rows(db)] == ["part one part two"]


def test_send(running, db, fake):
    text = "a < b & c 👍 " + "я" * 50
    send(db, text)
    running.send_queued()
    assert [m["state"] for m in rows(db)] == ["sent"]
    [r] = fake.sent
    assert (r["Phones"]["Phone"], r["Content"], r["Reserved"]) == (ME, text, "0")
    assert int(r["Length"]) == len(text) + 1  # the emoji is two
    # Its copy in the modem's sent box is the same message, not another.
    running.poll()
    [m] = rows(db)
    assert m["modem_index"] and m["on_modem"]


def test_plain_text_is_sent_as_gsm(running, db, fake):
    send(db, "plain £5")
    running.send_queued()
    assert fake.sent[0]["Reserved"] == "1"


def test_failures(running, db, fake):
    for mode in ("fail", "reject"):
        fake.send_mode = mode
        send(db, mode)
        running.send_queued()
    assert [m["state"] for m in rows(db)] == ["failed", "failed"]
    running.poll()
    assert len(rows(db)) == 2


def test_busy_is_tried_again(running, db, fake):
    fake.send_mode = "busy"
    send(db)
    running.send_queued()
    assert rows(db)[0]["state"] == "queued" and fake.sent == []
    fake.send_mode = "ok"
    running.send_queued()
    assert rows(db)[0]["state"] == "sent" and len(fake.sent) == 1


def test_timeout_is_unknown_and_never_sent_twice(running, db, fake):
    fake.send_mode = "hang"
    send(db)
    running.send_queued()
    assert rows(db)[0]["state"] == "unknown"
    running.send_queued()
    assert len(fake.sent) == 1
    # The modem's sent box settles it.
    running.poll()
    assert [m["state"] for m in rows(db)] == ["sent"]


def test_no_answer_about_the_result_is_unknown(running, db, fake):
    fake.send_mode = "silent"
    send(db)
    running.send_queued()
    assert rows(db)[0]["state"] == "unknown" and len(fake.sent) == 1


def test_restart(running, db, fake):
    a, b = send(db, "was sending"), send(db, "still queued")
    with db.write() as c:
        c.execute("UPDATE messages SET state = 'sending' WHERE id = ?", (a,))
    running.recover()
    running.send_queued()
    assert [m["state"] for m in rows(db)] == ["unknown", "sent"] and [r["Content"] for r in fake.sent] == ["still queued"]
    assert b


def test_stale_and_too_many(running, db, fake):
    old = send(db, "old")
    with db.write() as c:
        c.execute("UPDATE messages SET created = ? WHERE id = ?", (time.time() - 1000, old))
    running.per_hour = 3
    for i in range(3):
        send(db, f"m{i}")
    running.send_queued()
    assert [m["state"] for m in rows(db)] == ["failed", "sent", "sent", "failed"]


def test_long_text_goes_in_parts(running, db, fake):
    text = " ".join(f"слово{i}" for i in range(120))
    send(db, text)
    send(db, "after")
    running.send_queued()
    assert " ".join(r["Content"] for r in fake.sent[:4]) == text and fake.sent[4]["Content"] == "after"
    running.poll()
    assert [m["state"] for m in rows(db)] == ["sent"] * 5


def test_after_a_failed_part_the_rest_stays(running, db, fake):
    send(db, "a" * 1500)
    send(db, "another")
    fake.send_mode = "reject"
    real = running.modem.send

    def once(*args):
        try:
            real(*args)
        finally:
            fake.send_mode = "ok"

    running.modem.send = once
    running.send_queued()
    assert [m["state"] for m in rows(db)] == ["failed", "failed", "failed", "sent"]
    assert [r["Content"] for r in fake.sent] == ["another"]


def test_parts_are_not_started_if_they_do_not_all_fit_the_hour(running, db, fake):
    running.per_hour = 3
    send(db, "one")
    send(db, "a" * 1500)
    running.send_queued()
    assert [m["state"] for m in rows(db)] == ["sent", "failed", "failed", "failed"]


def test_old_database_gets_the_new_column(tmp_path):
    from hilink_inbox.db import Db

    path = str(tmp_path / "old.db")
    db = Db(path)
    db.conn.execute("ALTER TABLE messages DROP COLUMN batch")
    db = Db(path)
    assert send(db, "a" * 700) == 1 and [m["batch"] for m in rows(db)] == [1, 1]


def fill(fake, n):
    for i in range(n):
        fake.add(ME, f"m{i}", f"2026-01-01 {i // 3600:02}:{i // 60 % 60:02}:{i % 60:02}")


def test_cleanup_deletes_the_oldest_stored(running, db, fake):
    running.clean_at, running.clean_to = 60, 40
    fill(fake, 59)
    running.poll()
    assert fake.deleted == []
    fake.add(ME, "newest")
    running.poll()
    assert fake.deleted == list(range(40000, 40020))
    assert len(rows(db)) == 60 and sum(m["on_modem"] for m in rows(db)) == 40
    running.poll()
    assert len(fake.deleted) == 20


def test_cleanup_leaves_what_is_not_stored(running, db, fake):
    running.clean_at, running.clean_to = 10, 0
    fill(fake, 9)
    fake.add(ME, "half of a long one", "2025-01-01 00:00:00", kind=2)
    running.poll()
    assert [m["Content"] for m in fake.boxes[1]] == ["half of a long one"]


def test_cleanup_leaves_what_changed(running, db, fake, monkeypatch):
    running.clean_at, running.clean_to = 3, 0
    fill(fake, 3)
    monkeypatch.setattr(db, "import_sms", lambda *_: False)
    running.poll()
    assert fake.deleted == []


def test_alerts_once_and_again_when_back(running, db, fake, monkeypatch):
    link(db)
    clock = [1000.0]
    monkeypatch.setattr("hilink_inbox.worker.time.monotonic", lambda: clock[0])
    good, running.modem.url = running.modem.url, "http://127.0.0.1:1/"
    for minutes in (0, 10, 16, 20):
        clock[0] = 1000 + minutes * 60
        running.poll()
    assert running.status.error
    running.modem.url = good
    running.poll()
    running.poll()
    alerts = [d["alert"] for d in db.all("SELECT alert FROM deliveries")]
    assert len(alerts) == 2 and "out of reach" in alerts[0] and "back" in alerts[1]
    assert running.status.error is None and running.status.signal == 4
