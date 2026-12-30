import argparse
import logging
import os

import uvicorn

from .db import Db
from .modem import Modem
from .telegram import Bot
from .web import create_app
from .worker import Worker


def main() -> None:
    p = argparse.ArgumentParser(prog="hilink-inbox")
    p.add_argument("--modem", default="http://192.168.8.1/", help="the modem's address")
    p.add_argument("--data", default=".", help="directory for the database")
    p.add_argument("--host", default="127.0.0.1")
    p.add_argument("--port", type=int, default=8097)
    p.add_argument("--country-code", default="44", help="for numbers written with a leading 0")
    p.add_argument("--clean-at", type=int, default=300, help="delete old messages from the modem from this many")
    p.add_argument("--clean-to", type=int, default=200, help="and stop at this many")
    p.add_argument("--telegram-api", default="https://api.telegram.org")
    args = p.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    # These log addresses, and the Telegram ones contain the bot's token.
    for name in ("httpx", "httpcore"):
        logging.getLogger(name).setLevel(logging.WARNING)

    db = Db(os.path.join(args.data, "inbox.db"), args.country_code)
    worker = Worker(db, Modem(args.modem), clean_at=args.clean_at, clean_to=args.clean_to)
    app = create_app(db, worker, Bot(db, args.telegram_api))
    # No access log: it would keep a record of who is talked to.
    uvicorn.run(app, host=args.host, port=args.port, access_log=False)


if __name__ == "__main__":
    main()
