"""A HiLink modem, as far as SMS goes. Also runs on its own, for the VM test."""

from __future__ import annotations

import sys
import threading
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from xml.sax.saxutils import escape

import xmltodict


class FakeModem:
    def __init__(self, port: int = 0):
        self.boxes: dict[int, list[dict]] = {1: [], 2: []}
        self.next_index = 40000
        self.sent: list[dict] = []
        self.deleted: list[int] = []
        self.limit = 500
        self.send_mode = "ok"  # ok, fail, reject, busy, hang, silent
        self.release = threading.Event()
        self.token = 0
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def reply(self, xml: str, kind: str = "text/xml"):
                body = xml.encode()
                self.send_response(200)
                self.send_header("Content-Type", kind)
                self.send_header("Content-Length", str(len(body)))
                fake.token += 1
                self.send_header("__RequestVerificationToken", f"t{fake.token}")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.reply(*fake.get(self.path))

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                if "__RequestVerificationToken" not in self.headers:
                    return self.reply(error(125002))
                try:
                    self.reply(fake.post(self.path, xmltodict.parse(body)["request"]))
                except ConnectionAbortedError:
                    self.connection.close()

        self.server = ThreadingHTTPServer(("127.0.0.1", port), Handler)
        self.server.daemon_threads = True
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def start(self) -> FakeModem:
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        return self

    def stop(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()

    def add(self, phone, text, date=None, box=1, kind=1, index=None, status=0) -> int:
        if index is None:
            index = self.next_index
            self.next_index += 1
        date = date or datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        self.boxes[box].append(dict(Index=index, Phone=phone, Content=text, Date=date, SmsType=kind, Smstat=status))
        return index

    def get(self, path: str) -> tuple[str, str]:
        if path.endswith("/webserver/SesTokInfo"):
            return response("<SesInfo>SessionID=s</SesInfo><TokInfo>t0</TokInfo>"), "text/xml"
        if path.endswith("/webserver/token"):
            return error(100002), "text/xml"
        if path.endswith("/sms/sms-count"):
            n = [len(self.boxes[b]) for b in (1, 2)]
            return response(
                f"<LocalInbox>{n[0]}</LocalInbox><LocalOutbox>{n[1]}</LocalOutbox><LocalDraft>0</LocalDraft>"
                f"<LocalMax>{self.limit}</LocalMax>"
            ), "text/xml"
        if path.endswith("/monitoring/status"):
            return response("<SignalIcon>4</SignalIcon>"), "text/xml"
        if path.endswith("/sms/send-status"):
            phone = self.sent[-1]["Phones"]["Phone"] if self.sent else ""
            ok, bad, busy = {"fail": ("", phone, ""), "silent": ("", "", phone)}.get(self.send_mode, (phone, "", ""))
            return response(f"<Phone>{busy}</Phone><SucPhone>{ok}</SucPhone><FailPhone>{bad}</FailPhone>"), "text/xml"
        return "<html></html>", "text/html"

    def post(self, path: str, r: dict) -> str:
        if path.endswith("/sms/sms-list"):
            size, page = int(r["ReadCount"]), int(r["PageIndex"])
            found = sorted(self.boxes[int(r["BoxType"])], key=lambda m: (m["Date"], m["Index"]), reverse=True)
            found = found[(page - 1) * size : page * size]
            rows = "".join(
                "<Message>" + "".join(f"<{k}>{escape(str(v))}</{k}>" for k, v in m.items()) + "</Message>" for m in found
            )
            return response(f"<Count>{len(found)}</Count><Messages>{rows}</Messages>")
        if path.endswith("/sms/delete-sms"):
            index = int(r["Index"])
            self.deleted.append(index)
            for box in self.boxes.values():
                box[:] = [m for m in box if m["Index"] != index]
            return "<response>OK</response>"
        if path.endswith("/sms/send-sms"):
            if self.send_mode == "busy":
                return error(100004)
            if self.send_mode == "reject":
                return error(113018)
            self.sent.append(r)
            status = 4 if self.send_mode == "fail" else 3
            self.add(r["Phones"]["Phone"], r["Content"], r["Date"], box=2, status=status)
            if self.send_mode == "hang":
                self.release.wait(20)
                raise ConnectionAbortedError
            return "<response>OK</response>"
        return error(100002)


def response(inner: str) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><response>{inner}</response>'


def error(code: int) -> str:
    return f'<?xml version="1.0" encoding="UTF-8"?><error><code>{code}</code><message></message></error>'


if __name__ == "__main__":
    modem = FakeModem(int(sys.argv[1]))
    modem.add("+447700900001", "Hello from the fake modem", "2026-01-01 10:00:00")
    modem.server.serve_forever()
