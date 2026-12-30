"""EN: Image commands (ALWAYS give one explicitly):
    core         the gateway core
    relay        the relay (entry point for machines that cannot reach the core directly)
    healthcheck  GET http://127.0.0.1:$STATUS_PORT/healthz -> exit code 0/1 (container HealthCmd)
    send-test    one test message from every bot (through the queue of the running core)
    check-config [core|relay]  check the environment variables and exit
RU: Команды образа (ВСЕГДА указывайте явно):
    core         ядро визора
    relay        ретранслятор (вход для машин, которые не достают до ядра напрямую)
    healthcheck  GET http://127.0.0.1:$STATUS_PORT/healthz -> код выхода 0/1 (HealthCmd контейнера)
    send-test    по одному проверочному сообщению от каждого бота (через очередь работающего ядра)
    check-config [core|relay]  проверить переменные окружения и выйти
"""

import os
import sys
import time
import urllib.request

from . import __version__
from .config import ConfigError, CoreConfig, RelayConfig


def _healthcheck():
    port = os.environ.get("STATUS_PORT", "9890")
    try:
        with urllib.request.urlopen("http://127.0.0.1:%s/healthz" % port, timeout=5) as r:
            return 0 if r.status == 200 else 1
    except OSError:
        return 1


def _core_parts():
    from .resp import Redis
    cfg = CoreConfig()
    return cfg, Redis(cfg.redis_host, cfg.redis_port, cfg.redis_password)


def main(argv):
    cmd = argv[1] if len(argv) > 1 else ""
    try:
        if cmd == "healthcheck":
            return _healthcheck()
        if cmd == "core":
            from .core import serve
            cfg, redis = _core_parts()
            return serve(cfg, redis)
        if cmd == "relay":
            from .relay import serve
            return serve(RelayConfig())
        if cmd == "check-config":
            kind = argv[2] if len(argv) > 2 else "core"
            cfg = CoreConfig() if kind == "core" else RelayConfig()
            print("ok: clients %d%s" % (len(cfg.clients), ", bots %d, topics %d" % (len(cfg.bots), len(cfg.topics))
                                          if kind == "core" else ""))
            return 0
        if cmd == "send-test":
            from .store import Store
            cfg, redis = _core_parts()
            st = Store(redis, cfg.ttl, cfg.hist_max)
            now = time.time()
            for name in sorted(cfg.bots):
                mid = st.enqueue({"client": "visord", "bot": name, "label": "telegram-visord",
                                  "service": "telegram-visord", "level": "info", "silent": False, "topic": "INFRA",
                                  "ts_recv": now, "ts_event": now,
                                  "text": "🧪 <b>Проверка бота %s</b>: визор %s на связи." % (name, __version__)})
                print("%s: queued %s" % (name, mid))
            return 0
    except ConfigError as e:
        print("settings error: %s" % e, file=sys.stderr)
        return 2
    lang = os.environ.get("LC_ALL") or os.environ.get("LC_MESSAGES") or os.environ.get("LANG") or ""
    print(__doc__[4:].split("\nRU: ")[lang.startswith("ru")], file=sys.stderr)
    return 2


if __name__ == "__main__":
    sys.exit(main(sys.argv))
