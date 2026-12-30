"""EN: Webhooks of other systems -> an ordinary gateway message (0.2.0).

  POST /v1/hook/<source>, client key in the header «Authorization: Bearer <key>» or in ?token=<key>
  (Beszel/shoutrrr cannot set headers). The adapter turns the source's JSON into the same dict that /v1/send
  accepts ({service, text, level, silent, host?, ts?}); from there on the common path: dedup, storm, queue, footer.

  Sources:
    kuma     - Uptime Kuma 2.x, notification «Webhook», body application/json: {heartbeat, monitor, msg}
    grafana  - Grafana Alerting, contact point «Webhook»: {status, alerts[], commonLabels, ...}
    beszel   - Beszel hub, shoutrrr address generic://...?template=json: {title, message[, link]}
  Anything else (for example a Wazuh integration script) can post a ready card to /v1/send.

  The cards are in Russian («СЕРВИС НЕДОСТУПЕН / ВОССТАНОВЛЕН» = SERVICE DOWN / RESTORED) and are loud by default,
  recoveries included (silent=false explicitly). All text from the source is escaped (html.escape): markup is ours only.

  0.3.0: Kuma + Grafana glue. The adapter adds a service field «_glue» {key, state, source}: key - target name
  (Kuma: monitor.name, Grafana: the common label kuma_name), state - down|up. The core takes it before validate()
  and decides whether to glue the card to the first one (core.py, _glue_*). No name, mixed states in a Grafana
  group, the test button, «pending» and maintenance - no field, everything as in 0.2.1.
RU: Вебхуки других систем -> обычное сообщение визора (0.2.0).

  POST /v1/hook/<источник>, ключ клиента в заголовке «Authorization: Bearer <ключ>» или в ?token=<ключ>
  (Beszel/shoutrrr не умеет ставить заголовки). Адаптер переводит JSON источника в тот же словарь, что принимает
  /v1/send ({service, text, level, silent, host?, ts?}); дальше общий путь: дубли, шторм, очередь, подпись.

  Источники:
    kuma     - Uptime Kuma 2.x, уведомление «Webhook», тело application/json: {heartbeat, monitor, msg}
    grafana  - Grafana Alerting, контакт-пойнт «Webhook»: {status, alerts[], commonLabels, ...}
    beszel   - Beszel hub, адрес shoutrrr generic://...?template=json: {title, message[, link]}
  Всё остальное (например скрипт интеграции Wazuh) может слать готовую карточку в /v1/send.

  Карточки на русском («СЕРВИС НЕДОСТУПЕН / ВОССТАНОВЛЕН») и по умолчанию со звуком,
  в том числе восстановления (silent=false явно). Весь текст источника экранируется (html.escape): разметка только наша.

  0.3.0: склейка Kuma + Grafana. Адаптер добавляет служебное поле «_glue» {key, state, source}: key - имя цели
  (Kuma: monitor.name, Grafana: общая метка kuma_name), state - down|up. Ядро забирает его до validate()
  и решает, склеить ли карточку с первой (core.py, _glue_*). Нет имени, разные состояния в группе
  Grafana, кнопка теста, «под вопросом» и обслуживание - поля нет, всё как в 0.2.1.
"""

import html
import re
from datetime import datetime, timedelta, timezone

SOURCES = ("kuma", "grafana", "beszel")
LINE = "━━━━━━━━━━━━━━━"
MAX_ALERTS = 10            # Grafana: more alerts in one group - «... and N more» · Grafana: больше алертов в группе - «… и ещё N»
# EN: long source messages are cut so the card stays readable
# RU: длинные сообщения источника обрезаем, чтобы карточка читалась
MAX_FIELD = 600


class HookError(ValueError):
    """EN: The webhook body does not fit the adapter -> 400.
    RU: Тело вебхука не подходит адаптеру -> 400.
    """


def esc(v, n=MAX_FIELD):
    s = "" if v is None else str(v).strip()
    if len(s) > n:
        s = s[: n - 1].rstrip() + "…"
    return html.escape(s, quote=False)


def tz_from(offset):
    """EN: «+04:00» -> timezone; invalid -> UTC.
    RU: «+04:00» -> timezone; неверное значение -> UTC.
    """
    m = re.fullmatch(r"([+-])(\d{1,2}):?(\d{2})?", (offset or "").strip())
    if not m or int(m.group(2)) > 14:
        return timezone.utc
    sec = int(m.group(2)) * 3600 + int(m.group(3) or 0) * 60
    return timezone(timedelta(seconds=sec if m.group(1) == "+" else -sec))


def parse_iso(s):
    """EN: Grafana RFC 3339 -> datetime (UTC) or None; «0001-01-01...» (no end) -> None.
    RU: RFC 3339 от Grafana -> datetime (UTC) или None; «0001-01-01...» (нет конца) -> None.
    """
    if not isinstance(s, str) or not s or s.startswith("0001-"):
        return None
    # EN: nanoseconds -> microseconds
    # RU: наносекунды -> микросекунды
    s = re.sub(r"\.(\d{6})\d+", r".\1", s.replace("Z", "+00:00"))
    try:
        d = datetime.fromisoformat(s)
    except ValueError:
        return None
    return d if d.tzinfo else d.replace(tzinfo=timezone.utc)


def fmt_time(d, tz):
    return d.astimezone(tz).strftime("%d.%m %H:%M:%S") if d else "?"


def _kuma_utc(s):
    """EN: Kuma time in UTC «2026-12-27 21:43:00.123» -> datetime or None.
    RU: Время Kuma в UTC «2026-12-27 21:43:00.123» -> datetime или None.
    """
    if not isinstance(s, str):
        return None
    try:
        return datetime.strptime(s[:19], "%Y-%m-%d %H:%M:%S").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _human(sec):
    if sec < 60:
        return "%d с" % sec
    if sec < 3600:
        return "%d мин" % (sec // 60)
    if sec < 86400:
        return "%d ч %d мин" % (sec // 3600, sec % 3600 // 60)
    return "%d д %d ч" % (sec // 86400, sec % 86400 // 3600)


# --- Uptime Kuma webhook · вебхук Uptime Kuma --------------------------------------------------------------------
# EN: Kuma 2.x (server/model/monitor.js sendNotification) sends only important UP and DOWN beats; 2 and 3 just in case
# RU: Kuma 2.x (server/model/monitor.js sendNotification) шлёт только важные пульсы UP и DOWN; 2 и 3 на всякий случай
KUMA_STATUS = {
    0: ("🔴", "СЕРВИС НЕДОСТУПЕН", "crit"),
    1: ("🟢", "СЕРВИС ВОССТАНОВЛЕН", "info"),
    2: ("🟡", "СЕРВИС ПОД ВОПРОСОМ (повтор проверки)", "warn"),
    3: ("🔧", "ОБСЛУЖИВАНИЕ", "info"),
}


def kuma(p, tz):
    if not isinstance(p, dict):
        raise HookError("kuma: a JSON object is required")
    hb, mon, msg = p.get("heartbeat"), p.get("monitor"), p.get("msg")
    if not isinstance(hb, dict) or not isinstance(mon, dict):
        # EN: «Test» in the notification settings: heartbeat and monitor are empty, only msg is set
        # RU: «Test» в настройках уведомления: heartbeat и monitor пустые, заполнено только msg
        if not isinstance(msg, str) or not msg.strip():
            raise HookError("kuma: no heartbeat/monitor and no msg")
        return {"service": "uptime-kuma", "text": "🔔 <b>Uptime Kuma</b>\n%s" % esc(msg), "level": "info",
                "silent": False}
    status = hb.get("status")
    icon, title, level = KUMA_STATUS.get(status, ("ℹ️", "СОСТОЯНИЕ %s" % esc(status), "warn"))
    name = mon.get("name") or "монитор %s" % mon.get("id", "?")
    target = mon.get("url") if mon.get("url") not in (None, "", "https://") else mon.get("hostname")
    if target and mon.get("port") and mon.get("type") in ("port", "dns", "gamedig", "steam", "tailscale-ping"):
        target = "%s:%s" % (target, mon.get("port"))
    when = hb.get("localDateTime") or hb.get("time") or ""
    lines = ["%s <b>%s</b>" % (icon, title), LINE, "📡 <b>%s</b>" % esc(name, 200)]
    lines.append("🔗 <code>%s</code>" % esc(target or mon.get("type") or "-", 300))
    detail = hb.get("msg")
    if detail and str(detail).strip() not in ("", "OK", "200 - OK"):
        lines.append("📝 %s" % esc(detail))
    if status == 1:
        lines.append("✅ Восстановлено в %s" % esc(when, 40))
        down = _kuma_utc(hb.get("lastDownTime"))
        up = _kuma_utc(hb.get("time"))
        if down and up and up > down:
            lines.append("⏳ Простой: %s" % _human(int((up - down).total_seconds())))
    else:
        lines.append("⏱ С %s" % esc(when, 40))
    out = {"service": "uptime-kuma", "text": "\n".join(lines), "level": level, "silent": False}
    if status in (0, 1) and isinstance(mon.get("name"), str) and mon["name"].strip():
        out["_glue"] = {"key": mon["name"], "state": "down" if status == 0 else "up", "source": "kuma"}
    return out


# --- Grafana webhook · вебхук Grafana ----------------------------------------------------------------------------
GRAFANA_SEVERITY = {"critical": "crit", "crit": "crit", "error": "crit", "high": "crit",
                    "warning": "warn", "warn": "warn", "medium": "warn",
                    "info": "info", "low": "info", "none": "info"}
RANK = {"crit": 3, "warn": 2, "info": 1}


# EN: severity=info set on the alert itself is news (an update is out), not an outage: own header, silent, no glue
# RU: severity=info на самом алерте - это новость (вышло обновление), а не авария: своя шапка, без звука, без склейки
def _grafana_is_info(lb):
    """EN: The label severity is present and means info. No label is an outage, as before.
    RU: Метка severity есть и означает info. Нет метки - авария, как раньше.
    """
    return GRAFANA_SEVERITY.get(str(lb.get("severity", "")).lower()) == "info"


def _grafana_name(lb):
    if lb.get("kuma_name"):
        return lb["kuma_name"]
    if lb.get("server"):
        return "%s (%s)" % (lb["server"], lb.get("game", "?"))
    name = lb.get("rulename") or lb.get("alertname") or "алерт"
    return "%s: %s" % (name, lb["job"]) if lb.get("job") else name


def grafana(p, tz, hosts=None):
    """EN: hosts: Grafana label «source» -> host label (TV_GRAFANA_HOSTS); the label «host» wins.
    RU: hosts: метка Grafana «source» -> подпись хоста (TV_GRAFANA_HOSTS); метка «host» важнее.
    """
    if not isinstance(p, dict) or not isinstance(p.get("alerts"), list):
        raise HookError("grafana: no alerts list")
    alerts = [a for a in p["alerts"] if isinstance(a, dict)]
    if not alerts:
        raise HookError("grafana: empty alerts list")
    blocks, level = [], "info"
    infos = [_grafana_is_info(a["labels"]) if isinstance(a.get("labels"), dict) else False for a in alerts]
    for a, info in zip(alerts[:MAX_ALERTS], infos):
        lb = a.get("labels") if isinstance(a.get("labels"), dict) else {}
        an = a.get("annotations") if isinstance(a.get("annotations"), dict) else {}
        firing = a.get("status") == "firing"
        if firing:
            lv = GRAFANA_SEVERITY.get(str(lb.get("severity", "")).lower(), "crit")
        else:
            lv = "info"
        if RANK[lv] > RANK[level]:
            level = lv
        if info:
            title = esc(an.get("title") or lb.get("alertname") or "Уведомление", 200)
            head = "🔵 <b>%s</b>" % title if firing else "☑️ <b>Закрыто: %s</b>" % title
        else:
            head = "🔴 <b>СЕРВИС НЕДОСТУПЕН</b>" if firing else "🟢 <b>СЕРВИС ВОССТАНОВЛЕН</b>"
        b = [head, LINE, "📡 <b>%s</b>" % esc(_grafana_name(lb), 200)]
        target = lb.get("instance") or ("job=%s" % lb["job"] if lb.get("job") else "-")
        if not info or target != "-":
            b.append("🔗 <code>%s</code>" % esc(target, 300))
        if not lb.get("kuma_name") and an.get("summary"):
            b.append("📝 %s" % esc(an["summary"]))
        if firing:
            b.append("⏱ С %s" % fmt_time(parse_iso(a.get("startsAt")), tz))
        else:
            b.append("✅ %s в %s" % ("Закрыто" if info else "Восстановлено", fmt_time(parse_iso(a.get("endsAt")), tz)))
        blocks.append("\n".join(b))
    if len(alerts) > MAX_ALERTS:
        blocks.append("… и ещё %d" % (len(alerts) - MAX_ALERTS))
    common = p.get("commonLabels") if isinstance(p.get("commonLabels"), dict) else {}
    out = {"service": "grafana", "text": "\n\n".join(blocks), "level": level, "silent": all(infos)}
    host = common.get("host") or (hosts or {}).get(str(common.get("source", "")))
    if host:
        out["host"] = str(host)[:64]
    # EN: glue: the whole group is one target (common kuma_name) and one state
    # RU: склейка: вся группа - одна цель (общая kuma_name) и одно состояние
    states = {a.get("status") for a in alerts}
    name = common.get("kuma_name")
    if not any(infos) and isinstance(name, str) and name.strip() and len(states) == 1 and states <= {"firing", "resolved"}:
        out["_glue"] = {"key": name, "state": "down" if "firing" in states else "up", "source": "grafana"}
    return out


# --- Beszel webhook · вебхук Beszel ------------------------------------------------------------------------------
# EN: Title formats checked against the strings of the Beszel 0.21.2 binary:
#     «Connection to %s is %s %v», «%s %s above threshold», «%s %s below threshold»,
#     «SMART %s on %s: %s %s», «Storage pool %s on %s: %s», «%d system(s) down: %s».
#   For generic, Beszel appends the link to the system at the end of the text after an empty line.
# RU: Форматы заголовков сверены со строками бинарника Beszel 0.21.2:
#     «Connection to %s is %s %v», «%s %s above threshold», «%s %s below threshold»,
#     «SMART %s on %s: %s %s», «Storage pool %s on %s: %s», «%d system(s) down: %s».
#   Для generic Beszel дописывает ссылку на систему в конец текста после пустой строки.
BESZEL_CONN = re.compile(r"^Connection to (?P<host>.+?) is (?P<state>down|up)\b", re.IGNORECASE)
BESZEL_METRIC = re.compile(r"^(?P<host>\S+) (?P<what>.+?) (?P<dir>above|below) threshold", re.IGNORECASE)
BESZEL_ON_HOST = re.compile(r"^(?P<kind>SMART|Storage pool) .+? on (?P<host>[^:]+):", re.IGNORECASE)
BESZEL_MANY_DOWN = re.compile(r"^\d+ system\(s\) down", re.IGNORECASE)
TRAILING_URL = re.compile(r"\s*\n\s*\n\s*(https?://\S+)\s*\Z")


def _get_ci(d, *keys):
    low = {str(k).lower(): v for k, v in d.items()}
    for k in keys:
        v = low.get(k)
        if isinstance(v, str) and v.strip():
            return v.strip()
    return ""


def beszel(p, tz):
    # EN: shoutrrr without template=json sends plain text
    # RU: shoutrrr без template=json шлёт простой текст
    if isinstance(p, str):
        p = {"message": p}
    if not isinstance(p, dict):
        raise HookError("beszel: a JSON object or text is required")
    title = _get_ci(p, "title", "subject")
    message = _get_ci(p, "message", "body", "text")
    link = _get_ci(p, "link", "url")
    tail = TRAILING_URL.search(message)
    if tail:
        link = link or tail.group(1)
        message = message[: tail.start()].strip()
    if not title and not message:
        raise HookError("beszel: no title and no message")
    level, icon, host = "warn", "⚠️", None
    orig_title = title
    m = BESZEL_CONN.match(title)
    if m:
        host = m.group("host")
        down = m.group("state").lower() == "down"
        level, icon = ("crit", "🔴") if down else ("info", "🟢")
        title = "Связь с %s %s" % (host, "потеряна" if down else "восстановлена")
    else:
        m = BESZEL_METRIC.match(title)
        if m:
            host = m.group("host")
            above = m.group("dir").lower() == "above"
            level, icon = ("warn", "🟠") if above else ("info", "🟢")
        elif BESZEL_ON_HOST.match(title):
            host = BESZEL_ON_HOST.match(title).group("host").strip()
            bad = re.search(r"fail|degrad|fault|offline|unavail|error", title, re.IGNORECASE)
            level, icon = ("crit", "🔴") if bad else ("warn", "🟠")
        elif BESZEL_MANY_DOWN.match(title):
            level, icon = "crit", "🔴"
        elif title.lower().startswith("test"):
            level, icon = "info", "🔔"
    lines = ["%s <b>%s</b>" % (icon, esc(title or "Beszel", 200))]
    if message and message.rstrip(" .") != orig_title.rstrip(" .🔴✅"):
        lines.append(esc(message))
    if link.startswith(("http://", "https://")):
        lines.append('🔗 <a href="%s">%s</a>' % (html.escape(link, quote=True), esc(_get_ci(p, "linktext") or "Открыть в Beszel", 80)))
    out = {"service": "beszel", "text": "\n".join(lines), "level": level, "silent": False}
    if host:
        out["host"] = host[:64]
    return out


ADAPTERS = {"kuma": kuma, "grafana": grafana, "beszel": beszel}
GLUE_NAMES = {"kuma": "Uptime Kuma", "grafana": "Grafana"}


def glue_norm(key):
    """EN: Target name for comparison: case-insensitive, extra spaces ignored.
    RU: Имя цели для сравнения: без учёта регистра и лишних пробелов.
    """
    return " ".join(str(key).split()).casefold()


def convert(source, payload, tz=timezone.utc, grafana_hosts=None):
    """EN: -> dict for validate() or HookError.
    RU: -> словарь для validate() или HookError.
    """
    fn = ADAPTERS.get(source)
    if fn is None:
        raise HookError("no adapter: %s" % source)
    if source == "grafana":
        return fn(payload, tz, grafana_hosts)
    return fn(payload, tz)
