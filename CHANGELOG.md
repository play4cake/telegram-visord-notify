# Changelog

## Unreleased

- README: banner, detailed diagram, message examples, terminals (one animated), dashboard illustrations and one row of badges; `tools/render-images.sh` renders the PNG. No code changes.
- README: the English and Russian parts now match, comments moved out of the code blocks. No code changes.

## 0.5.0 — 2026-12-29: quiet cards for Grafana news

- Grafana alerts with the label `severity=info` (also `low`, `none`) are news, not outages: the header is
  «🔵 <annotation title, or alertname>» instead of «🔴 СЕРВИС НЕДОСТУПЕН», the resolved card is «☑️ Закрыто: …»
  ("closed"). Such cards are silent and are not glued to Kuma cards. A group that also has an outage stays loud.
- Alerts without the label or with another value look as before.

## 0.4.1 — 2026-12-28: published image

- The container image is published to `ghcr.io/play4cake/telegram-visord-notify` for every release
  (`:<version>` and `:latest`), built by GitHub Actions from the release tag with a signed build provenance
  attestation (`gh attestation verify oci://ghcr.io/play4cake/telegram-visord-notify:<version> -R
  play4cake/telegram-visord-notify`). Before publishing, the workflow checks the image's own layers and config for
  secrets and forbidden files.
- Base image `python:3.15-alpine` (was 3.13); the CI tests run on Python 3.15 too.
- No code changes.

## 0.4.0 — 2026-12-28: service version in the footer

- Clients may send `service` as «name X.Y.Z» (for example `snapd-daily-cleaner 1.5.0`). The card footer shows the
  full name.
- Metric labels (`service=`), topics, the storm window and exact duplicates use the key without the version
  (`service_key`: a tail « X.Y.Z», « vX.Y.Z» or « X.Y.Z-rc1» is cut off). Otherwise every release of a script would
  create new metric series and reset the storm window.
- Messages queued by 0.3.0 (no `skey` field) are handled as before.

First public release, on top of 0.4.0:
- Code comments, log lines, API errors, CLI messages and metric descriptions are in English. The texts the gateway
  writes to Telegram stay in Russian (see README «Message language»).
- Neutral defaults: `REDIS_HOST` is `127.0.0.1`, `TV_HOOK_TZ` is `+00:00`, the relay label `HOST_LABEL` is `relay`
  and its `X-TV-Via` header is `relay`. `TV_CORE_URL` of the relay has no default any more and must be an
  `http(s)://` address.
- The Grafana label `source` → host map is a setting now: `TV_GRAFANA_HOSTS=source=label,...` (was built in).
- Grafana generators in `tools/`: `grafana-dashboard.py` (dashboard «Telegram Alerting» and the Infinity data source)
  and `grafana-alert-rules.py` (rules «the gateway is silent» with the label `visord_bypass="1"`), configured by
  options and `GRAFANA_URL` / `GRAFANA_TOKEN`.
- `visord.env.example`, `relay.env.example`, MIT license, SECURITY.md, GitHub CI (tests on Python 3.13 with a Redis
  service, `tv-send` tests on Python 3.8, ShellCheck, image build), Dependabot.

## 0.3.0 — 2026-12-28: one card per target (Kuma + Grafana glue)

- The `kuma` and `grafana` adapters return the target name (`monitor.name` / label `kuma_name`) and the state
  down|up; the core sets the target key atomically (`SET NX EX`, window `TV_GLUE_WINDOW`, default 1800 s).
- A second card from another source in the same state and level is appended to the first one as a line
  «➕ … подтверждает»: into the card itself while it is queued, by `editMessageText` with the stored `message_id`
  after it was sent (the `message_id` is now kept from the `sendMessage` answer).
- Separate cards, as in 0.2.1: a different state or level, no target name, the same source again, a silent first
  card and a loud crit second one, an edit error, over 4096 characters.
- `telegram.edit()`; the answer «message is not modified» counts as success.
- Metrics `tv_glued_total{source,how}` and `tv_glue_separate_total{source,reason}`; field `glued_to` in `/api/recent`.
- `/v1/send` is never glued, only webhooks.

## 0.2.1 — 2026-12-28

- Webhooks: `?silent=1|0` in the address sets the sound instead of the adapter, so a system that used to send silent
  Telegram messages keeps doing so after switching to the gateway. Without the parameter nothing changes.

## 0.2.0 — 2026-12-28: webhooks of other systems

- `POST /v1/hook/kuma|grafana|beszel`: adapters in `hooks.py` turn the bodies of Uptime Kuma 2.x, Grafana Alerting
  and Beszel (shoutrrr generic) into ordinary gateway messages. The client key comes in `Authorization: Bearer` or
  `?token=`; body up to 1 MiB; the same answers as `/v1/send`, an unknown source is 404.
- Cards «СЕРВИС НЕДОСТУПЕН / ВОССТАНОВЛЕН» (service down / restored), loud; Kuma cards show the downtime from
  `lastDownTime`, Beszel cards the link to the system. Formats checked against the Kuma sources and the strings of
  the Beszel 0.21.2 binary.
- The target host is passed on to clients with `override`: Grafana by label, Beszel by system name.
- `TV_HOOK_TZ`: time zone of the times in Grafana cards.
- Metric `tv_hooks_total{source,code}`.
- `/v1/send` intake is unchanged (the common part moved to `_client` / `_ingest`).

## 0.1.1 — 2026-12-28

- The footer is «service · host» in italics at the bottom of the message, without the 🖥 icon (was «🖥 host ·
  service»). The same in the `tv-send` fallback.
- Topics stay optional: without `TV_TOPIC_*` everything goes to General.

## 0.1.0 — 2026-12-27

First version.

**Core:**
- intake over HTTP, queue in Redis;
- one sender thread per bot, 3 s between messages;
- Telegram errors: 429 waits as long as Telegram asks; 401/403/404 and «chat not found» keep the message waiting;
  other 400 and 413 drop it; unparsable HTML is resent as plain text; a deleted or closed topic falls back to General;
- chat topics, inline buttons, silent mode;
- exact duplicates (60 s) and the `dedup` key;
- storm digest (more than 5 a minute; critical messages always on their own);
- Prometheus metrics, `/api/recent`.

**Relay:**
- lets only known keys through, at most 120 messages a minute per client;
- core unreachable → queue on disk, sent in order;
- core silent for more than 10 minutes → one message directly with its own bot, and one more when the core is back.

**Client `tv-send`:**
- outbox, sent in order;
- fallback straight to Telegram after `TV_FALLBACK_AFTER`.

**Fixed before the first release:**
- relay: a 401/403 from the core at the head of the queue held the whole queue forever; such a message is now dropped
  with the metric `tv_relay_spool_dropped_total{reason="401"}`;
- relay: the «core unreachable» warning did not fire when the core answered `/healthz` but did not accept (503); it
  now also looks at the age of the queue («queue not moving for N min, code …»);
- relay: the lock was held during requests to the core, causing duplicates and piled-up threads; flushing now has its
  own lock and new messages go straight to the queue while a flush runs;
- core: duplicate keys were set before the message was queued; if Redis failed, the client's retry counted as a
  duplicate and the message was lost; the keys are now removed on error;
- `tv-send`: 401/403 is no longer queued with exit code 0; it now exits with 2 and sends directly if the fallback is
  configured;
- `tv-send`: with the gateway down, parallel senders no longer wait for each other; queueing takes no lock and
  flushing takes a non-blocking one;
- queue file names were «milliseconds + random tail», so two messages within one millisecond could go out of order;
  the name is now nanoseconds plus a counter.
