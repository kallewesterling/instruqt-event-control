import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path

from . import DEMO_ORG, ROOT


def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server(unittest.TestCase):
    """serve.py on a first run: the demo CTF it creates, and what it will and won't serve."""

    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.port = free_port()
        env = {**os.environ, "CTF_DB": str(Path(cls.tmp.name) / "ctf.db")}
        cls.proc = subprocess.Popen(
            [sys.executable, "serve.py", "--org", str(DEMO_ORG), "--port", str(cls.port), "--no-open", "--no-check"],
            cwd=ROOT, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        for _ in range(100):
            try:
                if cls.get("/api/ctfs")[0] == 200:
                    return
            except OSError:
                time.sleep(0.1)
        cls.tearDownClass()
        raise RuntimeError("serve.py didn't start")

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.communicate(timeout=10)
        cls.tmp.cleanup()

    @classmethod
    def get(cls, path):
        """GET a path exactly as given: no client-side clean-up of .. or %2e."""
        conn = http.client.HTTPConnection("127.0.0.1", cls.port, timeout=10)
        conn.request("GET", path)
        resp = conn.getresponse()
        body = resp.read()
        conn.close()
        return resp.status, body

    def test_a_first_run_creates_the_demo(self):
        status, body = self.get("/api/ctfs")
        self.assertEqual(status, 200)
        self.assertIn("riptide-demo", [c["slug"] for c in json.loads(body)])

    def test_the_page_carries_the_org(self):
        status, body = self.get("/c/riptide-demo/")
        self.assertEqual(status, 200)
        self.assertIn(b'"name": "Lanternfish Labs"', body)

    def test_the_pages_own_files_are_served(self):
        for path in ("/assets/qrcode.js", "/assets/flag.svg", "/org/assets/logo.svg", "/c/riptide-demo/assets/flag.svg"):
            self.assertEqual(self.get(path)[0], 200, path)

    def test_nothing_else_on_disk_is_served(self):
        for path in ("/ctf.py", "/serve.py", "/ctf.db", "/names.csv", "/README.md", "/examples/riptide-replay/names.json",
                     "/assets/../ctf.py", "/assets/%2e%2e/ctf.py", "/assets/%2e%2e/ctf.db", "/assets/%2E%2E%2Fctf.db", "/org/../../serve.py", "/org/%2e%2e/%2e%2e/serve.py",
                     "/c/riptide-demo/ctf.db", "/c/riptide-demo/../../ctf.py"):
            self.assertEqual(self.get(path)[0], 404, path)

    def test_it_only_listens_locally(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe:
                probe.connect(("192.0.2.1", 9))  # no packet is sent; this only picks the outgoing address
                host = probe.getsockname()[0]
        except OSError:
            host = "127.0.0.1"
        if host.startswith("127."):
            self.skipTest("no non-loopback address to try")
        with socket.socket() as s:
            s.settimeout(1)
            self.assertNotEqual(s.connect_ex((host, self.port)), 0)

    def post(self, path, origin=None):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("POST", path, body=b"{}", headers={"Content-Type": "text/plain", **({"Origin": origin} if origin else {})})
        status = conn.getresponse().status
        conn.close()
        return status

    def test_other_sites_cant_post(self):
        self.assertEqual(self.post("/c/riptide-demo/select", "https://evil.example"), 403)
        self.assertEqual(self.post("/c/riptide-demo/select", "null"), 403)
        self.assertEqual(self.post("/c/riptide-demo/select", f"http://127.0.0.1:{self.port}"), 204)
        self.assertEqual(self.post("/c/riptide-demo/select"), 204)  # curl, scripts and agents send no Origin

    def test_head_requests_are_refused(self):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request("HEAD", "/ctf.db")
        self.assertEqual(conn.getresponse().status, 405)
        conn.close()


if __name__ == "__main__":
    unittest.main()
