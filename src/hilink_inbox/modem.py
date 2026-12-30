"""The only place that talks to the modem."""

from __future__ import annotations

import time
from collections import OrderedDict
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime

import requests
from huawei_lte_api.api.Monitoring import Monitoring
from huawei_lte_api.api.Sms import Sms
from huawei_lte_api.Connection import Connection
from huawei_lte_api.enums.sms import BoxTypeEnum
from huawei_lte_api.exceptions import ResponseErrorException, ResponseErrorSystemBusyException

from .text import is_gsm, utf16_length

PAGE = 50
MULTIPART = 2


class Unreachable(Exception):
    """Nothing was asked of the modem; safe to try again."""


class Rejected(Exception):
    """The modem said no."""


class Unknown(Exception):
    """The modem was asked, and how it ended is not known. Never retry a send."""


@dataclass(frozen=True)
class Sms_:
    direction: str  # in, out
    index: int
    phone: str
    text: str
    date: str  # the modem's local time, YYYY-MM-DD HH:MM:SS
    multipart: bool = False
    failed: bool = False


@dataclass(frozen=True)
class Storage:
    used: int
    limit: int


class Modem:
    def __init__(self, url: str, timeout: float = 10):
        self.url = url
        self.timeout = timeout

    @contextmanager
    def _connect(self) -> Iterator[Connection]:
        try:
            connection = Connection(self.url, timeout=self.timeout)
        except Exception as e:  # whatever it answers while starting up
            raise Unreachable(_reason(e)) from e
        try:
            yield connection
        finally:
            connection.close()

    @contextmanager
    def _reading(self) -> Iterator[Connection]:
        with self._connect() as connection:
            try:
                yield connection
            except Exception as e:
                raise Unreachable(_reason(e)) from e

    def storage(self) -> Storage:
        with self._reading() as c:
            n = Sms(c).sms_count()
        return Storage(sum(int(n[k]) for k in ("LocalInbox", "LocalOutbox", "LocalDraft")), int(n["LocalMax"]))

    def signal(self) -> int | None:
        """0 to 5 bars."""
        with self._reading() as c:
            icon = Monitoring(c).status().get("SignalIcon")
        return int(icon) if icon else None

    def pages(self, direction: str) -> Iterator[list[Sms_]]:
        """Newest first."""
        box = BoxTypeEnum.LOCAL_INBOX if direction == "in" else BoxTypeEnum.LOCAL_SENT
        page = 1
        while True:
            with self._reading() as c:
                raw = Sms(c).get_sms_list(page, box, PAGE)
            # The answer's own Count is the number on this page, not in total.
            found = (raw.get("Messages") or {}).get("Message") or []
            if found:
                try:
                    parsed = [_parse(direction, m) for m in found]
                except (KeyError, ValueError) as e:
                    raise Unreachable(_reason(e)) from e
                yield parsed
            if len(found) < PAGE:
                return
            page += 1

    def delete(self, index: int) -> None:
        with self._reading() as c:
            Sms(c).delete_sms(index)

    def send(self, phone: str, text: str, date: str, wait: float = 60, step: float = 1) -> None:
        """Returns once the network took the message."""
        with self._connect() as c:
            try:
                # Not Sms.send_sms: it counts emoji as one, the modem as two.
                c.post_set(
                    "sms/send-sms",
                    OrderedDict(
                        Index=-1,
                        Phones={"Phone": [phone]},
                        Sca="",
                        Content=text,
                        Length=utf16_length(text),
                        Reserved=1 if is_gsm(text) else 0,
                        Date=date,
                    ),
                )
            except ResponseErrorSystemBusyException as e:
                raise Unreachable("the modem is busy") from e
            except ResponseErrorException as e:
                raise Rejected(_reason(e)) from e
            except Exception as e:
                raise Unknown(_reason(e)) from e
            deadline = time.monotonic() + wait
            while time.monotonic() < deadline:
                time.sleep(step)
                try:
                    status = Sms(c).send_status()
                except Exception:
                    continue
                if status.get("Phone"):
                    continue  # still busy with it
                if status.get("FailPhone"):
                    raise Rejected("the network did not accept it")
                if status.get("SucPhone"):
                    return
        raise Unknown("the modem did not say whether it was sent")


def _parse(direction: str, m: dict) -> Sms_:
    return Sms_(
        direction=direction,
        index=int(m["Index"]),
        phone=m.get("Phone") or "",
        text=m.get("Content") or "",
        date=m.get("Date") or "",
        multipart=int(m.get("SmsType") or 0) == MULTIPART,
        failed=int(m.get("Smstat") or 0) == 4,
    )


def _reason(e: Exception) -> str:
    if isinstance(e, requests.Timeout):
        return "the modem did not answer in time"
    if isinstance(e, requests.ConnectionError):
        return "cannot connect to the modem"
    if isinstance(e, ResponseErrorException):
        return f"the modem answered with an error ({e})"
    return f"the modem gave an unexpected answer ({type(e).__name__})"


def now() -> str:
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S")
