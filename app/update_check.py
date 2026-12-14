"""Проверка обновлений: в фоне спрашивает GitHub, есть ли релиз новее текущей версии.

Любая ошибка (нет интернета, GitHub недоступен, лимит запросов) молча игнорируется:
программа работает как обычно, просто без плашки «Доступна новая версия».
"""
import json
import re
import threading
import time
import urllib.request

from version import GITHUB_REPO, VERSION

LATEST_URL = f"https://api.github.com/repos/{GITHUB_REPO}/releases/latest"
RELEASES_PAGE = f"https://github.com/{GITHUB_REPO}/releases/latest"
TIMEOUT = 8  # секунд; проверка идёт в отдельном потоке и запуск не задерживает

# Результат проверки. Пустой словарь — обновлений нет или проверить не удалось.
update_info = {}


def parse_version(s):
    """'v1.2.3' → (1, 2, 3). Всё после первой не-цифровой части отбрасывается."""
    nums = []
    for part in str(s or "").strip().lstrip("vV").split("."):
        m = re.match(r"\d+", part)
        if not m:
            break
        nums.append(int(m.group()))
        if m.end() != len(part):
            break
    return tuple(nums)


def is_newer(remote, local=VERSION):
    a, b = parse_version(remote), parse_version(local)
    if not a:
        return False
    n = max(len(a), len(b))
    return a + (0,) * (n - len(a)) > b + (0,) * (n - len(b))


def _check():
    try:
        req = urllib.request.Request(LATEST_URL, headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"ContentFarm/{VERSION}",
        })
        with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
            data = json.loads(r.read().decode("utf-8"))
        tag = data.get("tag_name") or ""
        if data.get("draft") or data.get("prerelease") or not is_newer(tag):
            return
        url = data.get("html_url") or RELEASES_PAGE
        if not url.startswith("https://github.com/"):
            url = RELEASES_PAGE
        new = {"version": tag.lstrip("vV"), "url": url}
        for a in data.get("assets") or []:
            if a.get("name") == "ContentFarm.zip" and str(a.get("browser_download_url", "")).startswith("https://github.com/"):
                new["zip_url"] = a["browser_download_url"]
                new["zip_size"] = a.get("size")
                d = str(a.get("digest") or "")
                if d.startswith("sha256:"):
                    new["zip_sha256"] = d[7:]
        update_info.update(new)
        print(f"Доступна новая версия: {tag}")
    except Exception as e:  # без интернета и при любых сбоях — просто молчим
        print("Проверка обновлений не удалась:", repr(e))


def _loop():
    # при запуске и потом каждые 30 минут — чтобы увидеть обновление, даже если программа открыта весь день
    while True:
        _check()
        time.sleep(30 * 60)


def start():
    threading.Thread(target=_loop, daemon=True, name="update-check").start()
