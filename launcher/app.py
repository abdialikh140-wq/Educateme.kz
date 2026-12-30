"""Моя библиотека игр: добавляешь .exe или .zip, запускаешь одной кнопкой."""
import argparse
import json
import re
import secrets
import shutil
import socket
import stat
import sys
import threading
import time
import traceback
import urllib.request
import webbrowser
import zipfile
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import system
import window

HERE = Path(__file__).resolve().parent
MAX_BODY = 10 * 1024 * 1024
TMP = ".installing-"
NOT_A_GAME = re.compile(
    r"unins|setup|install|redist|dxweb|directx|dotnet|crash|report|helper|update|prereq", re.I)


def image_type(raw):
    if raw.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if raw.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if raw[:4] == b"RIFF" and raw[8:12] == b"WEBP":
        return "image/webp"
    raise ValueError("Обложка должна быть картинкой PNG, JPG или WebP")


def find_exes(folder):
    """Файлы .exe в папке: сначала самые похожие на саму игру."""
    found = [p for p in Path(folder).rglob("*") if p.suffix.lower() == ".exe" and p.is_file()]
    found.sort(key=lambda p: (bool(NOT_A_GAME.search(p.name)), -p.stat().st_size))
    return found[:50]


class Library:
    def __init__(self, data, games):
        self.data, self.folder = Path(data), Path(games).resolve()
        self.covers = self.data / "covers"
        self.covers.mkdir(parents=True, exist_ok=True)
        self.folder.mkdir(parents=True, exist_ok=True)
        for old in self.folder.glob(TMP + "*"):  # остатки прерванной распаковки
            shutil.rmtree(old, ignore_errors=True)
        self.lock = threading.RLock()
        self.file = self.data / "library.json"
        self.jobs, self.running = {}, {}
        self.games = {}
        if self.file.exists():
            self.games = json.loads(self.file.read_text("utf-8"))

    def save(self):
        tmp = self.file.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.games, ensure_ascii=False, indent=1), "utf-8")
        tmp.replace(self.file)

    def add(self, path):
        path = Path(path.strip().strip('"'))
        if not path.is_absolute() or not path.is_file():
            raise ValueError("Файл не найден. Нужен полный путь, например C:\\Games\\game.exe")
        kind = path.suffix.lower()
        if kind == ".exe":
            return self._new(path.stem, path, path.parent, False)
        if kind == ".zip":
            return self._install(path)
        if kind in (".rar", ".7z"):
            raise ValueError("Такой архив пока не открываю. Распакуй его и выбери .exe игры")
        raise ValueError("Нужен файл .exe или .zip")

    def _new(self, name, exe, folder, managed):
        with self.lock:
            if exe and any(g["exe"] == str(exe) for g in self.games.values()):
                raise ValueError("Эта игра уже есть в библиотеке")
            key = secrets.token_hex(8)
            self.games[key] = {"name": name.replace("_", " ").strip() or "Игра", "exe": str(exe),
                               "dir": str(folder), "managed": managed, "played": 0, "last": 0,
                               "added": time.time(), "cover": 0}
            self.save()
            return key

    def _install(self, archive):
        job = {"name": archive.stem, "done": 0, "total": 1, "error": ""}
        key = secrets.token_hex(8)
        with self.lock:
            self.jobs[key] = job
        threading.Thread(target=self._unpack, args=(archive, job, key), daemon=True).start()
        return key

    def _unpack(self, archive, job, key):
        tmp = self.folder / (TMP + key)
        try:
            tmp.mkdir()
            with zipfile.ZipFile(archive) as z:
                items = z.infolist()
                job["total"] = sum(i.file_size for i in items) or 1
                if job["total"] > shutil.disk_usage(self.folder).free:
                    raise ValueError("Не хватает места на диске")
                for i in items:
                    target = (tmp / i.filename.replace("\\", "/")).resolve()
                    if not target.is_relative_to(tmp) or stat.S_ISLNK(i.external_attr >> 16):
                        raise ValueError("В архиве подозрительные пути, распаковка остановлена")
                    if i.is_dir():
                        target.mkdir(parents=True, exist_ok=True)
                        continue
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with z.open(i) as src, open(target, "wb") as dst:
                        while chunk := src.read(1 << 20):
                            dst.write(chunk)
                            job["done"] += len(chunk)
                    if target.suffix.lower() == ".exe":
                        system.copy_download_mark(archive, target)
            if not find_exes(tmp):
                raise ValueError("В архиве нет ни одного .exe")
            base = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "", archive.stem).strip(" .") or "Игра"
            final, n = self.folder / base, 2
            while final.exists():
                final, n = self.folder / f"{base} ({n})", n + 1
            tmp.rename(final)
            self._new(archive.stem, find_exes(final)[0], final, True)
            with self.lock:
                del self.jobs[key]
        except Exception as e:  # любая ошибка должна дойти до страницы
            shutil.rmtree(tmp, ignore_errors=True)
            text = str(e)
            if isinstance(e, zipfile.BadZipFile):
                text = "Архив повреждён"
            elif "password" in text or "encrypted" in text:
                text = "Архив с паролем. Распакуй его сам и выбери .exe"
            job["error"] = text or type(e).__name__

    def get(self, key):
        if key not in self.games:
            raise ValueError("Игра не найдена")
        return self.games[key]

    def play(self, key):
        with self.lock:
            g = self.get(key)
            if key in self.running:
                raise ValueError("Игра уже запущена")
            if not Path(g["exe"]).is_file():
                raise ValueError("Файл игры не найден: его удалили или перенесли")
            self.running[key] = None
        try:
            game = system.launch(g["exe"])
        except (OSError, ValueError):
            with self.lock:
                del self.running[key]
            raise
        with self.lock:
            g["last"] = time.time()
            self.save()
        threading.Thread(target=self._watch, args=(key, g, game), daemon=True).start()

    def _watch(self, key, g, game):
        start, ended = time.monotonic(), False
        while not ended:
            ended = game.ended(20)
            now = time.monotonic()
            with self.lock:
                g["played"] += now - start
                start = now
                if ended:
                    del self.running[key]
                self.save()

    def edit(self, key, name=None, exe=None):
        with self.lock:
            g = self.get(key)
            if name is not None:
                name = str(name).strip()[:100]
                if not name:
                    raise ValueError("Название не может быть пустым")
                g["name"] = name
            if exe is not None:
                if exe not in self.exes(key):
                    raise ValueError("Этого файла нет в папке игры")
                g["exe"] = str(Path(g["dir"]) / exe)
            self.save()

    def exes(self, key):
        g = self.get(key)
        if not g["managed"]:
            return [Path(g["exe"]).name]
        return [str(p.relative_to(g["dir"])) for p in find_exes(g["dir"])]

    def set_cover(self, key, raw):
        image_type(raw)
        with self.lock:
            g = self.get(key)
            (self.covers / key).write_bytes(raw)
            g["cover"] = time.time_ns()
            self.save()

    def remove(self, key, files=False):
        with self.lock:
            if key in self.jobs:
                if not self.jobs[key]["error"]:
                    raise ValueError("Дождись конца распаковки")
                del self.jobs[key]
                return
            g = self.get(key)
            if key in self.running:
                raise ValueError("Сначала закрой игру")
            if files:
                # Удаляем только то, что сами распаковали в свою папку.
                if not g["managed"] or Path(g["dir"]).resolve().parent != self.folder:
                    raise ValueError("Файлы этой игры добавлены не через архив, удали их сам")
                if Path(g["dir"]).exists():
                    shutil.rmtree(g["dir"])
            del self.games[key]
            (self.covers / key).unlink(missing_ok=True)
            self.save()

    def status(self):
        with self.lock:
            return {"games": [{"id": k, **{f: g[f] for f in ("name", "managed", "played", "last",
                                                            "added", "cover", "dir")},
                               "running": k in self.running, "missing": not Path(g["exe"]).is_file()}
                              for k, g in self.games.items()],
                    "jobs": [{"id": k, **j} for k, j in self.jobs.items()]}


class Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = sys.platform != "win32"


def make_server(lib, port, token, on_quit, pick=None, on_show=None):
    page = (HERE / "index.html").read_text("utf-8").replace("__TOKEN__", token)
    page = page.replace("__APP__", "1" if pick else "")
    picking = threading.Lock()

    def pick_and_add():
        if not pick:
            raise ValueError("Вставь путь к файлу ниже")
        if not picking.acquire(blocking=False):
            raise ValueError("Окно выбора уже открыто, посмотри за программой")
        try:
            path = pick()
        finally:
            picking.release()
        if path:
            lib.add(path)

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="application/json; charset=utf-8"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            for k, v in {"Content-Type": kind, "Content-Length": len(body),
                         "Cache-Control": "no-store", "X-Frame-Options": "DENY",
                         "X-Content-Type-Options": "nosniff"}.items():
                self.send_header(k, str(v))
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, need_token=True):
            # Чужие сайты не должны запускать программы через браузер.
            p = self.server.server_port
            if self.headers.get("Host") not in (f"127.0.0.1:{p}", f"localhost:{p}"):
                return False
            return not need_token or secrets.compare_digest(
                self.headers.get("X-Token", "").encode(), token.encode())

        def do_GET(self):
            path = self.path.split("?")[0]
            if path == "/" and self.allowed(False):
                return self.reply(200, page.encode(), "text/html; charset=utf-8")
            if path.startswith("/cover/") and self.allowed(False):
                key = path[7:]
                if key in lib.games and lib.games[key]["cover"]:
                    raw = (lib.covers / key).read_bytes()
                    return self.reply(200, raw, image_type(raw))
                return self.reply(404, {"error": "Нет обложки"})
            if not self.allowed():
                return self.reply(403, {"error": "Нет доступа"})
            if path == "/api/status":
                return self.reply(200, lib.status())
            self.reply(404, {"error": "Не найдено"})

        def do_POST(self):
            if self.path == "/show" and self.allowed(False):  # программу запустили ещё раз
                if on_show:
                    on_show()
                return self.reply(200, {"window": bool(on_show)})
            if not self.allowed():
                return self.reply(403, {"error": "Нет доступа"})
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 <= n <= MAX_BODY:
                    return self.reply(413, {"error": "Картинка больше 10 МБ"})
                raw = self.rfile.read(n)
                if self.path.startswith("/api/cover/"):
                    lib.set_cover(self.path[11:], raw)
                    return self.reply(200, {"ok": True})
                d, out = json.loads(raw), {"ok": True}
                if self.path == "/api/pick":
                    pick_and_add()
                elif self.path == "/api/add":
                    lib.add(d["path"])
                elif self.path == "/api/play":
                    lib.play(d["id"])
                elif self.path == "/api/edit":
                    lib.edit(d["id"], d.get("name"), d.get("exe"))
                elif self.path == "/api/exes":
                    g = lib.get(d["id"])
                    out = {"exes": lib.exes(d["id"]), "now": str(Path(g["exe"]).relative_to(g["dir"]))}
                elif self.path == "/api/open":
                    system.open_folder(lib.get(d["id"])["dir"])
                elif self.path == "/api/remove":
                    lib.remove(d["id"], d.get("files") is True)
                elif self.path == "/api/quit":
                    self.reply(200, out)
                    return on_quit()
                else:
                    return self.reply(404, {"error": "Не найдено"})
                self.reply(200, out)
            except (ValueError, KeyError, TypeError, AttributeError, OSError) as e:
                self.reply(400, {"error": str(e)})

    return Server(("127.0.0.1", port), Handler)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", default=Path.home() / ".my-games")
    ap.add_argument("--games", default=Path.home() / "MyGames")
    ap.add_argument("--port", type=int, default=8770)
    ap.add_argument("--no-browser", action="store_true", help="без окна и браузера")
    ap.add_argument("--self-check", help="открыть окно, записать результат в файл и выйти")
    a = ap.parse_args()
    if sys.stdout is None:  # запуск без консоли: сообщения пишем в файл
        Path(a.data).mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(Path(a.data) / "log.txt", "a", encoding="utf-8", buffering=1)
    else:
        sys.stdout.reconfigure(errors="replace")
    url = f"http://127.0.0.1:{a.port}/"
    with socket.socket() as s:
        s.settimeout(1)
        busy = s.connect_ex(("127.0.0.1", a.port)) == 0
    if busy:
        print("Программа уже запущена.")
        with urllib.request.urlopen(url + "show", b"", timeout=5) as r:
            if not json.load(r)["window"] and not a.no_browser:
                webbrowser.open(url)
        return

    lib, win = Library(a.data, a.games), None
    if not a.no_browser and window.available():
        try:
            win = window.AppWindow(url, lambda: bool(lib.running))
        except Exception:  # без окна программа всё равно полезна
            traceback.print_exc()
    token = secrets.token_urlsafe(24)
    if win:
        server = make_server(lib, a.port, token, win.close, win.pick, win.show)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        win.run(a.self_check)
        return
    server = make_server(lib, a.port, token,
                         lambda: threading.Thread(target=server.shutdown).start())
    print(f"Открой {url}")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
