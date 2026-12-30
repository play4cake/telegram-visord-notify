import json
import os
import shutil
import socket
import tempfile
import threading
import time
import unittest

from telegram_visord import render, telegram
from telegram_visord.config import ConfigError, RelayConfig, sha256_hex
from telegram_visord.relay import Relay
from telegram_visord.resp import Redis, RedisError


class TestClassify(unittest.TestCase):
    def c(self, code, desc="", ra=None):
        body = {"ok": code == 200, "description": desc}
        if ra:
            body["parameters"] = {"retry_after": ra}
        return telegram.classify(code, json.dumps(body).encode())

    def test_outcomes(self):
        self.assertEqual(self.c(200).outcome, telegram.OK)
        r = self.c(429, "Too Many Requests", 17)
        self.assertEqual((r.outcome, r.retry_after), (telegram.RETRY, 17))
        self.assertEqual(self.c(401).outcome, telegram.BROKEN)
        self.assertEqual(self.c(400, "Bad Request: chat not found").outcome, telegram.BROKEN)
        self.assertTrue(self.c(400, "Bad Request: message thread not found").thread_error)
        self.assertTrue(self.c(400, "Bad Request: can't parse entities").parse_error)
        self.assertEqual(self.c(400, "message is too long").outcome, telegram.DROP)
        self.assertEqual(self.c(413).outcome, telegram.DROP)
        self.assertEqual(self.c(502).outcome, telegram.RETRY)
        self.assertEqual(telegram.classify(500, b"<html>").outcome, telegram.RETRY)

    def test_mask(self):
        self.assertEqual(telegram.mask("x 123456:" + "A" * 35 + " y"), "x <token> y")


class TestRender(unittest.TestCase):
    def test_footer_escaped(self):
        t, pm = render.compose("hi", "a<b", "svc&")
        self.assertIn("svc&amp; · a&lt;b", t)
        self.assertEqual(pm, "HTML")

    def test_too_long_plain(self):
        t, pm = render.compose("<b>" + "x" * 5000 + "</b>", "h", "s")
        self.assertEqual(pm, "")
        self.assertLessEqual(len(t), render.TG_LIMIT)
        self.assertNotIn("<b>", t)
        self.assertTrue(t.endswith("s · h"))


class FakeServer:
    """EN: RESP server on a socket: answers every command with predefined bytes.
    RU: Сервер RESP на сокете: на каждую команду отвечает заранее заданными байтами.
    """

    def __init__(self, replies):
        self.replies = list(replies)
        self.sock = socket.socket()
        self.sock.bind(("127.0.0.1", 0))
        self.sock.listen(1)
        self.port = self.sock.getsockname()[1]
        self.got = []
        threading.Thread(target=self.run, daemon=True).start()

    def run(self):
        conn, _ = self.sock.accept()
        f = conn.makefile("rb")
        while self.replies:
            line = f.readline()
            if not line:
                return
            n = int(line[1:-2])
            args = []
            for _ in range(n):
                ln = int(f.readline()[1:-2])
                args.append(f.read(ln + 2)[:-2])
            self.got.append(args)
            conn.sendall(self.replies.pop(0))
        conn.close()


class TestResp(unittest.TestCase):
    def test_types(self):
        srv = FakeServer([b"+PONG\r\n", b"$5\r\nhello\r\n", b"$-1\r\n", b":7\r\n", b"*2\r\n$1\r\na\r\n$-1\r\n",
                          b"-ERR wrong\r\n"])
        r = Redis("127.0.0.1", srv.port)
        self.assertEqual(r.execute("PING"), "PONG")
        self.assertEqual(r.execute("GET", "k"), b"hello")
        self.assertIsNone(r.execute("GET", "x"))
        self.assertEqual(r.execute("INCR", "n"), 7)
        self.assertEqual(r.execute("MGET", "a", "b"), [b"a", None])
        with self.assertRaises(RedisError):
            r.execute("BAD")
        self.assertEqual(srv.got[1], [b"GET", b"k"])

    def test_unicode_args(self):
        srv = FakeServer([b"+OK\r\n"])
        r = Redis("127.0.0.1", srv.port)
        r.execute("SET", "ключ", "значение")
        self.assertEqual(srv.got[0][1].decode(), "ключ")


class TestRelay(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix="tv-relay-")
        self.cfg = RelayConfig({
            "TV_CLIENT_PC1": "CUSTOM|my-pc|" + sha256_hex("key-pc"),
            "TV_CORE_URL": "http://127.0.0.1:9", "TV_SPOOL_DIR": self.dir, "TV_RATE_PER_MIN": "100",
            "TV_DOWN_ALERT_AFTER": "30",
            "TG_BOT_TOKEN": "111111:" + "C" * 35, "TG_CHAT_ID": "-100555",
        })
        self.core_up = True
        self.posted = []
        self.direct = []

        def post(url, token, body):
            if not self.core_up:
                return 0, b""
            self.posted.append(json.loads(body))
            return 202, b'{"id":"1"}'

        def tg(bot, text, *a, **k):
            self.direct.append(text)
            return telegram.Result(telegram.OK, 200)

        self.relay = Relay(self.cfg, post=post, probe=lambda u: self.core_up, tg_send=tg, sleep=lambda s: None)

    def tearDown(self):
        shutil.rmtree(self.dir, ignore_errors=True)

    def b(self, text="t"):
        return json.dumps({"service": "hw-error-notify", "text": text}).encode()

    def test_auth_and_forward(self):
        self.assertEqual(self.relay.accept("плохой", self.b())[0], 401)
        self.assertEqual(self.relay.accept("key-pc", self.b())[0], 202)
        self.assertIn("ts", self.posted[0])

    def test_spool_when_core_down_and_order(self):
        self.core_up = False
        for i in range(3):
            self.assertEqual(self.relay.accept("key-pc", self.b(str(i))), (202, {"spooled": True}))
        self.assertEqual(len(self.relay.spool_files()), 3)
        self.assertTrue(all(oct(os.stat(os.path.join(self.dir, f)).st_mode)[-3:] == "600"
                            for f in self.relay.spool_files()))
        self.core_up = True
        self.relay.check()
        self.assertEqual([p["text"] for p in self.posted], ["0", "1", "2"])
        self.assertEqual(self.relay.spool_files(), [])

    def test_down_alert_once_and_recovery(self):
        self.core_up = False
        self.relay.accept("key-pc", self.b())
        self.relay.down_since = time.time() - 60
        self.relay.check()
        self.relay.check()
        self.assertEqual(len(self.direct), 1)
        self.assertIn("недоступно", self.direct[0])
        self.assertIn("мимо визора", self.direct[0])
        self.core_up = True
        self.relay.check()
        self.assertEqual(len(self.direct), 2)
        self.assertIn("снова доступно", self.direct[1])

    def test_auth_error_does_not_block_spool(self):
        # EN: a 401 from the core at the head of the queue must not block the queue
        # RU: 401 от ядра во главе очереди не должен держать очередь
        self.core_up = False
        for i in range(3):
            self.relay.accept("key-pc", self.b(str(i)))
        self.core_up = True
        real = self.relay.post
        calls = []

        def post(url, token, body):
            calls.append(1)
            return (401, b"") if len(calls) == 1 else real(url, token, body)

        self.relay.post = post
        self.assertTrue(self.relay.flush())
        self.assertEqual([p["text"] for p in self.posted], ["1", "2"])
        self.assertIn('reason="401"', self.relay.metrics_text())

    def test_stuck_queue_alert_while_core_answers(self):
        # EN: the core answers /healthz but does not accept (503) - warning by queue age
        # RU: ядро отвечает на /healthz, но не принимает (503) - предупреждение по возрасту очереди
        self.core_up = False
        self.relay.accept("key-pc", self.b())
        self.core_up = True
        self.relay.post = lambda url, token, body: (503, b"")
        old = self.relay.spool_files()[0]
        aged = "%020d-000000.json" % int((time.time() - 120) * 1e9)
        os.rename(os.path.join(self.dir, old), os.path.join(self.dir, aged))
        self.relay.check()
        self.assertEqual(len(self.direct), 1)
        self.assertIn("не уходит", self.direct[0])
        self.assertIn("503", self.direct[0])

    def test_flush_running_spools_new(self):
        self.relay.flush_lock.acquire()
        try:
            self.assertEqual(self.relay.accept("key-pc", self.b("x")), (202, {"spooled": True}))
            self.assertFalse(self.relay.flush())
        finally:
            self.relay.flush_lock.release()
        self.assertEqual(self.posted, [])
        self.relay.check()
        self.assertEqual([p["text"] for p in self.posted], ["x"])

    def test_rate_limit(self):
        self.cfg.rate_per_min = 2
        codes = [self.relay.accept("key-pc", self.b(str(i)))[0] for i in range(3)]
        self.assertEqual(codes, [202, 202, 429])

    def test_spool_overflow(self):
        self.cfg.spool_max = 10
        self.core_up = False
        for i in range(15):
            self.relay.accept("key-pc", self.b(str(i)))
        self.assertEqual(len(self.relay.spool_files()), 10)

    def test_core_url_required(self):
        env = {"TV_CLIENT_PC1": "CUSTOM|my-pc|" + sha256_hex("key-pc"), "TV_SPOOL_DIR": self.dir}
        with self.assertRaises(ConfigError):
            RelayConfig(env)
        with self.assertRaises(ConfigError):
            RelayConfig(dict(env, TV_CORE_URL="192.0.2.10:9890"))
        self.assertEqual(RelayConfig(dict(env, TV_CORE_URL="http://192.0.2.10:9890/")).core_url, "http://192.0.2.10:9890")


if __name__ == "__main__":
    unittest.main()
