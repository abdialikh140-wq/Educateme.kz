"""Собирает MyGames.zip для Windows: Python уже внутри, ставить ничего не нужно."""
import io
import json
import shutil
import sys
import urllib.request
import zipfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
NUGET = "https://api.nuget.org/v3-flatcontainer/python"
SKIP = ("Lib/test/", "Lib/idlelib/", "Lib/tkinter/", "Lib/ensurepip/", "Lib/site-packages/",
        "include/", "libs/", "Scripts/")
BAT = '''@echo off
cd /d "%~dp0"
if not exist "python\\pythonw.exe" (
  echo Unpack the whole archive first, then run this file again.
  pause
  exit /b 1
)
start "" "python\\pythonw.exe" "app\\app.py" %*
'''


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
for f in ("app.py", "system.py", "index.html"):
    shutil.copy(HERE / f, root / "app" / f)
(root / "MyGames.bat").write_bytes(BAT.replace("\n", "\r\n").encode())
print(shutil.make_archive(str(out / "MyGames"), "zip", out, "MyGames"))
