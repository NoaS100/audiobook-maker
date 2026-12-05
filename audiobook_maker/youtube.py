"""
Everything that talks to YouTube through yt-dlp: video info, comments,
playlists, login cookies and friendly error messages.
"""
import json
import re
import shutil
import subprocess
import sys

from .process import CHILD_ENV, NO_WINDOW
from .timestamps import extract_timestamp_lines, parse_timestamps, score_candidate, seconds_to_ts


# YouTube login for yt-dlp: {"browser": "firefox" | "chrome" | ... | "", "file": "cookies.txt path"}
COOKIES = {"browser": "", "file": ""}


BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium"]


def ytdlp_base():
    """yt-dlp executable, or 'python -m yt_dlp' if only the pip module exists."""
    if shutil.which("yt-dlp"):
        return ["yt-dlp"]
    return [sys.executable, "-m", "yt_dlp"]


def ytdlp_cmd():
    cmd = ytdlp_base()
    if COOKIES.get("file"):
        cmd += ["--cookies", COOKIES["file"]]
    elif COOKIES.get("browser"):
        cmd += ["--cookies-from-browser", COOKIES["browser"]]
    return cmd


def explain_ytdlp_error(text):
    """Turn known yt-dlp failures into a short explanation with what to do."""
    t = text.lower()
    if "confirm you" in t and "not a bot" in t:
        if COOKIES.get("browser") or COOKIES.get("file"):
            return ("YouTube still asks to confirm you're not a bot, even with your login.\n\n"
                    "• Make sure you are logged in to YouTube in that browser (open youtube.com there).\n"
                    "• Click 'Update yt-dlp' - old versions get blocked more often.\n"
                    "• Wait a while and try again (YouTube sometimes blocks for an hour or so).")
        return ("YouTube asks to confirm you're not a bot.\n\n"
                "Fix: choose your browser in 'YouTube login' (a browser where you are logged in to "
                "YouTube) and try again. Firefox works best on Windows.\n\n"
                "Also try 'Update yt-dlp' - old versions get blocked more often.")
    if "could not copy" in t and "cookie database" in t:
        return ("Could not read the browser's cookies because the browser is open.\n\n"
                "Close the browser completely and try again, or choose Firefox / a cookies.txt file.")
    if "failed to decrypt" in t or "dpapi" in t or "app-bound" in t:
        return ("This browser does not let other programs read its cookies "
                "(Chrome and Edge on Windows block it).\n\n"
                "Use Firefox (log in to YouTube there once), or export a cookies.txt file and "
                "choose 'cookies.txt file...' in 'YouTube login'.")
    if "could not find" in t and "cookies database" in t:
        return ("That browser was not found on this computer (or has no profile).\n\n"
                "Choose a browser you actually use for YouTube in 'YouTube login'.")
    return None


def update_ytdlp():
    """Update yt-dlp. Returns its output."""
    if shutil.which("yt-dlp"):
        out = subprocess.run(["yt-dlp", "-U"], capture_output=True, text=True, encoding="utf-8",
                             errors="replace", creationflags=NO_WINDOW, env=CHILD_ENV)
        text = (out.stdout + out.stderr).strip()
        if "winget" in text.lower() or "pip" in text.lower() or "package manager" in text.lower():
            if shutil.which("winget"):
                w = subprocess.run(["winget", "upgrade", "--id", "yt-dlp.yt-dlp", "-e",
                                    "--accept-source-agreements", "--accept-package-agreements"],
                                   capture_output=True, text=True, encoding="utf-8", errors="replace",
                                   creationflags=NO_WINDOW)
                text += "\n" + (w.stdout + w.stderr).strip()
        return text
    out = subprocess.run([sys.executable, "-m", "pip", "install", "-U", "yt-dlp"], capture_output=True,
                         text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
    return (out.stdout + out.stderr).strip()[-1500:]


AUDIOBOOK_SUFFIX = re.compile(
    r"\s*[\(\[\|\-–—:]*\s*(full|complete|unabridged)?\s*(length\s*)?(audio\s*book|audiobook)s?"
    r"(\s*(full|complete|unabridged))?\s*[\)\]]?\s*$", re.IGNORECASE)


def clean_title(title):
    """'Sunrise on the Reaping | Full Audiobook' -> 'Sunrise on the Reaping'"""
    cleaned = AUDIOBOOK_SUFFIX.sub("", title or "").strip(" |-–—:")
    return cleaned or (title or "")


PART_SUFFIX = re.compile(r"\s*[\(\[\|\-–—:,]*\s*(part|pt\.?|vol\.?|volume|disc|cd)\s*\d+"
                         r"(\s*(of|/)\s*\d+)?\s*[\)\]]?\s*$", re.IGNORECASE)


def book_title_from_video(title):
    """'Sunrise on the Reaping (Part 2 of 3) | Full Audiobook' -> 'Sunrise on the Reaping'"""
    t = clean_title(PART_SUFFIX.sub("", title or ""))
    return clean_title(PART_SUFFIX.sub("", t)) or title


def _run_json(args):
    out = subprocess.run(ytdlp_cmd() + args, capture_output=True, text=True, encoding="utf-8",
                         errors="replace", creationflags=NO_WINDOW, env=CHILD_ENV)
    if out.returncode != 0:
        err = out.stderr.strip()
        raise RuntimeError(explain_ytdlp_error(err) or err[-800:] or "yt-dlp failed")
    return json.loads(out.stdout)


def fetch_video_info(url, with_comments=False, max_comments=300):
    """
    Returns {title, uploader, duration_ms, candidates}. Each candidate:
    {source, author, likes, text, count, coverage, score}, best first.
    """
    args = ["-J", "--no-playlist", "--no-warnings"]
    if with_comments:
        args += ["--write-comments", "--extractor-args",
                 f"youtube:comment_sort=top;max_comments={max_comments},all,0"]  # catalogs are top-level
    info = _run_json(args + [url])
    duration_ms = round((info.get("duration") or 0) * 1000) or None

    raw = []
    if info.get("chapters"):
        raw.append(("YouTube chapters", info.get("uploader", ""), None,
                    "\n".join(f"{seconds_to_ts(c['start_time'])} {c.get('title', '')}" for c in info["chapters"])))
    if info.get("description"):
        raw.append(("Description", info.get("uploader", ""), None, info["description"]))
    for c in info.get("comments") or []:
        src = "Comment" if c.get("parent", "root") == "root" else "Reply"
        raw.append((src, c.get("author", ""), c.get("like_count") or 0, c.get("text", "")))

    candidates, seen = [], set()
    for source, author, likes, text in raw:
        ts_text = extract_timestamp_lines(text)
        own = source not in ("Comment", "Reply")
        score, meta = score_candidate(ts_text, duration_ms, likes, min_count=1 if own else 3)
        if score is None:
            continue
        key = tuple(ms for ms, _ in parse_timestamps(ts_text))
        if key in seen:                       # same catalog copy-pasted by several people
            continue
        seen.add(key)
        if source != "Comment" and source != "Reply":
            score += 15                       # prefer the uploader's own data on ties
        candidates.append(dict(source=source, author=author, likes=likes, text=ts_text, score=score, **meta))
    candidates.sort(key=lambda c: c["score"], reverse=True)
    return {"title": clean_title(info.get("title", "")), "uploader": info.get("uploader", ""),
            "duration_ms": duration_ms, "candidates": candidates}


def fetch_playlist(url):
    """Return [(video_url, title)] for a YouTube playlist link."""
    info = _run_json(["-J", "--flat-playlist", "--yes-playlist", "--no-warnings", url])
    entries = info.get("entries") or []
    out = []
    for e in entries:
        vid = e.get("url") or e.get("id")
        if not vid:
            continue
        if not vid.startswith("http"):
            vid = f"https://www.youtube.com/watch?v={vid}"
        out.append((vid, e.get("title", "")))
    return clean_title(info.get("title", "")), out
