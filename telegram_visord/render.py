"""EN: Message layout: «service · host» in italics at the bottom, the Telegram limit of 4096, previews for Grafana.

  Footer format since 0.1.1: «service · host» in italics (was «🖥 host · service»).
RU: Вид сообщения: «служба · хост» курсивом внизу, лимит Telegram 4096, превью для Grafana.

  Вид подписи с 0.1.1: «служба · хост» курсивом (было «🖥 хост · служба»).
"""

import html
import re

TG_LIMIT = 4096
TAG_RE = re.compile(r"<[^>]+>")
LEVELS = ("crit", "warn", "info")


def strip_tags(text):
    return html.unescape(TAG_RE.sub("", text or ""))


def footer(label, service, via=""):
    extra = " · %s" % html.escape(via) if via else ""
    return "\n\n<i>%s · %s%s</i>" % (html.escape(service), html.escape(label), extra)


def compose(text, label, service, via=""):
    """EN: -> (text, parse_mode). Over 4096 - cut the plain text without HTML (otherwise tags could break).
    RU: -> (текст, parse_mode). Больше 4096 - режем простой текст без HTML (иначе теги могли бы сломаться).
    """
    foot = footer(label, service, via)
    full = (text or "").rstrip() + foot
    if len(full) <= TG_LIMIT:
        return full, "HTML"
    plain_foot = strip_tags(foot)
    room = TG_LIMIT - len(plain_foot) - 2
    body = strip_tags(text).rstrip()
    if len(body) > room:
        body = body[: room - 1].rstrip() + "…"
    return body + plain_foot, ""


def plain(text, label, service, via=""):
    """EN: Fallback when Telegram could not parse the HTML: the same text without markup.
    RU: Запасной вариант, если Telegram не смог разобрать HTML: тот же текст без разметки.
    """
    body = strip_tags(text).rstrip()
    foot = strip_tags(footer(label, service, via))
    room = TG_LIMIT - len(foot)
    if len(body) > room:
        body = body[: room - 1].rstrip() + "…"
    return body + foot


def preview(text, n=200):
    s = " ".join(strip_tags(text).split())
    return s if len(s) <= n else s[: n - 1] + "…"
