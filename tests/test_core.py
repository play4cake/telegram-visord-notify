import json
import time
import unittest

from telegram_visord import telegram
from telegram_visord.config import ConfigError, CoreConfig, sha256_hex
from telegram_visord.core import Core
from tests.fakes import FakeRedis, FakeTelegram

TOK = "123456:" + "A" * 35
TOK2 = "654321:" + "B" * 35


def env(**extra):
    e = {
        "TV_CHAT_ID": "-1001234567890",
        "TV_BOT_MAIN": TOK,
        "TV_BOT_CUSTOM": TOK2,
        "TV_CLIENT_SERVER1": "MAIN|dc/host1|" + sha256_hex("key-srv1"),
        "TV_CLIENT_PC1": "CUSTOM|my-pc|" + sha256_hex("key-pc"),
        "TV_CLIENT_HDDSTATS": "CUSTOM|desktop-hdd-stats|" + sha256_hex("key-hdd") + "|override",
        "TV_MIN_INTERVAL": "0",
        "TV_STORM_LIMIT": "5",
    }
    e.update(extra)
    return e


def body(**kw):
    d = {"service": "hw-error-notify", "text": "<b>ошибка</b>", "level": "warn"}
    d.update(kw)
    return json.dumps(d).encode()


class Base(unittest.TestCase):
    def make(self, script=None, **extra):
        self.cfg = CoreConfig(env(**extra))
        self.r = FakeRedis()
        self.tg = FakeTelegram(script)
        self.core = Core(self.cfg, self.r, send=self.tg, sleep=lambda s: None)
        return self.core

    def drain(self, bot="MAIN"):
        b = self.cfg.bots[bot]
        n = 0
        while True:
            mid = self.core.store.claim(bot, 0)
            if not mid:
                return n
            self.core.process(b, mid)
            n += 1


class TestConfig(unittest.TestCase):
    def test_ok(self):
        c = CoreConfig(env())
        self.assertEqual(set(c.bots), {"MAIN", "CUSTOM"})
        self.assertEqual(len(c.clients), 3)

    def test_unknown_bot(self):
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_CLIENT_X="NOPE|x|" + sha256_hex("x")))

    def test_bad_token(self):
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_BOT_MAIN="не токен"))

    def test_same_key_twice(self):
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_CLIENT_X="MAIN|x|" + sha256_hex("key-srv1")))

    def test_topics(self):
        c = CoreConfig(env(TV_TOPIC_INFRA="17", TV_TOPIC_JOBS="22"))
        self.assertEqual(c.topics, {"INFRA": 17, "JOBS": 22})
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_TOPIC_INFRA="abc"))


class TestAccept(Base):
    def test_auth(self):
        c = self.make()
        self.assertEqual(c.accept("плохой", body())[0], 401)
        self.assertEqual(c.accept("", body())[0], 401)

    def test_validation(self):
        c = self.make()
        self.assertEqual(c.accept("key-srv1", b"not json")[0], 400)
        self.assertEqual(c.accept("key-srv1", body(level="panic"))[0], 400)
        self.assertEqual(c.accept("key-srv1", body(text=""))[0], 400)
        self.assertEqual(c.accept("key-srv1", body(topic="NOPE"))[0], 400)
        self.assertEqual(c.accept("key-srv1", body(reply_markup={"keyboard": []}))[0], 400)
        self.assertEqual(c.accept("key-srv1", body(silent="yes"))[0], 400)

    def test_queue_and_send_with_footer(self):
        c = self.make()
        code, resp = c.accept("key-srv1", body())
        self.assertEqual(code, 202)
        self.assertEqual(self.drain(), 1)
        sent = self.tg.sent[0]
        self.assertIn("<b>ошибка</b>", sent["text"])
        self.assertIn("<i>hw-error-notify · dc/host1</i>", sent["text"])
        self.assertFalse(sent["silent"])
        m = c.store.get(resp["id"])
        self.assertEqual(m["status"], "sent")

    def test_info_is_silent(self):
        c = self.make()
        c.accept("key-srv1", body(level="info"))
        self.drain()
        self.assertTrue(self.tg.sent[0]["silent"])

    def test_exact_duplicate(self):
        c = self.make()
        self.assertEqual(c.accept("key-srv1", body())[0], 202)
        code, resp = c.accept("key-srv1", body())
        self.assertEqual((code, resp), (200, {"duplicate": True}))

    def test_dedup_key(self):
        c = self.make()
        self.assertEqual(c.accept("key-srv1", body(dedup="disk-sda", text="1"))[0], 202)
        self.assertEqual(c.accept("key-srv1", body(dedup="disk-sda", text="2"))[0], 200)

    def test_override_host(self):
        c = self.make()
        c.accept("key-hdd", body(service="desktop-hdd-stats", host="pc-2"))
        c.accept("key-pc", body(host="чужой"))
        self.drain("CUSTOM")
        self.assertIn("desktop-hdd-stats · pc-2", self.tg.sent[0]["text"])
        # EN: without override the host is not changed
        # RU: без override host не меняется
        self.assertIn("hw-error-notify · my-pc", self.tg.sent[1]["text"])

    def test_redis_down_503(self):
        c = self.make()
        self.r.up = False
        self.assertEqual(c.accept("key-srv1", body())[0], 503)

    def test_failed_enqueue_releases_dedup(self):
        # EN: dedup keys are released when enqueueing fails, so a retry after 503 is not a duplicate
        # RU: ключи дублей снимаются, если запись в очередь не удалась, поэтому повтор после 503 - не дубль
        c = self.make()
        real = c.store.enqueue

        def broken(msg, now=None):
            raise ConnectionError("redis down")

        c.store.enqueue = broken
        self.assertEqual(c.accept("key-srv1", body(dedup="disk-sda"))[0], 503)
        c.store.enqueue = real
        self.assertEqual(c.accept("key-srv1", body(dedup="disk-sda"))[0], 202)

    def test_buttons_and_topic(self):
        c = self.make(TV_TOPIC_GITHUB="42")
        rm = {"inline_keyboard": [[{"text": "Профиль", "url": "https://github.com/example"}]]}
        c.accept("key-srv1", body(service="github-notify", reply_markup=rm))
        self.drain()
        self.assertEqual(self.tg.sent[0]["reply_markup"], rm)
        self.assertEqual(self.tg.sent[0]["thread_id"], 42)

    def test_no_topic_configured_goes_general(self):
        c = self.make()
        c.accept("key-srv1", body())
        self.drain()
        self.assertIsNone(self.tg.sent[0]["thread_id"])


class TestServiceVersion(Base):
    """EN: 0.4.0: «name X.Y.Z» - in full in the footer, without the version in metrics/storm/duplicates.
    RU: 0.4.0: «имя X.Y.Z» - целиком в подписи, без версии в метриках/шторме/дублях.
    """
    def test_service_key(self):
        from telegram_visord.core import service_key
        for full, key in (("snapd-daily-cleaner 1.5.0", "snapd-daily-cleaner"), ("container-notify 1.3.0", "container-notify"),
                          ("tv v0.4.0", "tv"), ("x 1.2.3-rc1", "x"), ("hw-error-notify", "hw-error-notify"),
                          ("Grafana 2", "Grafana 2"), ("1.2.3", "1.2.3"), ("  a 1.0  ", "a")):
            self.assertEqual(service_key(full), key, full)

    def test_footer_full_metrics_key(self):
        c = self.make()
        c.accept("key-srv1", body(service="snapd-daily-cleaner 1.5.0"))
        self.drain()
        self.assertIn("<i>snapd-daily-cleaner 1.5.0 · dc/host1</i>", self.tg.sent[0]["text"])
        self.assertEqual(c.reg.get("tv_received_total", via="direct", client="server1", service="snapd-daily-cleaner",
                                   level="warn"), 1)
        self.assertEqual(c.reg.get("tv_received_total", via="direct", client="server1", service="snapd-daily-cleaner 1.5.0",
                                   level="warn"), 0)

    def test_duplicate_across_versions(self):
        c = self.make()
        self.assertEqual(c.accept("key-srv1", body(service="a 1.0.0"))[0], 202)
        # EN: same text, same service
        # RU: тот же текст, та же служба
        self.assertEqual(c.accept("key-srv1", body(service="a 1.1.0"))[0], 200)

    def test_storm_counts_all_versions(self):
        self.make()
        for i in range(8):
            self.core.accept("key-srv1", body(service="s 1.%d.0" % i, text="w%d" % i))
        self.drain()
        self.assertEqual(len(self.tg.sent), 5)

    def test_old_queue_message_without_skey(self):
        from telegram_visord.core import skey
        self.assertEqual(skey({"service": "snapd-daily-cleaner 1.4.0"}), "snapd-daily-cleaner")


class TestSendOutcomes(Base):
    def test_retry_then_ok(self):
        self.make([telegram.Result(telegram.RETRY, 0), telegram.Result(telegram.RETRY, 429, 3)])
        self.core.accept("key-srv1", body())
        self.drain()
        self.assertEqual(len(self.tg.sent), 3)

    def test_broken_waits_not_dropped(self):
        self.make([telegram.Result(telegram.BROKEN, 403, 0, "bot was kicked")] * 2)
        code, resp = self.core.accept("key-srv1", body())
        self.drain()
        self.assertEqual(len(self.tg.sent), 3)
        self.assertEqual(self.core.store.get(resp["id"])["status"], "sent")

    def test_drop_bad_message(self):
        self.make([telegram.Result(telegram.DROP, 400, 0, "message is too long")])
        code, resp = self.core.accept("key-srv1", body())
        self.drain()
        self.assertEqual(self.core.store.get(resp["id"])["status"], "dropped")
        self.assertEqual(self.core.store.depth("MAIN"), 0)

    def test_parse_error_resends_plain(self):
        self.make([telegram.Result(telegram.DROP, 400, 0, "can't parse entities", parse_error=True)])
        self.core.accept("key-srv1", body())
        self.drain()
        self.assertEqual(len(self.tg.sent), 2)
        self.assertEqual(self.tg.sent[1]["parse_mode"], "")
        self.assertNotIn("<b>", self.tg.sent[1]["text"])

    def test_thread_error_goes_general(self):
        self.make([telegram.Result(telegram.DROP, 400, 0, "message thread not found", thread_error=True)],
                  TV_TOPIC_HARDWARE="9")
        self.core.accept("key-srv1", body())
        self.drain()
        self.assertEqual([s["thread_id"] for s in self.tg.sent], [9, None])

    def test_expired_message_skipped(self):
        self.make()
        self.core.accept("key-srv1", body())
        self.r.expire_all()
        self.drain()
        self.assertEqual(self.tg.sent, [])

    def test_recover_after_crash(self):
        self.make()
        self.core.accept("key-srv1", body(text="1"))
        self.core.accept("key-srv1", body(text="2"))
        mid = self.core.store.claim("MAIN", 0)  # «crashed» while sending · «упали» посреди отправки
        self.assertTrue(mid)
        self.assertEqual(self.core.store.recover("MAIN"), 1)
        self.drain()
        self.assertTrue(self.tg.sent[0]["text"].startswith("1"))

    def test_delay_note(self):
        self.make()
        self.core.accept("key-srv1", body(ts=time.time() - 900))
        self.drain()
        self.assertIn("задержано на 15 мин", self.tg.sent[0]["text"])


class TestStorm(Base):
    def test_storm_digest_except_crit(self):
        self.make()
        for i in range(8):
            self.core.accept("key-srv1", body(text="w%d" % i))
        for i in range(3):
            self.core.accept("key-srv1", body(text="c%d" % i, level="crit"))
        self.drain()
        self.assertEqual(len(self.tg.sent), 5 + 3)  # 5 regular + all crit · 5 обычных + все crit
        self.assertEqual(self.core.flush_digests(now=time.time() + 120), 1)
        self.drain()
        digest = self.tg.sent[-1]["text"]
        self.assertIn("Шторм: ещё 3", digest)
        self.assertIn("w7", digest)

    def test_storm_off(self):
        self.make(TV_STORM_LIMIT="0")
        for i in range(10):
            self.core.accept("key-srv1", body(text="w%d" % i))
        self.drain()
        self.assertEqual(len(self.tg.sent), 10)


class TestMetricsRecent(Base):
    def test_metrics(self):
        self.make()
        self.core.accept("key-srv1", body())
        self.drain()
        m = self.core.metrics_text()
        self.assertIn('tv_sent_total{bot="MAIN",client="server1",level="warn",service="hw-error-notify"} 1', m)
        self.assertIn('tv_queue_depth{bot="MAIN"} 0', m)
        self.assertIn("tv_redis_maxmemory_bytes 104857600", m)
        self.assertNotIn(TOK, m)

    def test_recent(self):
        self.make()
        self.core.accept("key-srv1", body(text="<b>диск</b> sda"))
        self.drain()
        rows = self.core.recent(10)
        self.assertEqual(rows[0]["text"], "диск sda")
        self.assertEqual(rows[0]["status"], "sent")
        self.assertEqual(rows[0]["host"], "dc/host1")


if __name__ == "__main__":
    unittest.main()
