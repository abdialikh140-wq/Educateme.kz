"""Простой торрент-клиент: движок libtorrent, интерфейс в браузере."""
import argparse
import json
import os
import secrets
import shutil
import socket
import subprocess
import sys
import threading
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

import libtorrent as lt
import segno

HERE = Path(__file__).resolve().parent
MAX_BODY = 20 * 1024 * 1024
SLOW = 200 * 1024  # ниже этой скорости (байт/с) объясняем причину
STATES = {
    "checking_files": "Проверка файлов",
    "checking_resume_data": "Проверка файлов",
    "downloading_metadata": "Получаю описание",
    "downloading": "Загрузка",
    "finished": "Готово",
    "seeding": "Раздача",
}


def diagnose(t):
    """Объясняет простыми словами, почему торрент качается медленно."""
    if t["error"]:
        return "Ошибка: " + t["error"]
    if t["paused"] or t["progress"] >= 1 or t["state"].startswith("checking"):
        return ""
    if t["size"] and t["free"] < t["size"] - t["done"]:
        return "Не хватает места на диске."
    if t["age"] < 30:
        return "Ищу участников, подожди полминуты."
    if t["state"] == "downloading_metadata":
        return "Описание торрента ещё не получено: пока не нашлось, у кого его взять."
    if t["down"] >= SLOW:
        return ""
    if t["limit"] and t["down"] >= t["limit"] * 0.8:
        return "Скорость упёрлась в твой лимит загрузки."
    if t["peers"] == 0:
        return "Нет подключений: раздача мёртвая, либо мешает брандмауэр или провайдер."
    if t["seeds"] == 0 and 0 <= t["availability"] < 1:
        return "Ни у кого из подключённых нет полной копии: загрузка может не закончиться."
    if t["seeds"] < 3:
        return "Мало сидов: скорость зависит от них, а не от твоего интернета."
    return "Сиды есть, но отдают медленно: они заняты или провайдер замедляет торренты."


class Client:
    def __init__(self, downloads, data, listen="0.0.0.0:6881,[::]:6881", local_only=False):
        self.downloads, self.data = Path(downloads), Path(data)
        self.downloads.mkdir(parents=True, exist_ok=True)
        self.data.mkdir(parents=True, exist_ok=True)
        self.lock = threading.RLock()
        self.added = {}
        self.choosing = set()  # ждут, пока человек выберет файлы
        self.pending = 0
        net = not local_only
        self.ses = lt.session({
            "listen_interfaces": listen,
            "enable_dht": net, "enable_lsd": net, "enable_upnp": net, "enable_natpmp": net,
            "connections_limit": 500,
            "alert_mask": lt.alert.category_t.storage_notification
            | lt.alert.category_t.error_notification,
        })
        self.settings_file = self.data / "settings.json"
        try:
            saved = json.loads(self.settings_file.read_text("utf-8"))
            self.set_limits(saved["down"], saved["up"])
        except (OSError, ValueError, KeyError, TypeError):
            pass
        for f in self.data.glob("*.resume"):
            try:
                self._add(lt.read_resume_data(f.read_bytes()), restored=True)
            except (RuntimeError, OSError) as e:
                print(f"Не удалось восстановить {f.name}: {e}")

    @staticmethod
    def key(h):
        return str(h.info_hash())

    def _add(self, p, restored=False):
        if not restored:
            p.save_path = str(self.downloads)
        p.flags &= ~lt.torrent_flags.auto_managed
        if not restored:
            p.flags &= ~lt.torrent_flags.paused
            p.flags |= lt.torrent_flags.default_dont_download
        p.flags |= lt.torrent_flags.duplicate_is_error
        with self.lock:
            h = self.ses.add_torrent(p)
            self.added[self.key(h)] = time.time()
            if not restored:
                self.choosing.add(self.key(h))
                self._start_single(h)
                self._request_save(h)
        return self.key(h)

    def _start_single(self, h):
        """Если файл один, выбирать нечего: сразу качаем."""
        info = h.torrent_file()
        if info is not None and len(self.files(self.key(h))) == 1:
            self.choose_files(self.key(h), range(info.files().num_files()))

    def add_magnet(self, uri):
        uri = uri.strip()
        if not uri.lower().startswith("magnet:?"):
            raise ValueError("Это не magnet-ссылка: она начинается с magnet:?")
        return self._add(lt.parse_magnet_uri(uri))

    def add_file(self, raw):
        info = lt.bdecode(raw)
        if not isinstance(info, dict):
            raise ValueError("Это не торрент-файл")
        p = lt.add_torrent_params()
        p.ti = lt.torrent_info(info)
        # torrent_info не всегда передаёт трекеры при добавлении
        p.trackers = [t.url for t in p.ti.trackers()]
        return self._add(p)

    def find(self, key):
        for h in self.ses.get_torrents():
            if self.key(h) == key:
                return h
        raise KeyError("Торрент не найден")

    def action(self, key, name, delete_files=False):
        with self.lock:
            h = self.find(key)
            if name == "pause":
                h.pause()
            elif name == "resume":
                h.clear_error()
                h.resume()
                self.added[key] = time.time()
            elif name == "recheck":
                h.force_recheck()
            elif name == "remove":
                self.ses.remove_torrent(h, lt.session.delete_files if delete_files else 0)
                self.added.pop(key, None)
                self.choosing.discard(key)
                (self.data / f"{key}.resume").unlink(missing_ok=True)
                return
            else:
                raise ValueError("Неизвестное действие")
            self._request_save(h)

    def files(self, key):
        with self.lock:
            h = self.find(key)
            info = h.torrent_file()
            if info is None:
                return []
            fs, done, prio = info.files(), h.file_progress(), h.get_file_priorities()
            return [{"index": i, "path": fs.file_path(i).replace("\\", "/"),
                     "size": fs.file_size(i), "done": done[i], "wanted": prio[i] > 0}
                    for i in range(fs.num_files())
                    if not fs.file_flags(i) & lt.file_flags_t.flag_pad_file]

    def choose_files(self, key, wanted):
        wanted = {int(i) for i in wanted}
        with self.lock:
            h = self.find(key)
            info = h.torrent_file()
            if info is None:
                raise ValueError("Список файлов ещё не получен")
            old = h.get_file_priorities()
            h.prioritize_files([(old[i] or 4) if i in wanted else 0
                                for i in range(info.files().num_files())])
            self.choosing.discard(key)
            self._request_save(h)

    def open_folder(self, key):
        with self.lock:
            h = self.find(key)
            path, info = Path(h.status().save_path), h.torrent_file()
            if info is not None:
                own = path / Path(info.files().file_path(0)).parts[0]
                path = own if own.is_dir() else path
        if not path.is_dir():
            raise ValueError("Папки ещё нет")
        if sys.platform == "win32":
            os.startfile(path)
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])

    def set_limits(self, down, up):
        down, up = (min(max(0, int(x)), 2**31 - 1) for x in (down, up))
        self.ses.apply_settings({"download_rate_limit": down, "upload_rate_limit": up})
        self.settings_file.write_text(json.dumps({"down": down, "up": up}), "utf-8")

    def status(self):
        s = self.ses.get_settings()
        limit = s["download_rate_limit"]
        free = shutil.disk_usage(self.downloads).free
        out = []
        with self.lock:
            for h in self.ses.get_torrents():
                st, key = h.status(), self.key(h)
                left = st.total_wanted - st.total_wanted_done
                t = {
                    "id": key, "name": st.name or "Новый торрент", "state": str(st.state),
                    "paused": bool(st.flags & lt.torrent_flags.paused),
                    "progress": st.progress, "size": st.total_wanted,
                    "done": st.total_wanted_done,
                    "down": st.download_payload_rate, "up": st.upload_payload_rate,
                    "uploaded": st.all_time_upload,
                    "seeds": st.num_seeds, "peers": st.num_peers,
                    "availability": st.distributed_copies,
                    "error": st.errc.message() if st.errc.value() else "",
                    "age": time.time() - self.added.get(key, 0),
                    "limit": limit, "free": free,
                }
                t["eta"] = left / t["down"] if t["down"] > 1024 and left else None
                t["label"] = ("Ошибка" if t["error"] else "Пауза" if t["paused"]
                              else STATES.get(t["state"], t["state"]))
                if st.has_metadata and not t["size"] and not t["error"]:
                    t["progress"], t["label"] = 0, "Файлы не выбраны"
                t["choose"] = st.has_metadata and key in self.choosing
                if t["choose"]:
                    t["label"] = "Выбери файлы"
                t["why"] = diagnose(t) if t["size"] or not st.has_metadata else ""
                out.append(t)
        out.sort(key=lambda t: t["name"].lower())
        return {"torrents": out, "limits": {"down": limit, "up": s["upload_rate_limit"]},
                "folder": str(self.downloads), "free": free}

    def _request_save(self, h):
        h.save_resume_data(lt.torrent_handle.save_info_dict)
        self.pending += 1

    def save_all(self):
        with self.lock:
            for h in self.ses.get_torrents():
                self._request_save(h)

    def pump(self):
        """Записывает на диск готовые данные для продолжения загрузок."""
        with self.lock:
            for a in self.ses.pop_alerts():
                if isinstance(a, lt.save_resume_data_alert):
                    self.pending -= 1
                    key = self.key(a.handle) if a.handle.is_valid() else None
                    if key in self.added:
                        tmp = self.data / f"{key}.tmp"
                        tmp.write_bytes(lt.write_resume_data_buf(a.params))
                        tmp.replace(self.data / f"{key}.resume")
                elif isinstance(a, lt.save_resume_data_failed_alert):
                    self.pending -= 1
            for h in self.ses.get_torrents():
                if self.key(h) in self.choosing:
                    self._start_single(h)

    def run(self, stop):
        last = time.time()
        while not stop.wait(0.5):
            try:
                self.pump()
                if time.time() - last > 30:
                    self.save_all()
                    last = time.time()
            except OSError as e:
                print(f"Не удалось сохранить состояние: {e}")

    def close(self):
        self.pump()
        self.save_all()
        end = time.time() + 5
        while self.pending > 0 and time.time() < end:
            time.sleep(0.05)
            self.pump()


def lan_ip():
    """Адрес компьютера в домашней сети. Пакеты при этом не отправляются."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.connect(("10.255.255.255", 1))
            ip = s.getsockname()[0]
        except OSError:
            ip = "127.0.0.1"
    if ip.startswith("127."):
        raise ValueError("Компьютер не подключён к домашней сети")
    return ip


class Phone:
    """Доступ с телефона: выключен, пока его не включат на компьютере."""

    def __init__(self, client, port=8766, find_ip=lan_ip):
        self.client, self.port, self.find_ip = client, port, find_ip
        self.lock = threading.Lock()
        self.server, self.url = None, ""

    def info(self):
        qr = segno.make(self.url).svg_data_uri(scale=5, border=3, light="#fff") if self.url else ""
        return {"on": bool(self.url), "url": self.url, "qr": qr}

    def set(self, on):
        with self.lock:
            if on and not self.server:
                ip, token = self.find_ip(), secrets.token_urlsafe(16)
                try:
                    self.server = make_server(self.client, self.port, token, ip)
                except OSError:
                    raise ValueError(f"Порт {self.port} занят другой программой") from None
                threading.Thread(target=self.server.serve_forever, daemon=True).start()
                # Ключ стоит после #, поэтому браузер не шлёт его в адресе запроса.
                self.url = f"http://{ip}:{self.server.server_port}/#{token}"
            elif not on and self.server:
                self.server.shutdown()
                self.server.server_close()
                self.server, self.url = None, ""
            return self.info()


class Server(ThreadingHTTPServer):
    daemon_threads = True
    # В Windows этот флаг разрешил бы двум копиям занять один порт.
    allow_reuse_address = sys.platform != "win32"


def make_server(client, port, token, ip="127.0.0.1", phone=None, on_quit=None):
    page = (HERE / "index.html").read_text("utf-8")
    if phone:  # страница для телефона ключа не содержит
        page = page.replace("__TOKEN__", token)

    class Handler(BaseHTTPRequestHandler):
        timeout = 30

        def log_message(self, *a):
            pass

        def reply(self, code, body, kind="application/json"):
            if not isinstance(body, bytes):
                body = json.dumps(body, ensure_ascii=False).encode()
            self.send_response(code)
            self.send_header("Content-Type", kind + "; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Frame-Options", "DENY")
            self.end_headers()
            self.wfile.write(body)

        def allowed(self, need_token=True):
            # Чужие сайты не должны управлять клиентом через браузер.
            p = self.server.server_port
            if self.headers.get("Host") not in {f"{ip}:{p}"} | ({f"localhost:{p}"} if phone else set()):
                return False
            return not need_token or secrets.compare_digest(
                self.headers.get("X-Token", "").encode(), token.encode())

        def do_GET(self):
            url = urlsplit(self.path)
            if url.path == "/" and self.allowed(False):
                self.reply(200, page.encode(), "text/html")
            elif not self.allowed():
                self.reply(403, {"error": "Нет доступа"})
            elif url.path == "/api/status":
                self.reply(200, client.status())
            elif url.path == "/api/files":
                try:
                    key = parse_qs(url.query).get("id", [""])[0]
                    self.reply(200, {"files": client.files(key)})
                except (KeyError, RuntimeError):
                    self.reply(404, {"error": "Торрент не найден"})
            elif url.path == "/api/phone" and phone:
                self.reply(200, phone.info())
            else:
                self.reply(404, {"error": "Не найдено"})

        def do_POST(self):
            if not self.allowed():
                return self.reply(403, {"error": "Нет доступа"})
            try:
                n = int(self.headers.get("Content-Length", 0))
                if not 0 <= n <= MAX_BODY:
                    return self.reply(413, {"error": "Файл слишком большой"})
                raw = self.rfile.read(n)
                if self.path == "/api/file":
                    client.add_file(raw)
                else:
                    d = json.loads(raw)
                    if self.path == "/api/magnet":
                        client.add_magnet(d["uri"])
                    elif self.path == "/api/action":
                        client.action(d["id"], d["action"], d.get("delete_files") is True)
                    elif self.path == "/api/files":
                        client.choose_files(d["id"], d["wanted"])
                    elif self.path == "/api/open" and phone:
                        client.open_folder(d["id"])
                    elif self.path == "/api/quit" and on_quit:
                        self.reply(200, {"ok": True})
                        return on_quit()
                    elif self.path == "/api/phone" and phone:
                        return self.reply(200, phone.set(d["on"] is True))
                    elif self.path == "/api/limits":
                        client.set_limits(d["down"], d["up"])
                    else:
                        return self.reply(404, {"error": "Не найдено"})
                self.reply(200, {"ok": True})
            except (RuntimeError, ValueError, KeyError, TypeError, OSError) as e:
                text = str(e)
                if "already" in text or "duplicate" in text:
                    text = "Этот торрент уже добавлен"
                self.reply(400, {"error": text})

    return Server((ip, port), Handler)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--downloads", default=Path.home() / "Downloads" / "Torrents")
    ap.add_argument("--data", default=Path.home() / ".my-torrent")
    ap.add_argument("--port", type=int, default=8765)
    ap.add_argument("--no-browser", action="store_true")
    a = ap.parse_args()
    if sys.stdout is None:  # .exe без консоли: сообщения пишем в файл
        Path(a.data).mkdir(parents=True, exist_ok=True)
        sys.stdout = sys.stderr = open(Path(a.data) / "log.txt", "w", encoding="utf-8", buffering=1)
    else:
        sys.stdout.reconfigure(errors="replace")
    with socket.socket() as s:  # вторая копия испортила бы файлы первой
        s.settimeout(1)
        if s.connect_ex(("127.0.0.1", a.port)) == 0:
            print("Программа уже запущена.")
            if not a.no_browser:
                webbrowser.open(f"http://127.0.0.1:{a.port}/")
            return
    client = Client(a.downloads, a.data)
    phone = Phone(client)
    server = make_server(client, a.port, secrets.token_urlsafe(24), phone=phone,
                         on_quit=lambda: threading.Thread(target=server.shutdown).start())
    stop = threading.Event()
    threading.Thread(target=client.run, args=(stop,), daemon=True).start()
    url = f"http://127.0.0.1:{server.server_port}/"
    print(f"Открой {url}\nВыход: кнопка на странице или Ctrl+C")
    if not a.no_browser:
        webbrowser.open(url)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("Сохраняю...")
    finally:
        stop.set()
        phone.set(False)
        client.close()


if __name__ == "__main__":
    main()
