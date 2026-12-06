"""SongFinder core: download audio around a timestamp and identify it with Shazam.

The Shazam signature algorithm follows the open-source SongRec project
(reverse-engineered fingerprint format). Used for personal identification only.
"""
from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import zlib
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass

import numpy as np

from media import (SongFinderError, download_full, download_hls_section, format_headers,
                   aggregate, get_media_info, new_tempdir, parse_duration, parse_time, pick_format, plan_range,
                   plan_windows, shazam_request,
                   source_meta)

SAMPLE_RATE = 16000
SNIPPET_SECONDS = 12

# --------------------------------------------------------------------------
# Shazam signature
# --------------------------------------------------------------------------

HANNING = 0.5 - 0.5 * np.cos(2 * np.pi * np.arange(1, 2049) / 2049)
NEIGHBORS_49 = [-10, -7, -4, -3, 1, 2, 5, 8]
OTHER_OFFSETS = [-53, -45, 165, 172, 179, 186, 193, 200, 214, 221, 228, 235, 242, 249]


@dataclass
class Peak:
    fft_pass: int
    magnitude: int
    bin: int


class SignatureGenerator:
    def __init__(self):
        self.samples = np.zeros(2048, dtype=np.float64)
        self.samples_pos = 0
        self.fft_outputs = np.zeros((256, 1025))
        self.fft_pos = 0
        self.fft_written = 0
        self.spread = np.zeros((256, 1025))
        self.spread_pos = 0
        self.spread_written = 0
        self.bands: dict[int, list[Peak]] = {}
        self.number_samples = 0

    def feed(self, pcm: np.ndarray):
        """pcm: int16 mono 16 kHz"""
        pcm = pcm.astype(np.float64)
        n = len(pcm) - len(pcm) % 128
        for i in range(0, n, 128):
            self._fft(pcm[i:i + 128])
            self._spread()
            if self.spread_written >= 46:
                self._recognize()
        self.number_samples += n

    def _fft(self, chunk):
        p = self.samples_pos
        self.samples[p:p + 128] = chunk
        self.samples_pos = (p + 128) % 2048
        ordered = np.concatenate((self.samples[self.samples_pos:], self.samples[:self.samples_pos]))
        f = np.fft.rfft(ordered * HANNING)
        mag = (f.real ** 2 + f.imag ** 2) / (1 << 17)
        self.fft_outputs[self.fft_pos] = np.maximum(mag, 1e-10)
        self.fft_pos = (self.fft_pos + 1) % 256
        self.fft_written += 1

    def _spread(self):
        last = self.fft_outputs[(self.fft_pos - 1) % 256]
        s = last.copy()
        s[:1023] = np.maximum(np.maximum(last[:1023], last[1:1024]), last[2:1025])
        m = s
        for off in (1, 3, 6):
            idx = (self.spread_pos - off) % 256
            self.spread[idx] = np.maximum(self.spread[idx], m)
            m = self.spread[idx]
        self.spread[self.spread_pos] = s
        self.spread_pos = (self.spread_pos + 1) % 256
        self.spread_written += 1

    def _recognize(self):
        f46 = self.fft_outputs[(self.fft_pos - 46) % 256]
        f49 = self.spread[(self.spread_pos - 49) % 256]
        bins = np.arange(10, 1015)
        v = f46[10:1015]
        cand = (v >= 1 / 64) & (v >= f49[9:1014])
        nmax = np.zeros(1005)
        for o in NEIGHBORS_49:
            nmax = np.maximum(nmax, f49[10 + o:1015 + o])
        cand &= v > nmax
        if not cand.any():
            return
        omax = nmax.copy()
        for o in OTHER_OFFSETS:
            omax = np.maximum(omax, self.spread[(self.spread_pos + o) % 256][9:1014])
        cand &= v > omax
        fft_number = self.spread_written - 46
        for b in bins[cand]:
            mag = np.log(max(1 / 64, f46[b])) * 1477.3 + 6144
            before = np.log(max(1 / 64, f46[b - 1])) * 1477.3 + 6144
            after = np.log(max(1 / 64, f46[b + 1])) * 1477.3 + 6144
            var1 = mag * 2 - before - after
            if var1 <= 0:
                continue
            var2 = (after - before) * 32 / var1
            corrected = b * 64 + var2
            hz = corrected * (16000 / 2 / 1024 / 64)
            if hz < 250:
                continue
            elif hz < 520:
                band = 0
            elif hz < 1450:
                band = 1
            elif hz < 3500:
                band = 2
            elif hz <= 5500:
                band = 3
            else:
                continue
            self.bands.setdefault(band, []).append(Peak(fft_number, int(mag), int(corrected)))

    def encode(self) -> bytes:
        contents = bytearray()
        for band in sorted(self.bands):
            peaks = bytearray()
            last = 0
            for p in self.bands[band]:
                if p.fft_pass - last >= 255:
                    peaks += b"\xff" + p.fft_pass.to_bytes(4, "little")
                    last = p.fft_pass
                peaks.append(p.fft_pass - last)
                peaks += p.magnitude.to_bytes(2, "little") + p.bin.to_bytes(2, "little")
                last = p.fft_pass
            contents += (0x60030040 + band).to_bytes(4, "little")
            contents += len(peaks).to_bytes(4, "little")
            contents += peaks + b"\x00" * (-len(peaks) % 4)
        size = len(contents) + 8

        def header(crc):
            fields = [0xCAFE2580, crc, size, 0x94119C00, 0, 0, 0, 3 << 27, 0, 0,
                      int(self.number_samples + SAMPLE_RATE * 0.24), (15 << 19) + 0x40000]
            return b"".join(x.to_bytes(4, "little") for x in fields)

        body = (0x40000000).to_bytes(4, "little") + size.to_bytes(4, "little") + bytes(contents)
        crc = zlib.crc32(header(0)[8:] + body) & 0xFFFFFFFF
        return header(crc) + body


def make_signature(pcm: np.ndarray) -> tuple[str, int]:
    g = SignatureGenerator()
    g.feed(pcm)
    uri = "data:audio/vnd.shazam.sig;base64," + base64.b64encode(g.encode()).decode()
    return uri, int(g.number_samples / SAMPLE_RATE * 1000)


def shazam_lookup(pcm: np.ndarray, lang: str = "de") -> dict | None:
    uri, samplems = make_signature(pcm)
    return shazam_request(uri, samplems, lang)


def resource_dir() -> str:
    return getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__)))


def find_ffmpeg() -> str:
    exe = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    bundled = os.path.join(resource_dir(), exe)
    if os.path.exists(bundled):
        return bundled
    found = shutil.which("ffmpeg")
    if found:
        return found
    raise SongFinderError("no_ffmpeg")


def _popen_kwargs():
    if os.name == "nt":
        return {"creationflags": 0x08000000}  # CREATE_NO_WINDOW
    return {}


def decode_pcm(source: str, start: float, duration: float, headers: dict | None = None) -> np.ndarray:
    cmd = [find_ffmpeg(), "-nostdin", "-loglevel", "error"]
    if headers:
        cmd += ["-headers", "".join(f"{k}: {v}\r\n" for k, v in headers.items())]
    if start > 0:
        cmd += ["-ss", f"{start:.2f}"]
    cmd += ["-i", source, "-t", str(duration), "-vn", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", "-"]
    p = subprocess.run(cmd, capture_output=True, timeout=180, **_popen_kwargs())
    return np.frombuffer(p.stdout, dtype=np.int16)


def fetch_snippet(url: str, start: float, duration: float = SNIPPET_SECONDS, progress=None):
    """Return (pcm, source_meta). Local files are supported too."""
    if os.path.exists(url):
        return decode_pcm(url, start, duration), {"title": os.path.basename(url)}
    if not re.match(r"https?://", url.strip(), re.I):
        if "." in url and " " not in url.strip():
            url = "https://" + url.strip()
        else:
            raise SongFinderError("bad_url", url)

    if progress:
        progress("info")
    info = get_media_info(url)
    meta = source_meta(info)
    dur = info.get("duration")
    if dur and start >= dur:
        raise SongFinderError("time_past_end", str(int(dur)))
    fmt = pick_format(info)
    headers = format_headers(info, fmt)
    if progress:
        progress("audio")
    pcm = np.zeros(0, dtype=np.int16)
    tmp = new_tempdir()
    try:
        try:
            if "m3u8" in (fmt.get("protocol") or ""):
                path, off = download_hls_section(fmt["url"], start, duration, headers, tmp)
                pcm = decode_pcm(path, off, duration)
            elif fmt.get("url"):
                pcm = decode_pcm(fmt["url"], start, duration, headers)
        except SongFinderError as e:
            if e.code in ("time_past_end", "drm"):
                raise
        except Exception:  # noqa: BLE001
            pass
        if len(pcm) < SAMPLE_RATE * 3:
            # fallback: let yt-dlp fetch the whole file, then cut locally
            path = download_full(info.get("webpage_url") or url, tmp, find_ffmpeg())
            pcm = decode_pcm(path, start, duration)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    if len(pcm) < SAMPLE_RATE * 3:
        raise SongFinderError("no_audio")
    return pcm, meta


def normalize(pcm: np.ndarray) -> np.ndarray:
    """Bring quiet audio up to a normal level (the fingerprint uses absolute thresholds)."""
    x = pcm.astype(np.float64)
    rms = float(np.sqrt(np.mean(x * x))) if len(x) else 0.0
    if rms < 1:
        return pcm
    gain = min(5200.0 / rms, 20.0)
    if 0.8 < gain < 1.25:
        return pcm
    peak = float(np.max(np.abs(x)))
    gain = min(gain, 32000.0 / peak) if gain > 1 else gain
    return np.clip(x * gain, -32768, 32767).astype(np.int16)


def recognize(url: str, time_str="0", lang="de", progress=None, duration=None) -> dict:
    """Scan `duration` seconds starting at `time_str` (default: media.DEFAULT_RANGE)."""
    start = parse_time(time_str)
    end = start + parse_duration(duration) if duration not in (None, "") else None
    start, end = plan_range(start, end)
    pcm, meta = fetch_snippet(url, start, end - start, progress=progress)
    length = len(pcm) / SAMPLE_RATE
    windows = plan_windows(length)
    if progress:
        progress(f"recognize:0/{len(windows)}")
    done = [0]
    errors = []
    lock = threading.Lock()

    def one(w):
        off, dur = w
        seg = normalize(pcm[int(off * SAMPLE_RATE):int((off + dur) * SAMPLE_RATE)])
        song = None
        try:
            song = shazam_lookup(seg, lang)
        except Exception as e:  # noqa: BLE001
            errors.append(e)
        with lock:
            done[0] += 1
            if progress:
                progress(f"recognize:{done[0]}/{len(windows)}")
        return off, dur, song

    with ThreadPoolExecutor(max_workers=3) as ex:
        results = list(ex.map(one, windows))
    if errors and len(errors) == len(windows):
        raise SongFinderError("shazam_failed", str(errors[0]))
    res = aggregate(start, length, results)
    res.update(source=meta, time=start, end=round(start + length, 1))
    return res


if __name__ == "__main__":
    if len(sys.argv) < 2:
        print("usage: songfinder.py URL [ZEITSTELLE] [SEKUNDEN]")
        sys.exit(1)
    try:
        res = recognize(sys.argv[1], sys.argv[2] if len(sys.argv) > 2 else "0",
                        progress=lambda s: print("..", s, file=sys.stderr),
                        duration=sys.argv[3] if len(sys.argv) > 3 else None)
        print(json.dumps(res, ensure_ascii=False, indent=2))
    except SongFinderError as e:
        print("Fehler:", e.code, e.detail[:300])
        sys.exit(2)
