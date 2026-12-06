"""Media helpers shared by the PC app and the Android app (no numpy/ffmpeg needed)."""
from __future__ import annotations

import json
import os
import random
import re
import time
import uuid
import shutil
import tempfile
import urllib.parse
import urllib.request


class SongFinderError(Exception):
    def __init__(self, code: str, detail: str = ""):
        super().__init__(f"{code}: {detail}")
        self.code = code
        self.detail = detail


def parse_time(s) -> float:
    if s is None or str(s).strip() == "":
        return 0.0
    s = str(s).strip().replace(",", ".")
    parts = s.split(":")
    if len(parts) > 3 or not all(re.fullmatch(r"\d+(\.\d+)?", p) for p in parts):
        raise SongFinderError("bad_time", s)
    total = 0.0
    for p in parts:
        total = total * 60 + float(p)
    return total


def ydl_opts(extra=None):
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "format": "bestaudio[protocol^=http]/bestaudio/best[protocol^=http]/best",
        "socket_timeout": 20,
        "retries": 3,
    }
    runtimes = {}
    for name in ("deno", "node", "bun"):
        if shutil.which(name):
            runtimes[name] = {}
    if runtimes:
        opts["js_runtimes"] = runtimes
    if extra:
        opts.update(extra)
    return opts


def friendly_error(e: Exception) -> SongFinderError:
    if isinstance(e, SongFinderError):
        return e
    msg = str(e)
    low = msg.lower()
    if "drm" in low:
        return SongFinderError("drm", msg)
    if "private" in low or "sign in" in low or "log in" in low or "login" in low:
        return SongFinderError("private", msg)
    if "unsupported url" in low or "is not a valid url" in low:
        return SongFinderError("unsupported", msg)
    if "requested format is not available" in low or "only images are available" in low:
        return SongFinderError("no_formats", msg)
    if "429" in low or "too many" in low:
        return SongFinderError("rate_limited", msg)
    if "404" in low or "not found" in low or "unavailable" in low or "removed" in low:
        return SongFinderError("not_found", msg)
    if any(k in low for k in ("timed out", "getaddrinfo", "network", "urlopen", "name resolution",
                              "connection", "unreachable")):
        return SongFinderError("network", msg)
    return SongFinderError("download_failed", msg)


def get_media_info(url: str) -> dict:
    import yt_dlp
    try:
        with yt_dlp.YoutubeDL(ydl_opts()) as ydl:
            info = ydl.extract_info(url, download=False)
    except Exception as e:  # noqa: BLE001
        raise friendly_error(e)
    if info.get("_type") == "playlist":
        entries = [e for e in (info.get("entries") or []) if e]
        if not entries:
            raise SongFinderError("not_found", "empty playlist")
        info = entries[0]
    return info


def pick_format(info: dict) -> dict:
    fmts = info.get("requested_formats") or [info]
    return next((f for f in fmts if f.get("acodec") not in (None, "none")), fmts[0])


def format_headers(info: dict, fmt: dict) -> dict:
    headers = dict(fmt.get("http_headers") or info.get("http_headers") or {})
    cookies = fmt.get("cookies")
    if cookies:
        pairs = re.findall(r'(?:^|;\s*|,\s*)([^=;,\s]+)="?([^";]*)"?', cookies)
        skip = {"domain", "path", "expires", "max-age", "secure", "httponly", "samesite"}
        headers["Cookie"] = "; ".join(f"{k}={v}" for k, v in pairs if k.lower() not in skip)
    return headers


def source_meta(info: dict) -> dict:
    return {"title": info.get("title"), "duration": info.get("duration"),
            "uploader": info.get("uploader") or info.get("channel"),
            "thumbnail": info.get("thumbnail"), "webpage_url": info.get("webpage_url")}


# ---------------------------------------------------------------- scan range

WINDOW = 12.0          # seconds per Shazam query
DEFAULT_RANGE = 20.0   # scanned when no end time is given (3 overlapping windows)
MAX_RANGE = 900.0      # 15 minutes
MAX_WINDOWS = 45


def parse_duration(s) -> float:
    try:
        d = float(str(s).strip().replace(",", "."))
    except ValueError:
        raise SongFinderError("bad_duration", str(s))
    if d <= 0:
        raise SongFinderError("bad_duration", str(s))
    return d


def plan_range(start: float, end: float | None) -> tuple[float, float]:
    if end is None:
        end = start + DEFAULT_RANGE
    if end <= start:
        raise SongFinderError("bad_range", f"{start}-{end}")
    if end - start < 3:
        end = start + 3
    if end - start > MAX_RANGE:
        raise SongFinderError("range_too_long", str(int(MAX_RANGE)))
    return start, end


def plan_windows(length: float) -> list[tuple[float, float]]:
    """Overlapping windows (offset, duration) covering a range of `length` seconds."""
    if length <= WINDOW + 0.5:
        return [(0.0, length)]
    if length <= 45:
        step = 4.0
    elif length <= 120:
        step = 6.0
    else:
        step = max(WINDOW * 0.75, (length - WINDOW) / (MAX_WINDOWS - 1))
    offs = []
    o = 0.0
    while o + WINDOW <= length + 0.01:
        offs.append(round(o, 2))
        o += step
    if offs[-1] + WINDOW < length - 2:
        offs.append(round(length - WINDOW, 2))
    return [(x, WINDOW) for x in offs]


def song_key(song: dict) -> str:
    return (song.get("key") or f"{song.get('title')}|{song.get('artist')}").lower()


def aggregate(range_start: float, length: float, results: list) -> dict:
    """results: [(offset, duration, song|None), ...] -> overall result with voting."""
    groups: dict[str, dict] = {}
    for off, dur, song in results:
        if not song:
            continue
        g = groups.setdefault(song_key(song), {"song": song, "votes": 0, "from": off, "to": off + dur})
        g["votes"] += 1
        g["from"] = min(g["from"], off)
        g["to"] = max(g["to"], off + dur)
    ordered = sorted(groups.values(), key=lambda g: g["from"])
    best_votes = max((g["votes"] for g in ordered), default=0)
    songs = []
    for g in ordered:
        item = dict(g["song"])
        item.update(votes=g["votes"], start=round(range_start + g["from"], 1),
                    end=round(range_start + min(g["to"], length), 1),
                    uncertain=bool(g["votes"] == 1 and best_votes >= 3))
        songs.append(item)
    primary = max(songs, key=lambda x: (x["votes"], -x["start"])) if songs else None
    return {"found": primary is not None, "song": primary, "songs": songs,
            "windows": len(results), "matched": sum(1 for r in results if r[2])}


# ---------------------------------------------------------------- Shazam

USER_AGENTS = [
    "Dalvik/2.1.0 (Linux; U; Android 13; Pixel 7 Build/TQ3A.230805.001)",
    "Dalvik/2.1.0 (Linux; U; Android 14; SM-S918B Build/UP1A.231005.007)",
    "Dalvik/2.1.0 (Linux; U; Android 12; M2101K6G Build/SKQ1.210908.001)",
]


def shazam_request(uri: str, samplems: int, lang: str = "de") -> dict | None:
    """uri: data:audio/vnd.shazam.sig;base64,...  Returns parsed song or None."""
    now = int(time.time() * 1000)
    body = json.dumps({
        "geolocation": {"altitude": 300, "latitude": 45, "longitude": 2},
        "signature": {"samplems": samplems, "timestamp": now, "uri": uri},
        "timestamp": now,
        "timezone": "Europe/Berlin",
    }).encode()
    loc = "de/DE" if lang == "de" else "en/US"
    url = (f"https://amp.shazam.com/discovery/v5/{loc}/android/-/tag/"
           f"{str(uuid.uuid4()).upper()}/{uuid.uuid4()}"
           "?sync=true&webv3=true&sampling=true&connected=&shazamapiversion=v3&sharehub=true&video=v3")
    req = urllib.request.Request(url, data=body, method="POST", headers={
        "User-Agent": random.choice(USER_AGENTS),
        "Content-Type": "application/json",
        "Content-Language": "de_DE" if lang == "de" else "en_US",
    })
    with urllib.request.urlopen(req, timeout=20) as r:
        data = json.loads(r.read().decode())
    track = data.get("track")
    if not track:
        return None
    song = parse_track(track)
    try:
        enrich(song, track, lang)
    except Exception:  # noqa: BLE001
        pass
    return song


def parse_track(t: dict) -> dict:
    meta = {}
    for sec in t.get("sections", []):
        for m in sec.get("metadata", []) or []:
            meta[m.get("title", "").lower()] = m.get("text")
    album = meta.get("album")
    year = meta.get("released") or meta.get("veröffentlicht") or meta.get("veröffentlichung")
    if year:
        found = re.search(r"(19|20)\d\d", year)
        year = found.group(0) if found else year
    label = meta.get("label")
    images = t.get("images", {})
    apple = None
    for opt in (t.get("hub", {}) or {}).get("options", []) or []:
        for a in opt.get("actions", []) or []:
            if a.get("uri", "").startswith("https://music.apple.com"):
                apple = a["uri"]
    return {
        "title": t.get("title"),
        "artist": t.get("subtitle"),
        "album": album,
        "year": year,
        "label": label,
        "genre": (t.get("genres") or {}).get("primary"),
        "cover": images.get("coverarthq") or images.get("coverart"),
        "shazam_url": t.get("url"),
        "apple_music": apple,
        "isrc": t.get("isrc"),
        "key": str(t.get("key") or ""),
    }


# --------------------------------------------------------------------------
# Audio download
# --------------------------------------------------------------------------


def _itunes(path: str) -> list:
    data = json.loads(_get("https://itunes.apple.com/" + path, {"User-Agent": "Mozilla/5.0"}, 10))
    return data.get("results", [])


def enrich(song: dict, track: dict, lang: str):
    """Fill album/year/genre from the iTunes API when Shazam doesn't provide them."""
    if song.get("album") and song.get("year") and song.get("genre"):
        return
    country = "DE" if lang == "de" else "US"
    res = []
    apple_id = None
    for a in (track.get("hub") or {}).get("actions", []) or []:
        if a.get("id") and "apple" in (a.get("type", "") + a.get("name", "")).lower():
            apple_id = a["id"]
    if apple_id:
        res = [r for r in _itunes(f"lookup?id={apple_id}&country={country}") if r.get("kind") == "song"]
    if not res and song.get("title") and song.get("artist"):
        q = urllib.parse.quote(f"{song['artist']} {song['title']}")
        cands = _itunes(f"search?term={q}&entity=song&limit=10&country={country}")
        t = song["title"].lower()
        art = song["artist"].lower().split(" feat")[0].split(",")[0].split(" & ")[0].strip()
        cands = [r for r in cands if r.get("trackName", "").lower().startswith(t[:20])
                 and art in r.get("artistName", "").lower()]
        cands.sort(key=lambda r: r.get("releaseDate", "9999"))
        res = cands[:1]
    if not res:
        return
    r = res[0]
    song["album"] = song.get("album") or r.get("collectionName")
    if not song.get("year") and r.get("releaseDate"):
        song["year"] = r["releaseDate"][:4]
    song["genre"] = song.get("genre") or r.get("primaryGenreName")
    song["apple_music"] = song.get("apple_music") or r.get("trackViewUrl")


# ---------------------------------------------------------------- HTTP / HLS

def _get(url: str, headers: dict, timeout=30) -> bytes:
    req = urllib.request.Request(url, headers=headers or {"User-Agent": "Mozilla/5.0"})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return r.read()


def _parse_attrs(s: str) -> dict:
    return {k: v.strip('"') for k, v in re.findall(r'([A-Z0-9-]+)=("[^"]*"|[^,]*)', s)}


def download_hls_section(m3u8_url: str, start: float, duration: float, headers: dict,
                         out_dir: str) -> tuple[str, float]:
    """Download just the HLS segments covering [start, start+duration].

    Returns (file_path, offset_seconds_within_file)."""
    text = _get(m3u8_url, headers).decode("utf-8", "replace")
    if "#EXT-X-STREAM-INF" in text:  # master playlist -> pick lowest audio-capable variant
        lines = text.splitlines()
        variants = []
        for i, line in enumerate(lines):
            if line.startswith("#EXT-X-STREAM-INF"):
                bw = int(_parse_attrs(line.split(":", 1)[1]).get("BANDWIDTH", "0") or 0)
                for nxt in lines[i + 1:]:
                    if nxt and not nxt.startswith("#"):
                        variants.append((bw, urllib.parse.urljoin(m3u8_url, nxt.strip())))
                        break
        if not variants:
            raise SongFinderError("download_failed", "empty master playlist")
        variants.sort()
        m3u8_url = variants[len(variants) // 2][1] if len(variants) > 2 else variants[0][1]
        text = _get(m3u8_url, headers).decode("utf-8", "replace")

    if "#EXT-X-KEY" in text and "METHOD=NONE" not in text:
        raise SongFinderError("drm", "encrypted HLS")

    init_url = None
    segs = []  # (start, dur, url)
    t = 0.0
    pending = None
    for line in text.splitlines():
        line = line.strip()
        if line.startswith("#EXT-X-MAP"):
            init_url = urllib.parse.urljoin(m3u8_url, _parse_attrs(line.split(":", 1)[1])["URI"])
        elif line.startswith("#EXTINF"):
            pending = float(line.split(":", 1)[1].split(",")[0])
        elif line and not line.startswith("#") and pending is not None:
            segs.append((t, pending, urllib.parse.urljoin(m3u8_url, line)))
            t += pending
            pending = None
    if not segs:
        raise SongFinderError("download_failed", "empty playlist")
    if start >= t:
        raise SongFinderError("time_past_end", str(int(t)))

    chosen = [s for s in segs if s[0] + s[1] > start and s[0] < start + duration]
    first = chosen[0][0]
    ext = os.path.splitext(urllib.parse.urlparse(chosen[0][2]).path)[1] or ".ts"
    if init_url and ext in (".m4s", ".ts", ""):
        ext = ".mp4"
    path = os.path.join(out_dir, "section" + ext)
    with open(path, "wb") as f:
        if init_url:
            f.write(_get(init_url, headers))
        for _, _, u in chosen:
            f.write(_get(u, headers))
    return path, start - first


def download_full(url: str, out_dir: str, ffmpeg: str | None = None) -> str:
    import yt_dlp
    extra = {"outtmpl": os.path.join(out_dir, "full.%(ext)s")}
    if ffmpeg:
        extra["ffmpeg_location"] = ffmpeg
    else:
        # no ffmpeg (Android): pick a single file that needs no merging
        extra["format"] = "bestaudio[protocol^=http]/bestaudio/best[acodec!=none][vcodec!=none]/best"
    try:
        with yt_dlp.YoutubeDL(ydl_opts(extra)) as ydl:
            ydl.download([url])
    except Exception as e:  # noqa: BLE001
        raise friendly_error(e)
    files = [os.path.join(out_dir, f) for f in os.listdir(out_dir) if f.startswith("full.")
             and not f.endswith(".part")]
    if not files:
        raise SongFinderError("download_failed", "no file")
    return files[0]


def new_tempdir() -> str:
    return tempfile.mkdtemp(prefix="songfinder_")
