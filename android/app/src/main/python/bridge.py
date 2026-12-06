"""Python side of the Android app: link resolving, downloads and the Shazam request."""
import json
import os
import shutil

import media

# Android has no ffmpeg: prefer formats MediaExtractor can read and seek directly.
ANDROID_FORMAT = ("bestaudio[ext=m4a][protocol^=http]/bestaudio[acodec^=mp4a][protocol^=http]/"
                  "bestaudio[protocol^=http]/best[acodec!=none][protocol^=http]/bestaudio/best")


def init(cache_dir):
    tmp = os.path.join(cache_dir, "work")
    shutil.rmtree(tmp, ignore_errors=True)
    os.makedirs(tmp, exist_ok=True)
    return "ok"


def _err(e):
    e = media.friendly_error(e)
    return json.dumps({"error": {"code": e.code, "detail": e.detail[:1000]}})


def parse_time(s):
    try:
        return json.dumps({"seconds": media.parse_time(s)})
    except Exception as e:  # noqa: BLE001
        return _err(e)


def plan(time_str, duration_str):
    """-> {start, end} of the scan range."""
    try:
        start = media.parse_time(time_str)
        end = start + media.parse_duration(duration_str) if str(duration_str).strip() else None
        start, end = media.plan_range(start, end)
        return json.dumps({"start": start, "end": end})
    except Exception as e:  # noqa: BLE001
        return _err(e)


def windows(length):
    return json.dumps({"windows": media.plan_windows(float(length))})


def aggregate(range_start, length, results_json):
    """results_json: [[offset, duration, song_or_null], ...]"""
    res = media.aggregate(float(range_start), float(length), [tuple(r) for r in json.loads(results_json)])
    return json.dumps(res)


def prepare(url, start, duration, work_dir):
    """Resolve a link. Returns where Kotlin can read the audio from."""
    try:
        url = url.strip()
        if not url.lower().startswith(("http://", "https://")):
            if "." in url and " " not in url:
                url = "https://" + url
            else:
                raise media.SongFinderError("bad_url", url)
        import yt_dlp
        opts = media.ydl_opts({"format": ANDROID_FORMAT})
        opts.pop("js_runtimes", None)
        try:
            with yt_dlp.YoutubeDL(opts) as ydl:
                info = ydl.extract_info(url, download=False)
        except Exception as e:  # noqa: BLE001
            raise media.friendly_error(e)
        if info.get("_type") == "playlist":
            entries = [x for x in (info.get("entries") or []) if x]
            if not entries:
                raise media.SongFinderError("not_found", "empty playlist")
            info = entries[0]
        meta = media.source_meta(info)
        dur = info.get("duration")
        if dur and start >= dur:
            raise media.SongFinderError("time_past_end", str(int(dur)))
        fmt = media.pick_format(info)
        headers = media.format_headers(info, fmt)
        out = {"meta": meta, "page": info.get("webpage_url") or url}
        if "m3u8" in (fmt.get("protocol") or ""):
            d = os.path.join(work_dir, "hls")
            shutil.rmtree(d, ignore_errors=True)
            os.makedirs(d)
            path, off = media.download_hls_section(fmt["url"], start, duration, headers, d)
            out.update(kind="file", path=path, offset=off)
        else:
            out.update(kind="url", url=fmt.get("url"), headers=headers, offset=start)
        return json.dumps(out)
    except Exception as e:  # noqa: BLE001
        return _err(e)


def download_full(page_url, work_dir):
    try:
        d = os.path.join(work_dir, "full")
        shutil.rmtree(d, ignore_errors=True)
        os.makedirs(d)
        import yt_dlp  # noqa: F401
        orig = media.ydl_opts

        def opts(extra=None):
            o = orig(extra)
            o.pop("js_runtimes", None)
            o["format"] = ANDROID_FORMAT
            return o
        media.ydl_opts = opts
        try:
            path = media.download_full(page_url, d, None)
        finally:
            media.ydl_opts = orig
        return json.dumps({"path": path})
    except Exception as e:  # noqa: BLE001
        return _err(e)


def shazam(uri, samplems, lang):
    try:
        return json.dumps({"song": media.shazam_request(uri, int(samplems), lang)})
    except Exception as e:  # noqa: BLE001
        return json.dumps({"error": {"code": "shazam_failed", "detail": str(e)[:500]}})
