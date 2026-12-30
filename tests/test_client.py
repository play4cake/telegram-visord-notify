"""EN: tv-send: sending, queue while the gateway is unreachable, flush order, fallback.
RU: tv-send: отправка, очередь при недоступном визоре, порядок досылки, запасной путь.
"""

import importlib.machinery
import importlib.util
import json
import os
import shutil
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

HERE = os.path.dirname(os.path.abspath(__file__))
CLIENT = os.path.join(HERE, "..", "client", "tv-send")


def load_client(tmp):
    os.environ["TV_CONF"] = os.path.join(tmp, "tv.env")
    os.environ["TV_SPOOL"] = os.path.join(tmp, "spool")
    os.environ["TV_FALLBACK_ENV"] = os.path.join(tmp, "cn.env")
    loader = importlib.machinery.SourceFileLoader("tv_send_mod", CLIENT)
    spec = importlib.util.spec_from_loader("tv_send_mod", loader)
    mod = importlib.util.module_from_spec(spec)
    loader.exec_module(mod)
    return mod


class Visor:
    def __init__(self):
        self.code = 202
        self.got = []
        outer = self

        class H(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_POST(self):
                n = int(self.headers.get("Content-Length", "0"))
                outer.got.append((self.headers.get("Authorization"), json.loads(self.rfile.read(n))))
                data = b'{"id":"x"}'
                self.send_response(outer.code)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = "http://127.0.0.1:%d" % self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class TestClient(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="tv-client-")
        self.v = Visor()
        self.write_conf(self.v.url)
        self.m = load_client(self.tmp)

    def tearDown(self):
        self.v.close()
        shutil.rmtree(self.tmp, ignore_errors=True)
        for k in ("TV_CONF", "TV_SPOOL", "TV_FALLBACK_ENV"):
            os.environ.pop(k, None)

    def write_conf(self, url, fb="0"):
        with open(os.path.join(self.tmp, "tv.env"), "w") as f:
            f.write("TV_URL=%s\nTV_TOKEN=key-x\nTV_FALLBACK_AFTER=%s\n" % (url, fb))

    def spool(self):
        d = os.path.join(self.tmp, "spool")
        return sorted(f for f in os.listdir(d) if f.endswith(".json")) if os.path.isdir(d) else []

    def test_send_ok(self):
        rc = self.m.main(["-s", "snapd-daily-cleaner", "-l", "info", "-t", "<b>ok</b>", "-d", "k1"])
        self.assertEqual(rc, 0)
        auth, p = self.v.got[0]
        self.assertEqual(auth, "Bearer key-x")
        self.assertEqual((p["service"], p["level"], p["dedup"]), ("snapd-daily-cleaner", "info", "k1"))
        self.assertIn("ts", p)
        self.assertEqual(self.spool(), [])

    def test_no_config(self):
        os.unlink(os.path.join(self.tmp, "tv.env"))
        self.assertEqual(self.m.main(["-s", "x", "-t", "y"]), 1)

    def test_rejected_message(self):
        self.v.code = 400
        self.assertEqual(self.m.main(["-s", "x", "-t", "y"]), 2)
        self.assertEqual(self.spool(), [])

    def test_down_then_flush_in_order(self):
        self.write_conf("http://127.0.0.1:9")  # nobody listens · никто не слушает
        for i in range(3):
            self.assertEqual(self.m.main(["-s", "hw-error-notify", "-t", "m%d" % i]), 0)
            time.sleep(0.002)
        self.assertEqual(len(self.spool()), 3)
        self.write_conf(self.v.url)
        self.assertEqual(self.m.main(["--flush"]), 0)
        self.assertEqual([p["text"] for _, p in self.v.got], ["m0", "m1", "m2"])
        self.assertEqual(self.spool(), [])

    def test_server_error_spools(self):
        self.v.code = 503
        self.m.main(["-s", "x", "-t", "y"])
        self.assertEqual(len(self.spool()), 1)

    def test_fallback_direct_after_wait(self):
        self.write_conf("http://127.0.0.1:9", fb="1")
        sent = []
        self.m.direct = lambda payload, waited, why=None: sent.append(payload["text"]) or True
        self.m.main(["-s", "x", "-t", "старое"])
        self.assertEqual(len(self.spool()), 1)  # younger than a second - waits · младше секунды - ждёт
        time.sleep(1.1)
        self.m.main(["--flush"])
        self.assertEqual(sent, ["старое"])
        self.assertEqual(self.spool(), [])

    def test_unknown_key_not_spooled(self):
        # EN: 401/403 must not be queued (it would never be accepted later)
        # RU: 401/403 нельзя класть в очередь (позже его тоже не примут)
        self.v.code = 401
        sent = []
        self.m.direct = lambda payload, waited, why=None: sent.append(why) or True
        self.assertEqual(self.m.main(["-s", "x", "-t", "y"]), 2)
        self.assertEqual(self.spool(), [])
        self.assertEqual(sent, ["визор не принял ключ"])

    def test_flush_busy_does_not_wait(self):
        import fcntl
        self.write_conf("http://127.0.0.1:9")
        self.m.main(["-s", "x", "-t", "y"])
        self.write_conf(self.v.url)
        with open(os.path.join(self.tmp, "spool", ".lock"), "a") as lf:
            fcntl.flock(lf, fcntl.LOCK_EX)
            t0 = time.time()
            self.assertIsNone(self.m.Spool().flush(self.m.read_env(os.path.join(self.tmp, "tv.env"))))
            self.assertLess(time.time() - t0, 1)
        self.assertEqual(len(self.spool()), 1)
        self.assertEqual(self.m.main(["--flush"]), 0)
        self.assertEqual(self.spool(), [])

    def test_markup(self):
        rm = '{"inline_keyboard":[[{"text":"a","url":"https://x"}]]}'
        self.m.main(["-s", "jobs-feed", "-t", "y", "--markup", rm])
        self.assertEqual(self.v.got[0][1]["reply_markup"]["inline_keyboard"][0][0]["text"], "a")
        self.assertEqual(self.m.main(["-s", "jobs-feed", "-t", "z", "--markup", "{не json"]), 2)


if __name__ == "__main__":
    unittest.main()
