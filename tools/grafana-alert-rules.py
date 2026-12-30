#!/usr/bin/env python3
"""EN: Grafana alert rules «the gateway is silent» for telegram-visord-notify (standard library only).

  These signals must reach you AROUND the gateway: if the rules went through telegram-visord, a broken gateway would
  look like silence. Every rule carries the label visord_bypass="1": in the Grafana notification policy add a route
  for that label to a contact point that writes to Telegram directly, ABOVE the route that sends to the gateway.

  Grafana access (not needed for --print): GRAFANA_URL (e.g. http://127.0.0.1:3000) and GRAFANA_TOKEN (a service
  account token with the Editor role) in the environment. A second run overwrites the rules.

    grafana-alert-rules.py --folder-uid <uid> --prom-uid <uid>   create/update the rule group
    grafana-alert-rules.py --print                               only print the rules
    grafana-alert-rules.py --prom-uid <uid> --check              evaluate the expressions now: what would fire
  Without a relay add --no-relay (otherwise «relay down» fires all the time).
RU: Правила алертов Grafana «визор молчит» для telegram-visord-notify (только стандартная библиотека).

  Эти сигналы должны доходить до вас МИМО визора: если бы правила шли через telegram-visord, сломанный визор
  выглядел бы как тишина. У каждого правила метка visord_bypass="1": добавьте в политику уведомлений Grafana маршрут
  для этой метки на контакт-пойнт, который пишет в Telegram напрямую, ВЫШЕ маршрута, который шлёт в визор.

  Доступ к Grafana (для --print не нужен): GRAFANA_URL (например http://127.0.0.1:3000) и GRAFANA_TOKEN (токен
  сервисного аккаунта с ролью Editor) в окружении. Повторный запуск перезаписывает правила.

    grafana-alert-rules.py --folder-uid <uid> --prom-uid <uid>   создать/обновить группу правил
    grafana-alert-rules.py --print                               только вывести правила
    grafana-alert-rules.py --prom-uid <uid> --check              вычислить выражения сейчас: что сработало бы
  Без ретранслятора добавьте --no-relay (иначе «relay down» горит постоянно).
"""
# ruff: noqa: E501 - long Grafana JSON literals, wrapping them reads worse · длинные JSON Grafana, с переносами хуже
import argparse
import json
import os
import sys
import urllib.error
import urllib.parse
import urllib.request

ap = argparse.ArgumentParser(description=__doc__[4:].split("\nRU: ")[0], formatter_class=argparse.RawDescriptionHelpFormatter)
ap.add_argument("--print", action="store_true", help="print the rules and exit")
ap.add_argument("--check", action="store_true", help="evaluate the expressions once through Prometheus")
ap.add_argument("--folder-uid", default=os.environ.get("TV_FOLDER_UID", ""), help="uid of the Grafana folder for the rules")
ap.add_argument("--prom-uid", default=os.environ.get("TV_PROM_UID", "prometheus"), help="uid of the Prometheus data source")
ap.add_argument("--group", default="telegram-visord", help="rule group name")
ap.add_argument("--interval", type=int, default=60, help="evaluation interval of the group, seconds")
ap.add_argument("--job", default="telegram-visord", help="Prometheus job of the core")
ap.add_argument("--relay-job", default="telegram-visord-relay", help="Prometheus job of the relay")
ap.add_argument("--no-relay", action="store_true", help="skip the relay rules")
ap.add_argument("--dashboard-uid", default="telegram-alerting", help="dashboard linked from the rules")
ap.add_argument("--label", action="append", default=[], metavar="KEY=VALUE", help="extra label on every rule (repeatable)")
args = ap.parse_args()

DS = args.prom_uid
# EN: (uid, title, expression, operator, threshold, for, summary, description)
# RU: (uid, заголовок, выражение, оператор, порог, for, кратко, описание)
RULES = [
    ("tg-visord-core-down", "telegram visord core down",
     # EN: no metric at all (container not running) = 0: fires then too
     # RU: метрики нет совсем (контейнер не запущен) = 0: тогда тоже срабатывает
     f'min(max(up{{job="{args.job}"}}) * max(tv_redis_up)) or vector(0)', "lt", 1, "5m",
     "The Telegram alert gateway is not working (core or its Redis) - service alerts do not arrive",
     "Clients keep their queues; with TV_FALLBACK_AFTER they send directly with their own bots («мимо визора») "
     "after that time, otherwise they only wait. Check the core and Redis containers and the core log."),
    ("tg-visord-queue-stuck", "telegram visord queue stuck",
     "max(tv_oldest_pending_seconds)", "gt", 600, "5m",
     "Gateway: a message has been waiting for more than 10 minutes - Telegram does not accept it or a bot is broken",
     "See the «Telegram Alerting» dashboard (Telegram answers by code, bot states) and the core log. "
     "Messages are not lost - they go out by themselves."),
    ("tg-visord-bot-broken", "telegram visord bot broken",
     'max by (bot) (tv_bot_state{state="broken"})', "gt", 0, "10m",
     "Gateway: Telegram has not accepted bot {{ $labels.bot }} for more than 10 minutes (token, chat, rights)",
     "401/403/404 or «chat not found»: the bot was removed from the chat, the token was revoked or the chat changed. "
     "Messages wait in the queue."),
    ("tg-visord-relay-down", "telegram visord relay down",
     f'min(max(up{{job="{args.relay_job}"}})) or vector(0)', "lt", 1, "10m",
     "The gateway relay does not answer - alerts of its clients pile up locally on the clients",
     "Check the relay container, its reverse proxy and the network path from the relay to the core."),
    ("tg-visord-relay-spool", "telegram visord relay spool stuck",
     "max(tv_relay_spool_oldest_seconds)", "gt", 900, "5m",
     "The relay has not been able to hand its queue to the core for more than 15 minutes",
     "The core is unreachable from the relay (TV_CORE_URL) or does not accept the client keys. The queue is kept "
     "for up to a day."),
    ("tg-visord-redis-full", "telegram visord redis near limit",
     "max(tv_redis_used_memory_bytes) / max(tv_redis_maxmemory_bytes)", "gt", 0.8, "15m",
     "The gateway's Redis is more than 80% full",
     "Usually it never gets that full (messages live for a day). Possibly an alert flood or a stuck queue - see the "
     "«Telegram Alerting» dashboard; at 100% Redis evicts the messages closest to expiry."),
]
if args.no_relay:
    RULES = [r for r in RULES if "relay" not in r[0]]

LABELS = {"visord_bypass": "1"}
for item in args.label:
    k, sep, v = item.partition("=")
    if not sep or not k:
        sys.exit("ERROR: --label KEY=VALUE")
    LABELS[k] = v


def make(uid, title, expr, op, thr, dur, summary, desc):
    rng = {"from": 600, "to": 0}
    return {"uid": uid, "orgID": 1, "folderUID": args.folder_uid, "ruleGroup": args.group, "title": title, "condition": "C",
            "data": [
                {"refId": "A", "queryType": "", "relativeTimeRange": rng, "datasourceUid": DS,
                 "model": {"editorMode": "code", "expr": expr, "instant": True, "intervalMs": 1000, "maxDataPoints": 43200,
                           "range": False, "refId": "A"}},
                {"refId": "B", "queryType": "", "relativeTimeRange": rng, "datasourceUid": "__expr__",
                 "model": {"expression": "A", "intervalMs": 1000, "maxDataPoints": 43200, "reducer": "last", "refId": "B",
                           "type": "reduce"}},
                {"refId": "C", "queryType": "", "relativeTimeRange": rng, "datasourceUid": "__expr__",
                 "model": {"conditions": [{"evaluator": {"params": [thr], "type": op}}], "expression": "B", "intervalMs": 1000,
                           "maxDataPoints": 43200, "refId": "C", "type": "threshold"}}],
            # EN: «core/relay not working» is caught through vector(0); for the others no data = nothing waits = OK
            # RU: «ядро/ретранслятор не работает» ловится через vector(0); для остальных нет данных = ничего не ждёт = OK
            "noDataState": "OK", "execErrState": "Error", "for": dur, "isPaused": False,
            "annotations": {"summary": summary, "description": desc, "dashboardUid": args.dashboard_uid},
            "labels": dict(LABELS)}


if args.print:
    print(json.dumps([make(*r) for r in RULES], ensure_ascii=False, indent=1))
    sys.exit(0)


def call(path, body=None, method=None):
    url, tok = os.environ.get("GRAFANA_URL", "").rstrip("/"), os.environ.get("GRAFANA_TOKEN", "")
    if not url or not tok:
        sys.exit("ERROR: set GRAFANA_URL and GRAFANA_TOKEN")
    r = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                               headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                               method=method or ("GET" if body is None else "POST"))
    try:
        b = urllib.request.urlopen(r).read()
        return json.loads(b) if b else {}
    except urllib.error.HTTPError as e:
        if e.code == 404:
            return None
        sys.exit(f"ERROR {path}: {e.code} {e.read().decode()[:500]}")


if args.check:
    for _uid, title, expr, op, thr, *_ in RULES:
        res = call(f"/api/datasources/proxy/uid/{DS}/api/v1/query?" + urllib.parse.urlencode({"query": expr}))
        rows = (res or {}).get("data", {}).get("result", [])
        fire = [r for r in rows if (float(r["value"][1]) > thr if op == "gt" else float(r["value"][1]) < thr)]
        print(f"{title}: series {len(rows)}, would fire {len(fire)}"
              + "".join(f"\n   {r['metric']} = {r['value'][1]}" for r in fire[:10]))
    sys.exit(0)

if not args.folder_uid:
    sys.exit("ERROR: --folder-uid is required (uid of an existing Grafana folder)")
for r in RULES:
    rule = make(*r)
    old = call(f"/api/v1/provisioning/alert-rules/{rule['uid']}")
    res = call(f"/api/v1/provisioning/alert-rules/{rule['uid']}", rule, "PUT") if old else call("/api/v1/provisioning/alert-rules", rule)
    print("rule:", res.get("uid"), "|", res.get("title"), "|", "updated" if old else "created")
g = call(f"/api/v1/provisioning/folder/{args.folder_uid}/rule-groups/{args.group}")
if g and g.get("interval") != args.interval:
    g["interval"] = args.interval
    call(f"/api/v1/provisioning/folder/{args.folder_uid}/rule-groups/{args.group}", g, "PUT")
print("group", args.group, "ready")
