"""EN: 0.2.0: Kuma / Grafana / Beszel webhooks -> gateway message (adapters in hooks.py and core intake).
RU: 0.2.0: вебхуки Kuma / Grafana / Beszel -> сообщение визора (адаптеры в hooks.py и приём ядра).
"""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from telegram_visord import hooks
from telegram_visord.config import ConfigError, CoreConfig, sha256_hex
from telegram_visord.core import make_handler
from tests.test_core import Base, env

TZ = hooks.tz_from("+04:00")

KUMA_DOWN = {
    "heartbeat": {"monitorID": 263, "status": 0, "time": "2026-12-27 21:43:00.123", "msg": "connect ECONNREFUSED <x>",
                  "important": True, "duration": 60, "localDateTime": "2026-12-28 01:43:00", "timezone": "Asia/Dubai"},
    "monitor": {"id": 263, "name": "web@nextcloud \\ cloud.example.com", "url": "https://cloud.example.com/status.php",
                "hostname": None, "port": None, "type": "http"},
    "msg": "[web@nextcloud] [🔴 Down] connect ECONNREFUSED",
}
KUMA_UP = {
    "heartbeat": {"monitorID": 12, "status": 1, "msg": "OK", "localDateTime": "2026-12-28 01:50:00",
                  "time": "2026-12-27 21:50:00.000", "lastDownTime": "2026-12-27 20:25:30"},
    "monitor": {"id": 12, "name": "valheim", "url": "https://", "hostname": "192.0.2.10", "port": 2456, "type": "port"},
    "msg": "[valheim] [✅ Up] OK",
}
GRAFANA_FIRING = {
    "receiver": "visord", "status": "firing", "groupKey": "{}:{alertname=\"x\"}", "version": "1",
    "commonLabels": {"alertname": "Blackbox down", "source": "site-b"},
    "alerts": [{
        "status": "firing",
        "labels": {"alertname": "Blackbox down", "instance": "https://alerts.example.com/healthz", "job": "blackbox",
                   "source": "site-b"},
        "annotations": {"summary": "<script> нет ответа"},
        "startsAt": "2026-12-27T21:40:00.123456789Z", "endsAt": "0001-01-01T00:00:00Z",
    }],
}
GRAFANA_MIXED = {
    "status": "firing", "commonLabels": {},
    "alerts": [
        {"status": "resolved", "labels": {"kuma_name": "cs-s #1", "instance": "192.0.2.10:27015", "severity": "warning"},
         "annotations": {"summary": "скрыто при kuma_name"}, "startsAt": "2026-12-27T20:00:00Z",
         "endsAt": "2026-12-27T21:00:00Z"},
        {"status": "firing", "labels": {"alertname": "github api rate low", "severity": "warning"},
         "annotations": {}, "startsAt": "2026-12-27T21:00:00Z"},
    ],
}


class Adapters(unittest.TestCase):
    def test_kuma_down(self):
        m = hooks.kuma(KUMA_DOWN, TZ)
        self.assertEqual((m["service"], m["level"], m["silent"]), ("uptime-kuma", "crit", False))
        self.assertIn("🔴 <b>СЕРВИС НЕДОСТУПЕН</b>", m["text"])
        self.assertIn("web@nextcloud \\ cloud.example.com", m["text"])
        self.assertIn("<code>https://cloud.example.com/status.php</code>", m["text"])
        self.assertIn("ECONNREFUSED &lt;x&gt;", m["text"])        # source text is escaped · текст источника экранирован
        self.assertIn("⏱ С 2026-12-28 01:43:00", m["text"])
        self.assertNotIn("host", m)

    def test_kuma_up_port(self):
        m = hooks.kuma(KUMA_UP, TZ)
        self.assertEqual(m["level"], "info")
        self.assertFalse(m["silent"])                            # recoveries are loud · восстановления со звуком
        self.assertIn("🟢", m["text"])
        self.assertIn("<code>192.0.2.10:2456</code>", m["text"])
        self.assertIn("✅ Восстановлено в 2026-12-28 01:50:00", m["text"])
        self.assertNotIn("📝", m["text"])                        # «OK» is not repeated · «OK» не повторяется
        self.assertIn("⏳ Простой: 1 ч 24 мин", m["text"])

    def test_kuma_test_button(self):
        m = hooks.kuma({"heartbeat": None, "monitor": None, "msg": "Uptime Kuma Webhook Testing"}, TZ)
        self.assertEqual(m["level"], "info")
        self.assertIn("Testing", m["text"])
        with self.assertRaises(hooks.HookError):
            hooks.kuma({"heartbeat": None}, TZ)
        with self.assertRaises(hooks.HookError):
            hooks.kuma([1], TZ)

    def test_grafana_firing(self):
        # EN: no TV_GRAFANA_HOSTS map
        # RU: нет карты TV_GRAFANA_HOSTS
        self.assertNotIn("host", hooks.grafana(GRAFANA_FIRING, TZ))
        m = hooks.grafana(GRAFANA_FIRING, TZ, {"site-b": "vps-2"})
        self.assertEqual((m["service"], m["level"], m["host"]), ("grafana", "crit", "vps-2"))
        self.assertIn("🔴 <b>СЕРВИС НЕДОСТУПЕН</b>", m["text"])
        self.assertIn("<b>Blackbox down: blackbox</b>", m["text"])
        self.assertIn("&lt;script&gt;", m["text"])
        self.assertIn("⏱ С 28.12 01:40:00", m["text"])          # UTC 21:40 shown in +04:00 · UTC 21:40 показано в +04:00

    def test_grafana_mixed_and_severity(self):
        m = hooks.grafana(GRAFANA_MIXED, TZ)
        self.assertEqual(m["level"], "warn")                     # firing with severity=warning · firing с severity=warning
        self.assertNotIn("host", m)
        self.assertIn("✅ Восстановлено в 28.12 01:00:00", m["text"])
        self.assertIn("<b>cs-s #1</b>", m["text"])
        self.assertNotIn("скрыто при kuma_name", m["text"])
        resolved = dict(GRAFANA_MIXED, alerts=GRAFANA_MIXED["alerts"][:1])
        self.assertEqual(hooks.grafana(resolved, TZ)["level"], "info")

    def test_grafana_many_and_bad(self):
        many = dict(GRAFANA_FIRING, alerts=GRAFANA_FIRING["alerts"] * 13)
        self.assertIn("… и ещё 3", hooks.grafana(many, TZ)["text"])
        for bad in ({}, {"alerts": []}, {"alerts": "x"}, []):
            with self.assertRaises(hooks.HookError):
                hooks.grafana(bad, TZ)

    def test_beszel_connection(self):
        m = hooks.beszel({"title": "Connection to host1 is down 🔴", "message": "Connection to host1 is down",
                          "link": "https://beszel.example/system/host1", "linktext": "View host1"}, TZ)
        self.assertEqual((m["service"], m["level"], m["host"]), ("beszel", "crit", "host1"))
        self.assertIn("Связь с host1 потеряна", m["text"])
        # EN: the title is not repeated
        # RU: заголовок не повторяется
        self.assertNotIn("\nConnection to host1 is down", m["text"])
        self.assertIn('<a href="https://beszel.example/system/host1">View host1</a>', m["text"])
        up = hooks.beszel({"title": "Connection to host1 is up ✅", "message": "Connection to host1 is up"}, TZ)
        self.assertEqual((up["level"], up["silent"]), ("info", False))

    def test_beszel_link_in_message_and_other_titles(self):
        m = hooks.beszel({"title": "Connection to host2 is down 🔴",
                          "message": "Connection to host2 is down\n\nhttps://beszel.example/system/host2"}, TZ)
        self.assertEqual(m["text"].count("Connection to"), 0)
        self.assertIn('href="https://beszel.example/system/host2"', m["text"])
        s = hooks.beszel({"title": "SMART /dev/sda on pc2: FAILED", "message": "x"}, TZ)
        self.assertEqual((s["level"], s["host"]), ("crit", "pc2"))
        p = hooks.beszel({"title": "Storage pool tank on host1: resilvering", "message": "x"}, TZ)
        self.assertEqual((p["level"], p["host"]), ("warn", "host1"))
        d = hooks.beszel({"title": "3 system(s) down: a, b, c", "message": "x"}, TZ)
        self.assertEqual(d["level"], "crit")
        self.assertNotIn("host", d)

    def test_beszel_metric_and_text(self):
        m = hooks.beszel({"Title": "pc1 CPU usage above threshold",
                          "Message": "CPU usage averaged 91.20% for the previous 10 minutes."}, TZ)
        self.assertEqual((m["level"], m["host"]), ("warn", "pc1"))
        self.assertIn("averaged 91.20%", m["text"])
        below = hooks.beszel({"title": "pc1 Disk usage below threshold", "message": "x"}, TZ)
        self.assertEqual(below["level"], "info")
        plain = hooks.beszel("просто текст <b>", TZ)
        self.assertIn("просто текст &lt;b&gt;", plain["text"])
        bad_link = hooks.beszel({"title": "t", "message": "m", "link": "javascript:alert(1)"}, TZ)
        self.assertNotIn("href", bad_link["text"])
        with self.assertRaises(hooks.HookError):
            hooks.beszel({"foo": 1}, TZ)

    def test_tz(self):
        self.assertEqual(hooks.tz_from("bad"), hooks.timezone.utc)
        self.assertEqual(hooks.fmt_time(hooks.parse_iso("2026-12-27T21:40:00Z"), hooks.tz_from("-01:30")), "27.12 20:10:00")
        self.assertIsNone(hooks.parse_iso("0001-01-01T00:00:00Z"))


class CoreHooks(Base):
    def setUp(self):
        self.make(TV_CLIENT_HOOKS="MAIN|dc/host1|" + sha256_hex("key-hooks") + "|override", TV_GRAFANA_HOSTS="site-b=vps-2")

    def test_kuma_via_core_with_footer(self):
        code, obj = self.core.accept_hook("kuma", "key-hooks", json.dumps(KUMA_DOWN).encode())
        self.assertEqual(code, 202, obj)
        self.assertEqual(self.drain(), 1)
        sent = self.tg.sent[0]
        self.assertFalse(sent["silent"])
        self.assertTrue(sent["text"].rstrip().endswith("<i>uptime-kuma · dc/host1</i>"))
        self.assertIn('tv_hooks_total{code="202",source="kuma"} 1', self.core.metrics_text())

    def test_grafana_host_override(self):
        code, _ = self.core.accept_hook("grafana", "key-hooks", json.dumps(GRAFANA_FIRING).encode())
        self.assertEqual(code, 202)
        self.drain()
        self.assertIn("<i>grafana · vps-2</i>", self.tg.sent[0]["text"])

    def test_host_ignored_without_override(self):
        code, _ = self.core.accept_hook("grafana", "key-srv1", json.dumps(GRAFANA_FIRING).encode())
        self.assertEqual(code, 202)
        self.drain()
        self.assertIn("<i>grafana · dc/host1</i>", self.tg.sent[0]["text"])

    def test_errors(self):
        b = json.dumps(KUMA_DOWN).encode()
        self.assertEqual(self.core.accept_hook("kuma", "", b)[0], 401)
        self.assertEqual(self.core.accept_hook("kuma", "wrong", b)[0], 401)
        self.assertEqual(self.core.accept_hook("zabbix", "key-hooks", b)[0], 404)
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b"not json")[0], 400)
        self.assertEqual(self.core.accept_hook("grafana", "key-hooks", b'{"alerts": []}')[0], 400)
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b"\xff\xfe")[0], 400)
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b"x" * (1100 * 1024))[0], 413)
        self.assertEqual(self.tg.sent, [])
        m = self.core.metrics_text()
        self.assertIn('source="unknown"', m)
        self.assertIn('code="401"', m)

    def test_beszel_plain_text_body(self):
        code, _ = self.core.accept_hook("beszel", "key-hooks", "Connection to host2 is down 🔴".encode())
        self.assertEqual(code, 202)
        self.drain()
        self.assertIn("beszel", self.tg.sent[0]["text"])

    def test_silent_override(self):
        b = json.dumps(KUMA_DOWN).encode()
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b, silent=True)[0], 202)
        self.drain()
        self.assertTrue(self.tg.sent[0]["silent"])

    def test_duplicate_glued(self):
        b = json.dumps(KUMA_DOWN).encode()
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b)[0], 202)
        self.assertEqual(self.core.accept_hook("kuma", "key-hooks", b), (200, {"duplicate": True}))

    def test_tz_config(self):
        self.assertEqual(CoreConfig(env()).hook_tz, "+00:00")
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_HOOK_TZ="Asia/Dubai"))
        self.assertEqual(CoreConfig(env(TV_GRAFANA_HOSTS="a=host one, b=h2")).grafana_hosts, {"a": "host one", "b": "h2"})
        with self.assertRaises(ConfigError):
            CoreConfig(env(TV_GRAFANA_HOSTS="no-equals-sign"))


class HttpHooks(Base):
    """EN: Through real HTTP: route /v1/hook/<source>, key in the header or ?token=.
    RU: Через настоящий HTTP: маршрут /v1/hook/<источник>, ключ в заголовке или ?token=.
    """

    def setUp(self):
        self.make(TV_CLIENT_HOOKS="MAIN|dc/host1|" + sha256_hex("key-hooks") + "|override")
        self.srv = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(self.core))
        threading.Thread(target=self.srv.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True).start()
        self.url = "http://127.0.0.1:%d" % self.srv.server_address[1]

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()

    def post(self, path, body, headers=None):
        req = urllib.request.Request(self.url + path, body, headers or {}, method="POST")
        try:
            with urllib.request.urlopen(req, timeout=5) as r:
                return r.status
        except urllib.error.HTTPError as e:
            e.close()
            return e.code

    def test_bearer_and_query_token(self):
        b = json.dumps(KUMA_DOWN).encode()
        self.assertEqual(self.post("/v1/hook/kuma", b, {"Authorization": "Bearer key-hooks"}), 202)
        b2 = json.dumps(dict(KUMA_UP)).encode()
        self.assertEqual(self.post("/v1/hook/kuma?token=key-hooks", b2), 202)
        self.assertEqual(self.post("/v1/hook/kuma?token=bad", b2), 401)
        self.assertEqual(self.post("/v1/hook/nope?token=key-hooks", b2), 404)
        self.assertEqual(self.post("/v1/other", b2), 404)
        self.assertEqual(self.drain(), 2)

    def test_silent_query(self):
        b = json.dumps(KUMA_DOWN).encode()
        self.assertEqual(self.post("/v1/hook/kuma?token=key-hooks&silent=1", b), 202)
        b2 = json.dumps(GRAFANA_FIRING).encode()
        self.assertEqual(self.post("/v1/hook/grafana?silent=bad", b2, {"Authorization": "Bearer key-hooks"}), 202)
        self.drain()
        # EN: bad -> as the adapter set
        # RU: неверное значение -> как решил адаптер
        self.assertEqual([m["silent"] for m in self.tg.sent], [True, False])

    def test_send_still_works(self):
        b = json.dumps({"service": "x", "text": "t"}).encode()
        self.assertEqual(self.post("/v1/send", b, {"Authorization": "Bearer key-srv1"}), 202)
        # EN: /v1/send takes the key only from the header
        # RU: /v1/send берёт ключ только из заголовка
        self.assertEqual(self.post("/v1/send?token=key-srv1", b), 401)


class GrafanaInfoTest(unittest.TestCase):
    """EN: 0.5.0: severity=info is news, not an outage: own header, silent, no glue.
    RU: 0.5.0: severity=info - новость, а не авария: своя шапка, без звука, без склейки.
    """
    INFO = {"status": "firing", "commonLabels": {"kuma_name": "x", "severity": "info"}, "alerts": [
        {"status": "firing", "startsAt": "2026-12-27T21:00:00Z", "endsAt": "0001-01-01T00:00:00Z",
         "labels": {"alertname": "Mod update", "severity": "info", "server": "srv", "game": "valheim"},
         "annotations": {"title": "Вышло <обновление> мода", "summary": "1.0 -> 1.1"}}]}

    def test_firing(self):
        m = hooks.grafana(self.INFO, TZ)
        self.assertEqual((m["level"], m["silent"]), ("info", True))
        self.assertTrue(m["text"].startswith("🔵 <b>Вышло &lt;обновление&gt; мода</b>\n"))
        self.assertIn("📝 1.0 -&gt; 1.1", m["text"])
        self.assertNotIn("НЕДОСТУПЕН", m["text"])
        self.assertNotIn("🔗", m["text"])
        self.assertNotIn("_glue", m)

    def test_resolved_and_no_title(self):
        a = dict(self.INFO["alerts"][0], status="resolved", endsAt="2026-12-27T21:30:00Z", annotations={})
        m = hooks.grafana({"alerts": [a]}, TZ)
        self.assertTrue(m["text"].startswith("☑️ <b>Закрыто: Mod update</b>"))
        self.assertNotIn("ВОССТАНОВЛЕН", m["text"])
        self.assertTrue(m["silent"])

    def test_mixed_with_outage_is_loud(self):
        m = hooks.grafana({"alerts": self.INFO["alerts"] + GRAFANA_FIRING["alerts"]}, TZ)
        self.assertEqual((m["level"], m["silent"]), ("crit", False))
        self.assertIn("🔵", m["text"])
        self.assertIn("🔴 <b>СЕРВИС НЕДОСТУПЕН</b>", m["text"])


if __name__ == "__main__":
    unittest.main()
