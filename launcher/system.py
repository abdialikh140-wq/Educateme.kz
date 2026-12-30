"""Всё, что зависит от операционной системы: выбор файла и запуск игры."""
import ctypes
import os
import subprocess
import sys
from pathlib import Path

WINDOWS = sys.platform == "win32"


class PopenGame:
    def __init__(self, exe):
        self.p = subprocess.Popen([str(exe)], cwd=str(Path(exe).parent))

    def ended(self, seconds):
        try:
            self.p.wait(seconds)
            return True
        except subprocess.TimeoutExpired:
            return False


if WINDOWS:
    from ctypes import wintypes as w

    class ExecInfo(ctypes.Structure):
        _fields_ = [("cbSize", w.DWORD), ("fMask", w.ULONG), ("hwnd", w.HWND),
                    ("lpVerb", w.LPCWSTR), ("lpFile", w.LPCWSTR), ("lpParameters", w.LPCWSTR),
                    ("lpDirectory", w.LPCWSTR), ("nShow", ctypes.c_int), ("hInstApp", w.HINSTANCE),
                    ("lpIDList", ctypes.c_void_p), ("lpClass", w.LPCWSTR), ("hkeyClass", w.HKEY),
                    ("dwHotKey", w.DWORD), ("hIcon", w.HANDLE), ("hProcess", w.HANDLE)]

    class OpenName(ctypes.Structure):
        _fields_ = [("lStructSize", w.DWORD), ("hwndOwner", w.HWND), ("hInstance", w.HINSTANCE),
                    ("lpstrFilter", ctypes.c_void_p), ("lpstrCustomFilter", ctypes.c_void_p),
                    ("nMaxCustFilter", w.DWORD), ("nFilterIndex", w.DWORD),
                    ("lpstrFile", ctypes.c_void_p), ("nMaxFile", w.DWORD),
                    ("lpstrFileTitle", ctypes.c_void_p), ("nMaxFileTitle", w.DWORD),
                    ("lpstrInitialDir", w.LPCWSTR), ("lpstrTitle", w.LPCWSTR), ("Flags", w.DWORD),
                    ("nFileOffset", w.WORD), ("nFileExtension", w.WORD), ("lpstrDefExt", w.LPCWSTR),
                    ("lCustData", w.LPARAM), ("lpfnHook", ctypes.c_void_p),
                    ("lpTemplateName", w.LPCWSTR), ("pvReserved", ctypes.c_void_p),
                    ("dwReserved", w.DWORD), ("FlagsEx", w.DWORD)]

    shell32 = ctypes.WinDLL("shell32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.WaitForSingleObject.argtypes = [w.HANDLE, w.DWORD]
    kernel32.CloseHandle.argtypes = [w.HANDLE]

    class ShellGame:
        """Запуск как двойным кликом: Windows сама покажет свои предупреждения."""

        def __init__(self, exe):
            i = ExecInfo(cbSize=ctypes.sizeof(ExecInfo), fMask=0x40 | 0x100,
                         lpFile=str(exe), lpDirectory=str(Path(exe).parent), nShow=1)
            ctypes.windll.ole32.CoInitializeEx(None, 2)
            if not shell32.ShellExecuteExW(ctypes.byref(i)):
                code = ctypes.get_last_error()
                raise ValueError("Запуск отменён" if code == 1223
                                 else "Windows не смогла запустить игру: " + ctypes.FormatError(code))
            self.h = i.hProcess

        def ended(self, seconds):
            if not self.h:
                return True
            if kernel32.WaitForSingleObject(self.h, int(seconds * 1000)) == 0x102:
                return False
            kernel32.CloseHandle(self.h)
            self.h = None
            return True


def launch(exe):
    return ShellGame(exe) if WINDOWS else PopenGame(exe)


def pick_file():
    """Обычное окно выбора файла. Возвращает путь или пустую строку."""
    if not WINDOWS:
        raise ValueError("Окно выбора есть только в Windows. Вставь путь к файлу.")
    ctypes.windll.ole32.CoInitializeEx(None, 2)
    user32 = ctypes.windll.user32
    user32.GetForegroundWindow.restype = w.HWND
    kinds = ctypes.create_unicode_buffer("Игры (*.exe, *.zip)\0*.exe;*.zip\0\0")
    buf = ctypes.create_unicode_buffer(32768)
    o = OpenName(lStructSize=ctypes.sizeof(OpenName), hwndOwner=user32.GetForegroundWindow(),
                 lpstrFilter=ctypes.addressof(kinds), nFilterIndex=1,
                 lpstrFile=ctypes.addressof(buf), nMaxFile=len(buf),
                 lpstrTitle="Выбери игру", Flags=0x80000 | 0x1000 | 0x8 | 0x4)
    return buf.value if ctypes.windll.comdlg32.GetOpenFileNameW(ctypes.byref(o)) else ""


def open_folder(path):
    if not Path(path).is_dir():
        raise ValueError("Папка не найдена")
    if WINDOWS:
        os.startfile(path)
    else:
        subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(path)])


def copy_download_mark(source, target):
    """Переносит отметку «скачано из интернета», чтобы её видела защита Windows."""
    if WINDOWS:
        try:
            with open(f"{source}:Zone.Identifier", "rb") as f:
                mark = f.read()
            with open(f"{target}:Zone.Identifier", "wb") as f:
                f.write(mark)
        except OSError:
            pass
