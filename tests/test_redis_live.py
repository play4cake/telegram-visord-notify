"""EN: Against a real Redis (only when TV_TEST_REDIS=host:port is set; skipped during the image build).

  Checks what the fake Redis cannot confirm: MULTI/EXEC, BLMOVE, KEEPTTL, EXPIRE NX, maxmemory.
RU: Против настоящего Redis (только когда задан TV_TEST_REDIS=host:port; при сборке образа пропускается).

  Проверяет то, что поддельный Redis подтвердить не может: MULTI/EXEC, BLMOVE, KEEPTTL, EXPIRE NX, maxmemory.
"""

import json
import os
import time
import unittest

from telegram_visord.config import CoreConfig, sha256_hex
from telegram_visord.core import Core
from telegram_visord.resp import Redis
from tests.fakes import FakeTelegram

LIVE = os.environ.get("TV_TEST_REDIS", "")


@unittest.skipUnless(LIVE, "no TV_TEST_REDIS")
class TestLive(unittest.TestCase):
    def setUp(self):
        host, port = LIVE.split(":")
        self.r = Redis(host, int(port))
        self.r.execute("FLUSHALL")
        self.cfg = CoreConfig({
            "TV_CHAT_ID": "-1001234567", "TV_BOT_MAIN": "123456:" + "A" * 35, "TV_MIN_INTERVAL": "0",
            "TV_CLIENT_SERVER1": "MAIN|dc/host1|" + sha256_hex("k"), "TV_TTL_SECONDS": "600",
        })
        self.tg = FakeTelegram()
        self.core = Core(self.cfg, self.r, send=self.tg, sleep=lambda s: None)

    def test_full_cycle(self):
        code, resp = self.core.accept("k", json.dumps({"service": "x", "text": "привет"}).encode())
        self.assertEqual(code, 202)
        ttl = self.r.execute("TTL", "tv:msg:" + resp["id"])
        self.assertTrue(590 <= ttl <= 600)
        mid = self.core.store.claim("MAIN", 1)
        self.assertEqual(mid, resp["id"])
        self.core.process(self.cfg.bots["MAIN"], mid)
        self.assertEqual(self.core.store.get(mid)["status"], "sent")
        self.assertGreater(self.r.execute("TTL", "tv:msg:" + mid), 0)  # KEEPTTL kept the expiry · KEEPTTL сохранил срок
        self.assertEqual(self.core.store.depth("MAIN"), 0)

    def test_glue_cycle(self):
        """EN: 0.3.0: MULTI with DEL + SET NX + GET, appended lines list with TTL, glue before sending and by edit.
        RU: 0.3.0: MULTI с DEL + SET NX + GET, список дописанных строк с TTL, склейка до отправки и правкой.
        """
        from tests.test_glue import KUMA_DOWN, grafana
        c1, o1 = self.core.accept_hook("kuma", "k", json.dumps(KUMA_DOWN).encode())
        c2, o2 = self.core.accept_hook("grafana", "k", json.dumps(grafana()).encode())
        self.assertEqual((c1, c2), (202, 202))
        self.assertEqual(o2["glued_to"], o1["id"])
        keys = [k.decode() for k in self.r.execute("KEYS", "tv:gl:*")]
        self.assertEqual(len(keys), 1)
        self.assertTrue(1700 < self.r.execute("TTL", keys[0]) <= 1800)
        self.assertTrue(0 < self.r.execute("TTL", "tv:gla:" + o1["id"]) <= 600)
        for _ in range(2):
            self.core.process(self.cfg.bots["MAIN"], self.core.store.claim("MAIN", 1))
        self.assertEqual(len(self.tg.sent), 1)
        self.assertIn("Grafana подтверждает", self.tg.sent[0]["text"])
        self.assertEqual(self.core.store.get(o2["id"])["status"], "glued")
        # EN: the same target in state up removes the down key
        # RU: та же цель в состоянии up снимает ключ down
        from tests.test_glue import kuma_up
        self.core.accept_hook("kuma", "k", json.dumps(kuma_up()).encode())
        self.assertEqual(self.r.execute("EXISTS", keys[0]), 0)

    def test_blmove_timeout_returns_none(self):
        t = time.time()
        self.assertIsNone(self.core.store.claim("MAIN", 1))
        self.assertGreaterEqual(time.time() - t, 0.9)

    def test_storm_counter_has_ttl(self):
        for _ in range(3):
            self.core.store.storm_count("server1", "x", 60)
        self.assertTrue(0 < self.r.execute("TTL", "tv:rate:server1:x") <= 60)

    def test_maxmemory_policy(self):
        cfg = self.r.execute("CONFIG", "GET", "maxmemory-policy")
        self.assertEqual(cfg[1], b"volatile-ttl")

    def test_metrics(self):
        m = self.core.metrics_text()
        self.assertIn("tv_redis_up 1", m)
        self.assertIn("tv_redis_maxmemory_bytes 104857600", m)


if __name__ == "__main__":
    unittest.main()
