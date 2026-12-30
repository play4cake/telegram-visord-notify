#!/usr/bin/env python3
"""EN: Grafana dashboard «Telegram Alerting» for telegram-visord-notify (standard library only).

  Data sources:
    Prometheus that scrapes the core (job telegram-visord) and, if you use one, the relay (job telegram-visord-relay);
    Infinity (plugin yesoreyeram-infinity-datasource) for the table of recent alerts from the core's /api/recent.

  Grafana access (not needed for --print): GRAFANA_URL (e.g. http://127.0.0.1:3000) and GRAFANA_TOKEN (a service
  account token with the Editor role; the Infinity data source needs Admin) in the environment.
  A second run overwrites the dashboard.

    grafana-dashboard.py --prom-uid <uid> [--folder <title>]   create/update the dashboard
    grafana-dashboard.py --print                               only print the dashboard JSON
    grafana-dashboard.py --prom-uid <uid> --check              run the panel queries through Prometheus
    printf '%s' "<read key>" | grafana-dashboard.py --datasource --core-url http://192.0.2.10:9890
          create/update the Infinity data source (the read key goes to secureJsonData and is never printed)
RU: Дашборд Grafana «Telegram Alerting» для telegram-visord-notify (только стандартная библиотека).

  Источники данных:
    Prometheus, который опрашивает ядро (job telegram-visord) и, если он есть, ретранслятор (job telegram-visord-relay);
    Infinity (плагин yesoreyeram-infinity-datasource) для таблицы последних алертов из /api/recent ядра.

  Доступ к Grafana (для --print не нужен): GRAFANA_URL (например http://127.0.0.1:3000) и GRAFANA_TOKEN (токен
  сервисного аккаунта с ролью Editor; источнику данных Infinity нужна Admin) в окружении.
  Повторный запуск перезаписывает дашборд.

    grafana-dashboard.py --prom-uid <uid> [--folder <название>]   создать/обновить дашборд
    grafana-dashboard.py --print                               только вывести JSON дашборда
    grafana-dashboard.py --prom-uid <uid> --check              выполнить запросы панелей через Prometheus
    printf '%s' "<ключ чтения>" | grafana-dashboard.py --datasource --core-url http://192.0.2.10:9890
          создать/обновить источник Infinity (ключ чтения идёт в secureJsonData и никогда не выводится)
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
ap.add_argument("--print", action="store_true", help="print the dashboard JSON and exit")
ap.add_argument("--check", action="store_true", help="run every Prometheus panel query once")
ap.add_argument("--datasource", action="store_true", help="create/update the Infinity data source (read key on stdin)")
ap.add_argument("--prom-uid", default=os.environ.get("TV_PROM_UID", "prometheus"), help="uid of the Prometheus data source")
ap.add_argument("--core-url", default=os.environ.get("TV_CORE_URL", "http://127.0.0.1:9890"),
                help="address of the core as Grafana reaches it (Infinity table)")
ap.add_argument("--job", default="telegram-visord", help="Prometheus job of the core")
ap.add_argument("--relay-job", default="telegram-visord-relay", help="Prometheus job of the relay")
ap.add_argument("--folder", default="", help="Grafana folder title (default: General)")
ap.add_argument("--uid", default="telegram-alerting", help="dashboard uid")
args = ap.parse_args()

PROM = {"type": "prometheus", "uid": args.prom_uid}
INF_UID = "tv-visord-recent"
INF = {"type": "yesoreyeram-infinity-datasource", "uid": INF_UID}
CORE = args.core_url.rstrip("/")
JOB, RELAY = args.job, args.relay_job


def call(path, body=None, method=None):
    url, tok = os.environ.get("GRAFANA_URL", "").rstrip("/"), os.environ.get("GRAFANA_TOKEN", "")
    if not url or not tok:
        sys.exit("ERROR: set GRAFANA_URL and GRAFANA_TOKEN")
    req = urllib.request.Request(url + path, data=None if body is None else json.dumps(body).encode(),
                                 headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                                 method="GET" if method == "GET_OPT" else method or ("GET" if body is None else "POST"))
    try:
        b = urllib.request.urlopen(req).read()
        return json.loads(b) if b else {}
    except urllib.error.HTTPError as e:
        if e.code == 404 and method == "GET_OPT":
            return None
        sys.exit(f"ERROR {path}: {e.code} {e.read().decode()[:300]}")


GREEN, RED, ORANGE, BLUE = "#56A64B", "#E02F44", "#FF9830", "#3274D9"
ids = iter(range(1, 1000))


def tgt(expr, legend="", ref="A", instant=False):
    return {"datasource": PROM, "expr": expr, "legendFormat": legend, "refId": ref, "range": not instant, "instant": instant}


def stat(title, expr, x, y, w=3, h=4, unit="none", steps=None, desc="", mappings=None, no_value="0", decimals=None):
    d = {"unit": unit, "color": {"mode": "thresholds"}, "noValue": no_value,
         "thresholds": {"mode": "absolute", "steps": steps or [{"color": BLUE, "value": None}]}}
    if mappings:
        d["mappings"] = mappings
    if decimals is not None:
        d["decimals"] = decimals
    return {"id": next(ids), "type": "stat", "title": title, "description": desc, "datasource": PROM,
            "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": [tgt(expr, instant=True)],
            "fieldConfig": {"defaults": d, "overrides": []},
            "options": {"colorMode": "background", "graphMode": "none", "justifyMode": "center", "textMode": "value",
                        "reduceOptions": {"calcs": ["lastNotNull"], "fields": "", "values": False}}}


def ts(title, targets, x, y, w=12, h=8, unit="short", stack=False, bars=False, desc=""):
    return {"id": next(ids), "type": "timeseries", "title": title, "description": desc, "datasource": PROM,
            "gridPos": {"h": h, "w": w, "x": x, "y": y}, "targets": targets,
            "fieldConfig": {"defaults": {"unit": unit, "custom": {
                "drawStyle": "bars" if bars else "line", "lineWidth": 2, "fillOpacity": 60 if bars else 15,
                "stacking": {"mode": "normal" if stack else "none"}, "showPoints": "never", "spanNulls": True}},
                "overrides": []},
            "options": {"legend": {"displayMode": "table", "placement": "right", "calcs": ["sum"] if bars else ["lastNotNull", "max"]},
                        "tooltip": {"mode": "multi", "sort": "desc"}}}


def row(title, y):
    return {"id": next(ids), "type": "row", "title": title, "collapsed": False, "gridPos": {"h": 1, "w": 24, "x": 0, "y": y}}


UPDOWN = [{"type": "value", "options": {"0": {"text": "DOWN", "color": RED}, "1": {"text": "OK", "color": GREEN}}}]
BAD_IF_ANY = [{"color": GREEN, "value": None}, {"color": ORANGE, "value": 1}, {"color": RED, "value": 20}]
AGE = [{"color": GREEN, "value": None}, {"color": ORANGE, "value": 120}, {"color": RED, "value": 600}]

panels = [
    row("Now", 0),
    stat("Core", f'max(up{{job="{JOB}"}}) * max(tv_redis_up)', 0, 1, mappings=UPDOWN, no_value="DOWN",
         desc="The core answers Prometheus and sees its Redis"),
    stat("Relay", f'max(up{{job="{RELAY}"}}) * max(tv_relay_core_up)', 3, 1, mappings=UPDOWN,
         no_value="—", desc="The relay is alive and reaches the core itself (empty if you run no relay)"),
    stat("Sent in 24 h", 'sum(increase(tv_sent_total[24h]))', 6, 1, decimals=0),
    stat("Dropped in 24 h", 'sum(increase(tv_dropped_total[24h]))', 9, 1, steps=BAD_IF_ANY, decimals=0,
         desc="Telegram rejected the message itself (400/413) or it expired (one day)"),
    stat("Merged in 24 h", 'sum(increase(tv_duplicates_total[24h])) + sum(increase(tv_storm_deferred_total[24h]))',
         12, 1, decimals=0, desc="Duplicates + messages deferred to a storm digest"),
    stat("Queued", 'sum(tv_queue_depth) + (sum(tv_relay_spool_depth) or vector(0))', 15, 1, steps=BAD_IF_ANY, decimals=0,
         desc="Waiting in the core + in the relay queue"),
    stat("Oldest", 'max(tv_oldest_pending_seconds)', 18, 1, unit="s", steps=AGE, decimals=0),
    stat("Redis", 'max(tv_redis_used_memory_bytes) / max(tv_redis_maxmemory_bytes)', 21, 1, unit="percentunit",
         steps=[{"color": GREEN, "value": None}, {"color": ORANGE, "value": 0.7}, {"color": RED, "value": 0.9}],
         decimals=1, desc="Used share of Redis maxmemory"),

    row("Alert flow", 5),
    ts("By client", [tgt('sum by (client) (increase(tv_sent_total[$__interval]))', "{{client}}")],
       0, 6, bars=True, stack=True),
    ts("By service", [tgt('sum by (service) (increase(tv_sent_total[$__interval]))', "{{service}}")],
       12, 6, bars=True, stack=True),
    ts("By severity", [tgt('sum by (level) (increase(tv_sent_total[$__interval]))', "{{level}}")],
       0, 14, bars=True, stack=True),
    ts("By bot", [tgt('sum by (bot) (increase(tv_sent_total[$__interval]))', "{{bot}}")], 12, 14, bars=True, stack=True),

    row("Telegram and delivery", 22),
    ts("Telegram answers by code", [tgt('sum by (code) (increase(tv_telegram_responses_total[$__interval]))', "{{code}}")],
       0, 23, bars=True, stack=True, desc="200 - ok; 429 - rate limit, the gateway waits; 0 - network; 401/403 - bot broken"),
    ts("Delivery time (p50 / p95)", [
        tgt('histogram_quantile(0.5, sum by (le) (rate(tv_delivery_seconds_bucket[30m])))', "p50"),
        tgt('histogram_quantile(0.95, sum by (le) (rate(tv_delivery_seconds_bucket[30m])))', "p95", "B")],
       12, 23, unit="s", desc="From intake to Telegram answer 200"),
    ts("Queue by bot and at the relay", [
        tgt('tv_queue_depth', "{{bot}}"), tgt('tv_relay_spool_depth', "relay", "B")], 0, 31),
    ts("Dropped, merged, storm", [
        tgt('sum by (reason) (increase(tv_dropped_total[$__interval]))', "dropped: {{reason}}"),
        tgt('sum by (kind) (increase(tv_duplicates_total[$__interval]))', "duplicate: {{kind}}", "B"),
        tgt('sum(increase(tv_storm_deferred_total[$__interval]))', "to digest (storm)", "C"),
        tgt('sum(increase(tv_rejected_total[$__interval])) by (reason)', "rejected: {{reason}}", "D")],
       12, 31, bars=True),

    row("Clients", 39),
    {"id": next(ids), "type": "table", "title": "When each client last wrote", "datasource": PROM,
     "gridPos": {"h": 8, "w": 8, "x": 0, "y": 40},
     "targets": [tgt('time() - max by (client, label) (tv_client_last_seen_timestamp_seconds > 0)', instant=True)],
     "transformations": [{"id": "labelsToFields", "options": {}},
                         {"id": "organize", "options": {"excludeByName": {"Time": True},
                                                        "renameByName": {"Value": "ago"}}}],
     "fieldConfig": {"defaults": {"unit": "s", "decimals": 0}, "overrides": []},
     "options": {"sortBy": [{"displayName": "ago", "desc": False}]}},
    {"id": next(ids), "type": "table", "title": "Recent alerts (from the gateway's Redis, one day)", "datasource": INF,
     "gridPos": {"h": 16, "w": 16, "x": 8, "y": 40},
     "targets": [{"refId": "A", "datasource": INF, "type": "json", "source": "url", "format": "table", "parser": "backend",
                  "url": f"{CORE}/api/recent?limit=50", "url_options": {"method": "GET"},
                  "columns": [{"selector": s, "text": t, "type": ty} for s, t, ty in (
                      ("time", "time", "timestamp"), ("host", "host", "string"), ("service", "service", "string"),
                      ("level", "level", "string"), ("status", "status", "string"), ("topic", "topic", "string"),
                      ("delivery_s", "delivery, s", "number"), ("text", "text", "string"), ("error", "error", "string"))]}],
     "fieldConfig": {"defaults": {}, "overrides": [
         {"matcher": {"id": "byName", "options": "status"}, "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
             "sent": {"text": "sent", "color": GREEN}, "queued": {"text": "queued", "color": ORANGE},
             "glued": {"text": "glued", "color": BLUE}, "dropped": {"text": "dropped", "color": RED}}}]},
             {"id": "custom.cellOptions", "value": {"type": "color-text"}}]},
         {"matcher": {"id": "byName", "options": "level"}, "properties": [{"id": "mappings", "value": [{"type": "value", "options": {
             "crit": {"text": "🔴 crit", "color": RED}, "warn": {"text": "🟠 warn", "color": ORANGE},
             "info": {"text": "🔵 info", "color": BLUE}}}]}]},
         {"matcher": {"id": "byName", "options": "text"}, "properties": [{"id": "custom.width", "value": 420}]}]},
     "options": {"sortBy": [{"displayName": "time", "desc": True}], "cellHeight": "sm"}},
]

dash = {"uid": args.uid, "title": "Telegram Alerting", "tags": ["telegram", "alerting", "visord"], "timezone": "browser",
        "refresh": "1m", "time": {"from": "now-24h", "to": "now"}, "schemaVersion": 39, "panels": panels,
        "description": "telegram-visord-notify: queue, delivery, bots, storms, recent alerts"}

if args.print:
    print(json.dumps(dash, ensure_ascii=False, indent=1))
    sys.exit(0)

if args.datasource:
    key = sys.stdin.read().strip()
    if not key:
        sys.exit("ERROR: the read key goes to stdin")
    body = {"name": "telegram-visord (recent alerts)", "uid": INF_UID, "type": "yesoreyeram-infinity-datasource",
            "access": "proxy", "jsonData": {"httpHeaderName1": "Authorization", "allowedHosts": [CORE]},
            "secureJsonData": {"httpHeaderValue1": "Bearer " + key}}
    if call(f"/api/datasources/uid/{INF_UID}", method="GET_OPT") is None:
        call("/api/datasources", body)
        print("Infinity data source created")
    else:
        call(f"/api/datasources/uid/{INF_UID}", body, "PUT")
        print("Infinity data source updated")
    sys.exit(0)

if args.check:
    bad = 0
    for p in panels:
        for t in p.get("targets", []):
            if t.get("datasource") != PROM:
                continue
            q = t["expr"].replace("$__interval", "5m")
            r = call("/api/datasources/proxy/uid/%s/api/v1/query?%s" % (PROM["uid"], urllib.parse.urlencode({"query": q})))
            n = len(r.get("data", {}).get("result", []))
            if r.get("status") != "success":
                bad += 1
            print("%-45s %s %d" % (p["title"][:45], r.get("status"), n))
    sys.exit(1 if bad else 0)

fuid = None
if args.folder:
    folders = call("/api/folders?limit=1000")
    fuid = next((f["uid"] for f in folders if f["title"] == args.folder), None)
    if fuid is None:
        fuid = call("/api/folders", {"title": args.folder})["uid"]
res = call("/api/dashboards/db", {"dashboard": dash, "folderUid": fuid, "overwrite": True,
                                  "message": "grafana-dashboard.py"})
print("dashboard:", res.get("url"))
