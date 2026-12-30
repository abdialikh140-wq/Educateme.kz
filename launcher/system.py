"""Всё, что зависит от операционной системы: запуск игры и открытие папки."""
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
