"""
Audio files: duration, codec checks and the ffmpeg chapters file.
"""
import json
import re
import subprocess

from .process import NO_WINDOW


def audio_info(path):
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries",
                          "stream=codec_name,sample_rate,channels", "-of", "json", str(path)],
                         capture_output=True, text=True, creationflags=NO_WINDOW)
    try:
        st = json.loads(out.stdout)["streams"][0]
        return st.get("codec_name"), st.get("sample_rate"), st.get("channels")
    except Exception:
        return None, None, None


def can_copy_audio(paths):
    """True if every file is AAC with the same sample rate/channels -> can go into the M4B as is."""
    infos = [audio_info(p) for p in paths]
    return all(i[0] == "aac" for i in infos) and len(set(infos)) == 1


def _esc(value):
    # ffmetadata escaping: = ; # \ and newline must be escaped with a backslash
    return re.sub(r"([=;#\\\n])", r"\\\1", str(value))


def build_ffmetadata(chapters, duration_ms, meta):
    lines = [";FFMETADATA1"]
    for key in ("title", "artist", "album", "album_artist", "genre", "comment", "date"):
        if meta.get(key):
            lines.append(f"{key}={_esc(meta[key])}")
    for i, (start, title) in enumerate(chapters):
        end = chapters[i + 1][0] if i + 1 < len(chapters) else duration_ms
        lines += ["", "[CHAPTER]", "TIMEBASE=1/1000", f"START={start}", f"END={end}", f"title={_esc(title)}"]
    return "\n".join(lines) + "\n"


def probe_duration_ms(path):
    out = subprocess.run(
        ["ffprobe", "-v", "error", "-show_entries", "format=duration",
         "-of", "default=noprint_wrappers=1:nokey=1", str(path)],
        capture_output=True, text=True, check=True, creationflags=NO_WINDOW).stdout
    return round(float(out.strip()) * 1000)
