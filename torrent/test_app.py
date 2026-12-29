"""Сквозная проверка: раздаём файл из одной сессии и качаем через приложение."""
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path

import libtorrent as lt

import app


def wait(cond, sec=30):
    end = time.time() + sec
    while time.time() < end:
        if cond():
            return True
        time.sleep(0.1)
    return False


class EndToEnd(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(self.tmp.cleanup)
        self.root = Path(self.tmp.name)
        src = self.root / "src"
        src.mkdir()
        self.payload = os.urandom(3_000_000)
        (src / "test.bin").write_bytes(self.payload)
        fs = lt.file_storage()
        lt.add_files(fs, str(src / "test.bin"))
        ct = lt.create_torrent(fs)
        lt.set_piece_hashes(ct, str(src))
        self.raw = lt.bencode(ct.generate())
        self.seed = lt.session({"listen_interfaces": "127.0.0.1:0", "enable_dht": False,
                                "enable_lsd": False, "enable_upnp": False, "enable_natpmp": False,
                                "allow_multiple_connections_per_ip": True})
        self.seed_h = self.seed.add_torrent({"ti": lt.torrent_info(lt.bdecode(self.raw)),
                                             "save_path": str(src)})
        self.assertTrue(wait(lambda: self.seed_h.status().is_seeding))
        self.client = self.make()
        self.stop = threading.Event()
        self.addCleanup(self.stop.set)
        threading.Thread(target=self.client.run, args=(self.stop,), daemon=True).start()
        self.quit = threading.Event()
        self.phone = app.Phone(self.client, 0, lambda: "127.0.0.1")
        self.server = app.make_server(self.client, 0, "tok", phone=self.phone,
                                      on_quit=self.quit.set)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.phone.set, False)

    def make(self):
        return app.Client(self.root / "dl", self.root / "data", "127.0.0.1:0", local_only=True)

    def call(self, path, body=None, token="tok", host=None):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        r = urllib.request.Request(f"http://127.0.0.1:{self.server.server_port}/api/{path}",
                                   body, {"X-Token": token})
        if host:
            r.add_header("Host", host)
        try:
            with urllib.request.urlopen(r) as f:
                return f.status, json.load(f)
        except urllib.error.HTTPError as e:
            return e.code, json.load(e)

    def first(self):
        return self.call("status")[1]["torrents"][0]

    def fetch(self):
        self.client.find(self.first()["id"]).connect_peer(("127.0.0.1", self.seed.listen_port()))
        self.assertTrue(wait(lambda: self.first()["progress"] == 1), self.first())
        self.assertTrue(wait(lambda: (self.root / "dl/test.bin").read_bytes() == self.payload))

    def test_file_restart_remove(self):
        self.assertEqual(self.call("file", self.raw)[0], 200)
        self.assertEqual(self.call("file", self.raw), (400, {"error": "Этот торрент уже добавлен"}))
        self.fetch()
        key = self.first()["id"]
        self.assertEqual(self.call("action", {"id": key, "action": "pause"})[0], 200)
        self.assertTrue(wait(lambda: self.first()["paused"]))
        self.stop.set()
        self.client.close()
        again = self.make()
        self.assertTrue(wait(lambda: again.status()["torrents"][0]["progress"] == 1))
        self.assertTrue(again.status()["torrents"][0]["paused"])
        again.action(key, "remove", delete_files=True)
        self.assertTrue(wait(lambda: not (self.root / "dl/test.bin").exists()))
        self.assertEqual(list((self.root / "data").glob("*.resume")), [])

    def test_magnet_keeps_files_on_remove(self):
        uri = lt.make_magnet_uri(lt.torrent_info(lt.bdecode(self.raw)))
        self.assertEqual(self.call("magnet", {"uri": uri})[0], 200)
        self.fetch()
        self.call("action", {"id": self.first()["id"], "action": "remove"})
        self.assertEqual(self.call("status")[1]["torrents"], [])
        self.assertTrue((self.root / "dl/test.bin").exists())

    def test_bad_requests(self):
        self.assertEqual(self.call("status", token="x")[0], 403)
        self.assertEqual(self.call("status", host="evil.example")[0], 403)
        self.assertEqual(self.call("file", b"garbage")[0], 400)
        self.assertEqual(self.call("magnet", {"uri": "nope"})[0], 400)

    def test_quit(self):
        self.assertEqual(self.call("quit", {}, token="x")[0], 403)
        self.assertFalse(self.quit.is_set())
        self.assertEqual(self.call("quit", {})[0], 200)
        self.assertTrue(self.quit.wait(2))

    def test_limits_persist(self):
        self.assertEqual(self.call("limits", {"down": 102400, "up": 0})[0], 200)
        self.assertEqual(self.make().status()["limits"]["down"], 102400)


    def test_choose_files(self):
        src = self.root / "multi"
        src.mkdir()
        for n in "ab":
            (src / f"{n}.bin").write_bytes(os.urandom(400_000))
        fs = lt.file_storage()
        lt.add_files(fs, str(src))
        ct = lt.create_torrent(fs)
        lt.set_piece_hashes(ct, str(self.root))
        raw = lt.bencode(ct.generate())
        seed = self.seed.add_torrent({"ti": lt.torrent_info(lt.bdecode(raw)),
                                      "save_path": str(self.root)})
        self.assertTrue(wait(lambda: seed.status().is_seeding))
        self.call("file", raw)
        key = self.first()["id"]
        files = self.call(f"files?id={key}")[1]["files"]
        self.assertEqual([f["path"] for f in files], ["multi/a.bin", "multi/b.bin"])
        self.assertTrue(self.first()["choose"])
        self.assertEqual(self.first()["size"], 0)  # до выбора ничего не качаем
        self.assertEqual(self.call("files", {"id": key, "wanted": [files[0]["index"]]})[0], 200)
        self.assertFalse(self.first()["choose"])
        self.assertTrue(wait(lambda: self.first()["size"] == 400_000))
        self.client.find(key).connect_peer(("127.0.0.1", self.seed.listen_port()))
        self.assertTrue(wait(lambda: self.first()["progress"] == 1))
        self.assertTrue(wait(lambda: (self.root / "dl/multi/a.bin").read_bytes()
                             == (src / "a.bin").read_bytes()))
        self.assertFalse((self.root / "dl/multi/b.bin").exists())
        self.stop.set()
        self.client.close()
        again = self.make()
        self.assertTrue(wait(lambda: [f["wanted"] for f in again.files(key)] == [True, False]))

    def test_choose_nothing_then_file(self):
        self.call("file", self.raw)
        key = self.first()["id"]
        self.call("files", {"id": key, "wanted": []})
        self.assertTrue(wait(lambda: self.first()["label"] == "Файлы не выбраны"))
        self.assertEqual(self.first()["progress"], 0)
        self.call("files", {"id": key, "wanted": [0]})
        self.assertTrue(wait(lambda: self.first()["size"] == len(self.payload)))
        self.fetch()

    def test_phone(self):
        self.assertFalse(self.call("phone")[1]["on"])
        info = self.call("phone", {"on": True})[1]
        base, token = info["url"].split("/#")
        page = urllib.request.urlopen(base + "/").read().decode()
        self.assertNotIn(token, page)
        self.assertIn("__TOKEN__", page)

        def ask(path, tok):
            r = urllib.request.Request(f"{base}/api/{path}", headers={"X-Token": tok})
            try:
                return urllib.request.urlopen(r).status
            except urllib.error.HTTPError as e:
                e.close()
                return e.code
        self.assertEqual([ask("status", token), ask("status", "x"), ask("status", "tok"),
                          ask("phone", token)], [200, 403, 403, 404])
        for path in ("quit", "open"):  # только с компьютера
            r = urllib.request.Request(f"{base}/api/{path}", b'{"id": "x"}', {"X-Token": token})
            with self.assertRaises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(r)
            self.assertEqual(e.exception.code, 404)
            e.exception.close()
        self.assertFalse(self.quit.is_set())
        self.call("phone", {"on": False})
        with self.assertRaises(urllib.error.URLError):
            ask("status", token)


class Diagnose(unittest.TestCase):
    base = dict(error="", paused=False, progress=.1, state="downloading", size=100, done=10,
                free=10**9, age=99, down=1000, limit=0, peers=20, seeds=10, availability=10)

    def test_reasons(self):
        for change, word in [({}, "медленно"), ({"down": 10**7}, ""), ({"limit": 1000}, "лимит"),
                             ({"peers": 0, "seeds": 0}, "Нет подключений"), ({"seeds": 1}, "Мало сидов"),
                             ({"free": 5}, "места"), ({"paused": True}, "")]:
            got = app.diagnose({**self.base, **change})
            self.assertTrue(word in got if word else got == "", (change, got))


if __name__ == "__main__":
    unittest.main()
