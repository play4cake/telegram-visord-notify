"""EN: Sending to the Telegram Bot API and classifying the answer.

  Outcomes:
    OK      - delivered;
    RETRY   - network, 5xx, 429 (wait retry_after) - retry the same message, the queue waits;
    BROKEN  - the bot or chat is broken (401/403/404, 400 «chat not found» etc.) - the message WAITS until fixed;
    DROP    - the message itself is bad (other 400, 413) - drop it, otherwise it would block the queue forever.
  The bot token in error texts is replaced with <token>.
  0.3.0: message_id from the sendMessage answer (for gluing), edit() = editMessageText;
  «message is not modified» counts as success (the text is already the same).
RU: Отправка в Telegram Bot API и разбор ответа.

  Исходы:
    OK      - доставлено;
    RETRY   - сеть, 5xx, 429 (ждём retry_after) - повторяем то же сообщение, очередь ждёт;
    BROKEN  - бот или чат сломан (401/403/404, 400 «chat not found» и т.п.) - сообщение ЖДЁТ, пока не починят;
    DROP    - плохое само сообщение (прочие 400, 413) - выбрасываем, иначе оно навсегда заняло бы очередь.
  Токен бота в текстах ошибок заменяется на <token>.
  0.3.0: message_id из ответа sendMessage (для склейки), edit() = editMessageText;
  «message is not modified» считается успехом (текст уже такой).
"""

import json
import re
import urllib.error
import urllib.request

OK, RETRY, BROKEN, DROP = "ok", "retry", "broken", "drop"

BOT_PROBLEM = re.compile(
    r"chat not found|thread not found|upgraded to a supergroup|bot was kicked|bot was blocked|"
    r"not enough rights|have no rights|not a member",
    re.I,
)
# EN: the topic was deleted or topics were turned off - send the same message without a topic (General) at once
# RU: тему удалили или темы выключили - сразу шлём то же сообщение без темы (General)
THREAD_PROBLEM = re.compile(r"thread not found|topic_deleted|topic_closed|TOPIC_CLOSED", re.I)
PARSE_PROBLEM = re.compile(r"can't parse entities|unsupported start tag|can't find end tag", re.I)
NOT_MODIFIED = re.compile(r"message is not modified", re.I)
TOKEN_RE = re.compile(r"\d{5,12}:[A-Za-z0-9_-]{30,}")


def mask(s):
    return TOKEN_RE.sub("<token>", str(s))


class Result:
    __slots__ = ("outcome", "code", "retry_after", "desc", "parse_error", "thread_error", "message_id")

    def __init__(self, outcome, code=0, retry_after=0, desc="", parse_error=False, thread_error=False,
                 message_id=0):
        self.message_id = message_id
        self.outcome = outcome
        self.code = code
        self.retry_after = retry_after
        self.desc = desc
        self.parse_error = parse_error
        self.thread_error = thread_error


def classify(code, body):
    """EN: HTTP code + Telegram answer body -> Result.
    RU: Код HTTP + тело ответа Telegram -> Result.
    """
    desc = ""
    retry_after = 0
    message_id = 0
    try:
        data = json.loads(body or b"{}")
        desc = str(data.get("description", ""))
        retry_after = int((data.get("parameters") or {}).get("retry_after") or 0)
        res = data.get("result")
        if isinstance(res, dict) and isinstance(res.get("message_id"), int):
            message_id = res["message_id"]
    except (ValueError, TypeError, AttributeError):
        pass
    desc = mask(desc)[:300]
    if code == 200:
        return Result(OK, code, message_id=message_id)
    if code == 400 and NOT_MODIFIED.search(desc):
        return Result(OK, code, 0, desc)
    if code == 429:
        return Result(RETRY, code, max(1, min(retry_after or 5, 300)), desc)
    if code == 400 and THREAD_PROBLEM.search(desc):
        return Result(DROP, code, 0, desc, thread_error=True)
    if code in (401, 403, 404) or (code == 400 and BOT_PROBLEM.search(desc)):
        return Result(BROKEN, code, 0, desc)
    if code in (400, 413):
        return Result(DROP, code, 0, desc, bool(PARSE_PROBLEM.search(desc)))
    return Result(RETRY, code, 0, desc)


def send(bot, text, silent=False, parse_mode="HTML", api="https://api.telegram.org", timeout=15,
         thread_id=None, reply_markup=None):
    payload = {
        "chat_id": bot.chat_id,
        "text": text,
        "disable_web_page_preview": True,
        "disable_notification": bool(silent),
    }
    if parse_mode:
        payload["parse_mode"] = parse_mode
    if thread_id:
        payload["message_thread_id"] = int(thread_id)
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _call(bot, "sendMessage", payload, api, timeout)


def edit(bot, message_id, text, parse_mode="HTML", api="https://api.telegram.org", timeout=15, reply_markup=None):
    """EN: 0.3.0: append to a card (glue). An edit makes no sound - fine, the first card already did.
    RU: 0.3.0: дописать карточку (склейка). Правка идёт без звука - это нормально, первая карточка уже прозвучала.
    """
    payload = {"chat_id": bot.chat_id, "message_id": int(message_id), "text": text,
               "disable_web_page_preview": True}
    if parse_mode:
        payload["parse_mode"] = parse_mode
    # EN: without reply_markup editMessageText would remove the buttons
    # RU: без reply_markup editMessageText убрал бы кнопки
    if reply_markup:
        payload["reply_markup"] = reply_markup
    return _call(bot, "editMessageText", payload, api, timeout)


def _call(bot, method, payload, api, timeout):
    req = urllib.request.Request(
        "%s/bot%s/%s" % (api, bot.token, method),
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return classify(r.status, r.read())
    except urllib.error.HTTPError as e:
        try:
            body = e.read()
        except OSError:
            body = b""
        return classify(e.code, body)
    except (OSError, ValueError) as e:
        return Result(RETRY, 0, 0, mask("%s: %s" % (type(e).__name__, e))[:300])
