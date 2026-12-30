hilink-inbox
===

Keeps the SMS from a Huawei HiLink USB modem, which only stores a few hundred, and shows them as
conversations: on a web page, and in Telegram. Both can send, to any number.

- **Import:** every 15 seconds, from the modem's inbox and sent box. What was there before the first
  start is imported as history.
- **Cleaning up:** from 300 messages on the modem, the oldest are deleted from it down to 200, but only
  ones stored here exactly as they are there. An E3372 holds 500.
- **Sending:** the modem takes 612 characters at once, or 268 with emoji or other special ones. Longer
  texts are split between words, and curly quotes, long dashes and the like are made plain if that makes
  more fit. From 6 SMS it asks first. If a part fails, the rest isn't sent.
- **No doubles:** if the modem doesn't say how a message ended, it is marked "may not have been sent" and never sent again by
  itself. At most 30 messages an hour.
- **Telegram:** a private group with a topic per contact. Write in a topic to text that contact. In
  General: `/new <number> [name]`, `/send <number> <text>`, `/status`.

Tested with an E3372 (firmware 22.328). It uses
[huawei-lte-api](https://github.com/Salamek/huawei-lte-api), so other HiLink modems may work. A modem that
needs a login isn't supported.

NixOS
---

```nix
{
  inputs.hilink-inbox.url = "github:mingaleg/hilink-inbox";
  # in the host's modules:
  imports = [ hilink-inbox.nixosModules.default ];
  services.hilink-inbox.enable = true;
}
```

It listens on `127.0.0.1:8097`: put a web server with access control in front of it. On the first visit
you choose the password, so do that right away. Telegram is set up under Settings, with a bot of its own
from @BotFather.

Privacy
---

Messages, the bot's token and the password's hash are in `/var/lib/hilink-inbox/inbox.db`, which only the
service can read. Once Telegram is linked, every message, login codes included, is also stored there. The
bot obeys only the person who linked it, and only in that group. Neither the messages nor the numbers are
logged.

Once a message is deleted from the modem, that database has the only copy, so back it up.

Development
---

`nix flake check` runs the tests, against a fake modem and a fake Telegram, and a VM test.
