"""EN: Relay: entry point for machines that cannot reach the core directly (for example home PCs behind NAT, reached
  through a public reverse proxy) -> forwards to the core over a private network.

  The relay:
    - lets only known keys through (sha256 from TV_CLIENT_*), at most TV_RATE_PER_MIN per client;
    - forwards the request to the core as is (+ field ts, so the core can show «⏳ задержано» if it was queued);
    - core unreachable (network, 5xx) -> keeps the message in its own queue on disk (/data/spool), sends in order;
    - core silent for longer than TV_DOWN_ALERT_AFTER -> writes to Telegram ONCE, directly with its own bot (a fallback
      path around the gateway), and once more when the core is back.
  HTTP (port STATUS_PORT, 9891): POST /v1/send, GET /healthz, GET /metrics.
RU: Ретранслятор: вход для машин, которые не достают до ядра напрямую (например домашние ПК за NAT, доступ через
  публичный обратный прокси) -> пересылает ядру по частной сети.

  Ретранслятор:
    - пускает только известные ключи (sha256 из TV_CLIENT_*), не больше TV_RATE_PER_MIN на клиента;
    - пересылает запрос ядру как есть (+ поле ts, чтобы ядро могло показать «⏳ задержано», если сообщение ждало);
    - ядро недоступно (сеть, 5xx) -> держит сообщение в своей очереди на диске (/data/spool), досылает по порядку;
    - ядро молчит дольше TV_DOWN_ALERT_AFTER -> ОДИН раз пишет в Telegram напрямую своим ботом (запасной
      путь мимо визора) и ещё раз, когда ядро вернулось.
  HTTP (порт STATUS_PORT, 9891): POST /v1/send, GET /healthz, GET /metrics.
"""

import itertools
import json
import os
import signal
import sys
import threading
import time
import urllib.error
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlparse

from . import __version__, telegram
from .config import sha256_hex
from .core import MAX_BODY
from .metrics import Registry, gauge


# EN: queue file name: nanoseconds + a process counter -> order by name = order of arrival (names made of
#   «milliseconds-random» within one millisecond sorted out of order - found by a test)
# RU: имя файла очереди: наносекунды + счётчик процесса -> порядок по имени = порядок приёма (имена вида
#   «миллисекунды-случайное» в пределах одной миллисекунды сортировались не по порядку - нашёл тест)
_SEQ = itertools.count()


def spool_name():
    return "%020d-%06d.json" % (time.time_ns(), next(_SEQ) % 1000000)


def name_age(name, now):
    try:
        return max(0.0, now - int(name.split("-", 1)[0]) / 1e9)
    except ValueError:
        return 0.0


def log(msg):
    print(telegram.mask(msg), file=sys.stderr, flush=True)


def http_post(url, token, body, timeout=8):
    """EN: -> (code, body). Code 0 - network.
    RU: -> (код, тело). Код 0 - сеть.
    """
    req = urllib.request.Request(url, data=body, headers={
        "Content-Type": "application/json", "Authorization": "Bearer " + token, "X-TV-Via": "relay"})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        try:
            return e.code, e.read()
        except OSError:
            return e.code, b""
    except (OSError, ValueError):
        return 0, b""


def http_get_ok(url, timeout=5):
    try:
        with urllib.request.urlopen(url, timeout=timeout) as r:
            return r.status == 200
    except (OSError, ValueError):
        return False


class Relay:
    def __init__(self, cfg, post=http_post, probe=http_get_ok, tg_send=telegram.send, sleep=None):
        self.cfg = cfg
        self.post = post
        self.probe = probe
        self.tg_send = tg_send
        self.stop = threading.Event()
        self._sleep = sleep or (lambda s: self.stop.wait(s))
        self.reg = Registry()
        # EN: the shared lock covers only file operations and counters, NOT requests to the core (otherwise
        #   incoming requests waited up to 8 s x queue, tv-send timed out and kept its own copy -> duplicates).
        # RU: общая блокировка закрывает только файловые операции и счётчики, НЕ запросы к ядру (иначе входящие
        #   запросы ждали до 8 с x очередь, tv-send по таймауту сохранял свою копию -> дубли).
        self.lock = threading.Lock()
        # EN: one flush at a time; meanwhile new messages go to the queue end
        # RU: досылка одна за раз; новое в это время идёт в конец очереди
        self.flush_lock = threading.Lock()
        self.rate = {}
        self.core_up = True
        self.down_since = 0.0
        # EN: last failed answer of the core while flushing - for the warning text
        # RU: последний неудачный ответ ядра при досылке - для текста предупреждения
        self.last_code = None
        self.alerted = False
        os.makedirs(cfg.spool_dir, mode=0o700, exist_ok=True)

    # --- disk queue · очередь на диске ---------------------------------------------------------------------------
    def spool_files(self):
        try:
            return sorted(f for f in os.listdir(self.cfg.spool_dir) if f.endswith(".json"))
        except OSError:
            return []

    def spool_put(self, token, body):
        with self.lock:
            name = spool_name()
            path = os.path.join(self.cfg.spool_dir, name)
            tmp = path + ".tmp"
            fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump({"token": token, "body": body.decode("utf-8", "replace")}, f, ensure_ascii=False)
                f.flush()
                os.fsync(f.fileno())
            os.replace(tmp, path)
            files = self.spool_files()
            for old in files[: max(0, len(files) - self.cfg.spool_max)]:
                self._unlink(old)
                self.reg.inc("tv_relay_spool_dropped_total", reason="overflow")

    def _unlink(self, name):
        try:
            os.unlink(os.path.join(self.cfg.spool_dir, name))
        except OSError:
            pass

    def flush(self):
        """EN: Sends the queue in order. True if the queue is empty. One flush at a time (a second call - False at once).
        RU: Досылает очередь по порядку. True, если очередь пуста. Одна досылка за раз (второй вызов - сразу False).
        """
        if not self.flush_lock.acquire(blocking=False):
            return False
        try:
            return self._flush()
        finally:
            self.flush_lock.release()

    def _flush(self):
        now = time.time()
        for name in self.spool_files():
            age = name_age(name, now)
            if age > self.cfg.ttl:
                self._unlink(name)
                self.reg.inc("tv_relay_spool_dropped_total", reason="expired")
                continue
            try:
                with open(os.path.join(self.cfg.spool_dir, name), encoding="utf-8") as f:
                    item = json.load(f)
            except (OSError, ValueError):
                self._unlink(name)
                self.reg.inc("tv_relay_spool_dropped_total", reason="broken")
                continue
            code, _ = self.post(self.cfg.core_url + "/v1/send", item["token"], item["body"].encode("utf-8"))
            if 200 <= code < 300:
                self._unlink(name)
                self.reg.inc("tv_relay_forwarded_total", path="spool")
                continue
            # EN: 401/403 - the core does not know the client key (revoked/not added). Such a message used to stay at
            #   the head of the queue forever and block all others. Now it is dropped with a metric and a log line.
            # RU: 401/403 - ядро не знает ключ клиента (отозван/не добавлен). Раньше такое сообщение навсегда оставалось
            #   во главе очереди и держало все остальные. Теперь оно выбрасывается с метрикой и строкой в журнале.
            if code in (400, 401, 403, 413):
                self._unlink(name)
                self.reg.inc("tv_relay_spool_dropped_total", reason=str(code))
                if code in (401, 403):
                    log("the core rejected the client key (%d) - queued message dropped" % code)
                continue
            self.last_code = code
            # EN: network; 5xx/429 with a live /healthz - the core is «alive but not accepting» (see check)
            # RU: сеть; 5xx/429 при живом /healthz - ядро «живо, но не принимает» (см. check)
            if code == 0:
                self._mark(False)
            # EN: core unreachable / busy (429) - wait for the next check
            # RU: ядро недоступно / занято (429) - ждём следующей проверки
            return False
        self.last_code = None
        self._mark(True)
        return True

    # --- intake · приём -------------------------------------------------------------------------------------------
    def _allowed(self, client):
        minute = int(time.time() // 60)
        with self.lock:
            m, n = self.rate.get(client, (minute, 0))
            if m != minute:
                m, n = minute, 0
            n += 1
            self.rate[client] = (m, n)
        return n <= self.cfg.rate_per_min

    def accept(self, token, body):
        client = self.cfg.clients.get(sha256_hex(token)) if token else None
        if client is None:
            self.reg.inc("tv_relay_requests_total", client="?", result="auth")
            return 401, {"error": "unknown key"}
        if len(body) > MAX_BODY:
            self.reg.inc("tv_relay_requests_total", client=client.name, result="size")
            return 413, {"error": "more than %d bytes" % MAX_BODY}
        if not self._allowed(client.name):
            self.reg.inc("tv_relay_requests_total", client=client.name, result="rate")
            return 429, {"error": "too many requests"}
        # EN: event time - so the core can show the delay if the message waited in a queue
        # RU: время события - чтобы ядро могло показать задержку, если сообщение ждало в очереди
        try:
            p = json.loads(body.decode("utf-8"))
            if isinstance(p, dict) and "ts" not in p:
                p["ts"] = round(time.time(), 3)
                body = json.dumps(p, ensure_ascii=False).encode("utf-8")
        except (ValueError, UnicodeDecodeError):
            pass  # the core will answer 400 itself · ядро само ответит 400
        # EN: while the queue is not empty or a flush is running - new messages go to the end, never ahead of old ones
        # RU: пока очередь не пуста или идёт досылка - новые сообщения в конец, никогда не впереди старых
        if not self.flush_lock.locked() and not self.spool_files():
            code, resp = self.post(self.cfg.core_url + "/v1/send", token, body)
            if code and code < 500 and code != 429:
                self._mark(True)
                self.reg.inc("tv_relay_requests_total", client=client.name, result=str(code))
                if 200 <= code < 300:
                    self.reg.inc("tv_relay_forwarded_total", path="direct")
                try:
                    return code, json.loads(resp or b"{}")
                except ValueError:
                    return code, {}
            if code == 0:
                self._mark(False)
        self.spool_put(token, body)
        self.reg.inc("tv_relay_requests_total", client=client.name, result="spooled")
        return 202, {"spooled": True}

    # --- core alive? · ядро живо? ---------------------------------------------------------------------------------
    def _mark(self, up):
        with self.lock:
            now = time.time()
            if up and not self.core_up:
                log("core reachable again")
            if not up and self.core_up:
                self.down_since = now
                log("core unreachable - queueing")
            self.core_up = up

    def oldest_age(self, now=None):
        files = self.spool_files()
        return name_age(files[0], now or time.time()) if files else 0.0

    def check(self):
        up = self.probe(self.cfg.core_url + "/healthz")
        self._mark(up)
        if up:
            self.flush()
        now = time.time()
        # EN: warn not only on «core down» but also on the queue age - the core may answer /healthz but not accept
        #   (503 Redis, 429), while the core_up flag flips and used to reset the countdown.
        # RU: предупреждаем не только по «ядро лежит», но и по возрасту очереди - ядро может отвечать на /healthz, но не
        #   принимать (503 Redis, 429), а флаг core_up при этом мигает и раньше сбрасывал отсчёт.
        down_for = now - self.down_since if not self.core_up else 0.0
        stuck = max(down_for, self.oldest_age(now))
        if not self.alerted and stuck >= self.cfg.down_alert_after:
            if not self.core_up:
                head = "ядро недоступно %d мин" % round(stuck / 60)
            else:
                head = "очередь ретранслятора не уходит %d мин (ядро отвечает, код %s)" % (
                    round(stuck / 60), self.last_code)
            if self._direct("⚠️ <b>telegram-visord: %s</b>\nАлерты клиентов ретранслятора копятся в его очереди "
                            "(%d), уйдут, когда ядро их примет." % (head, len(self.spool_files()))):
                self.alerted = True
        elif self.alerted and self.core_up and not self.spool_files():
            if self._direct("✅ <b>telegram-visord: ядро снова доступно</b>, очередь ретранслятора досылана."):
                self.alerted = False

    def _direct(self, text):
        if not (self.cfg.fb_token and self.cfg.fb_chat):
            log("no TG_BOT_TOKEN/TG_CHAT_ID - cannot send the fallback message")
            return True
        from .config import Bot
        from . import render
        full = text + render.footer(self.cfg.label, "telegram-visord-relay", "мимо визора")
        res = self.tg_send(Bot("FALLBACK", self.cfg.fb_token, self.cfg.fb_chat), full, False, "HTML", self.cfg.api)
        self.reg.inc("tv_relay_fallback_alerts_total", result=res.outcome)
        return res.outcome in (telegram.OK, telegram.DROP)

    def run_checks(self):
        while not self.stop.is_set():
            try:
                self.check()
            except Exception as e:
                log("core check: %s: %s" % (type(e).__name__, e))
            self._sleep(30)

    def metrics_text(self):
        lines = self.reg.render_counters()
        files = self.spool_files()
        oldest = name_age(files[0], time.time()) if files else 0.0
        gauge(lines, "tv_relay_build_info", "Version", [({"version": __version__}, 1)])
        gauge(lines, "tv_relay_core_up", "The core answers", [({}, 1 if self.core_up else 0)])
        gauge(lines, "tv_relay_spool_depth", "In the relay queue", [({}, len(files))])
        gauge(lines, "tv_relay_spool_oldest_seconds", "Age of the oldest queued message", [({}, round(oldest, 1))])
        return "\n".join(lines) + "\n"


def make_handler(relay):
    class Handler(BaseHTTPRequestHandler):
        server_version = "telegram-visord-relay"
        sys_version = ""

        def log_message(self, fmt, *args):
            pass

        def _reply(self, code, obj, ctype="application/json; charset=utf-8"):
            data = obj if isinstance(obj, bytes) else json.dumps(obj, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)

        def do_GET(self):
            p = urlparse(self.path).path
            if p == "/healthz":
                ok = os.access(relay.cfg.spool_dir, os.W_OK)
                return self._reply(200 if ok else 503, {"ok": ok, "core_up": relay.core_up, "version": __version__})
            if p == "/metrics":
                return self._reply(200, relay.metrics_text().encode(), "text/plain; version=0.0.4; charset=utf-8")
            self._reply(404, {"error": "not found"})

        def do_POST(self):
            if urlparse(self.path).path != "/v1/send":
                return self._reply(404, {"error": "not found"})
            try:
                n = int(self.headers.get("Content-Length", "0"))
            except ValueError:
                n = -1
            if n < 0 or n > MAX_BODY:
                return self._reply(413, {"error": "size"})
            body = self.rfile.read(n)
            h = self.headers.get("Authorization", "")
            code, obj = relay.accept(h[7:].strip() if h.startswith("Bearer ") else "", body)
            self._reply(code, obj)

    return Handler


def serve(cfg):
    relay = Relay(cfg)
    t = threading.Thread(target=relay.run_checks, name="checks", daemon=True)
    t.start()
    httpd = ThreadingHTTPServer(("0.0.0.0", cfg.port), make_handler(relay))
    httpd.daemon_threads = True

    def _stop(*_):
        relay.stop.set()
        threading.Thread(target=httpd.shutdown, daemon=True).start()

    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    log("telegram-visord-relay %s: port %d -> %s, clients %d, queued %d" % (
        __version__, cfg.port, cfg.core_url, len(cfg.clients), len(relay.spool_files())))
    httpd.serve_forever()
    return 0
