"""Отделение голоса от фона прямо на компьютере (бесплатно): нейросеть MDX-Net (UVR-MDX-NET-Inst_HQ_3).

Из звука ролика получаем фон без голоса — звуки игры, музыку — чтобы положить поверх него новую озвучку.
Модель (~67 МБ) скачивается один раз в data/models при первом использовании."""
import os
import ssl
import subprocess
import urllib.request

import numpy as np

from .utils import log, check_cancel

MODEL_URL = ("https://github.com/TRvlvr/model_repo/releases/download/all_public_uvr_models/"
             "UVR-MDX-NET-Inst_HQ_3.onnx")
MODEL_NAME = "UVR-MDX-NET-Inst_HQ_3.onnx"
MODEL_SIZE = 66759214
SR = 44100
N_FFT, HOP, DIM_F, DIM_T = 6144, 1024, 3072, 256
COMPENSATE = 1.022


def _ssl_ctx():
    try:
        import certifi
        return ssl.create_default_context(cafile=certifi.where())
    except Exception:
        return ssl.create_default_context()


def model_path(models_dir):
    os.makedirs(models_dir, exist_ok=True)
    p = os.path.join(models_dir, MODEL_NAME)
    if os.path.isfile(p) and os.path.getsize(p) == MODEL_SIZE:
        return p
    log("Скачиваю нейросеть для отделения голоса от фона (67 МБ, один раз)…")
    tmp = p + ".part"
    req = urllib.request.Request(MODEL_URL, headers={"User-Agent": "ContentFarm"})
    with urllib.request.urlopen(req, timeout=60, context=_ssl_ctx()) as r, open(tmp, "wb") as fh:
        total = int(r.headers.get("Content-Length") or MODEL_SIZE)
        got, last = 0, -1
        while True:
            check_cancel()
            buf = r.read(1 << 20)
            if not buf:
                break
            fh.write(buf)
            got += len(buf)
            pct = int(got * 100 / max(1, total))
            if pct // 10 != last:
                last = pct // 10
                log(f"Нейросеть: скачано {pct}%")
    if os.path.getsize(tmp) != MODEL_SIZE:
        os.remove(tmp)
        raise RuntimeError("Нейросеть для отделения голоса скачалась не полностью — попробуй ещё раз")
    os.replace(tmp, p)
    return p


def _load(path):
    """Звук ролика → float32 [2, n] 44.1 кГц стерео."""
    out = subprocess.run(["ffmpeg", "-v", "error", "-i", path, "-vn", "-ac", "2", "-ar", str(SR),
                          "-f", "f32le", "-"], capture_output=True, check=True,
                         creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0)).stdout
    return np.frombuffer(out, dtype=np.float32).reshape(-1, 2).T.copy()


_WIN = None


def _stft(x):
    """x [C, L] → комплексный спектр [C, N_FFT//2+1, frames] (как torch.stft center=True, reflect)."""
    global _WIN
    if _WIN is None:
        _WIN = np.hanning(N_FFT + 1)[:-1].astype(np.float32)   # периодическое окно Ханна
    pad = N_FFT // 2
    x = np.pad(x, ((0, 0), (pad, pad)), mode="reflect")
    frames = 1 + (x.shape[1] - N_FFT) // HOP
    idx = np.arange(N_FFT)[None, :] + HOP * np.arange(frames)[:, None]
    fr = x[:, idx] * _WIN                                        # [C, frames, N_FFT]
    return np.fft.rfft(fr, axis=-1).transpose(0, 2, 1)           # [C, F, frames]


def _istft(spec, length):
    """spec [C, F, frames] → [C, length]."""
    fr = np.fft.irfft(spec.transpose(0, 2, 1), n=N_FFT, axis=-1) * _WIN   # [C, frames, N_FFT]
    c, frames, _ = fr.shape
    total = N_FFT + HOP * (frames - 1)
    out = np.zeros((c, total), dtype=np.float32)
    norm = np.zeros(total, dtype=np.float32)
    w2 = _WIN ** 2
    for i in range(frames):
        out[:, i * HOP:i * HOP + N_FFT] += fr[:, i]
        norm[i * HOP:i * HOP + N_FFT] += w2
    out /= np.maximum(norm, 1e-8)
    pad = N_FFT // 2
    return out[:, pad:pad + length]


def background(src, out_wav, models_dir, on_progress=None):
    """Фон без голоса из звука ролика src → out_wav (WAV 44.1 кГц стерео). Возвращает out_wav."""
    import onnxruntime as ort
    mp = model_path(models_dir)
    mix = _load(src)
    n = mix.shape[1]
    if n == 0:
        raise RuntimeError("В видео нет звука")
    opts = ort.SessionOptions()
    opts.log_severity_level = 3
    sess = ort.InferenceSession(mp, opts, providers=["CPUExecutionProvider"])
    chunk = HOP * (DIM_T - 1)
    trim = N_FFT // 2
    gen = chunk - 2 * trim
    pad = gen - n % gen
    mp_ = np.concatenate([np.zeros((2, trim), np.float32), mix, np.zeros((2, pad), np.float32),
                          np.zeros((2, trim), np.float32)], axis=1)
    parts = []
    steps = list(range(0, n + pad, gen))
    for k, i in enumerate(steps):
        check_cancel()
        wave = mp_[:, i:i + chunk]
        spec = _stft(wave)                                       # [2, 3073, 256]
        x = np.stack([spec[0].real, spec[0].imag, spec[1].real, spec[1].imag])[:, :DIM_F]
        y = sess.run(None, {"input": x[None].astype(np.float32)})[0][0]   # [4, 3072, 256]
        full = np.zeros((2, N_FFT // 2 + 1, DIM_T), dtype=np.complex64)
        full[0, :DIM_F] = y[0] + 1j * y[1]
        full[1, :DIM_F] = y[2] + 1j * y[3]
        w = _istft(full, chunk)
        parts.append(w[:, trim:trim + gen])
        if on_progress:
            on_progress((k + 1) / len(steps))
    inst = np.concatenate(parts, axis=1)[:, :n] * COMPENSATE
    inst = np.clip(inst, -1, 1)
    import wave
    with wave.open(out_wav, "wb") as wf:
        wf.setnchannels(2)
        wf.setsampwidth(2)
        wf.setframerate(SR)
        wf.writeframes((inst.T * 32767).astype("<i2").tobytes())
    return out_wav
