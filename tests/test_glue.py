"""EN: 0.3.0: Kuma + Grafana glue into one card per target (core._glue_*, hooks «_glue», telegram.edit).
RU: 0.3.0: склейка Kuma + Grafana в одну карточку на цель (core._glue_*, hooks «_glue», telegram.edit).
"""
import copy
import json
import unittest

from telegram_visord import hooks, telegram
from telegram_visord.config import sha256_hex
from tests.test_core import Base
from tests.test_hooks import KUMA_DOWN, KUMA_UP, TZ

NAME = "web@nextcloud \\ cloud.example.com"


def grafana(status="firing", name=NAME, severity=None):
    lb = {"alertname": "Kuma target down", "kuma_name": name, "instance": "https://cloud.example.com"}
    if severity:
        lb["severity"] = severity
    common = dict(lb)
    if name is None:
        lb.pop("kuma_name")
        common.pop("kuma_name")
    return {"status": status, "commonLabels": common,
            "alerts": [{"status": status, "labels": lb, "annotations": {},
                        "startsAt": "2026-12-27T21:40:00Z", "endsAt": "2026-12-27T21:55:00Z"}]}


def kuma_up(name=NAME):
    p = copy.deepcopy(KUMA_UP)
    p["monitor"]["name"] = name
    return p


class Adapters(unittest.TestCase):
    def test_glue_fields(self):
        self.assertEqual(hooks.kuma(KUMA_DOWN, TZ)["_glue"], {"key": NAME, "state": "down", "source": "kuma"})
        self.assertEqual(hooks.kuma(KUMA_UP, TZ)["_glue"]["state"], "up")
        self.assertEqual(hooks.grafana(grafana(), TZ)["_glue"], {"key": NAME, "state": "down", "source": "grafana"})
        self.assertEqual(hooks.grafana(grafana("resolved"), TZ)["_glue"]["state"], "up")

    def test_no_glue_fields(self):
        self.assertNotIn("_glue", hooks.grafana(grafana(name=None), TZ))                 # no kuma_name · нет kuma_name
        pending = copy.deepcopy(KUMA_DOWN)
        pending["heartbeat"]["status"] = 2
        self.assertNotIn("_glue", hooks.kuma(pending, TZ))                               # pending · «под вопросом»
        self.assertNotIn("_glue", hooks.kuma({"msg": "Testing"}, TZ))                    # test button · кнопка теста
        mixed = grafana()
        mixed["alerts"].append(dict(mixed["alerts"][0], status="resolved"))
        self.assertNotIn("_glue", hooks.grafana(mixed, TZ))                              # mixed states · разные состояния

    def test_norm(self):
        self.assertEqual(hooks.glue_norm("  Web@NextCloud   \\ Cloud "), "web@nextcloud \\ cloud")


class Telegram(unittest.TestCase):
    def test_message_id_and_not_modified(self):
        r = telegram.classify(200, b'{"ok":true,"result":{"message_id":777,"chat":{"id":-1}}}')
        self.assertEqual((r.outcome, r.message_id), (telegram.OK, 777))
        r = telegram.classify(400, b'{"ok":false,"description":"Bad Request: message is not modified: specified '
                                   b'new message content and reply markup are exactly the same"}')
        self.assertEqual(r.outcome, telegram.OK)
        r = telegram.classify(400, b'{"ok":false,"description":"Bad Request: message to edit not found"}')
        self.assertEqual(r.outcome, telegram.DROP)


class Glue(Base):
    def setUp(self):
        self.make(TV_CLIENT_HOOKS="MAIN|dc/host1|" + sha256_hex("key-hooks") + "|override")

    def hook(self, source, payload, silent=None):
        return self.core.accept_hook(source, "key-hooks", json.dumps(payload).encode(), silent=silent)

    def metric(self, line):
        return line in self.core.metrics_text()

    def test_race_first_still_queued(self):
        """EN: Both arrived while the first is queued: the line goes out with the first card, no edit.
        RU: Обе пришли, пока первая в очереди: строка уходит вместе с первой карточкой, правки нет.
        """
        c1, o1 = self.hook("kuma", KUMA_DOWN)
        c2, o2 = self.hook("grafana", grafana(name="  WEB@nextcloud   \\ cloud.example.com "))
        self.assertEqual((c1, c2), (202, 202))
        self.assertEqual(o2["glued_to"], o1["id"])
        self.assertEqual(self.drain(), 2)
        self.assertEqual(len(self.tg.sent), 1)
        self.assertEqual(self.tg.edits, [])
        text = self.tg.sent[0]["text"]
        self.assertIn("СЕРВИС НЕДОСТУПЕН", text)
        self.assertIn("➕ <i>Grafana подтверждает · ", text)
        # EN: one footer, at the bottom
        # RU: подпись одна, внизу
        self.assertEqual(text.count("<i>uptime-kuma · dc/host1</i>"), 1)
        self.assertTrue(text.rstrip().endswith("<i>uptime-kuma · dc/host1</i>"))
        self.assertEqual(self.core.store.get(o2["id"])["status"], "glued")
        self.assertTrue(self.metric('tv_glued_total{how="queued",source="grafana"} 1'))
        rec = {r["service"]: r for r in self.core.recent(10)}
        self.assertEqual(rec["grafana"]["glued_to"], o1["id"])
        self.assertEqual(rec["uptime-kuma"]["glued_to"], "")

    def test_edit_by_message_id(self):
        """EN: The first was already sent: the second is appended by editing message_id.
        RU: Первая уже отправлена: вторая дописывается правкой по message_id.
        """
        _, o1 = self.hook("grafana", grafana())
        self.drain()
        first = self.core.store.get(o1["id"])
        self.assertEqual(first["tg_id"], 101)
        _, o2 = self.hook("kuma", KUMA_DOWN)
        self.assertEqual(o2["glued_to"], o1["id"])
        self.drain()
        self.assertEqual(len(self.tg.sent), 1)
        self.assertEqual(len(self.tg.edits), 1)
        e = self.tg.edits[0]
        self.assertEqual((e["message_id"], e["parse_mode"]), (101, "HTML"))
        self.assertIn("➕ <i>Uptime Kuma подтверждает · ", e["text"])
        self.assertTrue(e["text"].rstrip().endswith("<i>grafana · dc/host1</i>"))
        self.assertLessEqual(len(e["text"]), 4096)
        self.assertEqual(self.core.store.get(o1["id"])["glued_n"], 1)
        self.assertTrue(self.metric('tv_glued_total{how="edit",source="kuma"} 1'))

    def test_edit_error_sends_separately(self):
        _, o1 = self.hook("kuma", KUMA_DOWN)
        self.drain()
        self.tg.edit_script = [telegram.Result(telegram.DROP, 400, 0, "message to edit not found")]
        _, o2 = self.hook("grafana", grafana())
        self.drain()
        self.assertEqual(len(self.tg.edits), 1)
        self.assertEqual(len(self.tg.sent), 2)
        self.assertIn("<i>grafana · dc/host1</i>", self.tg.sent[1]["text"])
        self.assertNotIn("➕", self.tg.sent[1]["text"])
        self.assertEqual(self.core.store.get(o2["id"])["status"], "sent")
        self.assertTrue(self.metric('tv_glue_separate_total{reason="edit_failed",source="grafana"} 1'))

    def test_edit_broken_bot_sends_separately(self):
        self.hook("kuma", KUMA_DOWN)
        self.drain()
        self.tg.edit_script = [telegram.Result(telegram.BROKEN, 403, 0, "bot was kicked")]
        self.hook("grafana", grafana())
        self.drain()
        self.assertEqual(len(self.tg.sent), 2)

    def test_edit_retry_then_ok(self):
        self.hook("kuma", KUMA_DOWN)
        self.drain()
        self.tg.edit_script = [telegram.Result(telegram.RETRY, 429, 2)]
        self.hook("grafana", grafana())
        self.drain()
        self.assertEqual(len(self.tg.edits), 2)
        self.assertEqual(len(self.tg.sent), 1)

    def test_different_states_are_separate(self):
        self.hook("kuma", KUMA_DOWN)
        _, o2 = self.hook("grafana", grafana("resolved"))
        self.assertNotIn("glued_to", o2)
        self.drain()
        self.assertEqual(len(self.tg.sent), 2)
        self.assertEqual(self.tg.edits, [])

    def test_state_change_closes_window(self):
        """EN: down -> up from Kuma, then a late down from Grafana: it does not stick to the old down.
        RU: down -> up от Kuma, потом запоздалый down от Grafana: к старому down он не прилипает.
        """
        self.hook("kuma", KUMA_DOWN)
        self.hook("kuma", kuma_up())
        _, o3 = self.hook("grafana", grafana())
        self.assertNotIn("glued_to", o3)
        self.drain()
        self.assertEqual(len(self.tg.sent), 3)

    def test_up_glued_even_if_first_silent(self):
        """EN: Recoveries (info): first silent, second loud - glued; the sound rule is for crit only.
        RU: Восстановления (info): первая без звука, вторая со звуком - склеиваются; правило звука только для crit.
        """
        _, o1 = self.hook("kuma", kuma_up(), silent=True)
        _, o2 = self.hook("grafana", grafana("resolved"))
        self.assertEqual(o2["glued_to"], o1["id"])

    def test_silent_first_loud_crit_separate(self):
        self.hook("kuma", KUMA_DOWN, silent=True)
        _, o2 = self.hook("grafana", grafana())
        self.assertNotIn("glued_to", o2)
        self.drain()
        self.assertEqual([m["silent"] for m in self.tg.sent], [True, False])
        self.assertTrue(self.metric('tv_glue_separate_total{reason="loud_crit",source="grafana"} 1'))

    def test_loud_first_silent_second_glued(self):
        _, o1 = self.hook("grafana", grafana())
        _, o2 = self.hook("kuma", KUMA_DOWN, silent=True)
        self.assertEqual(o2["glued_to"], o1["id"])

    def test_level_mismatch_separate(self):
        self.hook("kuma", KUMA_DOWN)
        _, o2 = self.hook("grafana", grafana(severity="warning"))
        self.assertNotIn("glued_to", o2)

    def test_no_key_no_glue(self):
        self.hook("kuma", KUMA_DOWN)
        _, o2 = self.hook("grafana", grafana(name=None))
        self.assertNotIn("glued_to", o2)
        self.drain()
        self.assertEqual(len(self.tg.sent), 2)

    def test_same_source_twice_separate(self):
        self.hook("kuma", KUMA_DOWN)
        other = copy.deepcopy(KUMA_DOWN)
        # EN: different text - not an exact duplicate
        # RU: другой текст - не точный дубль
        other["heartbeat"]["msg"] = "timeout"
        _, o2 = self.hook("kuma", other)
        self.assertNotIn("glued_to", o2)
        self.hook("grafana", grafana())
        g2 = grafana()
        g2["alerts"][0]["startsAt"] = "2026-12-27T21:41:00Z"
        # EN: a second Grafana card does not stick to it
        # RU: вторая карточка Grafana к ней не прилипает
        _, o4 = self.hook("grafana", g2)
        self.assertNotIn("glued_to", o4)

    def test_target_gone_separate(self):
        self.hook("kuma", KUMA_DOWN)
        self.drain()
        for k in [k for k in self.r.kv if k.startswith("tv:msg:")]:
            del self.r.kv[k]
        _, o2 = self.hook("grafana", grafana())
        self.assertNotIn("glued_to", o2)

    def test_target_dropped_at_send_sends_glue_separately(self):
        self.tg.script = [telegram.Result(telegram.DROP, 400, 0, "message is too long")]
        self.hook("kuma", KUMA_DOWN)
        _, o2 = self.hook("grafana", grafana())
        self.assertIn("glued_to", o2)                     # at intake the first is still queued · при приёме первая ещё в очереди
        self.drain()
        # EN: the first was dropped - the second went alone
        # RU: первую выбросили - вторая ушла сама
        self.assertEqual(len(self.tg.sent), 2)
        self.assertTrue(self.metric('tv_glue_separate_total{reason="target_not_sent",source="grafana"} 1'))

    def test_window_off(self):
        self.make(TV_CLIENT_HOOKS="MAIN|dc/host1|" + sha256_hex("key-hooks") + "|override", TV_GLUE_WINDOW="0")
        self.hook("kuma", KUMA_DOWN)
        _, o2 = self.hook("grafana", grafana())
        self.assertNotIn("glued_to", o2)

    def test_window_expired(self):
        self.hook("kuma", KUMA_DOWN)
        for k in [k for k in self.r.kv if k.startswith("tv:gl:")]:
            self.r.exp[k] = 0
        _, o2 = self.hook("grafana", grafana())
        self.assertNotIn("glued_to", o2)

    def test_storm_releases_key(self):
        self.make(TV_CLIENT_HOOKS="MAIN|dc/host1|" + sha256_hex("key-hooks") + "|override", TV_STORM_LIMIT="1")
        self.hook("kuma", kuma_up("другой монитор"))
        _, o2 = self.hook("kuma", kuma_up())
        self.assertEqual(o2, {"digest": True})
        # EN: only the other monitor
        # RU: только другой монитор
        self.assertEqual(len([k for k in self.r.kv if k.startswith("tv:gl:")]), 1)
        _, o3 = self.hook("grafana", grafana("resolved"))
        # EN: does not stick to a card that went to a digest
        # RU: не прилипает к карточке, ушедшей в сводку
        self.assertNotIn("glued_to", o3)

    def test_send_api_never_glues(self):
        b = json.dumps({"service": "uptime-kuma", "text": "x", "level": "crit"}).encode()
        self.assertEqual(self.core.accept("key-srv1", b)[0], 202)
        self.assertEqual([k for k in self.r.kv if k.startswith("tv:gl:")], [])

    def test_too_long_not_glued(self):
        msg = {"text": "<b>x</b>" + "я" * 4050, "label": "dc/host1", "service": "uptime-kuma"}
        body, n = self.core._glued_body(msg, [{"line": "➕ <i>Grafana подтверждает · 01:00:00</i>"}])
        self.assertEqual((body, n), (msg["text"], 0))
        msg["text"] = "<b>коротко</b>"
        body, n = self.core._glued_body(msg, [{"line": "➕ строка"}])
        self.assertEqual(n, 1)
        self.assertTrue(body.endswith("\n➕ строка"))


if __name__ == "__main__":
    unittest.main()
