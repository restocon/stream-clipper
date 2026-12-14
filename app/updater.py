"""Обновление в один клик: кнопка «Обновить» на плашке «Доступна новая версия».

1. Скачивает ContentFarm.zip из последнего релиза GitHub в папку _update рядом с программой
   и проверяет его контрольную сумму (sha256 из релиза).
2. Распаковывает и проверяет, что внутри целая программа.
3. Запускает маленький скрипт: он ждёт, пока программа закроется, копирует новые файлы поверх старых
   (папку data с настройками, ключами и моделями не трогает) и снова запускает Content Farm.exe.
Папка _update удаляется при следующем запуске."""
import hashlib
import os
import shutil
import subprocess
import threading
import time
import urllib.request
import zipfile

import update_check
from version import VERSION

status = {"state": "", "progress": None, "error": ""}   # state: "" | download | install | restart | error
_lock = threading.Lock()

APPLY_CMD = r"""@echo off
rem Wait for the old app to exit, copy the new version over it (except data), start it again
:wait
tasklist /FI "PID eq %CF_PID%" 2>nul | find "%CF_PID%" >nul
if not errorlevel 1 (
  ping -n 2 127.0.0.1 >nul
  goto wait
)
robocopy "%CF_SRC%" "%CF_DST%" /E /XD data _update /R:15 /W:1 /NFL /NDL /NJH /NJS /NP >nul
start "" "%CF_DST%\Content Farm.exe"
"""


def cleanup(root):
    """Удаляет остатки прошлого обновления (вызывается при запуске)."""
    d = os.path.join(root, "_update")
    if os.path.isdir(d):
        shutil.rmtree(d, ignore_errors=True)


def _set(**kw):
    with _lock:
        status.update(kw)


def _download(url, dest, size):
    req = urllib.request.Request(url, headers={"User-Agent": f"ContentFarm/{VERSION}"})
    h = hashlib.sha256()
    got = 0
    with urllib.request.urlopen(req, timeout=60) as r, open(dest, "wb") as fh:
        total = int(r.headers.get("Content-Length") or size or 0)
        while True:
            buf = r.read(1 << 20)
            if not buf:
                break
            fh.write(buf)
            h.update(buf)
            got += len(buf)
            if total:
                _set(progress=round(got / total, 3))
    return h.hexdigest(), got


def _run(root, on_exit):
    try:
        info = dict(update_check.update_info)
        url = info.get("zip_url")
        if not url:
            raise RuntimeError("В релизе не нашёлся архив ContentFarm.zip")
        work = os.path.join(root, "_update")
        shutil.rmtree(work, ignore_errors=True)
        os.makedirs(work, exist_ok=True)
        zpath = os.path.join(work, "ContentFarm.zip")
        _set(state="download", progress=0.0, error="")
        print(f"Обновление: скачиваю {info.get('version')}")
        digest, got = _download(url, zpath, info.get("zip_size"))
        want = (info.get("zip_sha256") or "").lower()
        if want and digest != want:
            raise RuntimeError("Архив скачался с ошибкой (не сошлась контрольная сумма) — попробуй ещё раз")
        _set(state="install", progress=None)
        new = os.path.join(work, "new")
        with zipfile.ZipFile(zpath) as z:
            z.extractall(new)
        src = new
        subs = [d for d in os.listdir(new) if os.path.isdir(os.path.join(new, d))]
        if len(subs) == 1 and not os.path.isfile(os.path.join(new, "Content Farm.exe")):
            src = os.path.join(new, subs[0])
        for need in ("Content Farm.exe", os.path.join("app", "main.py"), os.path.join("runtime", "pythonw.exe")):
            if not os.path.exists(os.path.join(src, need)):
                raise RuntimeError(f"В архиве обновления нет {need}")
        os.remove(zpath)
        script = os.path.join(work, "apply.cmd")
        with open(script, "w", encoding="ascii", newline="\r\n") as fh:
            fh.write(APPLY_CMD)
        env = dict(os.environ, CF_PID=str(os.getpid()), CF_SRC=src, CF_DST=root)
        flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        subprocess.Popen(["cmd", "/c", script], env=env, cwd=work, creationflags=flags, close_fds=True)
        _set(state="restart")
        print("Обновление: файлы готовы, перезапускаюсь")
        time.sleep(1.5)          # даём окну показать «Перезапускаюсь…»
        on_exit()
    except Exception as e:
        print("Обновление не удалось:", repr(e))
        _set(state="error", progress=None, error=str(e)[:300])


def start(root, on_exit):
    with _lock:
        if status["state"] in ("download", "install", "restart"):
            return False
        status.update(state="download", progress=0.0, error="")
    threading.Thread(target=_run, args=(root, on_exit), daemon=True, name="updater").start()
    return True
