# Security policy

## What this project touches

- **Keys.** Every client has its own key. The core and the relay keep only the sha256 of each key
  (`TV_CLIENT_<NAME>=…|<sha256>`), so their settings files do not contain usable client keys. The read key for
  `/api/recent` is stored the same way. Keep the settings files with mode 600: they do contain the **bot tokens**.
- **Bot tokens** are used only in the path of the HTTPS request to the Bot API (`TG_API_BASE`, default
  `https://api.telegram.org`). Log lines and stored Telegram error texts mask anything that looks like a bot token.
  A custom `TG_API_BASE` receives the tokens, so use only a Bot API server you control or trust.
- **Network.** The core (9890) and the relay (9891) are plain HTTP servers without TLS. Keep the core on a private
  network or behind a reverse proxy; publish the relay only through a reverse proxy with TLS. Redis must be reachable
  only by the core (`--bind 127.0.0.1` in a shared pod, or a private container network; set `REDIS_PASSWORD` if
  others can reach it).
- **Input limits.** `/v1/send` bodies up to 64 KiB, webhook bodies up to 1 MiB, `text` up to 16000 characters,
  `reply_markup` only inline buttons up to 4000 bytes. Unknown keys get 401 before the body is parsed. The relay also
  limits every client to `TV_RATE_PER_MIN` requests a minute and its disk queue to `TV_SPOOL_MAX` files.
- **Message text.** `text` from `/v1/send` is passed to Telegram as HTML: clients are trusted to send valid Telegram
  HTML. Webhook adapters (Kuma, Grafana, Beszel) HTML-escape every value that comes from the source; links are
  accepted only with `http://` or `https://`. Footers are escaped.
- **`override` clients** may put any host name into the footer. Give `override` only to monitoring systems and
  collectors that report on behalf of other machines.
- **Webhook keys in `?token=`** (for systems that cannot set headers) can end up in reverse-proxy access logs. Use
  the `Authorization` header where possible and a separate client key for webhooks.
- **Stored data.** Redis keeps messages (text, labels, status) for `TV_TTL_SECONDS` (one day by default) and nothing
  longer; `/api/recent` (read key required) returns previews of up to 200 characters. The relay keeps queued requests,
  including the client key, as files with mode 600 in `/data/spool` (directory mode 700) for at most a day.
- **Container.** The image runs as uid 65534 (`nobody`) and has no PyPI dependencies; only the relay needs a writable
  `/data`.
- **`tv-send`** reads `/etc/telegram-visord.env` and the fallback file (`TV_FALLBACK_ENV`, default
  `/etc/container-notify.env`) **as text**, never sources or runs them. Its queue is
  `/var/lib/telegram-visord/spool` (mode 700, files 600). The fallback sends the host bot's token only to
  `https://api.telegram.org`.
- **`client/install.sh`** (root) installs `tv-send` to `/usr/local/sbin`, a systemd service and timer, creates the
  queue directory and sets `/etc/telegram-visord.env` to mode 600 if it exists. `uninstall` removes all of that except
  the key file.
- **`deploy.sh`** logs in over ssh as root by key (`BatchMode`), copies the four client files to
  `/root/telegram-visord-client` and runs `install.sh` there.
- **`tools/`** read the Grafana token only from `GRAFANA_TOKEN` and the read key only from stdin; the read key is sent
  to Grafana as `secureJsonData` and never printed.
- **The tests** use a fake Redis, a fake Telegram and local HTTP stubs. The optional live test
  (`TV_TEST_REDIS=host:port`) runs `FLUSHALL`: point it only at an empty test Redis.

## Reporting a vulnerability

Please use GitHub's private reporting: **Security → Report a vulnerability** on this repository.
Do not open a public issue for security problems. You can expect a first answer within a week.

## Supported versions

Only the latest release.
