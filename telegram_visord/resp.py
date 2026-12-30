"""EN: Minimal Redis client (RESP2 protocol) on the standard library.

  Own client instead of redis-py: the image has no pip dependencies and the build never reaches PyPI.
  Each thread has its own connection (threading.local): one worker's blocking BLMOVE does not hold the others.
RU: Минимальный клиент Redis (протокол RESP2) на стандартной библиотеке.

  Свой клиент вместо redis-py: у образа нет pip-зависимостей, и сборка не ходит в PyPI.
  У каждого потока своё соединение (threading.local): блокирующий BLMOVE одного потока не держит остальных.
"""

import socket
import threading


class RedisError(Exception):
    """EN: Error answer from the server (-ERR ...).
    RU: Ответ сервера с ошибкой (-ERR ...).
    """


class Redis:
    def __init__(self, host="127.0.0.1", port=6379, password="", timeout=10.0):
        self.host = host
        self.port = int(port)
        self.password = password or ""
        self.timeout = timeout
        self._local = threading.local()

    # --- connection · соединение ----------------------------------------------------------------------------
    def _conn(self):
        c = getattr(self._local, "conn", None)
        if c is None:
            sock = socket.create_connection((self.host, self.port), timeout=self.timeout)
            sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            c = (sock, sock.makefile("rb"))
            self._local.conn = c
            if self.password:
                self._roundtrip(c, ("AUTH", self.password), self.timeout)
        return c

    def close(self):
        c = getattr(self._local, "conn", None)
        if c is not None:
            self._local.conn = None
            try:
                c[1].close()
                c[0].close()
            except OSError:
                pass

    @staticmethod
    def _encode(args):
        out = [b"*%d\r\n" % len(args)]
        for a in args:
            if isinstance(a, bytes):
                b = a
            elif isinstance(a, (int, float)):
                b = str(a).encode()
            else:
                b = str(a).encode("utf-8")
            out.append(b"$%d\r\n%s\r\n" % (len(b), b))
        return b"".join(out)

    @classmethod
    def _read(cls, f):
        line = f.readline()
        if not line or not line.endswith(b"\r\n"):
            raise ConnectionError("Redis closed the connection")
        t, body = line[:1], line[1:-2]
        if t == b"+":
            return body.decode()
        if t == b"-":
            raise RedisError(body.decode("utf-8", "replace"))
        if t == b":":
            return int(body)
        if t == b"$":
            n = int(body)
            if n < 0:
                return None
            data = f.read(n + 2)
            if len(data) != n + 2:
                raise ConnectionError("Redis cut the answer short")
            return data[:-2]
        if t == b"*":
            n = int(body)
            if n < 0:
                return None
            return [cls._read(f) for _ in range(n)]
        raise ConnectionError("unexpected Redis answer: %r" % line[:20])

    def _roundtrip(self, c, args, timeout):
        sock, f = c
        sock.settimeout(timeout)
        sock.sendall(self._encode(args))
        return self._read(f)

    def execute(self, *args, timeout=None):
        """EN: One command. A broken connection -> one reconnect attempt, then an exception.
        RU: Одна команда. Обрыв соединения -> одна попытка переподключиться, потом исключение.
        """
        t = self.timeout if timeout is None else timeout
        for attempt in (1, 2):
            try:
                return self._roundtrip(self._conn(), args, t)
            except RedisError:
                raise
            except (OSError, ConnectionError):
                self.close()
                if attempt == 2:
                    raise
        return None

    def transaction(self, commands):
        """EN: MULTI ... EXEC: all commands or none. Returns the list of EXEC answers.
        RU: MULTI ... EXEC: все команды или ни одной. Возвращает список ответов EXEC.
        """
        c = self._conn()
        try:
            self._roundtrip(c, ("MULTI",), self.timeout)
            for cmd in commands:
                self._roundtrip(c, cmd, self.timeout)  # the answer is +QUEUED · ответ +QUEUED
            return self._roundtrip(c, ("EXEC",), self.timeout)
        except (OSError, ConnectionError):
            self.close()
            raise
        except RedisError:
            try:
                self._roundtrip(c, ("DISCARD",), self.timeout)
            except (RedisError, OSError, ConnectionError):
                self.close()
            raise

    def ping(self):
        try:
            return self.execute("PING", timeout=3) == "PONG"
        except (OSError, ConnectionError, RedisError):
            return False

    def info(self, section="memory"):
        raw = self.execute("INFO", section)
        out = {}
        for line in (raw or b"").decode("utf-8", "replace").splitlines():
            if ":" in line and not line.startswith("#"):
                k, v = line.split(":", 1)
                out[k] = v.strip()
        return out
