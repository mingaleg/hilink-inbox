import pytest
from fake_modem import FakeModem

from hilink_inbox.db import Db
from hilink_inbox.modem import Modem
from hilink_inbox.worker import Worker


@pytest.fixture
def fake():
    modem = FakeModem().start()
    yield modem
    modem.stop()


@pytest.fixture
def db(tmp_path):
    return Db(str(tmp_path / "test.db"))


class QuickModem(Modem):
    def send(self, phone, text, date):
        super().send(phone, text, date, wait=0.5, step=0.05)


@pytest.fixture
def worker(db, fake):
    return Worker(db, QuickModem(fake.url, timeout=1))


@pytest.fixture
def running(worker, db):
    """Past the first import."""
    db.set("imported", 1)
    return worker
