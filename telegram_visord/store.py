"""EN: Data in Redis. Strict rotation: nothing lives longer than a day, Redis itself keeps the memory cap (maxmemory).

  Keys (prefix tv:):
    tv:msg:<id>     message JSON, TTL = TV_TTL_SECONDS (a day). Messages and short-lived counters have a TTL, queues do not -> when memory runs out,
                    Redis (volatile-ttl) first evicts those that would expire soon anyway.
    tv:q:<bot>      list of ids waiting to be sent (no TTL: the queue is never evicted; an id without tv:msg is skipped)
    tv:proc:<bot>   the id the bot is sending right now (BLMOVE): a crash mid-send -> returned to the queue on start
    tv:hist         latest ids (LTRIM to TV_HISTORY_MAX) for the «recent alerts» table
    tv:dd:<key>     duplicate suppression (SET NX EX)
    tv:seen         HSET client -> when it last wrote
    tv:rate:<client>:<service>  counter for the storm window (INCR + EXPIRE NX)
    tv:dg:<client>:<service>    messages deferred to a storm digest (TTL a day); tv:dg-due HSET «client|service» -> when
    tv:gl:<bot>:<target sha>:<down|up>:<level>  0.3.0 glue: id of the first card about a target (SET NX EX glue window)
    tv:gla:<id>     0.3.0: lines appended to card <id> by other sources (JSON list, TTL = TV_TTL_SECONDS)
  id = <milliseconds>-<8 hex>: the age is visible from the id.
RU: Данные в Redis. Строгая ротация: ничего не живёт дольше суток, потолок памяти держит сам Redis (maxmemory).

  Ключи (префикс tv:):
    tv:msg:<id>     JSON сообщения, TTL = TV_TTL_SECONDS (сутки). TTL есть у сообщений и временных счётчиков, у очередей нет -> когда память
                    кончается, Redis (volatile-ttl) первыми вытесняет те, что и так скоро истекли бы.
    tv:q:<бот>      список id, ждущих отправки (без TTL: очередь не вытесняется; id без tv:msg пропускается)
    tv:proc:<бот>   id, который бот отправляет прямо сейчас (BLMOVE): падение посреди отправки -> при старте вернётся в очередь
    tv:hist         последние id (LTRIM до TV_HISTORY_MAX) для таблицы «последние алерты»
    tv:dd:<ключ>    подавление дублей (SET NX EX)
    tv:seen         HSET клиент -> когда он писал в последний раз
    tv:rate:<клиент>:<служба>  счётчик окна шторма (INCR + EXPIRE NX)
    tv:dg:<клиент>:<служба>    отложенные в сводку шторма (TTL сутки); tv:dg-due HSET «клиент|служба» -> когда
    tv:gl:<бот>:<sha цели>:<down|up>:<уровень>  0.3.0 склейка: id первой карточки о цели (SET NX EX окно склейки)
    tv:gla:<id>     0.3.0: строки, дописанные к карточке <id> другими источниками (список JSON, TTL = TV_TTL_SECONDS)
  id = <миллисекунды>-<8 hex>: возраст виден по самому id.
"""

import json
import secrets
import time


def new_id(now=None):
    return "%d-%s" % (int((now if now is not None else time.time()) * 1000), secrets.token_hex(4))


def id_age(mid, now=None):
    try:
        ms = int(mid.split("-", 1)[0])
    except (ValueError, AttributeError):
        return 0.0
    return max(0.0, (now if now is not None else time.time()) - ms / 1000.0)


def _s(v):
    return v.decode("utf-8", "replace") if isinstance(v, bytes) else v


class Store:
    def __init__(self, redis, ttl=86400, hist_max=5000):
        self.r = redis
        self.ttl = ttl
        self.hist_max = hist_max

    # --- intake · приём ---------------------------------------------------------------------------------------------
    def dedup(self, key, ttl):
        """EN: True - the key is new (let the message through), False - the same key was seen within ttl seconds.
        RU: True - ключ новый (сообщение пропускаем), False - такой же ключ был в пределах ttl секунд.
        """
        return self.r.execute("SET", "tv:dd:" + key, "1", "NX", "EX", int(ttl)) == "OK"

    def undedup(self, keys):
        """EN: Remove dedup keys (intake failed - the client's retry must not count as a duplicate).
        RU: Снять ключи дублей (приём не удался - повтор клиента не должен считаться дублем).
        """
        if keys:
            self.r.execute("DEL", *["tv:dd:" + k for k in keys])

    def enqueue(self, msg, now=None, mid=None):
        mid = mid or new_id(now)
        msg = dict(msg, id=mid, status="queued")
        body = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        self.r.transaction([
            ("SET", "tv:msg:" + mid, body, "EX", self.ttl),
            ("RPUSH", "tv:q:" + msg["bot"], mid),
            ("LPUSH", "tv:hist", mid),
            ("LTRIM", "tv:hist", 0, self.hist_max - 1),
            ("HSET", "tv:seen", msg["client"], int(now if now is not None else time.time())),
        ])
        return mid

    # --- glue (0.3.0) · склейка (0.3.0) ----------------------------------------------------------------------------
    def glue_claim(self, key, mid, ttl, drop=()):
        """EN: Atomically: delete the keys of the other state (drop) and set key -> mid if it is not set.
          -> None if we are first (the key is ours), otherwise the id of the first card.
        RU: Атомарно: удалить ключи другого состояния (drop) и поставить key -> mid, если его нет.
          -> None, если мы первые (ключ наш), иначе id первой карточки.
        """
        cmds = [("DEL", *["tv:gl:" + k for k in drop])] if drop else []
        cmds += [("SET", "tv:gl:" + key, mid, "NX", "EX", int(ttl)), ("GET", "tv:gl:" + key)]
        res = self.r.transaction(cmds)
        if res[-2] == "OK":
            return None
        return _s(res[-1])

    def glue_release(self, key, mid):
        """EN: The first card was not queued (went to a storm digest) - remove the key if it is still ours.
        RU: Первая карточка не встала в очередь (ушла в сводку шторма) - убрать ключ, если он ещё наш.
        """
        if _s(self.r.execute("GET", "tv:gl:" + key)) == mid:
            self.r.execute("DEL", "tv:gl:" + key)

    def glue_add(self, target, item):
        """EN: Line for card target -> line number (1, 2, ...).
        RU: Строка к карточке target -> номер строки (1, 2, ...).
        """
        k = "tv:gla:" + target
        res = self.r.transaction([
            ("RPUSH", k, json.dumps(item, ensure_ascii=False, separators=(",", ":"))),
            ("EXPIRE", k, self.ttl),
        ])
        return int(res[0])

    def glue_lines(self, target):
        out = []
        for raw in self.r.execute("LRANGE", "tv:gla:" + target, 0, -1) or []:
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
        return out

    # --- storm · шторм ----------------------------------------------------------------------------------------------
    def storm_count(self, client, service, window):
        k = "tv:rate:%s:%s" % (client, service)
        res = self.r.transaction([("INCR", k), ("EXPIRE", k, int(window), "NX")])
        return int(res[0])

    def digest_add(self, client, service, item, due):
        k = "tv:dg:%s:%s" % (client, service)
        self.r.transaction([
            ("RPUSH", k, json.dumps(item, ensure_ascii=False, separators=(",", ":"))),
            ("EXPIRE", k, self.ttl),
            ("HSETNX", "tv:dg-due", "%s|%s" % (client, service), int(due)),
        ])

    def digests_due(self, now=None):
        now = now if now is not None else time.time()
        raw = self.r.execute("HGETALL", "tv:dg-due") or []
        out = []
        for i in range(0, len(raw) - 1, 2):
            field, due = _s(raw[i]), int(raw[i + 1])
            if due <= now and "|" in field:
                out.append(tuple(field.split("|", 1)))
        return out

    def digest_take(self, client, service):
        k = "tv:dg:%s:%s" % (client, service)
        res = self.r.transaction([("LRANGE", k, 0, -1), ("DEL", k), ("HDEL", "tv:dg-due", "%s|%s" % (client, service))])
        items = []
        for raw in res[0] or []:
            try:
                items.append(json.loads(raw))
            except ValueError:
                continue
        return items

    # --- sending · отправка ----------------------------------------------------------------------------------------
    def recover(self, bot):
        """EN: Worker start: whatever was being sent during a crash goes back to the head of the queue (order kept).
        RU: Старт потока: то, что отправлялось во время падения, возвращается в начало очереди (порядок сохраняется).
        """
        n = 0
        while self.r.execute("LMOVE", "tv:proc:" + bot, "tv:q:" + bot, "RIGHT", "LEFT") is not None:
            n += 1
        return n

    def claim(self, bot, timeout=5):
        v = self.r.execute("BLMOVE", "tv:q:" + bot, "tv:proc:" + bot, "LEFT", "RIGHT", timeout,
                           timeout=timeout + 10)
        return _s(v)

    def get(self, mid):
        raw = self.r.execute("GET", "tv:msg:" + mid)
        if raw is None:
            return None
        try:
            return json.loads(raw)
        except ValueError:
            return None

    def update(self, msg):
        body = json.dumps(msg, ensure_ascii=False, separators=(",", ":"))
        # EN: KEEPTTL: the record lives as long as it would from the time it was received
        # RU: KEEPTTL: запись живёт столько, сколько ей положено со времени приёма
        self.r.execute("SET", "tv:msg:" + msg["id"], body, "KEEPTTL", "XX")

    def done(self, bot, mid):
        self.r.execute("LREM", "tv:proc:" + bot, 1, mid)

    # --- metrics and table · метрики и таблица ---------------------------------------------------------------------
    def depth(self, bot):
        return int(self.r.execute("LLEN", "tv:q:" + bot)) + int(self.r.execute("LLEN", "tv:proc:" + bot))

    def oldest_age(self, bot, now=None):
        head = self.r.execute("LINDEX", "tv:proc:" + bot, 0) or self.r.execute("LINDEX", "tv:q:" + bot, 0)
        return id_age(_s(head), now) if head else 0.0

    def recent(self, limit=50):
        ids = [_s(x) for x in (self.r.execute("LRANGE", "tv:hist", 0, max(0, limit * 2 - 1)) or [])]
        if not ids:
            return []
        raws = self.r.execute("MGET", *["tv:msg:" + i for i in ids]) or []
        out = []
        for raw in raws:
            if raw is None:
                continue
            try:
                out.append(json.loads(raw))
            except ValueError:
                continue
            if len(out) >= limit:
                break
        return out

    def seen(self):
        raw = self.r.execute("HGETALL", "tv:seen") or []
        return {_s(raw[i]): int(raw[i + 1]) for i in range(0, len(raw) - 1, 2)}
