"""Окно приложения. Если показать его нельзя, программа откроется в браузере."""
import ctypes
import os
import sys
import threading
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
TITLE = "Мои игры"


def available():
    """Окну нужен WebView2. В Windows 11 он есть всегда, в Windows 10 почти всегда."""
    if sys.platform != "win32":
        return False
    import winreg
    key = r"Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"
    for root, path in ((winreg.HKEY_LOCAL_MACHINE, "SOFTWARE\\WOW6432Node\\" + key),
                       (winreg.HKEY_CURRENT_USER, "SOFTWARE\\" + key)):
        try:
            with winreg.OpenKey(root, path) as k:
                if winreg.QueryValueEx(k, "pv")[0] not in ("", "0.0.0.0"):
                    return True
        except OSError:
            pass
    return False


def unblock_own_libraries():
    """.NET не загружает библиотеки с отметкой «из интернета». Снимаем её только со своих."""
    for dll in (HERE.parent / "python/Lib/site-packages").rglob("*.dll"):
        try:
            os.remove(f"{dll}:Zone.Identifier")
        except OSError:
            pass


class AppWindow:
    def __init__(self, url, busy):
        unblock_own_libraries()
        import webview
        self.webview, self.busy = webview, busy
        self.waiting = False
        self.w = webview.create_window(TITLE, url, width=1180, height=760, min_size=(480, 420),
                                       background_color="#15171c")
        self.w.events.closing += self.on_closing

    def on_closing(self):
        """Пока игра запущена, прячемся, а не выходим: иначе время не досчитается."""
        if not self.busy():
            return True
        if not self.waiting:
            self.waiting = True
            threading.Thread(target=self._finish_later, daemon=True).start()
        return False

    def _finish_later(self):
        self.w.hide()
        while self.waiting and self.busy():
            time.sleep(0.5)
        if self.waiting:
            self.w.destroy()

    def show(self):
        self.waiting = False
        self.w.show()
        self.w.restore()

    def close(self):
        self.w.destroy()

    def pick(self):
        got = self.w.create_file_dialog(self.webview.FileDialog.OPEN,
                                        file_types=("Игры (*.exe;*.zip)",))
        return got[0] if got else ""

    def run(self, check=None):
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("MyGames.Library")
        self.webview.start(self._check if check else None, (check,), gui="edgechromium",
                           icon=str(HERE / "icon.ico"))

    def _check(self, report):
        """Самопроверка для сборки: окно открылось и страница в нём работает."""
        text = "timeout"
        for _ in range(60):
            time.sleep(0.5)
            try:
                if self.w.evaluate_js("typeof S==='object' && !document.getElementById('empty').hidden"):
                    seen = ctypes.windll.user32.FindWindowW(None, TITLE)
                    text = f"ok {self.webview.renderer} window={bool(seen)}"
                    break
            except Exception as e:
                text = repr(e)
        Path(report).write_text(text, "utf-8")
        self.close()
