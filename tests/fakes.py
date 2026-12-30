"""EN: Fake Redis (exactly the commands the gateway uses) and fake Telegram for tests without network.
RU: Поддельный Redis (ровно те команды, что использует визор) и поддельный Telegram для тестов без сети.
"""

import time

from telegram_visord import telegram


class FakeRedis:
    def __init__(self):
        self.kv = {}       # key -> bytes · ключ -> bytes
        self.exp = {}      # key -> expiry time · ключ -> время истечения
        self.lists = {}    # key -> list[bytes] · ключ -> list[bytes]
        self.hashes = {}   # key -> dict · ключ -> dict
        self.up = True
        self.now = time.time

    def _b(self, v):
        return v if isinstance(v, bytes) else str(v).encode()

    def _alive(self, k):
        e = self.exp.get(k)
        if e is not None and e <= self.now():
            self.kv.pop(k, None)
            self.lists.pop(k, None)
            self.exp.pop(k, None)
        return k in self.kv or k in self.lists

    def expire_all(self):
        for k in list(self.exp):
            self.exp[k] = 0
            self._alive(k)

    def ping(self):
        return self.up

    def info(self, section="memory"):
        return {"used_memory": "1024", "maxmemory": str(100 * 1024 * 1024), "evicted_keys": "0", "expired_keys": "0"}

    def transaction(self, cmds):
        return [self.execute(*c) for c in cmds]

    def execute(self, *args, timeout=None):
        if not self.up:
            raise ConnectionError("redis down")
        cmd = args[0].upper()
        a = list(args[1:])
        if cmd == "PING":
            return "PONG"
        if cmd == "SET":
            k, v, rest = a[0], a[1], [str(x).upper() for x in a[2:]]
            exists = self._alive(k)
            if "NX" in rest and exists:
                return None
            if "XX" in rest and not exists:
                return None
            self.kv[k] = self._b(v)
            if "EX" in rest:
                self.exp[k] = self.now() + int(a[2 + rest.index("EX") + 1])
            elif "KEEPTTL" not in rest:
                self.exp.pop(k, None)
            return "OK"
        if cmd == "GET":
            return self.kv.get(a[0]) if self._alive(a[0]) else None
        if cmd == "MGET":
            return [self.kv.get(k) if self._alive(k) else None for k in a]
        if cmd == "DEL":
            n = 0
            for k in a:
                n += int(self.kv.pop(k, None) is not None or self.lists.pop(k, None) is not None)
                self.exp.pop(k, None)
            return n
        if cmd == "INCR":
            self._alive(a[0])
            v = int(self.kv.get(a[0], b"0")) + 1
            self.kv[a[0]] = self._b(v)
            return v
        if cmd == "EXPIRE":
            k, sec, flags = a[0], int(a[1]), [str(x).upper() for x in a[2:]]
            if not self._alive(k):
                return 0
            if "NX" in flags and k in self.exp:
                return 0
            self.exp[k] = self.now() + sec
            return 1
        if cmd in ("RPUSH", "LPUSH"):
            self._alive(a[0])
            lst = self.lists.setdefault(a[0], [])
            for v in a[1:]:
                (lst.append if cmd == "RPUSH" else lambda x: lst.insert(0, x))(self._b(v))
            return len(lst)
        if cmd == "LTRIM":
            lst = self.lists.get(a[0], [])
            start, stop = int(a[1]), int(a[2])
            self.lists[a[0]] = lst[start: (None if stop == -1 else stop + 1)]
            return "OK"
        if cmd == "LRANGE":
            if not self._alive(a[0]):
                return []
            lst = self.lists.get(a[0], [])
            start, stop = int(a[1]), int(a[2])
            return lst[start: (None if stop == -1 else stop + 1)]
        if cmd == "LLEN":
            return len(self.lists.get(a[0], [])) if self._alive(a[0]) else 0
        if cmd == "LINDEX":
            lst = self.lists.get(a[0], [])
            i = int(a[1])
            return lst[i] if -len(lst) <= i < len(lst) else None
        if cmd == "LREM":
            lst = self.lists.get(a[0], [])
            v = self._b(a[2])
            if v in lst:
                lst.remove(v)
                return 1
            return 0
        if cmd in ("LMOVE", "BLMOVE"):
            src, dst, wf, wt = a[0], a[1], a[2].upper(), a[3].upper()
            lst = self.lists.get(src, [])
            if not lst:
                return None
            v = lst.pop(0) if wf == "LEFT" else lst.pop()
            d = self.lists.setdefault(dst, [])
            d.insert(0, v) if wt == "LEFT" else d.append(v)
            return v
        if cmd == "HSET":
            self.hashes.setdefault(a[0], {})[self._b(a[1])] = self._b(a[2])
            return 1
        if cmd == "HSETNX":
            h = self.hashes.setdefault(a[0], {})
            if self._b(a[1]) in h:
                return 0
            h[self._b(a[1])] = self._b(a[2])
            return 1
        if cmd == "HDEL":
            return int(self.hashes.get(a[0], {}).pop(self._b(a[1]), None) is not None)
        if cmd == "HGETALL":
            out = []
            for k, v in self.hashes.get(a[0], {}).items():
                out += [k, v]
            return out
        raise NotImplementedError(cmd)


class FakeTelegram:
    """EN: Answers from a script: a list of Result; when it runs out - OK. Remembers what was sent.
      0.3.0: hands out message_id (101, 102, ...); edit() - editMessageText with its own script edit_script.
    RU: Отвечает по сценарию: список Result; когда он кончился - OK. Запоминает отправленное.
      0.3.0: выдаёт message_id (101, 102, ...); edit() - editMessageText со своим сценарием edit_script.
    """

    def __init__(self, script=None, edit_script=None):
        self.script = list(script or [])
        self.edit_script = list(edit_script or [])
        self.sent = []
        self.edits = []
        self.next_id = 100

    def __call__(self, bot, text, silent=False, parse_mode="HTML", api="", timeout=15, thread_id=None,
                 reply_markup=None):
        self.sent.append({"bot": bot.name, "text": text, "silent": silent, "parse_mode": parse_mode,
                          "thread_id": thread_id, "reply_markup": reply_markup})
        res = self.script.pop(0) if self.script else telegram.Result(telegram.OK, 200)
        if res.outcome == telegram.OK and not res.message_id:
            self.next_id += 1
            res.message_id = self.next_id
        return res

    def edit(self, bot, message_id, text, parse_mode="HTML", api="", timeout=15, reply_markup=None):
        self.edits.append({"bot": bot.name, "message_id": message_id, "text": text, "parse_mode": parse_mode,
                           "reply_markup": reply_markup})
        return self.edit_script.pop(0) if self.edit_script else telegram.Result(telegram.OK, 200)
