import json
import os
import re
import subprocess
import sys
import threading
import time

_t0 = time.time()
_listeners = []
cancel_event = threading.Event()


class Cancelled(Exception):
    pass


def check_cancel():
    if cancel_event.is_set():
        raise Cancelled("Остановлено пользователем")


def add_log_listener(fn):
    _listeners.append(fn)


def remove_log_listener(fn):
    if fn in _listeners:
        _listeners.remove(fn)


def log(msg: str, progress: float | None = None):
    """msg — текст для пользователя; progress — 0..1 для текущего этапа (необязательно)."""
    line = f"[{time.time() - _t0:7.1f}s] {msg}"
    try:
        print(line, file=sys.stderr, flush=True)
    except Exception:
        pass
    for fn in list(_listeners):
        try:
            fn(msg, progress)
        except TypeError:
            fn(msg)
        except Exception:
            pass
    check_cancel()


def _no_window():
    return {"creationflags": 0x08000000} if os.name == "nt" else {}  # CREATE_NO_WINDOW


def run(cmd, **kw):
    kw.setdefault("check", True)
    return subprocess.run(cmd, **_no_window(), **kw)


def popen(cmd, **kw):
    p = subprocess.Popen(cmd, **_no_window(), **kw)
    _active.add(p)
    return p


_active = set()


def kill_all():
    """Добить все запущенные ffmpeg/yt-dlp (при закрытии окна)."""
    for p in list(_active):
        try:
            p.kill()
        except Exception:
            pass


def run_proc(cmd, timeout=None, cwd=None):
    """Запуск ffmpeg с ограничением по времени и реакцией на «Стоп». Возвращает stdout (bytes).
    Бросает TimeoutError, если процесс завис, и RuntimeError с текстом ошибки ffmpeg."""
    import time
    p = popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE, cwd=cwd)
    t0 = time.time()
    try:
        while True:
            try:
                out, err = p.communicate(timeout=1)
                break
            except subprocess.TimeoutExpired:
                if cancel_event.is_set():
                    p.kill()
                    p.communicate()
                    raise Cancelled("Остановлено пользователем")
                if timeout and time.time() - t0 > timeout:
                    p.kill()
                    p.communicate()
                    raise TimeoutError(f"процесс не ответил за {int(timeout)} с")
    finally:
        _active.discard(p)
    if p.returncode != 0:
        raise RuntimeError("ffmpeg: " + (err or b"").decode("utf-8", "replace")[-400:])
    return out


def python_exe() -> str:
    """Консольный python рядом с текущим (pythonw не годится для передачи данных через pipe)."""
    d = os.path.dirname(sys.executable)
    for n in ("python.exe", "python3", "python"):
        p = os.path.join(d, n)
        if os.path.isfile(p):
            return p
    return sys.executable


def install_ca():
    """Добавляет сертификаты certifi к системным: на некоторых Windows без этого Python не может
    проверить сертификат GitHub (CERTIFICATE_VERIFY_FAILED), хотя браузер открывает его нормально."""
    import ssl
    try:
        import certifi
    except ImportError:
        return
    base = ssl.create_default_context

    def ctx(*a, **k):
        c = base(*a, **k)
        try:
            c.load_verify_locations(certifi.where())
        except Exception:
            pass
        return c
    ssl._create_default_https_context = ctx


def is_remote(src) -> bool:
    return isinstance(src, str) and src.startswith(("http://", "https://"))


_HLS_CACHE = {}


def _fetch_text(url, headers=None):
    import urllib.request
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=30) as r:
        return r.read().decode("utf-8", "replace")


def hls_window(url, start, dur, headers=None):
    """HLS (Twitch, Kick…): вместо перемотки внутри потока собираем маленький плейлист только из
    нужных кусков. Возвращает (путь к локальному .m3u8, сдвиг внутри первого куска)."""
    import tempfile
    from urllib.parse import urljoin
    text = _HLS_CACHE.get(url)
    if text is None:
        text = _fetch_text(url, headers)
        url_base = url
        if "#EXT-X-STREAM-INF" in text:  # мастер-плейлист — берём первый вариант
            lines = text.splitlines()
            for i, ln in enumerate(lines):
                if ln.startswith("#EXT-X-STREAM-INF") and i + 1 < len(lines):
                    sub_url = urljoin(url, lines[i + 1].strip())
                    text = _fetch_text(sub_url, headers)
                    url_base = sub_url
                    break
        _HLS_CACHE[url] = text
        _HLS_CACHE[url + "#base"] = url_base
    base = _HLS_CACHE[url + "#base"]

    def absolute(u):
        u = urljoin(base, u.strip())
        return u.replace("-unmuted.", "-muted.")  # заглушённые Twitch куски

    header, segs, t, pending, pending_d = [], [], 0.0, [], 0.0
    for ln in text.splitlines():
        ln = ln.strip()
        if not ln:
            continue
        if ln.startswith("#EXT-X-MAP") or ln.startswith("#EXT-X-KEY"):
            import re
            ln = re.sub(r'URI="([^"]+)"', lambda m: f'URI="{absolute(m.group(1))}"', ln)
            (header if not segs else pending).append(ln)
        elif ln.startswith("#EXTINF"):
            d = float(ln.split(":", 1)[1].split(",")[0])
            pending.append(ln)
            pending_d = d
        elif ln.startswith("#EXT-X-ENDLIST") or ln.startswith("#EXT-X-PROGRAM-DATE-TIME") or ln.startswith("#EXT-X-DISCONTINUITY-SEQ"):
            continue
        elif ln.startswith("#"):
            if not segs and not pending:
                header.append(ln)
        else:
            segs.append((t, pending_d, pending + [absolute(ln)]))
            t += pending_d
            pending = []
    if not segs:
        raise RuntimeError("Пустой HLS-плейлист")
    end = start + dur
    chosen = [s for s in segs if s[0] + s[1] > start and s[0] < end]
    if not chosen:
        chosen = segs[-1:]
    first_t = chosen[0][0]
    hdr = [h for h in header if not h.startswith("#EXT-X-MEDIA-SEQUENCE") and not h.startswith("#EXT-X-PLAYLIST-TYPE")]
    out = ["#EXTM3U"] + [h for h in hdr if h != "#EXTM3U"] + ["#EXT-X-PLAYLIST-TYPE:VOD", "#EXT-X-MEDIA-SEQUENCE:0"]
    for _, _, lines in chosen:
        out += lines
    out.append("#EXT-X-ENDLIST")
    fd, path = tempfile.mkstemp(prefix="sc_", suffix=".m3u8")
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        f.write("\n".join(out) + "\n")
    return path, max(0.0, start - first_t)


def ff_input(src, start=None, headers=None, dur=None) -> list:
    """Аргументы ffmpeg для одного входа: локальный файл или ссылка (с переподключением и заголовками)."""
    args = []
    if is_remote(src) and ".m3u8" in src.split("?")[0] and start is not None and dur:
        local, offset = hls_window(src, start, dur, headers)
        # куски берёт вложенный http-клиент ffmpeg; CDN Twitch/Kick заголовков не требуют
        return ["-protocol_whitelist", "file,http,https,tcp,tls,crypto", "-ss", f"{offset:.2f}", "-i", local]
    if is_remote(src):
        args += ["-reconnect", "1", "-reconnect_on_network_error", "1", "-reconnect_delay_max", "5",
                 "-rw_timeout", "30000000"]
        if headers:
            args += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    if start is not None:
        args += ["-ss", f"{max(0.0, start):.2f}"]
    return args + ["-i", src]


def probe_duration(path: str) -> float:
    out = run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "json", path],
        capture_output=True,
    ).stdout.decode("utf-8", "replace")
    return float(json.loads(out)["format"]["duration"])


def fmt_ts(sec: float) -> str:
    sec = max(0, int(sec))
    return f"{sec // 3600:d}:{sec % 3600 // 60:02d}:{sec % 60:02d}"


def safe_name(s: str, maxlen: int = 60) -> str:
    s = re.sub(r"[^\w\s\-]", "", s, flags=re.UNICODE).strip()
    s = re.sub(r"\s+", "_", s)
    return s[:maxlen] or "clip"
