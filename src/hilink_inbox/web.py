"""The page: conversations, sending, settings."""

from __future__ import annotations

import hashlib
import secrets
import time
from collections import defaultdict
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import urlencode, urlsplit

from fastapi import Depends, FastAPI, Form, HTTPException, Request
from fastapi.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from itsdangerous import BadSignature, URLSafeTimedSerializer

from .db import Db
from .telegram import Bot, BotError, Deliverer, Receiver, new_link_code, unlink
from .text import ASK_FROM, can_reply, cost, normalize, prepare, problem
from .worker import Worker

HERE = Path(__file__).parent
COOKIE = "hilink_inbox"
SIGNED_IN = 60 * 60 * 24 * 30
TRIES, PER = 5, 5 * 60  # wrong passwords, per address


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    return f"{salt.hex()}${hashlib.scrypt(password.encode(), salt=salt, n=2**14, r=8, p=1).hex()}"


def verify_password(password: str, stored: str) -> bool:
    salt, _, digest = stored.partition("$")
    given = hashlib.scrypt(password.encode(), salt=bytes.fromhex(salt), n=2**14, r=8, p=1).hex()
    return secrets.compare_digest(given, digest)


def local_path(url: str) -> str:
    return url if url.startswith("/") and not url.startswith(("//", "/\\")) else "/"


def go(path: str, **query: str) -> RedirectResponse:
    return RedirectResponse(path + ("?" + urlencode(query) if query else ""), status_code=303)


def create_app(db: Db, worker: Worker, bot: Bot, background: bool = True) -> FastAPI:
    @asynccontextmanager
    async def lifespan(_: FastAPI):
        threads = [worker, Receiver(bot, worker), Deliverer(bot)]
        if background:
            for t in threads:
                t.start()
        yield
        if background:
            worker.stop()
            threads[1].stopping.set()  # type: ignore[union-attr]
            threads[2].stop()  # type: ignore[union-attr]
            worker.join(5)

    app = FastAPI(title="hilink-inbox", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.mount("/static", StaticFiles(directory=HERE / "static"), name="static")
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    failures: dict[str, list[float]] = defaultdict(list)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Another site's page must not be able to send texts through a visitor.
        if request.method != "GET":
            origin = request.headers.get("origin")
            foreign = origin is not None and urlsplit(origin).netloc != request.headers.get("host")
            if foreign or request.headers.get("sec-fetch-site") in ("cross-site", "same-site"):
                return PlainTextResponse("This request came from another site.", status_code=403)
        response = await call_next(request)
        response.headers.setdefault("Cache-Control", "no-cache" if request.url.path.startswith("/static") else "no-store")
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["Referrer-Policy"] = "same-origin"
        return response

    # signing in

    def signer() -> URLSafeTimedSerializer:
        return URLSafeTimedSerializer(db.secret_key())

    def signed_in(request: Request) -> None:
        if not db.get("password"):
            raise HTTPException(418)
        try:
            signer().loads(request.cookies.get(COOKIE, ""), max_age=SIGNED_IN)
        except BadSignature:
            raise HTTPException(401) from None

    @app.exception_handler(401)
    async def unauthorized(request: Request, _):
        if request.url.path.endswith("/part"):
            return PlainTextResponse("signed out", status_code=401)
        return go("/login", next=request.url.path if request.method == "GET" else "/")

    @app.exception_handler(418)
    async def first_visit(*_):
        return go("/setup")

    def sign_in(path: str) -> Response:
        response = go(path)
        response.set_cookie(COOKIE, signer().dumps("ok"), max_age=SIGNED_IN, httponly=True, samesite="lax")
        return response

    def set_password(password: str, confirm: str) -> str | None:
        if len(password) < 8:
            return "Use at least 8 characters."
        if password != confirm:
            return "The two passwords are not the same."
        db.set("password", hash_password(password))
        db.set("secret_key", None)  # signs out everywhere
        return None

    def page(request: Request, name: str, status_code: int = 200, **context) -> HTMLResponse:
        return templates.TemplateResponse(request, name, context, status_code=status_code)

    @app.get("/setup")
    def setup_form(request: Request):
        return go("/login") if db.get("password") else page(request, "login.html", setup=True)

    @app.post("/setup")
    def setup(request: Request, password: str = Form(), confirm: str = Form()):
        if db.get("password"):
            return go("/login")
        if wrong := set_password(password, confirm):
            return page(request, "login.html", 400, setup=True, error=wrong)
        return sign_in("/settings")

    @app.get("/login")
    def login_form(request: Request, next: str = "/"):
        return page(request, "login.html", next=next) if db.get("password") else go("/setup")

    @app.post("/login")
    def login(request: Request, password: str = Form(), next: str = Form("/")):
        who = request.client.host if request.client else ""
        recent = failures[who] = [t for t in failures[who] if t > time.time() - PER]
        if len(recent) >= TRIES:
            return page(request, "login.html", 429, next=next, error="Too many tries. Wait five minutes.")
        if not verify_password(password, db.get("password") or "00$"):
            recent.append(time.time())
            return page(request, "login.html", 401, next=next, error="Wrong password.")
        failures.pop(who, None)
        return sign_in(local_path(next))

    @app.post("/logout")
    def logout():
        response = go("/login")
        response.delete_cookie(COOKIE)
        return response

    # conversations

    def conversations() -> list[dict]:
        rows = db.all(
            "SELECT c.id, c.phone, c.name, m.text, m.date, m.direction, m.state,"
            " (SELECT count(*) FROM messages WHERE contact_id = c.id AND read = 0) AS unread"
            " FROM contacts c JOIN messages m ON m.id ="
            " (SELECT id FROM messages WHERE contact_id = c.id ORDER BY date DESC, id DESC LIMIT 1)"
            " ORDER BY m.date DESC, m.id DESC"
        )
        return [dict(r) for r in rows]

    def common() -> dict:
        return {
            "conversations": conversations(),
            "modem": worker.status,
        }

    def to_confirm(text: str, confirmed: str) -> int | None:
        """How many SMS it is, if that is a lot and this is not the go-ahead for just that many."""
        n = cost(prepare(text))
        return n if n >= ASK_FROM and confirmed != str(n) else None

    @app.post("/count", dependencies=[Depends(signed_in)])
    def count(text: str = Form("")) -> PlainTextResponse:
        if not text.strip():
            return PlainTextResponse("")
        n = cost(prepare(text))
        return PlainTextResponse(problem(text) or f"{len(text)} characters, {n} SMS")

    def contact_or_404(contact_id: int):
        contact = db.one("SELECT * FROM contacts WHERE id = ?", contact_id)
        if not contact:
            raise HTTPException(404, "There is no such conversation.")
        return contact

    def thread(contact_id: int) -> dict:
        contact = contact_or_404(contact_id)
        with db.write() as c:
            c.execute("UPDATE messages SET read = 1 WHERE contact_id = ? AND read = 0", (contact_id,))
        messages = db.all("SELECT * FROM messages WHERE contact_id = ? ORDER BY date, id", contact_id)
        return {"contact": contact, "messages": messages, "can_reply": can_reply(contact["phone"])}

    @app.get("/", dependencies=[Depends(signed_in)])
    def home(request: Request):
        return page(request, "chat.html", contact=None, **common())

    @app.get("/new", dependencies=[Depends(signed_in)])
    def new_form(request: Request):
        return page(request, "chat.html", contact=None, new=True, **common())

    @app.post("/new", dependencies=[Depends(signed_in)])
    def new(request: Request, phone: str = Form(), text: str = Form(), confirmed: str = Form("")):
        text = text.replace("\r\n", "\n")
        number = normalize(phone, db.country_code)
        wrong = problem(text) if can_reply(number) else "That is not a phone number."
        if wrong:
            return page(request, "chat.html", 400, contact=None, new=True, error=wrong, phone=phone, text=text, **common())
        if n := to_confirm(text, confirmed):
            return page(request, "chat.html", contact=None, new=True, confirm=n, phone=phone, text=text, **common())
        contact = db.contact(number)["id"]
        db.queue(contact, text, "web")
        return go(f"/c/{contact}")

    # Changing parts of the page, fetched every few seconds.
    @app.get("/list/part", dependencies=[Depends(signed_in)])
    def list_part(request: Request, open: int = 0):
        return page(request, "_list.html", open=open, **common())

    @app.get("/c/{contact_id}/part", dependencies=[Depends(signed_in)])
    def thread_part(request: Request, contact_id: int):
        return page(request, "_thread.html", **thread(contact_id))

    @app.get("/c/{contact_id}", dependencies=[Depends(signed_in)])
    def conversation(request: Request, contact_id: int):
        return page(request, "chat.html", **thread(contact_id), **common())

    @app.post("/c/{contact_id}/send", dependencies=[Depends(signed_in)])
    def send(request: Request, contact_id: int, text: str = Form(""), confirmed: str = Form("")):
        contact = contact_or_404(contact_id)
        text = text.replace("\r\n", "\n")
        wrong = problem(text) if can_reply(contact["phone"]) else "This sender can't be answered."
        if wrong:
            return page(request, "chat.html", 400, error=wrong, text=text, **thread(contact_id), **common())
        if n := to_confirm(text, confirmed):
            return page(request, "chat.html", confirm=n, text=text, **thread(contact_id), **common())
        db.queue(contact_id, text, "web")
        return go(f"/c/{contact_id}")

    @app.post("/c/{contact_id}/name", dependencies=[Depends(signed_in)])
    def rename(contact_id: int, name: str = Form("")):
        contact_or_404(contact_id)
        with db.write() as c:
            c.execute("UPDATE contacts SET name = ? WHERE id = ?", (name.strip()[:100], contact_id))
        return go(f"/c/{contact_id}")

    # settings

    @app.get("/settings", dependencies=[Depends(signed_in)])
    def settings(request: Request, ok: str = "", error: str = ""):
        code = None
        if db.get("telegram_token") and not db.get("telegram_chat"):
            valid = db.get("link_code") and int(db.get("link_expires") or 0) > time.time() + 60
            code = db.get("link_code") if valid else new_link_code(db)
        return page(
            request, "settings.html", modem=worker.status, clean_at=worker.clean_at, code=code, ok=ok, error=error,
            total=(db.one("SELECT count(*) AS n FROM messages") or {"n": 0})["n"],
            waiting=(db.one("SELECT count(*) AS n FROM deliveries") or {"n": 0})["n"],
            telegram={k: db.get(f"telegram_{k}") for k in ("bot", "chat", "title", "error", "blocked")},
        )  # fmt: skip

    @app.post("/settings/token", dependencies=[Depends(signed_in)])
    def token(token: str = Form()):
        try:
            me = bot.call("getMe", token=token.strip())
        except BotError as e:
            return go("/settings", error=f"Telegram did not accept that token: {e}.")
        unlink(db)
        with db.write():
            db.set("telegram_token", token.strip())
            db.set("telegram_bot", me["username"])
            db.set("telegram_offset", None)
        return go("/settings", ok="The bot is set. Now link it to your group.")

    @app.post("/settings/unlink", dependencies=[Depends(signed_in)])
    def forget():
        unlink(db)
        db.set("telegram_token", None)
        return go("/settings", ok="Telegram is off.")

    @app.post("/settings/password", dependencies=[Depends(signed_in)])
    def password(old: str = Form(), password: str = Form(), confirm: str = Form()):
        if not verify_password(old, db.get("password") or "00$"):
            return go("/settings", error="The current password is wrong.")
        if wrong := set_password(password, confirm):
            return go("/settings", error=wrong)
        return sign_in("/settings?ok=The+password+is+changed.")

    return app
