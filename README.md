<p align="center"><img src="docs/banner.png" alt="telegram-visord-notify" width="100%"></p>

<p align="center">
  <a href="https://github.com/play4cake/telegram-visord-notify/releases"><img src="https://img.shields.io/github/v/release/play4cake/telegram-visord-notify?style=flat-square&amp;color=7cc4ff&amp;labelColor=231b4a" alt="Release"></a>
  <a href="https://github.com/play4cake/telegram-visord-notify/actions/workflows/ci.yml"><img src="https://img.shields.io/github/actions/workflow/status/play4cake/telegram-visord-notify/ci.yml?branch=main&amp;label=CI&amp;style=flat-square&amp;labelColor=231b4a" alt="CI"></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/play4cake/telegram-visord-notify?style=flat-square&amp;color=a99be0&amp;labelColor=231b4a" alt="License: MIT"></a>
  <img src="docs/badges/telegram-gateway.svg" alt="Telegram alert gateway">
  <img src="docs/badges/redis.svg" alt="Redis queue">
  <img src="docs/badges/prometheus.svg" alt="Prometheus metrics">
  <img src="docs/badges/grafana.svg" alt="Grafana dashboard">
  <a href="https://github.com/play4cake/telegram-visord-notify/pkgs/container/telegram-visord-notify"><img src="docs/badges/container-image.svg" alt="Container image: Docker, Podman"></a>
</p>

<p align="center"><a href="#english">🇬🇧 English</a> · <a href="#russian">🇷🇺 Русский</a></p>

<a id="contents"></a>

## 📖 Contents · Содержание

| 🇬🇧 English | 🇷🇺 Русский |
| --- | --- |
| [📣 telegram-visord-notify](#english) | [📣 telegram-visord-notify](#russian) |
| [🧭 How it fits together](#en-overview) | [🧭 Как устроено](#ru-overview) |
| [🚀 1. Run the core](#en-run) | [🚀 1. Запуск ядра](#ru-run) |
| [🔑 2. Bots, clients and keys](#en-keys) | [🔑 2. Боты, клиенты и ключи](#ru-keys) |
| [📮 3. HTTP API](#en-api) | [📮 3. HTTP API](#ru-api) |
| [🪝 Webhooks: Uptime Kuma, Grafana, Beszel](#en-hooks) | [🪝 Вебхуки: Uptime Kuma, Grafana, Beszel](#ru-hooks) |
| [🔁 Relay](#en-relay) | [🔁 Ретранслятор](#ru-relay) |
| [💻 Client tv-send](#en-client) | [💻 Клиент tv-send](#ru-client) |
| [📊 Metrics and Grafana](#en-metrics) | [📊 Метрики и Grafana](#ru-metrics) |
| [🧾 All settings](#en-settings) | [🧾 Все настройки](#ru-settings) |
| [🗣️ Message language](#en-language) | [🔒 Безопасность](#ru-security) |
| [🔒 Security](#en-security) | [🧪 Тесты](#ru-tests) |
| [🧪 Tests](#en-tests) · [📄 License](#en-license) | [📄 Лицензия](#ru-license) |

<a id="english"></a>

# 📣 telegram-visord-notify

**One gateway for all your Telegram alerts.** Scripts, services and monitoring systems stop calling the Bot API
themselves and hand their messages to the gateway instead. The gateway:

- accepts messages over a small HTTP API: `POST /v1/send` with a per-client key;
- accepts **webhooks of Uptime Kuma, Grafana and Beszel** and turns them into tidy cards;
- keeps **one queue per bot in Redis**: nothing is lost while Telegram or the network is down, order is kept;
- respects the **Telegram rate limits** (one message every 3 s per bot, `retry_after` on 429);
- **suppresses duplicates** (the same text within 60 s, or your own `dedup` key) and turns a **storm** (more than
  5 messages a minute from one service) into one digest; critical alerts always go through on their own;
- **glues Kuma + Grafana** alerts about the same target into one card instead of two;
- picks the **bot by client** and adds a footer «service · host» to every message;
- has a **relay** for machines that cannot reach the core (home PCs behind NAT) with its own disk queue;
- comes with the **`tv-send` client**: a CLI with an outbox and a fallback straight to Telegram if the gateway is gone;
- exports **Prometheus metrics** and a table of recent alerts; generators for a Grafana dashboard and alert rules
  are in `tools/`.

Python 3.15, standard library only (its own small Redis client), one container image for the core and the relay.
The `tv-send` client needs Python 3.8+.

<a id="en-overview"></a>
## 🧭 How it fits together

```
 servers ──── tv-send / HTTP ──────────────────────────────┐
 Uptime Kuma, Grafana, Beszel ── webhooks ────────────────┤
                                                          ▼
 PCs behind NAT ── HTTPS ──► relay :9891 ── private net ─► core :9890 ◄──► Redis
                             (disk queue)                    │  one sender thread per bot
                                                             ▼
                                              Telegram (one chat, one or more bots)
                                              Prometheus /metrics → Grafana
```

<p align="center"><img src="docs/architecture.png" alt="How it works: servers, monitoring webhooks and PCs behind NAT send alerts to the core or through the relay; the core removes duplicates, keeps a queue per bot in Redis and sends to Telegram; Prometheus and Grafana read the metrics; dashed lines are the fallback paths" width="100%"></p>

- The **core** accepts, queues and sends. Only the core talks to Redis; Redis should not be reachable from outside.
- The **relay** is optional: put it on a host every client can reach, behind a TLS reverse proxy.
- If the gateway is unreachable, `tv-send` keeps the message in its own queue and, if you allow it, sends it
  directly with the host's own bot after `TV_FALLBACK_AFTER` seconds, marked «мимо визора» ("bypassed the gateway").
- Alerts about the gateway itself must not go through the gateway: see the alert rules in `tools/`.

<a id="en-run"></a>
## 🚀 1. Run the core

You need: Podman or Docker, a Telegram bot from [@BotFather](https://t.me/BotFather) that is a member of your
chat (or group with topics), and the chat id.

Build the image (the unit tests run during the build):

```bash
podman build -t localhost/telegram-visord-notify .
# or: docker build -t telegram-visord-notify -f Containerfile .
```

Or take the published image `ghcr.io/play4cake/telegram-visord-notify:<version>` (from 0.4.1 on). GitHub Actions
builds it from the release tag (the tests run in that build too) and signs its build provenance. Check it before
use and then put this name in place of `localhost/telegram-visord-notify` below:

```bash
podman pull ghcr.io/play4cake/telegram-visord-notify:0.5.0
gh attestation verify oci://ghcr.io/play4cake/telegram-visord-notify:0.5.0 -R play4cake/telegram-visord-notify
```

Copy `visord.env.example` to `visord.env` (mode 600) and fill it in (see [keys](#en-keys)). Then start Redis and the
core in one pod, so the core reaches Redis at `127.0.0.1`:

```bash
podman pod create --name visord -p 127.0.0.1:9890:9890
podman run -d --pod visord --name visord-redis -v visord-redis:/data docker.io/library/redis:8-alpine \
  redis-server --bind 127.0.0.1 --maxmemory 100mb --maxmemory-policy volatile-ttl --appendonly yes
podman run -d --pod visord --name visord-core --env-file visord.env localhost/telegram-visord-notify core
curl -s http://127.0.0.1:9890/healthz      # {"ok": true, "version": "0.5.0"}
```

With Docker compose the same looks like this (`REDIS_HOST=redis`):

```yaml
services:
  redis:
    image: docker.io/library/redis:8-alpine
    command: ["redis-server", "--maxmemory", "100mb", "--maxmemory-policy", "volatile-ttl", "--appendonly", "yes"]
    volumes: ["visord-redis:/data"]
    restart: unless-stopped
  core:
    build: {context: ., dockerfile: Containerfile}
    command: ["core"]
    env_file: visord.env
    environment: {REDIS_HOST: redis}
    ports: ["127.0.0.1:9890:9890"]
    depends_on: [redis]
    restart: unless-stopped
volumes:
  visord-redis:
```

- **Redis settings matter**: only message records have a TTL, so with `maxmemory-policy volatile-ttl` Redis evicts
  the messages closest to expiry first and never the queues. `--appendonly yes` keeps the queue over a restart.
- Publish port 9890 only where your clients are (a private network, a VPN, `127.0.0.1` + a reverse proxy).
  The core speaks plain HTTP.
- Commands of the image: `core`, `relay`, `healthcheck` (the image `HEALTHCHECK`), `check-config [core|relay]`,
  `send-test` (one test message from every bot through the running core's queue).

<p align="center"><img src="docs/terminal-core.png" alt="Terminal: check-config, the core log, healthz, a message through /v1/send, the same message again answered as a duplicate, send-test and metrics" width="90%"><br><sub>The core: settings check, start, API answers (the second identical message is a duplicate), a test from every bot, metrics. Example data.</sub></p>

<a id="en-keys"></a>
## 🔑 2. Bots, clients and keys

- **Bots**: `TV_BOT_<NAME>=<token>`. All bots write to `TV_CHAT_ID`; a bot can have its own chat in
  `TV_BOT_<NAME>_CHAT`. Several bots are useful to split the Telegram rate limit, e.g. one bot for servers and
  one for PCs.
- **Clients**: every machine or service gets its own key. The core stores only the **sha256** of the key:
  `TV_CLIENT_<NAME>=<bot>|<label>|<sha256>[|override]`.
  - `<bot>` is the bot that sends this client's messages;
  - `<label>` is the host name in the footer «service · label»;
  - `override` lets the client name another host in a message (field `host`): for a monitoring system or a
    collector that reports on behalf of other machines. Without it `host` is ignored.

Make a key and its sha256:

```bash
key=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf %s "$key" | sha256sum | cut -d' ' -f1     # -> into TV_CLIENT_<NAME>
```

The key itself goes only to the client (`TV_TOKEN` of `tv-send`, a webhook header). The read key for
`/api/recent` is made the same way (`TV_READ_TOKEN_SHA256`). Check the file with
`podman run --rm --env-file visord.env localhost/telegram-visord-notify check-config core`.

<a id="en-api"></a>
## 📮 3. HTTP API

`POST /v1/send` with the header `Authorization: Bearer <client key>`, body up to 64 KiB:

```json
{"service": "backup", "text": "<b>Backup failed</b>\nexit code 2", "level": "crit",
 "silent": false, "dedup": "backup-db", "dedup_ttl": 600, "topic": "INFRA", "host": "server2",
 "ts": 1766800000.0, "reply_markup": {"inline_keyboard": [[{"text": "Logs", "url": "https://example.com/logs"}]]}}
```

| Field | Meaning |
| --- | --- |
| `service` | **required**, 1..64 characters. May carry a version: `backup 1.5.0`. The footer shows the full name; metrics, storm and duplicate keys use the name without the version. |
| `text` | **required**, Telegram HTML, up to 16000 characters (longer than 4096 after the footer → sent as plain text, cut) |
| `level` | `crit`, `warn` (default) or `info` |
| `silent` | no sound; default `true` for `info`, `false` otherwise |
| `dedup`, `dedup_ttl` | your duplicate key: a second message with the same key within `dedup_ttl` seconds (default 600) is not sent |
| `topic` | `INFRA SECURITY HARDWARE GITHUB NEXTCLOUD JOBS`; default by service name, unknown → `INFRA`. Works only with `TV_TOPIC_<TOPIC>` set (forum topics), otherwise General |
| `host` | label in the footer, only for clients with `override` |
| `ts` | time of the event (unix); if the message arrives 5+ minutes later, the footer says «⏳ задержано на N мин» (delayed by N min) |
| `reply_markup` | inline buttons only (`url` or `callback_data`), up to 4000 bytes |

| Answer | When |
| --- | --- |
| 202 `{"id"}` | queued |
| 202 `{"digest": true}` | deferred to a storm digest |
| 202 `{"spooled": true}` | the relay kept it in its queue (core unreachable) |
| 200 `{"duplicate": true}` | duplicate, suppressed |
| 400 / 413 | bad request, do not retry |
| 401 | unknown key |
| 429 | relay: more than `TV_RATE_PER_MIN` per minute from this client |
| 503 | Redis unavailable, retry later |

Other endpoints: `GET /healthz` (200 if Redis answers), `GET /metrics` (Prometheus),
`GET /api/recent?limit=50` (latest alerts as JSON, header `Authorization: Bearer <read key>`).

Telegram errors: 429 waits as long as Telegram asks; 401/403/404 and «chat not found» keep the message waiting until
the bot is fixed; other 400 and 413 drop the message; unparsable HTML is resent once as plain text; a deleted topic
falls back to General.

<a id="en-hooks"></a>
## 🪝 Webhooks: Uptime Kuma, Grafana, Beszel

`POST /v1/hook/<kuma|grafana|beszel>` takes the system's own JSON (up to 1 MiB) and turns it into a card; from there
on it is the same path as `/v1/send`. The client key goes in `Authorization: Bearer <key>` or, for systems that
cannot set headers, in `?token=<key>`. `?silent=1` / `?silent=0` overrides the sound (by default cards are loud,
recoveries included). Use a client with `override` so that the footer shows the host from the alert (Grafana: label
`host`, or label `source` mapped through `TV_GRAFANA_HOSTS`; Beszel: the system name).

| Source | Setup | Levels |
| --- | --- | --- |
| `kuma` | Uptime Kuma 2.x → notification **Webhook**, Post URL `http://<core>:9890/v1/hook/kuma`, Request Body `application/json`, Additional Headers `{"Authorization": "Bearer <key>"}` | Down → crit, Up → info |
| `grafana` | contact point **Webhook**, URL `http://<core>:9890/v1/hook/grafana`, Authorization header: scheme `Bearer`, credentials = key | firing → by label `severity` (no label → crit), resolved → info; `severity=info` is news, not an outage: «🔵 <annotation `title` or alertname>», silent, not glued |
| `beszel` | notification URL `generic://<core>:9890/v1/hook/beszel?template=json&token=<key>&disabletls=yes` | down / SMART failed / N systems down → crit, above threshold → warn, up / below → info |

All text that comes from the source is HTML-escaped. Times in the cards use `TV_HOOK_TZ` (default `+00:00`).

**One card per target (glue).** If Uptime Kuma and Grafana report the same target, the second card is not sent on its
own: it is appended to the first as a line «➕ Grafana подтверждает · HH:MM:SS» ("Grafana confirms").

- The target is the Kuma monitor name and, on the Grafana side, the label `kuma_name` common to the whole alert
  group. Names are compared ignoring case and extra spaces. No name, no glue.
- Only the same state and level are glued: down with down (both crit), up with up (both info). A new state of the
  target closes the window of the old one.
- The window is `TV_GLUE_WINDOW` (1800 s by default, `0` turns it off), counted from the first card.
- If the first card is still queued, the line goes out with it; if it was sent, the gateway edits it
  (`editMessageText`, same bot, same rate limit).
- An edit makes no sound, so if the first card was silent and the second one is a loud crit, the second is sent on
  its own. If the edit fails (Telegram error, over 4096 characters, first card dropped or older than 47 h), the
  second card is sent on its own too.
- `/v1/send` is never glued, only webhooks.

<p align="center"><img src="docs/cards-webhooks.png" alt="Telegram chat: a Kuma «service down» card with the line «Grafana confirms», the «service restored» card with the downtime, and a Beszel card about CPU usage" width="75%"><br><sub>Webhook cards: down and restored from Uptime Kuma, each with the glued Grafana line, and a Beszel threshold (the texts are in Russian, see <a href="#en-language">Message language</a>).</sub></p>

<a id="en-relay"></a>
## 🔁 Relay

The relay is the entry point for machines that cannot reach the core: it sits on a host that everybody can reach and
forwards to the core over a private network. Copy `relay.env.example` to `relay.env` and start it from the same image:

```bash
podman run -d --name visord-relay -p 127.0.0.1:9891:9891 --env-file relay.env \
  -v visord-relay:/data:U localhost/telegram-visord-notify relay
```

- Publish it through a reverse proxy with TLS (Caddy, nginx), for example as `https://alerts.example.com`; the relay
  itself speaks plain HTTP. Only `/v1/send` is accepted, `/healthz` and `/metrics` are for you.
- It lets only known keys through (the same `TV_CLIENT_*` lines as in the core, sha256 only), at most
  `TV_RATE_PER_MIN` requests per minute per client, and forwards each request with the client's own key.
- Core unreachable → the message is kept in `/data/spool` (writable by uid 65534; `:U` does that for Podman) and
  sent in order later. The queue holds at most `TV_SPOOL_MAX` messages for at most a day.
- If the core has been unreachable (or the queue stuck) for `TV_DOWN_ALERT_AFTER` seconds, the relay writes **once**
  directly to Telegram with `TG_BOT_TOKEN` / `TG_CHAT_ID`, and once more when the queue is delivered.

<a id="en-client"></a>
## 💻 Client tv-send

`client/tv-send` is a CLI for shell scripts, cron jobs and systemd units. Install it on a machine as root:

```bash
sudo bash client/install.sh install      # tv-send -> /usr/local/sbin, timer telegram-visord-flush
./deploy.sh root@server1 root@pc1 install # or over ssh to several machines
```

Settings: `/etc/telegram-visord.env` (root:root 600):

```
TV_URL=http://192.0.2.10:9890        # the core, or the relay: https://alerts.example.com
TV_TOKEN=<this machine's key>
TV_FALLBACK_AFTER=600                # 0 = never bypass the gateway, only wait
```

```bash
echo "<b>Disk sda</b>: 3 reallocated sectors" | tv-send -s smart-check -l warn
tv-send -s backup -l crit -t "backup failed" -d backup-db
tv-send --status        # gateway, queue, fallback
tv-send --test          # a test message through the gateway
```

- Options: `-l crit|warn|info`, `-q`/`--loud` (sound), `-d KEY` + `--dedup-ttl`, `-H HOST` (override clients),
  `-T TOPIC`, `--markup JSON` (inline buttons). Exit codes: `0` sent or queued, `1` no settings, `2` bad request
  or the gateway rejected the key.
- Gateway unreachable → the message waits in `/var/lib/telegram-visord/spool` (at most 200, one day). The timer
  `telegram-visord-flush` sends the queue once a minute, in order.
- **Fallback**: with `TV_FALLBACK_AFTER` > 0, a message that has waited that long is sent directly to Telegram with
  the host's own bot from `TV_FALLBACK_ENV` (default `/etc/container-notify.env`: `TG_BOT_TOKEN`, `TG_CHAT_ID`,
  `HOST_LABEL`), marked «⚠️ мимо визора». A key the gateway rejects (401/403) is never queued: the message goes
  through the fallback right away, if there is one.

<p align="center"><img src="docs/terminal-client.svg" alt="Animated terminal: install tv-send, a test, a message while the gateway is unreachable goes to the queue, status, flush, the queue is empty again" width="90%"><br><sub><code>tv-send</code>: install, a message while the network is down, the queue and its delivery. A still frame: <a href="docs/terminal-client.png">terminal-client.png</a>.</sub></p>

<p align="center"><img src="docs/cards-outage.png" alt="Telegram chat: a message delayed by 12 minutes, a storm digest, the relay warning that the core is unreachable, a message sent around the gateway, and the core is back" width="75%"><br><sub>What the chat shows in bad times: a delayed message, a storm digest, the relay warning, a message around the gateway, the core is back (service texts are in Russian).</sub></p>

<a id="en-metrics"></a>
## 📊 Metrics and Grafana

`/metrics` of the core: `tv_received_total`, `tv_sent_total`, `tv_dropped_total`, `tv_duplicates_total`,
`tv_rejected_total`, `tv_storm_deferred_total`, `tv_storm_digests_total`, `tv_telegram_responses_total{code}`,
`tv_hooks_total{source,code}`, `tv_glued_total`, `tv_glue_separate_total{reason}`, `tv_delivery_seconds` (histogram),
`tv_queue_depth`, `tv_oldest_pending_seconds`, `tv_bot_state`, `tv_client_last_seen_timestamp_seconds`, Redis memory.
The relay: `tv_relay_requests_total`, `tv_relay_forwarded_total`, `tv_relay_spool_depth`,
`tv_relay_spool_oldest_seconds`, `tv_relay_core_up`. Scrape them as jobs `telegram-visord` and `telegram-visord-relay`.

`tools/` has two generators (standard library, `GRAFANA_URL` + `GRAFANA_TOKEN` in the environment, `--print` works
without Grafana):

```bash
python3 tools/grafana-dashboard.py --prom-uid <prometheus uid> --folder Monitoring
printf %s "<read key>" | python3 tools/grafana-dashboard.py --datasource --core-url http://192.0.2.10:9890
python3 tools/grafana-alert-rules.py --prom-uid <prometheus uid> --folder-uid <folder uid> [--no-relay]
```

- The dashboard «Telegram Alerting»: state of the core and the relay, flow by client/service/level/bot, Telegram
  answers, delivery time, queues, and a table of recent alerts (Infinity plugin, `/api/recent` with the read key).
- The alert rules (core down, queue stuck, bot broken, relay down, relay queue stuck, Redis near its limit) carry
  the label `visord_bypass="1"`: route that label to a contact point that writes to Telegram **directly**,
  above the route to the gateway. Otherwise a broken gateway would look like silence.

<p align="center"><img src="docs/dashboard-flow.png" alt="Grafana dashboard Telegram Alerting: state of the core and the relay, sent, dropped, merged, queued, and the alert flow by client, service, severity and bot" width="100%"><br><sub>Top of the dashboard: the state now and the alert flow.</sub></p>

<p align="center"><img src="docs/dashboard-delivery.png" alt="Grafana dashboard Telegram Alerting: Telegram answers by code, delivery time, queues, merged messages, when each client last wrote and the table of recent alerts" width="100%"><br><sub>Delivery, queues, clients and recent alerts. Illustrations with example data, not screenshots.</sub></p>

<a id="en-settings"></a>
## 🧾 All settings

Core (`core`):

| Variable | Default | Meaning |
| --- | --- | --- |
| `TV_CHAT_ID` | — | chat for all bots (`-100…`) |
| `TV_BOT_<NAME>` | — | bot token; at least one |
| `TV_BOT_<NAME>_CHAT` | `TV_CHAT_ID` | this bot's own chat |
| `TV_CLIENT_<NAME>` | — | `<bot>\|<label>\|<sha256>[\|override]`; at least one |
| `TV_READ_TOKEN_SHA256` | off | sha256 of the read key for `/api/recent` |
| `TV_TOPIC_<TOPIC>` | — | `message_thread_id` of a forum topic (`INFRA SECURITY HARDWARE GITHUB NEXTCLOUD JOBS`) |
| `REDIS_HOST` / `REDIS_PORT` / `REDIS_PASSWORD` | `127.0.0.1` / `6379` / — | Redis |
| `STATUS_PORT` | `9890` | HTTP port |
| `TV_MIN_INTERVAL` | `3` | seconds between two messages of one bot |
| `TV_DUP_WINDOW` | `60` | exact duplicates (client + service + text) within this many seconds are dropped; `0` off |
| `TV_STORM_LIMIT` / `TV_STORM_WINDOW` | `5` / `60` | more than N non-critical messages from a service within the window → one digest; `0` off |
| `TV_GLUE_WINDOW` | `1800` | Kuma + Grafana glue window, s; `0` off |
| `TV_HOOK_TZ` | `+00:00` | offset of the times in webhook cards |
| `TV_GRAFANA_HOSTS` | — | `source=label,...`: Grafana label `source` → host in the footer |
| `TV_TTL_SECONDS` | `86400` | how long messages live in Redis |
| `TV_HISTORY_MAX` | `5000` | length of the `/api/recent` history |
| `TV_BROKEN_PAUSE` | `300` | pause before retrying a broken bot, s |
| `TG_API_BASE` | `https://api.telegram.org` | Bot API address |

Relay (`relay`): `TV_CORE_URL` (**required**, e.g. `http://192.0.2.10:9890`), `TV_CLIENT_<NAME>` (as in the core),
`STATUS_PORT` (`9891`), `TV_SPOOL_DIR` (`/data/spool`), `TV_SPOOL_MAX` (`1000`), `TV_TTL_SECONDS` (`86400`),
`TV_RATE_PER_MIN` (`120`), `TV_DOWN_ALERT_AFTER` (`600`), `TG_BOT_TOKEN` / `TG_CHAT_ID` (fallback bot, optional),
`HOST_LABEL` (`relay`, footer of the fallback messages), `TG_API_BASE`.

Client (`tv-send`): `/etc/telegram-visord.env` with `TV_URL`, `TV_TOKEN`, `TV_FALLBACK_AFTER` (`0`); the environment
variables `TV_CONF`, `TV_SPOOL`, `TV_FALLBACK_ENV` change the file paths.

<a id="en-language"></a>
## 🗣️ Message language

The texts the gateway itself writes to Telegram are **in Russian**; there is no language setting. Your own `text`
is sent as is. What you will see:

| Text | Meaning |
| --- | --- |
| 🔴 СЕРВИС НЕДОСТУПЕН / 🟢 СЕРВИС ВОССТАНОВЛЕН | service down / restored (Kuma, Grafana cards) |
| 🔵 … / ☑️ Закрыто: … | Grafana news with `severity=info` / closed |
| ⏱ С … / ✅ Восстановлено в … / ⏳ Простой: … | since … / restored at … / downtime: … |
| Связь с X потеряна / восстановлена | connection to X lost / restored (Beszel) |
| ➕ Grafana подтверждает · 12:34:56 | Grafana confirms (glued line) |
| 🌀 Шторм: ещё N сообщ. от X за ~60 с | storm: N more messages from X in ~60 s (digest) |
| ⏳ задержано на N мин | delayed by N min |
| мимо визора | bypassed the gateway (fallback path) |

Logs, API errors and the CLI are in English.

<a id="en-security"></a>
## 🔒 Security

- Client keys are stored only as sha256; every client has its own key and its own label, so a leaked key can be
  replaced without touching the others. Bot tokens live only in the core's (and the fallback) settings and are
  masked in logs.
- The core and the relay speak plain HTTP: keep the core on a private network and put the relay behind TLS.
  A webhook key in `?token=` can end up in proxy access logs: use the header where the system supports it.
- `text` is Telegram HTML from trusted clients; webhook adapters escape everything that comes from the source.
- Details: [SECURITY.md](SECURITY.md).

<a id="en-tests"></a>
## 🧪 Tests

```bash
python3 -m unittest discover -s tests              # fake Redis and Telegram, no network
TV_TEST_REDIS=127.0.0.1:6379 python3 -m unittest tests.test_redis_live   # + a real, EMPTY test Redis
```

The live test runs `FLUSHALL`: never point it at a Redis with data. It also expects `maxmemory 100mb` and
`maxmemory-policy volatile-ttl`. CI runs all tests on Python 3.15 with a Redis service, the `tv-send` tests on
Python 3.8, ShellCheck and an image build.

<a id="en-license"></a>
## 📄 License

[MIT](LICENSE).

---

<a id="russian"></a>

# 📣 telegram-visord-notify

**Один шлюз для всех Telegram-алертов.** Скрипты, службы и системы мониторинга больше не ходят в Bot API сами,
а отдают сообщения шлюзу («визору»). Визор:

- принимает сообщения по простому HTTP API: `POST /v1/send` с ключом клиента;
- принимает **вебхуки Uptime Kuma, Grafana и Beszel** и превращает их в аккуратные карточки;
- держит **очередь на каждого бота в Redis**: пока Telegram или сеть лежат, ничего не теряется, порядок сохраняется;
- соблюдает **лимиты Telegram** (одно сообщение в 3 с на бота, `retry_after` при 429);
- **склеивает дубли** (тот же текст за 60 с или ваш ключ `dedup`) и сводит **шторм** (больше 5 сообщений в минуту от
  одной службы) в одну сводку; аварии (crit) всегда идут отдельно;
- **склеивает алерты Kuma и Grafana** об одной цели в одну карточку;
- выбирает **бота по клиенту** и ставит под каждым сообщением подпись «служба · хост»;
- умеет работать через **ретранслятор** для машин, которые не достают до ядра (домашние ПК за NAT), со своей очередью на диске;
- поставляется с **клиентом `tv-send`**: консольная команда с очередью и запасным путём напрямую в Telegram;
- отдаёт **метрики Prometheus** и таблицу последних алертов; генераторы дашборда и правил Grafana лежат в `tools/`.

Python 3.15, только стандартная библиотека (свой маленький клиент Redis), один образ для ядра и ретранслятора.
Клиенту `tv-send` хватает Python 3.8+.

<a id="ru-overview"></a>
## 🧭 Как устроено

```
 серверы ──── tv-send / HTTP ─────────────────────────────┐
 Uptime Kuma, Grafana, Beszel ── вебхуки ─────────────────┤
                                                          ▼
 ПК за NAT ── HTTPS ──► ретранслятор :9891 ── частная сеть ─► ядро :9890 ◄──► Redis
                        (очередь на диске)                     │  один поток-отправитель на бота
                                                               ▼
                                              Telegram (один чат, один или несколько ботов)
                                              Prometheus /metrics → Grafana
```

<p align="center"><img src="docs/architecture.png" alt="Как устроено: серверы, вебхуки мониторинга и ПК за NAT отдают алерты ядру или через ретранслятор; ядро убирает дубли, держит в Redis очередь на каждого бота и шлёт в Telegram; Prometheus и Grafana читают метрики; пунктир — запасные пути" width="100%"><br><sub>Схема (подписи на английском)</sub></p>

- **Ядро** принимает, ставит в очередь и отправляет. С Redis работает только ядро; снаружи Redis быть виден не должен.
- **Ретранслятор** не обязателен: его ставят на хост, до которого достают все клиенты, за обратный прокси с TLS.
- Если визор недоступен, `tv-send` держит сообщение в своей очереди и, если разрешено, через `TV_FALLBACK_AFTER`
  секунд шлёт его напрямую ботом хоста с пометкой «мимо визора».
- Алерты о самом визоре не должны идти через визор: см. правила в `tools/`.

<a id="ru-run"></a>
## 🚀 1. Запуск ядра

Нужны Podman или Docker, бот от [@BotFather](https://t.me/BotFather), добавленный в ваш чат (или группу с темами),
и id чата.

Сборка образа (юнит-тесты гоняются при сборке):

```bash
podman build -t localhost/telegram-visord-notify .
# или: docker build -t telegram-visord-notify -f Containerfile .
```

Или возьмите готовый образ `ghcr.io/play4cake/telegram-visord-notify:<версия>` (начиная с 0.4.1). Его собирает
GitHub Actions из тега релиза (тесты гоняются и там) и подписывает запись о сборке. Проверьте подпись перед
запуском и подставьте это имя вместо `localhost/telegram-visord-notify` в командах ниже:

```bash
podman pull ghcr.io/play4cake/telegram-visord-notify:0.5.0
gh attestation verify oci://ghcr.io/play4cake/telegram-visord-notify:0.5.0 -R play4cake/telegram-visord-notify
```

Скопируйте `visord.env.example` в `visord.env` (права 600) и заполните (см. [ключи](#ru-keys)). Затем запустите
Redis и ядро в одном поде, чтобы ядро видело Redis на `127.0.0.1`:

```bash
podman pod create --name visord -p 127.0.0.1:9890:9890
podman run -d --pod visord --name visord-redis -v visord-redis:/data docker.io/library/redis:8-alpine \
  redis-server --bind 127.0.0.1 --maxmemory 100mb --maxmemory-policy volatile-ttl --appendonly yes
podman run -d --pod visord --name visord-core --env-file visord.env localhost/telegram-visord-notify core
curl -s http://127.0.0.1:9890/healthz      # {"ok": true, "version": "0.5.0"}
```

Вариант для Docker compose — в [английской части](#en-run) (там `REDIS_HOST=redis`).

- **Настройки Redis важны**: TTL есть только у записей сообщений, поэтому при `maxmemory-policy volatile-ttl` Redis
  вытесняет сначала те, что и так скоро истекут, и никогда — очереди. `--appendonly yes` сохраняет очередь при перезапуске.
- Порт 9890 открывайте только туда, где клиенты (частная сеть, VPN, `127.0.0.1` + обратный прокси). Ядро говорит по
  обычному HTTP.
- Команды образа: `core`, `relay`, `healthcheck` (`HEALTHCHECK` образа), `check-config [core|relay]`, `send-test`
  (по одному проверочному сообщению каждым ботом через очередь работающего ядра).

<p align="center"><img src="docs/terminal-core.png" alt="Терминал: check-config, журнал ядра, healthz, сообщение через /v1/send, такое же ещё раз — ответ «дубль», send-test и метрики" width="90%"><br><sub>Ядро: проверка настроек, запуск, ответы API (второе такое же сообщение — дубль), проверка каждым ботом, метрики. Данные вымышленные.</sub></p>

<a id="ru-keys"></a>
## 🔑 2. Боты, клиенты и ключи

- **Боты**: `TV_BOT_<ИМЯ>=<токен>`. Все боты пишут в `TV_CHAT_ID`; свой чат боту — `TV_BOT_<ИМЯ>_CHAT`. Несколько
  ботов делят лимит Telegram, например один бот для серверов и один для ПК.
- **Клиенты**: у каждой машины или службы свой ключ. Ядро хранит только **sha256** ключа:
  `TV_CLIENT_<ИМЯ>=<бот>|<подпись>|<sha256>[|override]`.
  - `<бот>` — какой бот шлёт сообщения клиента;
  - `<подпись>` — имя хоста в подписи «служба · подпись»;
  - `override` разрешает клиенту указать в сообщении другой хост (поле `host`): для мониторинга или сборщика,
    который пишет от имени других машин. Без него `host` не учитывается.

Ключ и его sha256:

```bash
key=$(python3 -c 'import secrets; print(secrets.token_urlsafe(32))')
printf %s "$key" | sha256sum | cut -d' ' -f1     # -> в TV_CLIENT_<ИМЯ>
```

Сам ключ получает только клиент (`TV_TOKEN` у `tv-send`, заголовок вебхука). Ключ чтения для `/api/recent` делается
так же (`TV_READ_TOKEN_SHA256`). Проверить файл:
`podman run --rm --env-file visord.env localhost/telegram-visord-notify check-config core`.

<a id="ru-api"></a>
## 📮 3. HTTP API

`POST /v1/send` с заголовком `Authorization: Bearer <ключ клиента>`, тело до 64 КиБ. Пример тела и полный разбор
полей — в [английской части](#en-api). Коротко:

- обязательны только `service` (1..64 символа, можно с версией: «backup 1.5.0» — в подписи целиком, в метриках, шторме
  и дублях — без версии) и `text` (HTML Telegram, до 16000 символов);
- `level`: `crit`, `warn` (по умолчанию), `info`; `silent` по умолчанию `true` только для `info`;
- `dedup` + `dedup_ttl` (600 с) — свой ключ склейки; `topic` — тема форума (работает только с `TV_TOPIC_<ТЕМА>`);
- `host` — подпись от имени другого хоста, только у клиента с `override`;
- `ts` — время события; если сообщение пришло на 5+ минут позже, в подписи будет «⏳ задержано на N мин»;
- `reply_markup` — только inline-кнопки (`url` или `callback_data`), до 4000 байт.

Ответы: 202 `{"id"}` — в очереди; 202 `{"digest": true}` — в сводку шторма; 202 `{"spooled": true}` — ретранслятор
положил в свою очередь; 200 `{"duplicate": true}` — дубль; 400/413 — ошибка в запросе, повторять бесполезно; 401 —
неверный ключ; 429 — ретранслятор: больше `TV_RATE_PER_MIN` в минуту; 503 — Redis недоступен, повторить позже.

Остальное: `GET /healthz`, `GET /metrics`, `GET /api/recent?limit=50` (ключ чтения в `Authorization: Bearer`).

Ошибки Telegram: при 429 визор ждёт, сколько просит Telegram; 401/403/404 и «chat not found» — сообщение ждёт, пока
бота не починят; прочие 400 и 413 — выбрасывается; неразобранный HTML — один повтор простым текстом; удалённая
тема — повтор в General.

<a id="ru-hooks"></a>
## 🪝 Вебхуки: Uptime Kuma, Grafana, Beszel

`POST /v1/hook/<kuma|grafana|beszel>` принимает JSON самой системы (до 1 МиБ) и делает из него карточку, дальше всё
как у `/v1/send`. Ключ клиента — в `Authorization: Bearer <ключ>` или, если система не умеет заголовки, в
`?token=<ключ>`. `?silent=1` / `?silent=0` задаёт звук (по умолчанию карточки со звуком, восстановления тоже).
Клиенту нужен `override`, чтобы в подписи был хост из алерта (Grafana — метка `host` или метка `source` через
`TV_GRAFANA_HOSTS`; Beszel — имя системы). Настройка каждой системы — в [таблице английской части](#en-hooks).

**Одна карточка на цель (склейка).** Если Uptime Kuma и Grafana сообщают об одной цели, вторая карточка не приходит
отдельно, а дописывается в первую строкой «➕ Grafana подтверждает · ЧЧ:ММ:СС».

- Цель — имя монитора Kuma и метка `kuma_name`, общая для всей группы алертов Grafana. Регистр и лишние пробелы не
  важны. Нет имени — нет склейки.
- Склеиваются только одинаковые состояние и уровень: down к down (оба crit), up к up (оба info). Новое состояние
  цели закрывает окно старого.
- Окно — `TV_GLUE_WINDOW` (по умолчанию 1800 с, `0` — выключено), отсчёт от первой карточки.
- Первая ещё в очереди — строка уходит вместе с ней; уже отправлена — правка `editMessageText` тем же ботом.
- Правка не звенит: если первая была без звука, а вторая — авария со звуком, вторая приходит отдельно. Не вышла
  правка (ошибка Telegram, больше 4096 символов, первую выбросили или ей больше 47 ч) — тоже отдельно.
- `/v1/send` не склеивается, только вебхуки.

<p align="center"><img src="docs/cards-webhooks.png" alt="Чат Telegram: карточка Kuma «Сервис недоступен» со строкой «Grafana подтверждает», карточка «Сервис восстановлен» с простоем и карточка Beszel о загрузке процессора" width="75%"><br><sub>Карточки вебхуков: падение и восстановление от Uptime Kuma, в каждой — приклеенная строка Grafana, и порог Beszel.</sub></p>

<a id="ru-relay"></a>
## 🔁 Ретранслятор

Вход для машин, которые не достают до ядра: стоит на хосте, доступном всем, и пересылает в ядро по частной сети.
Скопируйте `relay.env.example` в `relay.env` и запустите тот же образ:

```bash
podman run -d --name visord-relay -p 127.0.0.1:9891:9891 --env-file relay.env \
  -v visord-relay:/data:U localhost/telegram-visord-notify relay
```

- Наружу — только через обратный прокси с TLS (Caddy, nginx), например `https://alerts.example.com`; сам ретранслятор
  говорит по HTTP. Принимается только `/v1/send`, `/healthz` и `/metrics` — для вас.
- Пропускает только известные ключи (те же строки `TV_CLIENT_*`, что у ядра), не больше `TV_RATE_PER_MIN` запросов в
  минуту на клиента, и пересылает запрос с ключом самого клиента.
- Ядро недоступно — сообщение ждёт в `/data/spool` (запись для uid 65534; в Podman это делает `:U`) и уходит по порядку.
  В очереди не больше `TV_SPOOL_MAX` сообщений и не дольше суток.
- Если ядро недоступно (или очередь не уходит) дольше `TV_DOWN_ALERT_AFTER` секунд, ретранслятор **один раз** пишет в
  Telegram напрямую ботом `TG_BOT_TOKEN` / `TG_CHAT_ID`, и ещё раз — когда очередь досылана.

<a id="ru-client"></a>
## 💻 Клиент tv-send

`client/tv-send` — команда для скриптов, cron и юнитов systemd. Установка на машину (root):

```bash
sudo bash client/install.sh install      # tv-send -> /usr/local/sbin, таймер telegram-visord-flush
./deploy.sh root@server1 root@pc1 install # или по ssh сразу на несколько машин
```

Настройки — `/etc/telegram-visord.env` (root:root 600): `TV_URL` (ядро или ретранслятор), `TV_TOKEN` (ключ машины),
`TV_FALLBACK_AFTER` (секунды до запасного пути, `0` — только ждать).

```bash
echo "<b>Диск sda</b>: 3 переназначенных сектора" | tv-send -s smart-check -l warn
tv-send --status        # визор, очередь, запасной путь
tv-send --test          # проверочное сообщение через визор
```

- Визор недоступен — сообщение ждёт в `/var/lib/telegram-visord/spool` (до 200 штук, сутки); таймер
  `telegram-visord-flush` досылает очередь раз в минуту по порядку.
- **Запасной путь**: при `TV_FALLBACK_AFTER` > 0 сообщение, ждущее дольше, уходит напрямую ботом хоста из
  `TV_FALLBACK_ENV` (по умолчанию `/etc/container-notify.env`: `TG_BOT_TOKEN`, `TG_CHAT_ID`, `HOST_LABEL`) с пометкой
  «⚠️ мимо визора». Ключ, который визор не принял (401/403), в очередь не кладётся: сообщение сразу идёт запасным путём,
  если он есть.
- Коды выхода: `0` — отправлено или в очереди, `1` — нет настроек, `2` — ошибка в запросе или ключ не принят.

<p align="center"><img src="docs/terminal-client.svg" alt="Анимированный терминал: установка tv-send, проверка, сообщение при недоступном визоре уходит в очередь, status, flush, очередь снова пуста" width="90%"><br><sub><code>tv-send</code>: установка, сообщение без сети, очередь и её досылка. Статичный кадр: <a href="docs/terminal-client.png">terminal-client.png</a>.</sub></p>

<p align="center"><img src="docs/cards-outage.png" alt="Чат Telegram: сообщение с задержкой 12 минут, сводка шторма, предупреждение ретранслятора о недоступном ядре, сообщение мимо визора, ядро снова доступно" width="75%"><br><sub>Что видно в чате при сбоях: задержанное сообщение, сводка шторма, предупреждение ретранслятора, сообщение мимо визора, ядро вернулось.</sub></p>

<a id="ru-metrics"></a>
## 📊 Метрики и Grafana

Список метрик ядра и ретранслятора — в [английской части](#en-metrics); задания Prometheus — `telegram-visord` и
`telegram-visord-relay`. В `tools/` два генератора (стандартная библиотека, `GRAFANA_URL` и `GRAFANA_TOKEN` в окружении,
`--print` работает без Grafana):

- `grafana-dashboard.py` — дашборд «Telegram Alerting» (состояние, поток по клиентам/службам/уровням/ботам, ответы
  Telegram, задержка доставки, очереди, таблица последних алертов через плагин Infinity и ключ чтения);
- `grafana-alert-rules.py` — правила «визор молчит» (ядро, очередь, бот, ретранслятор, Redis) с меткой
  `visord_bypass="1"`: направьте её на контакт-пойнт, который пишет в Telegram **напрямую**, выше маршрута на визор.
  Без ретранслятора — `--no-relay`.

<p align="center"><img src="docs/dashboard-flow.png" alt="Дашборд Grafana Telegram Alerting: состояние ядра и ретранслятора, отправлено, выброшено, склеено, в очереди и поток алертов по клиентам, службам, уровням и ботам" width="100%"><br><sub>Верх дашборда: состояние сейчас и поток алертов.</sub></p>

<p align="center"><img src="docs/dashboard-delivery.png" alt="Дашборд Grafana Telegram Alerting: ответы Telegram по кодам, время доставки, очереди, склеенное, когда писал каждый клиент и таблица последних алертов" width="100%"><br><sub>Доставка, очереди, клиенты и последние алерты. Иллюстрации с примерными данными, не снимки экрана.</sub></p>

<a id="ru-settings"></a>
## 🧾 Все настройки

Таблица переменных ядра, ретранслятора и клиента — в [английской части](#en-settings). Обязательны: у ядра
`TV_CHAT_ID`, хотя бы один `TV_BOT_*` и один `TV_CLIENT_*`; у ретранслятора `TV_CORE_URL` и хотя бы один `TV_CLIENT_*`;
у клиента `TV_URL` и `TV_TOKEN`.

Тексты, которые визор пишет в Telegram сам (карточки вебхуков, сводки, «задержано», «мимо визора»), — на русском,
настройки языка нет. Журналы, ошибки API и сообщения командной строки — на английском.

<a id="ru-security"></a>
## 🔒 Безопасность

- Ключи клиентов хранятся только как sha256; у каждого клиента свой ключ и своя подпись, утёкший ключ меняется, не
  трогая остальных. Токены ботов есть только в настройках ядра (и запасного пути) и маскируются в журналах.
- Ядро и ретранслятор говорят по обычному HTTP: ядро держите в частной сети, ретранслятор — за TLS. Ключ вебхука в
  `?token=` может попасть в журналы прокси: где система умеет, передавайте ключ в заголовке.
- `text` — HTML Telegram от доверенных клиентов; адаптеры вебхуков экранируют всё, что пришло от источника.
- Подробно: [SECURITY.md](SECURITY.md).

<a id="ru-tests"></a>
## 🧪 Тесты

```bash
python3 -m unittest discover -s tests              # поддельные Redis и Telegram, без сети
TV_TEST_REDIS=127.0.0.1:6379 python3 -m unittest tests.test_redis_live   # + настоящий ПУСТОЙ тестовый Redis
```

Живой тест делает `FLUSHALL`: никогда не направляйте его на Redis с данными. Он ждёт `maxmemory 100mb` и
`maxmemory-policy volatile-ttl`. CI гоняет все тесты на Python 3.15 с сервисом Redis, тесты `tv-send` на Python 3.8,
ShellCheck и сборку образа.

<a id="ru-license"></a>
## 📄 Лицензия

[MIT](LICENSE).
