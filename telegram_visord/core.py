"""EN: Gateway core: alerts over HTTP -> queue in Redis -> sent to Telegram by the client's bot; /metrics.

  HTTP (port STATUS_PORT, 9890):
    POST /v1/send     Authorization: Bearer <client key>; JSON {service, text, level?, silent?, dedup?, dedup_ttl?,
                      host?, ts?} -> 202 {"id": ...} | 200 {"duplicate": true} | 400/401/413/503
    GET  /healthz     200 if Redis answers (container healthcheck, uptime monitors)
    GET  /metrics     Prometheus
    GET  /api/recent  latest alerts as JSON (Grafana Infinity), Authorization: Bearer <read key>
    POST /v1/hook/<kuma|grafana|beszel>  0.2.0: webhooks of other systems (hooks.py), client key -
                      Authorization: Bearer <key> or ?token=<key>; 202 | 200 {"duplicate"} | 400/401/404/413/503
                      0.2.1: ?silent=1|0 - the webhook address sets the sound
  Glue (0.3.0): Kuma and Grafana reporting the same target (monitor.name = kuma_name) in the same state and level
  within TV_GLUE_WINDOW give one card: the second one is appended to the first as a line «➕ … подтверждает».
  If the first card is still queued, the line goes out with it; if it was already sent - editMessageText with the
  same bot and through the same rate limiter. If that fails (edit error, over 4096, first card dropped) - the
  second card is sent on its own.
  One sender thread per bot: bots do not slow each other down, order within a bot is kept.
RU: Ядро визора: алерты по HTTP -> очередь в Redis -> отправка в Telegram ботом клиента; /metrics.

  HTTP (порт STATUS_PORT, 9890):
    POST /v1/send     Authorization: Bearer <ключ клиента>; JSON {service, text, level?, silent?, dedup?, dedup_ttl?,
                      host?, ts?} -> 202 {"id": ...} | 200 {"duplicate": true} | 400/401/413/503
    GET  /healthz     200, если Redis отвечает (healthcheck контейнера, мониторинг доступности)
    GET  /metrics     Prometheus
    GET  /api/recent  последние алерты в JSON (Grafana Infinity), Authorization: Bearer <ключ чтения>
    POST /v1/hook/<kuma|grafana|beszel>  0.2.0: вебхуки других систем (hooks.py), ключ клиента -
                      Authorization: Bearer <ключ> или ?token=<ключ>; 202 | 200 {"duplicate"} | 400/401/404/413/503
                      0.2.1: ?silent=1|0 - звук задаёт адрес вебхука
  Склейка (0.3.0): Kuma и Grafana об одной цели (monitor.name = kuma_name) в одном состоянии и уровне
  в пределах TV_GLUE_WINDOW дают одну карточку: вторая дописывается к первой строкой «➕ … подтверждает».
  Первая карточка ещё в очереди - строка уйдёт вместе с ней; уже отправлена - editMessageText тем же
  ботом и через тот же ограничитель частоты. Не вышло (ошибка правки, больше 4096, первую выбросили) -
  вторая карточка уходит отдельно.
  Один поток отправки на бота: боты не тормозят друг друга, порядок внутри бота сохраняется.
"""

import hashlib
import json
import re
import signal
import sys
import threading
import time
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from . import __version__, hooks, render, telegram, topics
from .config import sha256_hex
from .metrics import Registry, gauge
from .store import Store, id_age, new_id

MAX_BODY = 64 * 1024
# EN: 0.2.0: a Grafana alert group or a Kuma heartbeat with a response field can be large
# RU: 0.2.0: группа алертов Grafana или heartbeat Kuma с полем response бывают большими
HOOK_MAX_BODY = 1024 * 1024
MAX_TEXT = 16000
# EN: arrived 5+ minutes after the event -> a «delayed» mark in the footer
# RU: пришло через 5+ минут после события -> «⏳ задержано» в подписи
DELAY_NOTE = 300
BUCKETS = (1, 5, 15, 60, 300, 900, 3600)
MAX_MARKUP = 4000
ICON = {"crit": "🔴", "warn": "🟠", "info": "🔵"}
DIGEST_LINES = 15
# EN: Telegram does not allow editing old messages (~48 h) - then a separate card
# RU: Telegram не даёт править старые сообщения (~48 ч) - тогда отдельная карточка
EDIT_MAX_AGE = 47 * 3600


def _check_markup(rm):
    """EN: Only inline buttons (links or callbacks), at most 4000 bytes of JSON.
    RU: Только inline-кнопки (ссылки или callback), не больше 4000 байт JSON.
    """
    if not isinstance(rm, dict) or set(rm) != {"inline_keyboard"} or not isinstance(rm["inline_keyboard"], list):
        return "reply_markup: only {\"inline_keyboard\": [[...]]}"
    for row in rm["inline_keyboard"]:
        if not isinstance(row, list):
            return "reply_markup: button rows must be lists"
        for b in row:
            if not isinstance(b, dict) or not isinstance(b.get("text"), str) or not (
                    isinstance(b.get("url"), str) or isinstance(b.get("callback_data"), str)):
                return "reply_markup: button = {text, url | callback_data}"
    if len(json.dumps(rm, ensure_ascii=False).encode()) > MAX_MARKUP:
        return "reply_markup: more than %d bytes" % MAX_MARKUP
    return None


def log(msg):
    print(telegram.mask(msg), file=sys.stderr, flush=True)


# EN: 0.4.0: clients may send service as «name X.Y.Z». The card footer keeps the full name, while metric labels, topics,
#   storm and duplicate keys use the name without the version - otherwise every release of a script would create new
#   metric series and reset the storm window.
# RU: 0.4.0: клиенты могут слать service как «имя X.Y.Z». В подписи карточки остаётся полное имя, а метки метрик, темы,
#   ключи шторма и дублей берут имя без версии - иначе каждый релиз скрипта создавал бы новые ряды метрик
#   и сбрасывал окно шторма.
VERSION_TAIL = re.compile(r"\s+v?\d+(?:\.\d+){1,3}(?:[-+][0-9A-Za-z.]+)?$")


def service_key(service):
    """EN: «snapd-daily-cleaner 1.5.0» -> «snapd-daily-cleaner»; a name without a version - as is.
    RU: «snapd-daily-cleaner 1.5.0» -> «snapd-daily-cleaner»; имя без версии - как есть.
    """
    s = (service or "").strip()
    return VERSION_TAIL.sub("", s) or s


def skey(msg):
    """EN: Service key of a message; messages queued by 0.3.0 have no skey field.
    RU: Ключ службы сообщения; у сообщений, поставленных в очередь версией 0.3.0, поля skey нет.
    """
    return msg.get("skey") or service_key(msg.get("service", ""))


def validate(payload, client):
    """EN: Client JSON -> (message, None) or (None, error text).
    RU: JSON клиента -> (сообщение, None) или (None, текст ошибки).
    """
    if not isinstance(payload, dict):
        return None, "a JSON object is required"
    service = payload.get("service")
    text = payload.get("text")
    if not isinstance(service, str) or not 1 <= len(service.strip()) <= 64:
        return None, "service: string 1..64"
    if not isinstance(text, str) or not text.strip():
        return None, "text: non-empty string"
    if len(text) > MAX_TEXT:
        return None, "text: at most %d" % MAX_TEXT
    level = payload.get("level", "warn")
    if level not in render.LEVELS:
        return None, "level: crit | warn | info"
    silent = payload.get("silent", level == "info")
    if not isinstance(silent, bool):
        return None, "silent: true/false"
    dedup = payload.get("dedup")
    if dedup is not None and (not isinstance(dedup, str) or not 1 <= len(dedup) <= 200):
        return None, "dedup: string 1..200"
    dedup_ttl = payload.get("dedup_ttl", 600)
    if isinstance(dedup_ttl, bool) or not isinstance(dedup_ttl, int) or not 1 <= dedup_ttl <= 86400:
        return None, "dedup_ttl: 1..86400"
    ts = payload.get("ts")
    if ts is not None and (isinstance(ts, bool) or not isinstance(ts, (int, float))):
        return None, "ts: unix time"
    topic = payload.get("topic")
    if topic is not None and topic not in topics.TOPICS:
        return None, "topic: " + " | ".join(topics.TOPICS)
    rm = payload.get("reply_markup")
    if rm is not None:
        err = _check_markup(rm)
        if err:
            return None, err
    label = client.label
    host = payload.get("host")
    if host is not None:
        if not isinstance(host, str) or not 1 <= len(host.strip()) <= 64:
            return None, "host: string 1..64"
        if client.override:
            label = host.strip()
    now = time.time()
    msg = {
        "client": client.name,
        "bot": client.bot,
        "label": label,
        "service": service.strip(),
        "skey": service_key(service),
        "level": level,
        "silent": silent,
        "text": text,
        "ts_recv": round(now, 3),
        "ts_event": round(float(ts), 3) if ts is not None and 0 < ts <= now + 300 else round(now, 3),
        "topic": topics.topic_for(service_key(service), topic),
    }
    if rm:
        msg["reply_markup"] = rm
    if dedup:
        msg["dedup"] = dedup
        msg["dedup_ttl"] = dedup_ttl
    return msg, None


class Core:
    def __init__(self, cfg, redis, send=telegram.send, sleep=None, edit=None):
        self.cfg = cfg
        self.redis = redis
        self.store = Store(redis, cfg.ttl, cfg.hist_max)
        self.send = send
        self.edit = edit or getattr(send, "edit", telegram.edit)
        self.stop = threading.Event()
        self._sleep = sleep or (lambda s: self.stop.wait(s))
        self.reg = Registry()
        self.last_ok = {b: 0.0 for b in cfg.bots}
        self.bot_state = {b: "ok" for b in cfg.bots}
        self.reg.describe("tv_received_total", "Alerts accepted (after validation, before duplicate suppression)")
        self.reg.describe("tv_sent_total", "Delivered to Telegram")
        self.reg.describe("tv_dropped_total", "Dropped: bad message (400/413) or expired")
        self.reg.describe("tv_duplicates_total", "Duplicates suppressed")
        self.reg.describe("tv_rejected_total", "Rejected at intake (key, format, size)")
        self.reg.describe("tv_telegram_responses_total", "Telegram answers by code (0 = network)")
        self.reg.describe("tv_hooks_total", "Webhooks of other systems by source and answer code (0.2.0)")
        self.reg.describe("tv_glued_total", "Glued to the first card about a target (0.3.0): how=queued - before "
                                            "sending, edit - by editing the sent card")
        self.reg.describe("tv_glue_separate_total", "Gluing failed, the card was sent on its own (0.3.0), by reason")
        self.hook_tz = hooks.tz_from(getattr(cfg, "hook_tz", "+00:00"))
        self.grafana_hosts = getattr(cfg, "grafana_hosts", {})

    # --- intake · приём --------------------------------------------------------------------------------------------
    def _client(self, token, body, via, limit):
        """EN: Key and size -> (client, None) or (None, (code, answer)).
        RU: Ключ и размер -> (клиент, None) или (None, (код, ответ)).
        """
        client = self.cfg.clients.get(sha256_hex(token)) if token else None
        if client is None:
            self.reg.inc("tv_rejected_total", reason="auth", via=via or "direct")
            return None, (401, {"error": "unknown key"})
        if len(body) > limit:
            self.reg.inc("tv_rejected_total", reason="size", via=via or "direct")
            return None, (413, {"error": "more than %d bytes" % limit})
        return client, None

    def accept(self, token, body, via=""):
        """EN: -> (HTTP code, answer dict). Separate from HTTP so it can be tested without sockets.
        RU: -> (код HTTP, словарь ответа). Отдельно от HTTP, чтобы тестировать без сокетов.
        """
        client, fail = self._client(token, body, via, MAX_BODY)
        if fail:
            return fail
        try:
            payload = json.loads(body.decode("utf-8"))
        except (ValueError, UnicodeDecodeError):
            self.reg.inc("tv_rejected_total", reason="json", via=via or "direct")
            return 400, {"error": "not JSON"}
        return self._ingest(client, payload, via)

    def accept_hook(self, source, token, body, via="", silent=None):
        """EN: 0.2.0: Kuma/Grafana/Beszel webhook -> adapter in hooks.py -> the same path as /v1/send.
          0.2.1: silent (from ?silent=) - True/False replaces the sound chosen by the adapter; None - keep it.
        RU: 0.2.0: вебхук Kuma/Grafana/Beszel -> адаптер в hooks.py -> тот же путь, что у /v1/send.
          0.2.1: silent (из ?silent=) - True/False заменяет звук, выбранный адаптером; None - оставить его.
        """
        code, obj = self._accept_hook(source, token, body, via, silent)
        self.reg.inc("tv_hooks_total", source=source if source in hooks.SOURCES else "unknown", code=str(code))
        return code, obj

    def _accept_hook(self, source, token, body, via, silent=None):
        if source not in hooks.SOURCES:
            return 404, {"error": "no adapter: " + " | ".join(hooks.SOURCES)}
        client, fail = self._client(token, body, via, HOOK_MAX_BODY)
        if fail:
            return fail
        try:
            text = body.decode("utf-8")
        except UnicodeDecodeError:
            self.reg.inc("tv_rejected_total", reason="json", via=via or "direct")
            return 400, {"error": "not UTF-8"}
        try:
            payload = json.loads(text)
        except ValueError:
            # EN: shoutrrr generic without template=json sends plain text
            # RU: shoutrrr generic без template=json шлёт простой текст
            if source != "beszel":
                self.reg.inc("tv_rejected_total", reason="json", via=via or "direct")
                return 400, {"error": "not JSON"}
            payload = text
        try:
            payload = hooks.convert(source, payload, self.hook_tz, self.grafana_hosts)
        except hooks.HookError as e:
            self.reg.inc("tv_rejected_total", reason="format", via=via or "direct")
            return 400, {"error": str(e)}
        if len(payload.get("text", "")) > MAX_TEXT:
            payload["text"] = payload["text"][: MAX_TEXT - 1] + "…"
        if silent is not None:
            payload["silent"] = bool(silent)
        glue = payload.pop("_glue", None)
        return self._ingest(client, payload, via, glue)

    def _ingest(self, client, payload, via, glue=None):
        msg, err = validate(payload, client)
        if err:
            self.reg.inc("tv_rejected_total", reason="format", via=via or "direct")
            return 400, {"error": err}
        if via:
            msg["via"] = via[:32]
        labels = dict(client=client.name, service=msg["skey"], level=msg["level"])
        # EN: dedup keys already set - removed again if intake fails
        # RU: поставленные ключи дублей - снимаются, если приём не удался
        taken = []
        try:
            if self.cfg.dup_window:
                h = hashlib.sha256(("%s\0%s\0%s" % (client.name, msg["skey"], msg["text"])).encode()).hexdigest()
                if not self.store.dedup("x:" + h[:32], self.cfg.dup_window):
                    self.reg.inc("tv_duplicates_total", kind="exact", **labels)
                    return 200, {"duplicate": True}
                taken.append("x:" + h[:32])
            if msg.get("dedup"):
                k = "k:%s:%s" % (client.name, msg["dedup"])
                if not self.store.dedup(k, msg["dedup_ttl"]):
                    self.reg.inc("tv_duplicates_total", kind="key", **labels)
                    return 200, {"duplicate": True}
                taken.append(k)
            mid = new_id()
            glue_key = self._glue_accept(msg, glue, mid) if glue and self.cfg.glue_window else None
            if (self.cfg.storm_limit and msg["level"] != "crit" and not msg.get("reply_markup")
                    # EN: a line appended to the first card is not a new message
                    # RU: дописка к первой карточке - не новое сообщение
                    and msg.get("kind") != "glue"):
                n = self.store.storm_count(client.name, msg["skey"], self.cfg.storm_window)
                if n > self.cfg.storm_limit:
                    if glue_key:
                        self.store.glue_release(glue_key, mid)
                    item = {"level": msg["level"], "label": msg["label"], "ts": msg["ts_event"],
                            "text": render.preview(msg["text"], 150)}
                    self.store.digest_add(client.name, msg["skey"], item, time.time() + self.cfg.storm_window)
                    self.reg.inc("tv_received_total", via=via or "direct", **labels)
                    self.reg.inc("tv_storm_deferred_total", **labels)
                    return 202, {"digest": True}
            mid = self.store.enqueue(msg, mid=mid)
        except Exception as e:
            # EN: Redis unreachable - the client keeps the message in its own queue and retries
            # RU: Redis недоступен - клиент оставит сообщение в своей очереди и повторит
            log("intake: Redis unreachable: %s" % type(e).__name__)
            # EN: otherwise the client's retry would get «duplicate» and the message would be lost
            # RU: иначе повтор клиента получил бы «duplicate», и сообщение потерялось бы
            try:
                self.store.undedup(taken)
            except Exception as e2:
                log("intake: could not remove dedup keys: %s" % type(e2).__name__)
            self.reg.inc("tv_rejected_total", reason="redis", via=via or "direct")
            return 503, {"error": "queue unavailable, retry later"}
        self.reg.inc("tv_received_total", via=via or "direct", **labels)
        if msg.get("kind") == "glue":
            return 202, {"id": mid, "glued_to": msg["glue_to"]}
        return 202, {"id": mid}

    # --- glue (0.3.0) · склейка (0.3.0) ----------------------------------------------------------------------------
    def _glue_accept(self, msg, glue, mid):
        """EN: First card about a target -> sets the key and returns it. A second card from another source within the
          window -> msg becomes a job «append to the first card» (kind=glue). Otherwise None, as in 0.2.1.
        RU: Первая карточка о цели -> ставит ключ и возвращает его. Вторая карточка от другого источника в пределах
          окна -> msg становится заданием «дописать к первой карточке» (kind=glue). Иначе None, как в 0.2.1.
        """
        if not isinstance(glue, dict):
            return None
        src = str(glue.get("source", "?"))
        norm = hooks.glue_norm(glue.get("key", ""))
        state = glue.get("state")
        if not norm or state not in ("down", "up"):
            return None
        h = hashlib.sha256(norm.encode()).hexdigest()[:24]
        # EN: the level is part of the key: only the same state and level are glued (Grafana warning + Kuma crit: no)
        # RU: уровень входит в ключ: склеиваются только одинаковые состояние и уровень (Grafana warning + Kuma crit: нет)
        key = "%s:%s:%s:%s" % (msg["bot"], h, state, msg["level"])
        other = "up" if state == "down" else "down"
        # EN: a new state of the target closes the window of the old one: down after up won't stick to an old down
        # RU: новое состояние цели закрывает окно старого: down после up не прилипнет к старому down
        drop = ["%s:%s:%s:%s" % (msg["bot"], h, other, lv) for lv in render.LEVELS]
        first = self.store.glue_claim(key, mid, self.cfg.glue_window, drop)
        if first is None:
            msg["glue_first"] = True
            return key
        target = self.store.get(first)
        why = self._glue_refuse(msg, src, first, target)
        if why:
            self.reg.inc("tv_glue_separate_total", source=src, reason=why)
            return None
        when = datetime.fromtimestamp(msg["ts_recv"], self.hook_tz).strftime("%H:%M:%S")
        line = "➕ <i>%s подтверждает · %s</i>" % (render.html.escape(hooks.GLUE_NAMES.get(src, src)), when)
        n = self.store.glue_add(first, {"source": src, "line": line, "id": mid})
        msg.update(kind="glue", glue_to=first, glue_n=n, glue_source=src)
        return None

    def _glue_refuse(self, msg, src, first, target):
        """EN: Reason not to glue (label of tv_glue_separate_total) or None.
        RU: Причина не склеивать (метка tv_glue_separate_total) или None.
        """
        if target is None:
            return "target_gone"
        if target.get("status") == "dropped":
            return "target_dropped"
        if target.get("service") == msg["service"] or any(i.get("source") == src for i in self.store.glue_lines(first)):
            return "same_source"
        # EN: an edit makes no sound: the first card was silent and the second is a loud crit -> separate, so it is heard
        # RU: правка идёт без звука: первая карточка была тихой, а вторая - crit со звуком -> отдельно, чтобы её услышали
        if target.get("silent") and not msg["silent"] and msg["level"] == "crit":
            return "loud_crit"
        return None

    def _glued_body(self, msg, lines):
        """EN: Text of the first card + appended lines -> (text, number of lines included). If it does not fit into 4096
          with markup - without the lines (their jobs are then sent as separate cards).
        RU: Текст первой карточки + дописанные строки -> (текст, сколько строк вошло). Не влезает в 4096
          вместе с разметкой - без строк (их задания тогда уходят отдельными карточками).
        """
        if not lines:
            return msg["text"], 0
        full = msg["text"].rstrip() + "\n" + "\n".join(i.get("line", "") for i in lines)
        if not msg.get("plain") and render.compose(full, msg["label"], msg["service"])[1] != "HTML":
            return msg["text"], 0
        return full, len(lines)

    def _glue_edit(self, bot, mid, msg):
        """EN: Job kind=glue -> ("done", None) | ("retry", pause) | ("separate", reason).
        RU: Задание kind=glue -> ("done", None) | ("retry", пауза) | ("separate", причина).
        """
        tid = msg["glue_to"]
        target = self.store.get(tid)
        if target is None:
            return "separate", "target_gone"
        if target.get("status") != "sent" or not target.get("tg_id"):
            return "separate", "target_not_sent"
        # EN: the line went out together with the first card
        # RU: строка ушла вместе с первой карточкой
        if target.get("glued_n", 0) >= msg["glue_n"]:
            self._glued(bot, mid, msg, "queued")
            return "done", None
        if time.time() - target.get("ts_sent", 0) > EDIT_MAX_AGE:
            return "separate", "too_old"
        body, n = self._glued_body(target, self.store.glue_lines(tid))
        if n < msg["glue_n"]:
            return "separate", "too_long"
        via = self._via(target)
        if target.get("plain"):
            text, pm = render.plain(body, target["label"], target["service"], via), ""
        else:
            text, pm = render.compose(body, target["label"], target["service"], via)
        res = self.edit(bot, target["tg_id"], text, pm, self.cfg.api, reply_markup=target.get("reply_markup"))
        setattr(self, "_last_" + bot.name, time.time())
        msg["attempts"] = msg.get("attempts", 0) + 1
        self.reg.inc("tv_telegram_responses_total", bot=bot.name, code=str(res.code))
        if res.outcome == telegram.OK:
            target["glued_n"] = n
            self.store.update(target)
            self._glued(bot, mid, msg, "edit")
            self.last_ok[bot.name] = time.time()
            self._state(bot.name, "ok")
            return "done", None
        if res.outcome == telegram.RETRY:
            self._state(bot.name, "retry")
            return "retry", res.retry_after
        log("bot %s: editing card %s failed (%s %s) - sending %s separately" % (bot.name, tid, res.code, res.desc, mid))
        return "separate", "edit_failed"

    def _glued(self, bot, mid, msg, how):
        msg["ts_sent"] = round(time.time(), 3)
        self._finish(bot, mid, msg, "glued", "")
        self.reg.inc("tv_glued_total", source=msg.get("glue_source", "?"), how=how)

    # --- storm digests · сводки при шторме -------------------------------------------------------------------------
    def flush_digests(self, now=None):
        """EN: Messages deferred during a storm -> one message per (client, service). Returns the number of digests.
        RU: Сообщения, отложенные при шторме -> одно сообщение на (клиент, служба). Возвращает число сводок.
        """
        by_name = {c.name: c for c in self.cfg.clients.values()}
        sent = 0
        for cname, service in self.store.digests_due(now):
            items = self.store.digest_take(cname, service)
            client = by_name.get(cname)
            if not items or client is None:
                continue
            items.sort(key=lambda i: i.get("ts", 0))
            lines = ["🌀 <b>Шторм: ещё %d сообщ. от %s за ~%d с</b>" % (
                len(items), render.html.escape(service), self.cfg.storm_window)]
            for it in items[:DIGEST_LINES]:
                host = it.get("label", "")
                lines.append("%s %s%s" % (ICON.get(it.get("level"), "•"),
                                          "<b>%s</b>: " % render.html.escape(host) if host != client.label else "",
                                          render.html.escape(it.get("text", ""))))
            if len(items) > DIGEST_LINES:
                lines.append("… и ещё %d - полностью в Grafana «Telegram Alerting»" % (len(items) - DIGEST_LINES))
            t0 = time.time() if now is None else now
            msg = {"client": client.name, "bot": client.bot, "label": client.label, "service": service,
                   "level": "warn", "silent": False, "text": "\n".join(lines), "ts_recv": round(t0, 3),
                   "ts_event": round(items[0].get("ts", t0), 3), "topic": topics.topic_for(service), "kind": "digest"}
            self.store.enqueue(msg, now)
            self.reg.inc("tv_storm_digests_total", client=client.name, service=service)
            sent += 1
        return sent

    def run_digests(self):
        while not self.stop.is_set():
            try:
                self.flush_digests()
            except Exception as e:
                log("digests: %s: %s" % (type(e).__name__, e))
            self._sleep(5)

    # --- sending · отправка ----------------------------------------------------------------------------------------
    def run_bot(self, bot):
        need_recover = True
        while not self.stop.is_set():
            try:
                if need_recover:
                    n = self.store.recover(bot.name)
                    if n:
                        log("bot %s: returned %d unfinished messages to the queue" % (bot.name, n))
                    need_recover = False
                mid = self.store.claim(bot.name, 5)
                if mid:
                    self.process(bot, mid)
            except Exception as e:
                log("bot %s: %s: %s" % (bot.name, type(e).__name__, e))
                need_recover = True
                self._sleep(5)

    def process(self, bot, mid):
        """EN: One message to the end: delivered / dropped / stop (then it stays in tv:proc).
        RU: Одно сообщение до конца: доставлено / выброшено / остановка (тогда остаётся в tv:proc).
        """
        msg = self.store.get(mid)
        if msg is None:  # TTL expired or evicted for memory · истёк TTL или вытеснено по памяти
            self.store.done(bot.name, mid)
            self.reg.inc("tv_dropped_total", bot=bot.name, client="?", service="?", reason="expired")
            return
        backoff = 5
        while not self.stop.is_set():
            if id_age(mid) > self.cfg.ttl:
                self._finish(bot, mid, msg, "dropped", "storage time expired")
                self.reg.inc("tv_dropped_total", bot=bot.name, client=msg["client"], service=skey(msg),
                             reason="expired")
                return
            wait = self.cfg.min_interval - (time.time() - getattr(self, "_last_" + bot.name, 0.0))
            if wait > 0:
                self._sleep(wait)
            if msg.get("kind") == "glue" and not msg.get("glue_failed"):
                what, info = self._glue_edit(bot, mid, msg)
                if what == "done":
                    return
                if what == "retry":
                    pause = info or backoff
                    backoff = min(backoff * 2, 60)
                    self._sleep(pause)
                    continue
                # EN: from here on - an ordinary separate card
                # RU: дальше - обычная отдельная карточка
                msg["glue_failed"] = info
                self.reg.inc("tv_glue_separate_total", source=msg.get("glue_source", "?"), reason=info)
                continue
            via = self._via(msg)
            body, glued_n = self._glued_body(msg, self.store.glue_lines(mid)) if msg.get("glue_first") \
                else (msg["text"], 0)
            if msg.get("plain"):
                text, pm = render.plain(body, msg["label"], msg["service"], via), ""
            else:
                text, pm = render.compose(body, msg["label"], msg["service"], via)
            thread = None if msg.get("no_thread") else topics.thread_id(self.cfg.topics, msg.get("topic"))
            res = self.send(bot, text, msg["silent"], pm, self.cfg.api, thread_id=thread,
                            reply_markup=msg.get("reply_markup"))
            setattr(self, "_last_" + bot.name, time.time())
            msg["attempts"] = msg.get("attempts", 0) + 1
            self.reg.inc("tv_telegram_responses_total", bot=bot.name, code=str(res.code))
            if res.outcome == telegram.OK:
                now = time.time()
                msg["ts_sent"] = round(now, 3)
                if msg.get("glue_first"):
                    # EN: for editing (glue); chat = the bot's chat
                    # RU: для правки (склейка); chat = чат бота
                    msg["tg_id"] = res.message_id
                    msg["glued_n"] = glued_n
                self._finish(bot, mid, msg, "sent", "")
                self.reg.inc("tv_sent_total", bot=bot.name, client=msg["client"], service=skey(msg),
                             level=msg["level"])
                self._observe(bot.name, now - msg["ts_recv"])
                self.last_ok[bot.name] = now
                self._state(bot.name, "ok")
                return
            if res.outcome == telegram.DROP:
                if res.thread_error and thread and not msg.get("no_thread"):
                    # EN: topic deleted/closed - send to General, do not wait
                    # RU: тему удалили/закрыли - отправляем в General, не ждём
                    msg["no_thread"] = True
                    log("bot %s: topic %s unavailable (%s) - to General" % (bot.name, msg.get("topic"), res.desc))
                    continue
                if res.parse_error and not msg.get("plain"):
                    # EN: HTML not parsed - the same text without markup, right away
                    # RU: HTML не разобрался - тот же текст без разметки, сразу
                    msg["plain"] = True
                    continue
                self._finish(bot, mid, msg, "dropped", "%s %s" % (res.code, res.desc))
                self.reg.inc("tv_dropped_total", bot=bot.name, client=msg["client"], service=skey(msg),
                             reason=str(res.code))
                log("bot %s: Telegram rejected message %s (%s): %s" % (bot.name, mid, res.code, res.desc))
                return
            if res.outcome == telegram.BROKEN:
                if self.bot_state[bot.name] != "broken":
                    log("bot %s: Telegram does not accept the bot (%s %s) - check the token, chat and rights; "
                        "messages wait in the queue" % (bot.name, res.code, res.desc))
                self._state(bot.name, "broken")
                self._sleep(self.cfg.broken_pause)
                continue
            # outcome RETRY · исход RETRY
            self._state(bot.name, "retry")
            pause = res.retry_after or backoff
            backoff = min(backoff * 2, 60)
            self._sleep(pause)

    def _via(self, msg):
        parts = []
        delay = msg["ts_recv"] - msg.get("ts_event", msg["ts_recv"])
        if delay >= DELAY_NOTE:
            parts.append("⏳ задержано на %d мин" % round(delay / 60))
        # EN: the path (relay) is shown only in the Grafana table and metrics, not in the chat: extra noise
        # RU: путь (ретранслятор) виден только в таблице Grafana и метриках, не в чате: лишний шум
        return ", ".join(parts)

    def _finish(self, bot, mid, msg, status, error):
        msg["status"] = status
        if error:
            msg["error"] = error[:300]
        try:
            self.store.update(msg)
        finally:
            self.store.done(bot.name, mid)

    def _observe(self, bot, seconds):
        for b in BUCKETS:
            if seconds <= b:
                self.reg.inc("tv_delivery_seconds_bucket", bot=bot, le=str(b))
        self.reg.inc("tv_delivery_seconds_bucket", bot=bot, le="+Inf")
        self.reg.inc("tv_delivery_seconds_sum", seconds, bot=bot)
        self.reg.inc("tv_delivery_seconds_count", bot=bot)

    def _state(self, bot, state):
        self.bot_state[bot] = state

    # --- metrics and table · метрики и таблица ---------------------------------------------------------------------
    def metrics_text(self):
        lines = self.reg.render_counters()
        gauge(lines, "tv_build_info", "Version", [({"version": __version__}, 1)])
        up = self.redis.ping()
        gauge(lines, "tv_redis_up", "Redis answers", [({}, 1 if up else 0)])
        gauge(lines, "tv_bot_state", "Bot state: 1 for the current state",
              [({"bot": b, "state": s}, 1 if self.bot_state[b] == s else 0)
               for b in sorted(self.cfg.bots) for s in ("ok", "retry", "broken")])
        gauge(lines, "tv_last_success_timestamp_seconds", "Last delivery by the bot",
              [({"bot": b}, self.last_ok[b]) for b in sorted(self.cfg.bots)])
        gauge(lines, "tv_clients_configured", "Clients in the settings", [({}, len(self.cfg.clients))])
        if up:
            try:
                now = time.time()
                gauge(lines, "tv_queue_depth", "Waiting to be sent",
                      [({"bot": b}, self.store.depth(b)) for b in sorted(self.cfg.bots)])
                gauge(lines, "tv_oldest_pending_seconds", "Age of the oldest unsent message",
                      [({"bot": b}, round(self.store.oldest_age(b, now), 1)) for b in sorted(self.cfg.bots)])
                labels = {c.name: c.label for c in self.cfg.clients.values()}
                seen = self.store.seen()
                gauge(lines, "tv_client_last_seen_timestamp_seconds", "When the client last wrote",
                      [({"client": c, "label": labels.get(c, "?")}, seen.get(c, 0)) for c in sorted(labels)])
                mem = self.redis.info("memory")
                st = self.redis.info("stats")
                gauge(lines, "tv_redis_used_memory_bytes", "Redis memory", [({}, int(mem.get("used_memory", 0)))])
                gauge(lines, "tv_redis_maxmemory_bytes", "Redis memory cap", [({}, int(mem.get("maxmemory", 0)))])
                gauge(lines, "tv_redis_evicted_keys", "Keys evicted for memory (since Redis start)",
                      [({}, int(st.get("evicted_keys", 0)))])
                gauge(lines, "tv_redis_expired_keys", "Keys expired by TTL (since Redis start)",
                      [({}, int(st.get("expired_keys", 0)))])
            except Exception as e:
                log("metrics: %s" % type(e).__name__)
        return "\n".join(lines) + "\n"

    def recent(self, limit):
        out = []
        for m in self.store.recent(limit):
            out.append({
                "time": datetime.fromtimestamp(m.get("ts_recv", 0), timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "host": m.get("label", ""),
                "service": m.get("service", ""),
                "level": m.get("level", ""),
                "status": m.get("status", ""),
                "bot": m.get("bot", ""),
                "client": m.get("client", ""),
                "via": m.get("via", ""),
                "topic": m.get("topic", ""),
                "kind": m.get("kind", ""),
                "delivery_s": round(m["ts_sent"] - m["ts_recv"], 1) if m.get("ts_sent") else None,
                "attempts": m.get("attempts", 0),
                "text": render.preview(m.get("text", "")),
                "error": m.get("error", ""),
                "glued_to": m.get("glue_to", "") if m.get("status") == "glued" else "",
            })
        return out


def make_handler(core):
    class Handler(BaseHTTPRequestHandler):
        server_version = "telegram-visord"
        sys_version = ""

        # EN: no access log: metrics and /healthz are polled every 30 s
        # RU: доступ не журналируем: метрики и /healthz опрашивают каждые 30 с
        def log_message(self, fmt, *args):
            pass

        def _reply(self, code, obj, ctype="application/json; charset=utf-8"):
            data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def _token(self):
            h = self.headers.get("Authorization", "")
            return h[7:].strip() if h.startswith("Bearer ") else ""

        def do_GET(self):
            u = urlparse(self.path)
            if u.path == "/healthz":
                ok = core.redis.ping()
                return self._reply(200 if ok else 503, {"ok": ok, "version": __version__})
            if u.path == "/metrics":
                return self._reply(200, core.metrics_text().encode(), "text/plain; version=0.0.4; charset=utf-8")
            if u.path == "/api/recent":
                if not core.cfg.read_sha or sha256_hex(self._token()) != core.cfg.read_sha:
                    return self._reply(401, {"error": "read key required"})
                try:
                    limit = max(1, min(500, int(parse_qs(u.query).get("limit", ["50"])[0])))
                except ValueError:
                    limit = 50
                try:
                    return self._reply(200, core.recent(limit))
                except Exception as e:
                    return self._reply(503, {"error": type(e).__name__})
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            u = urlparse(self.path)
            hook = u.path[len("/v1/hook/"):] if u.path.startswith("/v1/hook/") else None
            if u.path != "/v1/send" and hook is None:
                return self._reply(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > (MAX_BODY if hook is None else HOOK_MAX_BODY):
                return self._reply(413, {"error": "size"})
            body = self.rfile.read(n)
            via = self.headers.get("X-TV-Via", "").strip()
            if hook is None:
                code, obj = core.accept(self._token(), body, via)
            else:
                # EN: 0.2.0: Beszel (shoutrrr) cannot set headers - the key may come in ?token=
                # RU: 0.2.0: Beszel (shoutrrr) не умеет ставить заголовки - ключ может прийти в ?token=
                q = parse_qs(u.query)
                token = self._token() or q.get("token", [""])[0].strip()
                sv = q.get("silent", [""])[0].strip().lower()
                silent = True if sv in ("1", "true", "yes") else False if sv in ("0", "false", "no") else None
                code, obj = core.accept_hook(hook.strip("/"), token, body, via, silent)
            self._reply(code, obj)

    return Handler


def serve(cfg, redis):
    core = Core(cfg, redis)
    threads = [threading.Thread(target=core.run_bot, args=(b,), name="bot-" + n, daemon=True)
               for n, b in sorted(cfg.bots.items())]
    threads.append(threading.Thread(target=core.run_digests, name="digests", daemon=True))
    for t in threads:
        t.start()
    httpd = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(core))
    httpd.daemon_threads = True

    def _stop(*_):
        core.stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log("telegram-visord %s: port %d, bots %d, clients %d" % (__version__, cfg.port, len(cfg.bots),
                                                              len(cfg.clients)))
    httpd.serve_forever()
    for t in threads:
        t.join(timeout=20)
    return 0
