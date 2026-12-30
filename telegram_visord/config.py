"""EN: Settings from environment variables (for example a podman/docker env file, mode 600 on the host).

  Bots:      TV_BOT_<NAME>=<token>             e.g. TV_BOT_MAIN=123456:abc...
  Chat:      TV_CHAT_ID=-100...                shared by all bots; a bot's own chat: TV_BOT_<NAME>_CHAT=-100...
  Clients:   TV_CLIENT_<NAME>=<bot>|<label>|<sha256 of the key>[|override]
             label - shown at the bottom in italics as «service · label»; override - the client may set its own
             host in a message (for a service that reports on behalf of other machines).
  Topics:    TV_TOPIC_<TOPIC>=<message_thread_id>  INFRA SECURITY HARDWARE GITHUB NEXTCLOUD JOBS (no topic -> General)
  Storm:     TV_STORM_LIMIT=5 TV_STORM_WINDOW=60 - more than 5 non-critical messages a minute from one service ->
             the rest come as one digest.
  Reading:   TV_READ_TOKEN_SHA256=<sha256> - key for /api/recent (Grafana Infinity).
  Webhooks:  TV_HOOK_TZ=+00:00 - time zone of the times in Kuma/Grafana/Beszel cards (0.2.0).
             TV_GRAFANA_HOSTS=<source>=<label>,... - Grafana label «source» -> host label (for override clients).
  The client key itself is never stored in the core's settings - only its sha256.
RU: Настройки из переменных окружения (например env-файл podman/docker, права 600 на хосте).

  Боты:      TV_BOT_<ИМЯ>=<токен>              например TV_BOT_MAIN=123456:abc...
  Чат:       TV_CHAT_ID=-100...                общий для всех ботов; свой чат бота: TV_BOT_<ИМЯ>_CHAT=-100...
  Клиенты:   TV_CLIENT_<ИМЯ>=<бот>|<подпись>|<sha256 ключа>[|override]
             подпись - внизу курсивом «служба · подпись»; override - клиент может указать в сообщении
             свой host (для службы, которая сообщает от имени других машин).
  Темы:      TV_TOPIC_<ТЕМА>=<message_thread_id>  INFRA SECURITY HARDWARE GITHUB NEXTCLOUD JOBS (нет темы -> General)
  Шторм:     TV_STORM_LIMIT=5 TV_STORM_WINDOW=60 - больше 5 некритичных сообщений в минуту от одной службы ->
             остальные приходят одной сводкой.
  Чтение:    TV_READ_TOKEN_SHA256=<sha256> - ключ для /api/recent (Grafana Infinity).
  Вебхуки:   TV_HOOK_TZ=+00:00 - часовой пояс времени в карточках Kuma/Grafana/Beszel (0.2.0).
             TV_GRAFANA_HOSTS=<source>=<подпись>,... - метка Grafana «source» -> подпись хоста (для клиентов с override).
  Сам ключ клиента в настройках ядра не хранится - только его sha256.
"""

import hashlib
import os
import re

NAME_RE = re.compile(r"^[A-Z0-9_]{1,40}$")
SHA_RE = re.compile(r"^[0-9a-f]{64}$")


class ConfigError(ValueError):
    pass


def sha256_hex(s):
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def _int(env, key, default, lo, hi):
    raw = env.get(key, "")
    if raw == "":
        return default
    try:
        v = int(raw)
    except ValueError:
        raise ConfigError("%s: must be an integer" % key) from None
    if not lo <= v <= hi:
        raise ConfigError("%s: allowed %d..%d" % (key, lo, hi))
    return v


def _float(env, key, default, lo, hi):
    raw = env.get(key, "")
    if raw == "":
        return default
    try:
        v = float(raw)
    except ValueError:
        raise ConfigError("%s: must be a number" % key) from None
    if not lo <= v <= hi:
        raise ConfigError("%s: allowed %s..%s" % (key, lo, hi))
    return v


class Bot:
    __slots__ = ("name", "token", "chat_id")

    def __init__(self, name, token, chat_id):
        self.name = name
        self.token = token
        self.chat_id = chat_id


class Client:
    __slots__ = ("name", "bot", "label", "token_sha", "override")

    def __init__(self, name, bot, label, token_sha, override):
        self.name = name
        self.bot = bot
        self.label = label
        self.token_sha = token_sha
        self.override = override


def parse_clients(env, bots=None):
    """EN: TV_CLIENT_* -> {sha256: Client}. bots=None - do not check bot names (the relay has no bots).
    RU: TV_CLIENT_* -> {sha256: Client}. bots=None - не проверять имена ботов (у ретранслятора ботов нет).
    """
    clients = {}
    for key, raw in sorted(env.items()):
        if not key.startswith("TV_CLIENT_"):
            continue
        name = key[len("TV_CLIENT_"):]
        if not NAME_RE.match(name):
            raise ConfigError("%s: client name - A-Z 0-9 _" % key)
        parts = raw.split("|")
        if len(parts) not in (3, 4) or (len(parts) == 4 and parts[3] != "override"):
            raise ConfigError("%s: format <bot>|<label>|<sha256>[|override]" % key)
        bot, label, sha = parts[0].strip().upper(), parts[1].strip(), parts[2].strip().lower()
        if bots is not None and bot not in bots:
            raise ConfigError("%s: no bot TV_BOT_%s" % (key, bot))
        if not label or len(label) > 64:
            raise ConfigError("%s: label must be 1..64 characters" % key)
        if not SHA_RE.match(sha):
            raise ConfigError("%s: the third field is the sha256 of the key (64 hex)" % key)
        if sha in clients:
            raise ConfigError("%s: this key already belongs to client %s" % (key, clients[sha].name))
        clients[sha] = Client(name.lower(), bot, label, sha, len(parts) == 4)
    return clients


def parse_grafana_hosts(raw):
    """EN: «src1=label 1,src2=label2» -> {"src1": "label 1", "src2": "label2"}.
    RU: «src1=подпись 1,src2=подпись2» -> {"src1": "подпись 1", "src2": "подпись2"}.
    """
    out = {}
    for item in (raw or "").split(","):
        if not item.strip():
            continue
        src, sep, label = item.partition("=")
        src, label = src.strip(), label.strip()
        if not sep or not src or not label or len(label) > 64:
            raise ConfigError("TV_GRAFANA_HOSTS: format <source>=<label>[,<source>=<label>...]")
        out[src] = label
    return out


class CoreConfig:
    def __init__(self, env=None):
        env = dict(os.environ if env is None else env)
        self.port = _int(env, "STATUS_PORT", 9890, 1, 65535)
        self.redis_host = env.get("REDIS_HOST", "127.0.0.1")
        self.redis_port = _int(env, "REDIS_PORT", 6379, 1, 65535)
        self.redis_password = env.get("REDIS_PASSWORD", "")
        self.api = env.get("TG_API_BASE", "https://api.telegram.org").rstrip("/")
        # EN: strict rotation: Redis itself drops everything older than a day (TTL)
        # RU: строгая ротация: всё старше суток Redis выбрасывает сам (TTL)
        self.ttl = _int(env, "TV_TTL_SECONDS", 86400, 600, 7 * 86400)
        self.hist_max = _int(env, "TV_HISTORY_MAX", 5000, 100, 100000)
        # EN: Telegram: about 20 messages a minute per bot in a group -> at most one every 3 s
        # RU: Telegram: около 20 сообщений в минуту на бота в группе -> не чаще одного раза в 3 с
        self.min_interval = _float(env, "TV_MIN_INTERVAL", 3.0, 0.0, 60.0)
        self.dup_window = _int(env, "TV_DUP_WINDOW", 60, 0, 3600)
        self.broken_pause = _int(env, "TV_BROKEN_PAUSE", 300, 1, 3600)
        self.read_sha = env.get("TV_READ_TOKEN_SHA256", "").strip().lower()
        if self.read_sha and not SHA_RE.match(self.read_sha):
            raise ConfigError("TV_READ_TOKEN_SHA256: 64 hex")
        self.storm_limit = _int(env, "TV_STORM_LIMIT", 5, 0, 1000)  # 0 - no digests · 0 - без сводок
        self.storm_window = _int(env, "TV_STORM_WINDOW", 60, 10, 3600)
        # EN: 0.2.0: time zone of the times in webhook cards (Grafana sends UTC)
        # RU: 0.2.0: часовой пояс времени в карточках вебхуков (Grafana отдаёт UTC)
        self.hook_tz = env.get("TV_HOOK_TZ", "+00:00").strip()
        if not re.fullmatch(r"[+-]\d{1,2}:?\d{2}", self.hook_tz):
            raise ConfigError("TV_HOOK_TZ: an offset like +04:00")
        self.grafana_hosts = parse_grafana_hosts(env.get("TV_GRAFANA_HOSTS", ""))
        # EN: 0.3.0: window for gluing Kuma + Grafana cards about one target into one card, s; 0 - off.
        #   A Grafana rule with for=15m and a slow scrape interval fires 10-25 min after Kuma, hence 30 min.
        # RU: 0.3.0: окно склейки карточек Kuma + Grafana об одной цели в одну карточку, с; 0 - выключено.
        #   Правило Grafana с for=15m и редким опросом срабатывает через 10-25 мин после Kuma, поэтому 30 мин.
        self.glue_window = _int(env, "TV_GLUE_WINDOW", 1800, 0, 7200)
        self.topics = {}
        for key, raw in sorted(env.items()):
            if key.startswith("TV_TOPIC_") and raw.strip():
                name = key[len("TV_TOPIC_"):]
                if not NAME_RE.match(name) or not raw.strip().isdigit():
                    raise ConfigError("%s: topic number (message_thread_id) must be an integer" % key)
                self.topics[name] = int(raw.strip())
        default_chat = env.get("TV_CHAT_ID", "").strip()
        self.bots = {}
        for key, tok in sorted(env.items()):
            if not key.startswith("TV_BOT_") or key.endswith("_CHAT"):
                continue
            name = key[len("TV_BOT_"):]
            if not NAME_RE.match(name):
                raise ConfigError("%s: bot name - A-Z 0-9 _" % key)
            tok = tok.strip()
            if not re.match(r"^\d{5,12}:[A-Za-z0-9_-]{30,}$", tok):
                raise ConfigError("%s: does not look like a bot token" % key)
            chat = env.get(key + "_CHAT", default_chat).strip()
            if not re.match(r"^-?\d{5,20}$", chat):
                raise ConfigError("%s: no chat (TV_CHAT_ID or %s_CHAT)" % (key, key))
            self.bots[name] = Bot(name, tok, chat)
        if not self.bots:
            raise ConfigError("no bot TV_BOT_*")
        self.clients = parse_clients(env, self.bots)
        if not self.clients:
            raise ConfigError("no client TV_CLIENT_*")


class RelayConfig:
    def __init__(self, env=None):
        env = dict(os.environ if env is None else env)
        self.port = _int(env, "STATUS_PORT", 9891, 1, 65535)
        self.core_url = env.get("TV_CORE_URL", "").strip().rstrip("/")
        if not re.match(r"^https?://\S+$", self.core_url):
            raise ConfigError("TV_CORE_URL: address of the core, e.g. http://192.0.2.10:9890")
        self.spool_dir = env.get("TV_SPOOL_DIR", "/data/spool")
        self.spool_max = _int(env, "TV_SPOOL_MAX", 1000, 10, 100000)
        self.ttl = _int(env, "TV_TTL_SECONDS", 86400, 600, 7 * 86400)
        self.down_alert_after = _int(env, "TV_DOWN_ALERT_AFTER", 600, 30, 86400)
        self.rate_per_min = _int(env, "TV_RATE_PER_MIN", 120, 1, 100000)
        self.label = env.get("HOST_LABEL", "relay")
        # EN: fallback for «core unreachable»: a bot of the relay's own host, straight to Telegram
        # RU: запасной путь для «ядро недоступно»: бот хоста самого ретранслятора, напрямую в Telegram
        self.fb_token = env.get("TG_BOT_TOKEN", "").strip()
        self.fb_chat = env.get("TG_CHAT_ID", "").strip()
        self.api = env.get("TG_API_BASE", "https://api.telegram.org").rstrip("/")
        self.clients = parse_clients(env, None)
        if not self.clients:
            raise ConfigError("the relay needs at least one TV_CLIENT_* (who may pass)")
