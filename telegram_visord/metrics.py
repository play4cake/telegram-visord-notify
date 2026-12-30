"""EN: In-process counters + output in the Prometheus text format (no prometheus_client).

  A restart resets the counters - Prometheus handles that (increase/rate account for resets).
RU: Счётчики в памяти процесса + вывод в текстовом формате Prometheus (без prometheus_client).

  Перезапуск обнуляет счётчики - Prometheus с этим справляется (increase/rate учитывают сброс).
"""

import threading


def _esc(v):
    return str(v).replace("\\", "\\\\").replace("\n", "\\n").replace('"', '\\"')


def _labels(d):
    if not d:
        return ""
    return "{" + ",".join('%s="%s"' % (k, _esc(v)) for k, v in sorted(d.items())) + "}"


class Registry:
    def __init__(self):
        self._lock = threading.Lock()
        self._counters = {}  # name -> {label tuple: value} · имя -> {кортеж меток: значение}
        self._help = {}

    def describe(self, name, text):
        self._help[name] = text

    def inc(self, name, value=1.0, **labels):
        key = tuple(sorted(labels.items()))
        with self._lock:
            m = self._counters.setdefault(name, {})
            m[key] = m.get(key, 0.0) + value

    def get(self, name, **labels):
        with self._lock:
            return self._counters.get(name, {}).get(tuple(sorted(labels.items())), 0.0)

    def render_counters(self):
        out = []
        with self._lock:
            items = [(n, dict(v)) for n, v in sorted(self._counters.items())]
        for name, series in items:
            if name in self._help:
                out.append("# HELP %s %s" % (name, self._help[name]))
            out.append("# TYPE %s counter" % name)
            for key, val in sorted(series.items()):
                out.append("%s%s %s" % (name, _labels(dict(key)), _num(val)))
        return out


def _num(v):
    return str(int(v)) if float(v).is_integer() else "%.6g" % v


def gauge(lines, name, help_text, series):
    """EN: series: list of (labels dict, value).
    RU: series: список пар (словарь меток, значение).
    """
    lines.append("# HELP %s %s" % (name, help_text))
    lines.append("# TYPE %s gauge" % name)
    for labels, val in series:
        lines.append("%s%s %s" % (name, _labels(labels), _num(val)))
