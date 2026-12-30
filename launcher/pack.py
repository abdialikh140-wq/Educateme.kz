"""Собирает MyGames.zip для Windows: Python уже внутри, ставить ничего не нужно."""
import io
import json
import shutil
import subprocess
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NUGET = "https://api.nuget.org/v3-flatcontainer/python"
SKIP = ("Lib/test/", "Lib/idlelib/", "Lib/tkinter/", "Lib/ensurepip/", "Lib/site-packages/",
        "include/", "libs/", "Scripts/")
LIBS = ["pywebview==6.2.1", "pythonnet==3.0.5", "clr_loader", "cffi", "pycparser", "bottle",
        "typing_extensions", "proxy_tools"]


def run(*cmd):
    subprocess.run([str(c) for c in cmd], check=True)


def tool(name):
    return shutil.which(f"x86_64-w64-mingw32-{name}") or shutil.which(name)


def get(url):
    with urllib.request.urlopen(url, timeout=90) as r:
        return r.read()


out = Path(sys.argv[1] if len(sys.argv) > 1 else "dist")
root = out / "MyGames"
if root.exists():
    shutil.rmtree(root)
version = [v for v in json.loads(get(f"{NUGET}/index.json"))["versions"]
           if v.startswith("3.13.") and "-" not in v][-1]
with zipfile.ZipFile(io.BytesIO(get(f"{NUGET}/{version}/python.{version}.nupkg"))) as z:
    for i in z.infolist():
        name = i.filename.removeprefix("tools/")
        if name != i.filename and not i.is_dir() and not name.startswith(SKIP):
            p = root / "python" / name
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_bytes(z.read(i))
(root / "app").mkdir()
for f in ("app.py", "system.py", "window.py", "index.html", "icon.ico"):
    shutil.copy(HERE / f, root / "app" / f)

# Библиотеки окна. proxy_tools выложен только исходником, поэтому сначала собираем его.
wheels, site = out / "wheels", root / "python/Lib/site-packages"
pip = [sys.executable, "-m", "pip", "-q", "--disable-pip-version-check"]
run(*pip, "wheel", "proxy_tools", "--no-deps", "-w", wheels)
run(*pip, "install", "--target", site, "--no-deps", "--platform", "win_amd64", "--python-version",
    "3.13", "--only-binary=:all:", "--find-links", wheels, *LIBS)
shutil.rmtree(site / "bin", ignore_errors=True)

# MyGames.exe со значком
(out / "icon.rc").write_text('1 ICON "icon.ico"\n')
run(tool("windres"), "-I", HERE, out / "icon.rc", "-O", "coff", "-o", out / "icon.res")
run(tool("gcc"), "-municode", "-mwindows", "-O2", "-s", "-static", "-finput-charset=UTF-8",
    HERE / "MyGames.c", out / "icon.res", "-o", root / "MyGames.exe")
print(shutil.make_archive(str(out / "MyGames"), "zip", out, "MyGames"))
