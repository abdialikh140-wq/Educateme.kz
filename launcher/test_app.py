import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path

import app
import window

PNG = b"\x89PNG\r\n\x1a\n" + b"0" * 20


def wait(cond, sec=20):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.05)
    return False


def real_program(path):
    """Настоящая короткая программа с расширением .exe."""
    if sys.platform == "win32":
        shutil.copy(Path(os.environ["SystemRoot"]) / "System32/whoami.exe", path)
    else:
        path.write_text("#!/bin/sh\nsleep 0.5\n")
        path.chmod(0o755)


class Launcher(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(t.cleanup)
        self.root = Path(t.name).resolve()
        self.lib = self.make()
        self.quit = threading.Event()
        self.picked, self.shown = "", []
        self.server = app.make_server(self.lib, 0, "tok", self.quit.set,
                                      lambda: self.picked, lambda: self.shown.append(1))
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def make(self):
        return app.Library(self.root / "data", self.root / "games")

    def call(self, path, body=None, token="tok", host=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        r = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/{path}", body,
                                   {"X-Token": token})
        if host:
            r.add_header("Host", host)
        try:
            with urllib.request.urlopen(r) as f:
                raw = f.read()
                return f.status, json.loads(raw) if raw[:1] == b"{" else raw
        except urllib.error.HTTPError as e:
            with e:
                return e.code, json.loads(e.read())

    def games(self):
        return self.call("api/status")[1]["games"]

    def zip(self, name, files):
        p = self.root / name
        with zipfile.ZipFile(p, "w") as z:
            for n, b in files.items():
                z.writestr(n, b)
        return str(p)

    def job_error(self, path):
        self.assertEqual(self.call("api/add", {"path": path})[0], 200)
        self.assertTrue(wait(lambda: any(j["error"] for j in self.lib.status()["jobs"])))
        j = self.lib.status()["jobs"][0]
        self.assertEqual(self.call("api/remove", {"id": j["id"]})[0], 200)
        self.assertEqual(list((self.root / "games").iterdir()), [])
        return j["error"]

    def test_exe_play_time_and_restart(self):
        exe = self.root / "My_Game.exe"
        real_program(exe)
        self.picked = str(exe)
        self.assertEqual(self.call("api/pick", {})[0], 200)
        self.assertEqual(self.call("api/add", {"path": f'"{exe}"'})[0], 400)  # повтор
        g = self.games()[0]
        self.assertEqual(g["name"], "My Game")
        self.assertEqual(self.call("api/play", {"id": g["id"]}), (200, {"ok": True}))
        self.assertTrue(wait(lambda: not self.games()[0]["running"]))
        self.assertGreater(self.games()[0]["played"], 0)
        self.assertGreater(self.make().status()["games"][0]["played"], 0)
        # чужую папку удалять нельзя, но убрать из списка можно
        self.assertEqual(self.call("api/remove", {"id": g["id"], "files": True})[0], 400)
        self.assertEqual(self.call("api/remove", {"id": g["id"]})[0], 200)
        self.assertTrue(exe.exists())

    def test_zip_install_edit_cover_delete(self):
        p = self.zip("Cool_Game.zip", {"game/redist/setup.exe": b"x" * 900, "game/cool.exe": b"x" * 500,
                                       "game/tool.exe": b"x" * 10, "game/data.bin": b"d"})
        self.assertEqual(self.call("api/add", {"path": p})[0], 200)
        self.assertTrue(wait(lambda: self.games()))
        key = self.games()[0]["id"]
        r = self.call("api/exes", {"id": key})[1]
        self.assertEqual(Path(r["now"]).name, "cool.exe")
        self.assertEqual(len(r["exes"]), 3)
        self.assertEqual(self.call("api/edit", {"id": key, "name": "Крутая", "exe": r["exes"][1]})[0], 200)
        self.assertEqual(self.call("api/edit", {"id": key, "exe": "../../x.exe"})[0], 400)
        self.assertEqual(Path(self.call("api/exes", {"id": key})[1]["now"]).name, "tool.exe")
        self.assertEqual(self.call(f"api/cover/{key}", PNG)[0], 200)
        self.assertEqual(self.call(f"cover/{key}")[1], PNG)
        self.assertEqual(self.call(f"api/cover/{key}", b"<svg>")[0], 400)
        self.assertEqual(self.games()[0]["name"], "Крутая")
        self.assertEqual(self.call("api/remove", {"id": key, "files": True})[0], 200)
        self.assertEqual(list((self.root / "games").iterdir()), [])
        self.assertTrue(Path(p).exists())

    def test_bad_archives(self):
        self.assertIn("подозрительные", self.job_error(self.zip("a.zip", {"../evil.exe": b"x"})))
        self.assertFalse((self.root / "evil.exe").exists())
        self.assertFalse((self.root / "games/evil.exe").exists())
        self.assertIn("нет ни одного", self.job_error(self.zip("b.zip", {"a.txt": b"x"})))
        (self.root / "c.zip").write_bytes(b"garbage")
        self.assertIn("повреждён", self.job_error(str(self.root / "c.zip")))

    def test_access_and_errors(self):
        self.assertEqual(self.call("api/status", token="x")[0], 403)
        self.assertEqual(self.call("api/play", {"id": "x"}, token="x")[0], 403)
        self.assertEqual(self.call("", host="evil.example")[0], 403)
        for bad in ("game.exe", str(self.root / "no.exe"), str(self.root)):
            self.assertEqual(self.call("api/add", {"path": bad})[0], 400)
        self.assertEqual(self.call("api/play", {"id": "x"})[0], 400)
        self.assertFalse(self.quit.is_set())
        self.assertEqual(self.call("api/quit", {})[0], 200)
        self.assertTrue(self.quit.wait(2))

    def test_second_start_shows_window(self):
        self.assertEqual(self.call("show", b"", host="evil.example")[0], 403)
        self.assertEqual(self.call("show", b"", token="")[1], {"window": True})
        self.assertEqual(self.shown, [1])

    def test_close_waits_for_game(self):
        class Fake:
            log = []

            def __getattr__(self, name):
                return lambda: self.log.append(name)
        busy = [True]
        w = window.AppWindow.__new__(window.AppWindow)
        w.w, w.busy, w.waiting = Fake(), lambda: busy[0], False
        self.assertFalse(w.on_closing())
        self.assertTrue(wait(lambda: w.w.log == ["hide"]))
        busy[0] = False
        self.assertTrue(wait(lambda: w.w.log == ["hide", "destroy"]))
        self.assertTrue(w.on_closing())


if __name__ == "__main__":
    unittest.main()
