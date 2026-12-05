"""
Audiobook Maker - YouTube -> M4B with chapters and cover.

Requirements (on PATH): yt-dlp, ffmpeg, ffprobe. Python 3.9+ (tkinter included on Windows).
Run: double-click "Audiobook Maker.bat"  (or:  python audiobook_maker.py)
"""

import json
import os
import queue
import re
import shutil
import subprocess
import sys
import threading
import time
from pathlib import Path

# ---------------------------------------------------------------------------
# Core logic (no GUI)
# ---------------------------------------------------------------------------

NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
TS_RE = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,3}):(\d{2})(?:[.,](\d{1,3}))?(?![\d:])")
BAD_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')


def safe_name(text):
    return BAD_FILENAME_CHARS.sub("", text).strip().rstrip(".")


# YouTube login for yt-dlp: {"browser": "firefox" | "chrome" | ... | "", "file": "cookies.txt path"}
COOKIES = {"browser": "", "file": ""}
BROWSERS = ["firefox", "chrome", "edge", "brave", "opera", "vivaldi", "chromium"]

# make yt-dlp (a Python program) print UTF-8 on Windows, so "you're" isn't garbled
CHILD_ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")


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


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if not shutil.which("yt-dlp"):
        try:
            subprocess.run([sys.executable, "-m", "yt_dlp", "--version"], capture_output=True,
                           check=True, creationflags=NO_WINDOW, env=CHILD_ENV)
        except Exception:
            missing.append("yt-dlp")
    return missing


def seconds_to_ts(sec):
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}"


def _clean_title(text):
    t = re.sub(r"[\(\[]\s*[\)\]]", "", text)          # "(1:33) Title" leaves "()" behind
    t = t.strip().strip("-–—|:•· \t").lstrip(")]").rstrip("([").strip().strip("-–—|:•· \t")
    # drop brackets left unbalanced by removing the timestamp, keep real ones: "Chapter 2 (continued)"
    if t and t[0] in "([" and t.count(t[0]) > t.count(")" if t[0] == "(" else "]"):
        t = t[1:].strip().strip("-–—|:•· \t")
    if t and t[-1] in ")]" and t.count(t[-1]) > t.count("(" if t[-1] == ")" else "["):
        t = t[:-1].strip().strip("-–—|:•· \t")
    return t.strip()


NUMBER_ONLY = re.compile(r"#?\s*(\d{1,3})\s*[.):\-–—]*")


def parse_timestamps(text, fill_empty=True):
    """
    Parse lines like:
        0:00 Opening
        1:33 Chapter 1 - Part 1: The Birthday
        (12:01:05) - Epilogue
    Returns list of (start_ms, title). Lines without a timestamp are ignored.
    Entries that share the same timestamp are merged into one chapter
    (e.g. "Part 1: The Birthday" + "Chapter 1" -> "Chapter 1 - Part 1: The Birthday").
    """
    entries = []
    for line in extract_timestamp_lines(text).splitlines():
        m = TS_RE.search(line)
        if not m:
            continue
        h, mnt, s, frac = m.groups()
        ms = ((int(h or 0) * 3600) + int(mnt) * 60 + int(s)) * 1000
        if frac:
            ms += int(frac.ljust(3, "0"))
        title = _clean_title(line[:m.start()] + " " + line[m.end():])
        title = re.sub(r"\s{2,}", " ", title)
        num = NUMBER_ONLY.fullmatch(title)
        if num:                                   # "9", "#9", "9." -> "Chapter 9"
            title = f"Chapter {int(num.group(1))}"
        entries.append([ms, title])

    merged = []
    for ms, title in entries:
        if merged and merged[-1][0] == ms:
            prev = merged[-1][1]
            parts = [prev, title]
            # put "Part ..." after the chapter name, like: Chapter 1 - Part 1: X
            parts.sort(key=lambda t: t.lower().startswith("part"))
            merged[-1][1] = " - ".join(p for p in parts if p)
        else:
            merged.append([ms, title])

    if fill_empty:
        for e in merged:
            if not e[1]:
                e[1] = next_chapter_name([t for _, t in merged[:merged.index(e)]])
    return [tuple(e) for e in merged]


CHAPTER_NUM = re.compile(r"\bchapter\s+(\d+)", re.IGNORECASE)


def next_chapter_name(previous_titles):
    """Name for a timestamp with no title: one more than the last 'Chapter N' before it."""
    for t in reversed(previous_titles):
        m = CHAPTER_NUM.search(t or "")
        if m:
            return f"Chapter {int(m.group(1)) + 1}"
    return "Chapter 1"


def validate_chapters(chapters, duration_ms=None):
    errors = []
    if not chapters:
        errors.append("No timestamps found.")
        return errors
    for i in range(1, len(chapters)):
        if chapters[i][0] <= chapters[i - 1][0]:
            errors.append(f"Timestamps not in order: '{chapters[i - 1][1]}' -> '{chapters[i][1]}'")
    if duration_ms is not None and chapters[-1][0] >= duration_ms:
        errors.append(f"Last chapter starts after the audio ends ({seconds_to_ts(duration_ms / 1000)}).")
    return errors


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


def _stream(cmd, on_line):
    proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                            encoding="utf-8", errors="replace", bufsize=1, creationflags=NO_WINDOW,
                            env=CHILD_ENV)
    tail = []
    for line in proc.stdout:
        line = line.rstrip()
        tail = (tail + [line])[-15:]
        on_line(line)
    proc.wait()
    if proc.returncode != 0:
        text = "\n".join(tail)
        raise RuntimeError(explain_ytdlp_error(text) or f"Command failed ({cmd[0]}):\n" + text)


CHAPTER_WORDS = re.compile(r"\b(chapter|ch\.?|part|prologue|epilogue|opening|intro|credits|book)\b|פרק|חלק",
                           re.IGNORECASE)


RANGE_SEP = re.compile(r"\s*(-|–|—|~|to|until)\s*", re.IGNORECASE)


def extract_timestamp_lines(text):
    """
    Keep only lines with timestamps, one chapter per line.
    - "0:00 - 1:33 Opening" is a range: the end time is dropped, it stays one chapter.
    - A line with several chapters is split into separate lines. The names can come after
      the times ("0:00 Intro 1:33 Ch 1") or before them ("Ch 1: 0:00 | Ch 2: 45:12").
    """
    out = []
    for line in (text or "").splitlines():
        hits = list(TS_RE.finditer(line))
        if not hits:
            continue
        # times that only end a range ("start - end") are removed from the line
        starts, range_ends = [hits[0]], []
        for prev, h in zip(hits, hits[1:]):
            if RANGE_SEP.fullmatch(line[prev.end():h.start()]):
                range_ends.append(h)
            else:
                starts.append(h)

        def without_range_ends(a, b):
            seg = line[a:b]
            for r in reversed(range_ends):
                if a <= r.start() and r.end() <= b:
                    seg = seg[:r.start() - a] + " " + seg[r.end() - a:]
            seg = re.sub(r"(\d)\s*(-|–|—|~)\s+", r"\1 ", seg)   # leftover dash of the removed range
            return seg.strip()

        if len(starts) == 1:
            out.append(without_range_ends(0, len(line)))
            continue
        names_before = bool(re.search(r"\w", line[:starts[0].start()]))
        if names_before:     # "Ch 1: 0:00 | Ch 2: 45:12" -> each name belongs to the time after it
            cuts = [0] + [h.end() for h in starts[:-1]]
            ends = [h.end() for h in starts]
            ends[-1] = len(line)
        else:                # "0:00 Intro 1:33 Ch 1" -> each name belongs to the time before it
            cuts = [h.start() for h in starts]
            ends = cuts[1:] + [len(line)]
        out += [without_range_ends(a, b) for a, b in zip(cuts, ends)]
    return "\n".join(out)


def score_candidate(text, duration_ms=None, likes=0, min_count=3):
    """Return (score, info) for a block of timestamp text, or (None, None) if it is not a catalog.
    Comments need at least 3 timestamps (to skip "3:45:12 this part made me cry");
    the video's own description/chapters may have fewer (one part of a split book)."""
    chapters = parse_timestamps(text)
    n = len(chapters)
    if n < min_count:
        return None, None
    ordered = 1.0 if n == 1 else sum(chapters[i][0] > chapters[i - 1][0] for i in range(1, n)) / (n - 1)
    if ordered < 0.9:
        return None, None
    coverage = None
    if duration_ms:
        last = chapters[-1][0]
        if last > duration_ms + 60_000:          # timestamps past the end -> wrong video/edition
            return None, None
        coverage = min(last / duration_ms, 1.0)
    keyword = sum(bool(CHAPTER_WORDS.search(t)) for _, t in chapters) / n
    if n < 3 and keyword < 1:      # short lists only count if every line looks like a chapter name
        return None, None
    import math
    score = (min(n, 80) * 1.0 + (coverage or 0) * 40 + keyword * 25 + math.log1p(likes or 0) * 3) * ordered
    return score, {"count": n, "coverage": coverage, "ordered": ordered == 1.0}


AUDIOBOOK_SUFFIX = re.compile(
    r"\s*[\(\[\|\-–—:]*\s*(full|complete|unabridged)?\s*(length\s*)?(audio\s*book|audiobook)s?"
    r"(\s*(full|complete|unabridged))?\s*[\)\]]?\s*$", re.IGNORECASE)


def clean_title(title):
    """'Sunrise on the Reaping | Full Audiobook' -> 'Sunrise on the Reaping'"""
    cleaned = AUDIOBOOK_SUFFIX.sub("", title or "").strip(" |-–—:")
    return cleaned or (title or "")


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


CONTINUED_RE = re.compile(r"[\(\[]?\s*(continued|cont\.?|con't|cont'd)\s*[\)\]]?", re.IGNORECASE)


def _norm_title(title):
    t = CONTINUED_RE.sub("", title.lower())
    return re.sub(r"[^\w]+", " ", t).strip()


def job_parts(job):
    """Parts of a job: [{'url', 'chapters_text'}]. Supports old single-link jobs."""
    if job.get("parts"):
        return job["parts"]
    return [{"url": job.get("url", ""), "chapters_text": job.get("chapters_text", "")}]


def combine_parts_detailed(parts_texts):
    """
    Merge per-part timestamp texts into one chapter list for the whole book (times not shifted yet).
    Returns entries: dict(part, ms, title, joined) - joined=True means this line continues the
    previous chapter and does not start a new one.
    Rules:
      - a part that starts with the same chapter the previous part ended with
        (e.g. "Chapter 5 (continued)") is not counted as a new chapter
      - a line with no title becomes the next chapter number, counted across the whole book
      - a part with no timestamps continues the previous chapter
      - if no part has timestamps, every part becomes one chapter ("Part 1", "Part 2"...)
    """
    per_part = [parse_timestamps(t, fill_empty=False) for t in parts_texts]
    if not any(per_part):
        return [dict(part=i, ms=0, title=f"Part {i + 1}", joined=False) for i in range(len(per_part))]
    out, titles = [], []
    for i, chapters in enumerate(per_part):
        for j, (ms, title) in enumerate(chapters):
            if not title:
                title = next_chapter_name(titles)
            joined = j == 0 and bool(titles) and _norm_title(title) == _norm_title(titles[-1])
            out.append(dict(part=i, ms=ms, title=title, joined=joined))
            if not joined:
                titles.append(title)
    return out


def combine_parts(parts_texts, durations_ms=None):
    """Final chapter list [(start_ms, title)] for the book; times shifted by the parts before."""
    offsets = _offsets(durations_ms, len(parts_texts))
    merged = [(e["ms"] + offsets[e["part"]], e["title"])
              for e in combine_parts_detailed(parts_texts) if not e["joined"]]
    if merged and merged[0][0] != 0:
        merged[0] = (0, merged[0][1])
    return merged


def _offsets(durations_ms, n):
    if not durations_ms:
        return [0] * n
    out, total = [], 0
    for d in durations_ms:
        out.append(total)
        total += d
    return out


def check_parts(parts):
    """Validate each part's timestamps on its own. Returns list of error strings."""
    errs = []
    if not any(p["url"].strip() for p in parts):
        return ["Add a YouTube link."]
    for i, p in enumerate(parts, 1):
        label = f"Part {i}: " if len(parts) > 1 else ""
        if not p["url"].strip():
            errs.append(f"{label}missing YouTube link.")
        chapters = parse_timestamps(p["chapters_text"])
        if chapters:
            errs += [label + e for e in validate_chapters(chapters)]
    if len(parts) == 1 and not parse_timestamps(parts[0]["chapters_text"]):
        errs.append("No timestamps found.")
    return errs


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


def make_audiobook(job, log, progress):
    """
    job keys: parts [{url, chapters_text}], title, author, comment, genre, cover (path or ''),
              out_dir, bitrate, square_cover, keep_source
    log(str), progress(fraction 0..1 or None, label)
    """
    out_dir = Path(job["out_dir"])
    out_dir.mkdir(parents=True, exist_ok=True)
    base = safe_name(job["title"]) or "Audiobook"
    final = out_dir / f"{base} - {safe_name(job['author'])}.m4b" if job["author"] else out_dir / f"{base}.m4b"
    parts = job_parts(job)
    n = len(parts)

    errs = check_parts(parts)
    if errs:
        raise RuntimeError("\n".join(errs))
    parts_texts = [p["chapters_text"] for p in parts]
    parts_chapters = [parse_timestamps(t) for t in parts_texts]
    if n > 1:
        log(f"{n} parts, {sum(map(len, parts_chapters))} timestamps in total.")
    else:
        log(f"Found {len(parts_chapters[0])} chapters.")

    # 1. Download audio (each part)
    # Smaller source for lower output quality: speech sounds the same, the download is ~half the size.
    fast = job.get("fast_build", True)
    kbps = int(re.sub(r"\D", "", job["bitrate"]) or 128)
    if fast:
        fmt = "bestaudio[ext=m4a]/bestaudio"   # AAC already: no re-encoding needed
    else:
        fmt = "bestaudio[abr<=80]/bestaudio" if kbps <= 96 else "bestaudio"
    dl_re = re.compile(r"\[download\]\s+([\d.]+)%(?:\s+of\s+~?\s*([\d.]+\w+))?(?:.*?at\s+([\d.]+\w+/s))?"
                       r"(?:.*?ETA\s+([\d:]+))?")
    want_thumb = not job.get("cover")
    cover_stem = f"{base} - cover"
    audios = []
    t0 = time.time()
    for i, part in enumerate(parts):
        stem = f"{base} - source" + (f" - part {i + 1:02d}" if n > 1 else "")
        label = "Step 1/4: downloading audio" + (f" (part {i + 1}/{n})" if n > 1 else "")
        progress(i / n, label)
        for old in out_dir.glob(f"{glob_escape(stem)}.*"):
            old.unlink()

        def on_dl(line, i=i, label=label):
            m = dl_re.search(line)
            if m:
                pct, size, speed, eta = m.groups()
                extra = " · ".join(x for x in (f"{size}" if size else "", speed or "",
                                               f"ETA {eta}" if eta else "") if x)
                progress((i + float(pct) / 100) / n, label + (f"  [{extra}]" if extra else ""))
            elif line.strip() and not line.startswith("[youtube]"):
                log(line)

        cmd = ytdlp_cmd() + ["-f", fmt, "--no-playlist", "--newline", "-N", "4",
                             "-o", str(out_dir / f"{stem}.%(ext)s")]
        if i == 0 and want_thumb:   # grab the thumbnail in the same call (saves a second YouTube request)
            cmd += ["--write-thumbnail", "--convert-thumbnails", "jpg",
                    "-o", "thumbnail:" + str(out_dir / f"{cover_stem}.%(ext)s")]
        _stream(cmd + [part["url"]], on_dl)
        found = [p for p in out_dir.glob(f"{glob_escape(stem)}.*")
                 if p.suffix.lower() not in (".part", ".jpg", ".webp", ".png", ".ytdl")]
        if not found:
            raise RuntimeError(f"Download finished but the audio file was not found ({stem}).")
        audios.append(found[0])
        mb = found[0].stat().st_size / 1e6
        log(f"Audio: {found[0].name} ({mb:.0f} MB)")
    log(f"Download took {_fmt_secs(time.time() - t0)}.")

    # 2. Cover
    progress(None, "Step 2/4: cover")
    cover = Path(job["cover"]) if job.get("cover") else None
    temp_cover = None
    if not cover:
        found = list(out_dir.glob(f"{glob_escape(cover_stem)}.jpg"))
        cover = temp_cover = found[0] if found else None
        log("No cover chosen - using the YouTube thumbnail." if cover
            else "Could not get the thumbnail - continuing without a cover.")
    elif not cover.exists():
        raise RuntimeError(f"Cover file not found: {cover}")

    # 3. Chapters file with the real durations
    progress(None, "Step 3/4: chapters")
    durations = [probe_duration_ms(a) for a in audios]
    errs = []
    for i, (chapters, dur) in enumerate(zip(parts_chapters, durations)):
        if n > 1:
            log(f"Part {i + 1} duration: {seconds_to_ts(dur / 1000)}")
        if chapters:
            errs += [(f"Part {i + 1}: " if n > 1 else "") + e for e in validate_chapters(chapters, dur)]
    if errs:
        raise RuntimeError("\n".join(errs))
    duration_ms = sum(durations)
    chapters = combine_parts(parts_texts, durations)
    log(f"Total duration: {seconds_to_ts(duration_ms / 1000)}, {len(chapters)} chapters.")
    meta = {"title": job["title"], "artist": job["author"], "album": job["title"],
            "album_artist": job["author"], "genre": job["genre"] or "Audiobook",
            "comment": job["comment"]}
    chapters_file = out_dir / f"{base} - chapters.txt"
    chapters_file.write_text(build_ffmetadata(chapters, duration_ms, meta), encoding="utf-8")
    log(f"Chapters file: {chapters_file.name}")

    # 4. Build M4B (joining the parts if there are several)
    copy = fast and can_copy_audio(audios)
    if fast and not copy:
        log("The YouTube audio isn't AAC (or the parts differ) - converting instead (slower).")
    what = ("joining parts and " if n > 1 else "") + ("packing M4B (no re-encoding)" if copy
                                                       else "converting audio and building M4B")
    label = "Step 4/4: " + what
    progress(0, label)
    cmd = ["ffmpeg", "-y", "-hide_banner", "-loglevel", "error", "-nostats", "-progress", "pipe:1"]
    list_file = None
    if copy and n > 1:
        # join the files as they are (same codec), no decoding
        list_file = out_dir / f"{base} - parts.txt"
        list_file.write_text("".join("file '" + str(a).replace("'", "'\\''") + "'\n" for a in audios),
                             encoding="utf-8")
        cmd += ["-f", "concat", "-safe", "0", "-i", str(list_file)]
        n_in = 1
    else:
        for a in audios:
            cmd += ["-i", str(a)]
        n_in = n
    meta_idx, cover_idx = n_in, n_in + 1
    cmd += ["-i", str(chapters_file)]
    if cover:
        cmd += ["-i", str(cover)]
    crop = "crop='min(iw,ih)':'min(iw,ih)'"
    if n_in > 1:
        # bring every part to the same format, then join them end to end
        chains = [f"[{i}:a]aresample=44100,aformat=sample_fmts=fltp:channel_layouts=stereo[a{i}]"
                  for i in range(n_in)]
        joined = "".join(f"[a{i}]" for i in range(n_in)) + f"concat=n={n_in}:v=0:a=1[aout]"
        filters = ";".join(chains + [joined])
        if cover and job.get("square_cover"):
            filters += f";[{cover_idx}:v]{crop}[vout]"
        cmd += ["-filter_complex", filters, "-map", "[aout]"]
        if cover:
            cmd += ["-map", "[vout]" if job.get("square_cover") else f"{cover_idx}:v"]
    else:
        cmd += ["-map", "0:a"]
        if cover:
            cmd += ["-map", f"{cover_idx}:v"]
            if job.get("square_cover"):
                cmd += ["-vf", crop]
    cmd += ["-map_metadata", str(meta_idx), "-map_chapters", str(meta_idx)]
    cmd += ["-c:a", "copy"] if copy else ["-c:a", "aac", "-b:a", job["bitrate"]]
    if cover:
        cmd += ["-c:v", "mjpeg", "-disposition:v:0", "attached_pic",
                "-metadata:s:v:0", "title=Cover", "-metadata:s:v:0", "comment=Cover (front)"]
    for k, v in meta.items():
        if v:
            cmd += ["-metadata", f"{k}={v}"]
    cmd += ["-f", "ipod", str(final)]

    def on_ff(line):
        if line.startswith("out_time_ms="):
            try:
                progress(min(int(line.split("=")[1]) / 1000 / duration_ms, 1), label)
            except ValueError:
                pass
        elif "=" not in line and line.strip():
            log(line)

    t1 = time.time()
    _stream(cmd, on_ff)
    log(f"Building the M4B took {_fmt_secs(time.time() - t1)}.")

    if not job.get("keep_source"):
        for p in audios + [chapters_file, temp_cover, list_file]:
            if p and p.exists():
                p.unlink()
        log("Temporary files deleted.")
    progress(1, "Done!")
    return final


def _fmt_secs(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"


def glob_escape(text):
    return re.sub(r"([\[\]*?])", r"[\1]", text)


# ---------------------------------------------------------------------------
# GUI
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
SETTINGS = HERE / "settings.json"
QUEUE_FILE = HERE / "queue.json"

EXAMPLE = """0:00 Opening
1:33 Chapter 1 - Part 1: The Birthday
44:41 Chapter 2
..."""

FORM_KEYS = ("title", "author", "comment", "genre", "cover", "out_dir", "bitrate")

PART_SUFFIX = re.compile(r"\s*[\(\[\|\-–—:,]*\s*(part|pt\.?|vol\.?|volume|disc|cd)\s*\d+"
                         r"(\s*(of|/)\s*\d+)?\s*[\)\]]?\s*$", re.IGNORECASE)


def book_title_from_video(title):
    """'Sunrise on the Reaping (Part 2 of 3) | Full Audiobook' -> 'Sunrise on the Reaping'"""
    t = clean_title(PART_SUFFIX.sub("", title or ""))
    return clean_title(PART_SUFFIX.sub("", t)) or title


def main():
    import tkinter as tk
    import uuid
    from tkinter import ttk, filedialog, messagebox, scrolledtext, simpledialog

    settings = {}
    if SETTINGS.exists():
        try:
            settings = json.loads(SETTINGS.read_text(encoding="utf-8"))
        except Exception:
            pass

    # ---- job queue state (shared with worker thread; guarded by lock) ----
    lock = threading.Lock()
    jobs = []
    state = {"paused": False, "running_id": None}
    wake = threading.Event()

    if QUEUE_FILE.exists():
        try:
            for j in json.loads(QUEUE_FILE.read_text(encoding="utf-8")):
                if j.get("status") == "Running":
                    j["status"] = "Waiting"
                j["parts"] = job_parts(j)
                jobs.append(j)
        except Exception:
            pass

    def save_queue():
        with lock:
            data = [dict(j) for j in jobs]
        QUEUE_FILE.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")

    root = tk.Tk()
    root.title("Audiobook Maker")
    root.geometry("920x980")
    root.minsize(780, 820)
    pad = {"padx": 6, "pady": 3}

    frm = ttk.Frame(root, padding=10)
    frm.pack(fill="both", expand=True)
    frm.columnconfigure(1, weight=1)

    v = {k: tk.StringVar() for k in FORM_KEYS}
    v["genre"].set("Audiobook")
    v["bitrate"].set(settings.get("bitrate", "128k"))
    v["out_dir"].set(settings.get("out_dir", str(Path.home() / "Downloads")))
    square = tk.BooleanVar(value=settings.get("square_cover", False))
    keep = tk.BooleanVar(value=settings.get("keep_source", False))
    fast = tk.BooleanVar(value=settings.get("fast_build", True))
    COOKIES.update(browser=settings.get("cookies_browser", ""), file=settings.get("cookies_file", ""))
    LOGIN_NONE, LOGIN_FILE = "No login", "cookies.txt file..."
    login_choices = [LOGIN_NONE] + [b.capitalize() for b in BROWSERS] + [LOGIN_FILE]

    def login_label():
        if COOKIES["file"]:
            return f"File: {Path(COOKIES['file']).name}"
        return COOKIES["browser"].capitalize() if COOKIES["browser"] else LOGIN_NONE

    login = tk.StringVar(value=login_label())

    def save_settings():
        SETTINGS.write_text(json.dumps({
            "out_dir": v["out_dir"].get().strip(), "bitrate": v["bitrate"].get(),
            "square_cover": square.get(), "keep_source": keep.get(), "fast_build": fast.get(),
            "cookies_browser": COOKIES["browser"], "cookies_file": COOKIES["file"]}), encoding="utf-8")

    def on_login(_=None):
        choice = login.get()
        if choice == LOGIN_FILE:
            p = filedialog.askopenfilename(title="Choose cookies.txt (exported from your browser)",
                                           filetypes=[("Cookies file", "*.txt"), ("All", "*.*")])
            if p:
                COOKIES.update(browser="", file=p)
        elif choice == LOGIN_NONE:
            COOKIES.update(browser="", file="")
        else:
            COOKIES.update(browser=choice.lower(), file="")
            if choice.lower() in ("chrome", "edge") and sys.platform == "win32":
                messagebox.showinfo("YouTube login",
                                    f"{choice} on Windows often blocks other programs from reading its "
                                    "cookies.\n\nIf it fails, close the browser completely and try again, "
                                    "or use Firefox.")
        login.set(login_label())
        save_settings()
        log(f"YouTube login: {login_label()}")

    def run_update():
        log("Updating yt-dlp...")

        def work():
            try:
                ui_q.put(("log", update_ytdlp() or "Done."))
            except Exception as e:
                ui_q.put(("log", f"Update failed: {e}"))
        threading.Thread(target=work, daemon=True).start()

    row = 0

    def add_row(label, var, button=None):
        nonlocal row
        ttk.Label(frm, text=label).grid(row=row, column=0, sticky="w", **pad)
        ttk.Entry(frm, textvariable=var).grid(row=row, column=1, sticky="ew", **pad)
        if button:
            ttk.Button(frm, text=button[0], command=button[1]).grid(row=row, column=2, sticky="ew", **pad)
        row += 1

    def browse_cover():
        p = filedialog.askopenfilename(title="Choose cover image",
                                       filetypes=[("Images", "*.jpg *.jpeg *.png *.webp"), ("All", "*.*")])
        if p:
            v["cover"].set(p)

    def browse_out():
        p = filedialog.askdirectory(title="Output folder", initialdir=v["out_dir"].get())
        if p:
            v["out_dir"].set(p)

    # ---------------- book details ----------------
    ttk.Label(frm, text="New book", font=("Segoe UI", 11, "bold")).grid(row=row, column=0, sticky="w", **pad)
    row += 1
    add_row("Book title:", v["title"])
    add_row("Author:", v["author"])
    add_row("Comment / series:", v["comment"])
    add_row("Genre:", v["genre"])
    add_row("Cover image:", v["cover"], ("Browse...", browse_cover))
    ttk.Label(frm, text="(leave empty to use the YouTube thumbnail of part 1)", foreground="gray").grid(
        row=row, column=1, sticky="w", padx=6)
    row += 1
    add_row("Save to folder:", v["out_dir"], ("Browse...", browse_out))

    opts = ttk.Frame(frm)
    opts.grid(row=row, column=1, columnspan=2, sticky="w", **pad)
    quality_box = ttk.Combobox(opts, textvariable=v["bitrate"], values=["64k", "96k", "128k", "192k"],
                               width=6, state="readonly")

    def on_fast():
        quality_box.configure(state="disabled" if fast.get() else "readonly")

    ttk.Checkbutton(opts, text="Fast (no re-encoding)", variable=fast, command=on_fast).pack(side="left")
    ttk.Label(opts, text="   Quality:").pack(side="left")
    quality_box.pack(side="left", padx=(4, 16))
    on_fast()
    ttk.Checkbutton(opts, text="Crop cover to square", variable=square).pack(side="left", padx=(0, 16))
    ttk.Checkbutton(opts, text="Keep temp files", variable=keep).pack(side="left")
    row += 1

    ttk.Label(frm, text="YouTube login:").grid(row=row, column=0, sticky="w", **pad)
    login_row = ttk.Frame(frm)
    login_row.grid(row=row, column=1, columnspan=2, sticky="ew", **pad)
    login_box = ttk.Combobox(login_row, textvariable=login, values=login_choices, width=22, state="readonly")
    login_box.pack(side="left")
    login_box.bind("<<ComboboxSelected>>", on_login)
    ttk.Button(login_row, text="Update yt-dlp", command=run_update).pack(side="right")
    ttk.Label(login_row, text="  fixes \"confirm you're not a bot\"", foreground="gray").pack(side="left")
    row += 1

    # ---------------- audio parts ----------------
    parts_head = ttk.Frame(frm)
    parts_head.grid(row=row, column=0, columnspan=3, sticky="ew", padx=6, pady=(10, 3))
    ttk.Label(parts_head, text="Audio", font=("Segoe UI", 11, "bold")).pack(side="left")
    ttk.Label(parts_head, text="  — one tab per YouTube video; timestamps are relative to each video",
              foreground="gray").pack(side="left")
    ttk.Button(parts_head, text="📃  From playlist...", command=lambda: import_playlist()).pack(side="right")
    ttk.Button(parts_head, text="✖  Remove part", command=lambda: remove_part()).pack(side="right", padx=4)
    ttk.Button(parts_head, text="➕  Add part", command=lambda: (add_part(), nb.select(len(tabs) - 1))
               ).pack(side="right")
    row += 1

    nb = ttk.Notebook(frm)
    nb.grid(row=row, column=0, columnspan=3, sticky="nsew", **pad)
    frm.rowconfigure(row, weight=3)
    row += 1
    tabs = []   # each: {frame, url, ts, fetch_btn, comments_btn}

    def tab_ts_text(tab):
        t = tab["ts"].get("1.0", "end")
        return "" if t.strip() == EXAMPLE.strip() else t.strip()

    def set_tab_ts(tab, text):
        tab["ts"].delete("1.0", "end")
        tab["ts"].insert("1.0", text or EXAMPLE)
        tab["ts"].configure(foreground="black" if text else "gray")

    def relabel_tabs():
        for i, t in enumerate(tabs):
            nb.tab(t["frame"], text=f"  Part {i + 1}  " if len(tabs) > 1 else "  Video  ")

    def add_part(url="", ts=""):
        f = ttk.Frame(nb, padding=6)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(2, weight=1)
        tab = {"frame": f, "url": tk.StringVar(value=url)}
        ttk.Label(f, text="YouTube link:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(f, textvariable=tab["url"]).grid(row=0, column=1, sticky="ew", **pad)
        tab["fetch_btn"] = ttk.Button(f, text="Fetch info", command=lambda: fetch_info(tab))
        tab["fetch_btn"].grid(row=0, column=2, **pad)
        tab["comments_btn"] = ttk.Button(f, text="🔍  Find in comments", command=lambda: fetch_info(tab, True))
        tab["comments_btn"].grid(row=0, column=3, **pad)
        ttk.Label(f, text="Timestamps (one per line, e.g. '1:33 Chapter 1 - Part 1: The Birthday'):").grid(
            row=1, column=0, columnspan=4, sticky="w", **pad)
        tab["ts"] = scrolledtext.ScrolledText(f, height=8, wrap="none", font=("Consolas", 10))
        tab["ts"].grid(row=2, column=0, columnspan=4, sticky="nsew", **pad)
        tab["ts"].bind("<FocusIn>", lambda e: tab_ts_text(tab) == "" and set_tab_ts(tab, "")
                       or tab["ts"].configure(foreground="black"))
        set_tab_ts(tab, ts)
        tabs.append(tab)
        nb.add(f)
        relabel_tabs()
        return tab

    def current_tab():
        return tabs[nb.index(nb.select())]

    def remove_part():
        if len(tabs) == 1:
            tabs[0]["url"].set("")
            set_tab_ts(tabs[0], "")
            return
        tab = current_tab()
        if (tab["url"].get().strip() or tab_ts_text(tab)) and not messagebox.askyesno(
                "Remove part", f"Remove {nb.tab(tab['frame'], 'text').strip()}?"):
            return
        nb.forget(tab["frame"])
        tabs.remove(tab)
        relabel_tabs()

    def set_parts(parts):
        for t in tabs:
            nb.forget(t["frame"])
        tabs.clear()
        for p in parts or [{"url": "", "chapters_text": ""}]:
            add_part(p.get("url", ""), p.get("chapters_text", ""))
        nb.select(0)

    def get_parts():
        return [{"url": t["url"].get().strip(), "chapters_text": tab_ts_text(t)} for t in tabs]

    add_part()

    form_btns = ttk.Frame(frm)
    form_btns.grid(row=row, column=0, columnspan=3, sticky="ew", **pad)
    ttk.Button(form_btns, text="Check chapters", command=lambda: preview()).pack(side="left")
    ttk.Button(form_btns, text="Clear form", command=lambda: clear_form()).pack(side="left", padx=6)
    ttk.Button(form_btns, text="➕  Add to queue", command=lambda: add_to_queue()).pack(side="right")
    row += 1

    ttk.Separator(frm).grid(row=row, column=0, columnspan=3, sticky="ew", pady=8)
    row += 1

    # ---------------- queue ----------------
    ttk.Label(frm, text="Queue", font=("Segoe UI", 11, "bold")).grid(row=row, column=0, sticky="w", **pad)
    row += 1
    tree_frame = ttk.Frame(frm)
    tree_frame.grid(row=row, column=0, columnspan=3, sticky="nsew", **pad)
    tree_frame.columnconfigure(0, weight=1)
    tree_frame.rowconfigure(0, weight=1)
    frm.rowconfigure(row, weight=2)
    tree = ttk.Treeview(tree_frame, columns=("title", "author", "parts", "chapters", "status"),
                        show="headings", height=5, selectmode="browse")
    for col, text, width, stretch in (("title", "Title", 290, True), ("author", "Author", 160, True),
                                      ("parts", "Parts", 50, False), ("chapters", "Chapters", 70, False),
                                      ("status", "Status", 190, False)):
        tree.heading(col, text=text)
        tree.column(col, width=width, stretch=stretch, anchor="w" if stretch else "center")
    tree.grid(row=0, column=0, sticky="nsew")
    sb = ttk.Scrollbar(tree_frame, orient="vertical", command=tree.yview)
    sb.grid(row=0, column=1, sticky="ns")
    tree.configure(yscrollcommand=sb.set)
    tree.tag_configure("Done", foreground="#1a7f37")
    tree.tag_configure("Failed", foreground="#cf222e")
    tree.tag_configure("Running", foreground="#0969da")
    row += 1

    q_btns = ttk.Frame(frm)
    q_btns.grid(row=row, column=0, columnspan=3, sticky="ew", **pad)
    ttk.Button(q_btns, text="▲", width=3, command=lambda: move(-1)).pack(side="left")
    ttk.Button(q_btns, text="▼", width=3, command=lambda: move(1)).pack(side="left", padx=(2, 8))
    ttk.Button(q_btns, text="Edit", command=lambda: edit_selected()).pack(side="left")
    ttk.Button(q_btns, text="Remove", command=lambda: remove_selected()).pack(side="left", padx=4)
    ttk.Button(q_btns, text="Retry failed", command=lambda: retry_failed()).pack(side="left")
    ttk.Button(q_btns, text="Clear finished", command=lambda: clear_finished()).pack(side="left", padx=4)
    pause_btn = ttk.Button(q_btns, text="⏸  Pause queue", command=lambda: toggle_pause())
    pause_btn.pack(side="right")
    row += 1

    status = tk.StringVar(value="Idle")
    ttk.Label(frm, textvariable=status).grid(row=row, column=0, columnspan=3, sticky="w", **pad)
    row += 1
    bar = ttk.Progressbar(frm, mode="determinate", maximum=1.0)
    bar.grid(row=row, column=0, columnspan=3, sticky="ew", **pad)
    row += 1

    log_box = scrolledtext.ScrolledText(frm, height=6, state="disabled", font=("Consolas", 9))
    log_box.grid(row=row, column=0, columnspan=3, sticky="nsew", **pad)
    frm.rowconfigure(row, weight=1)

    ui_q = queue.Queue()

    def write_log(msg):
        log_box.configure(state="normal")
        log_box.insert("end", msg + "\n")
        log_box.see("end")
        log_box.configure(state="disabled")

    def log(msg):
        # UI thread writes right away (keeps the order); worker threads go through the queue
        if threading.current_thread() is threading.main_thread():
            write_log(msg)
        else:
            ui_q.put(("log", msg))

    def chapter_count(parts):
        return len(combine_parts([p["chapters_text"] for p in parts]))

    # ---------------- queue helpers ----------------
    def find(job_id):
        for j in jobs:
            if j["id"] == job_id:
                return j
        return None

    def refresh_tree():
        sel = tree.selection()
        tree.delete(*tree.get_children())
        with lock:
            snapshot = [dict(j) for j in jobs]
        for j in snapshot:
            st = j["status"]
            parts = job_parts(j)
            tree.insert("", "end", iid=j["id"], tags=(st.split()[0] if st else "",),
                        values=(j["title"], j["author"], len(parts), chapter_count(parts), st))
        if sel and tree.exists(sel[0]):
            tree.selection_set(sel[0])

    def set_status(job_id, st):
        with lock:
            j = find(job_id)
            if j:
                j["status"] = st
        if tree.exists(job_id):
            tree.set(job_id, "status", st)
            tree.item(job_id, tags=(st.split()[0],))

    def selected_job():
        sel = tree.selection()
        if not sel:
            messagebox.showinfo("Queue", "Select a book in the queue first.")
            return None
        return find(sel[0])

    def move(delta):
        j = selected_job()
        if not j:
            return
        with lock:
            i = jobs.index(j)
            k = i + delta
            if 0 <= k < len(jobs):
                jobs[i], jobs[k] = jobs[k], jobs[i]
        save_queue()
        refresh_tree()

    def remove_selected():
        j = selected_job()
        if not j:
            return
        if j["id"] == state["running_id"]:
            messagebox.showwarning("Queue", "This book is being processed right now.")
            return
        with lock:
            jobs.remove(j)
        save_queue()
        refresh_tree()

    def edit_selected():
        j = selected_job()
        if not j:
            return
        if j["id"] == state["running_id"]:
            messagebox.showwarning("Queue", "This book is being processed right now.")
            return
        for k in FORM_KEYS:
            v[k].set(j.get(k, ""))
        square.set(j.get("square_cover", False))
        keep.set(j.get("keep_source", False))
        fast.set(j.get("fast_build", True))
        on_fast()
        set_parts(job_parts(j))
        with lock:
            jobs.remove(j)
        save_queue()
        refresh_tree()
        log(f"Moved '{j['title']}' back to the form for editing. Click 'Add to queue' when done.")

    def retry_failed():
        with lock:
            for j in jobs:
                if j["status"].startswith("Failed"):
                    j["status"] = "Waiting"
        save_queue()
        refresh_tree()
        wake.set()

    def clear_finished():
        with lock:
            jobs[:] = [j for j in jobs if j["status"] != "Done"]
        save_queue()
        refresh_tree()

    def toggle_pause():
        state["paused"] = not state["paused"]
        pause_btn.configure(text="▶  Resume queue" if state["paused"] else "⏸  Pause queue")
        if state["paused"]:
            log("Queue paused - the current book will finish, then it stops.")
            if not state["running_id"]:
                status.set("Paused")
        else:
            log("Queue resumed.")
            wake.set()

    # ---------------- form helpers ----------------
    def clear_form():
        for k in ("title", "author", "comment", "cover"):
            v[k].set("")
        v["genre"].set("Audiobook")
        set_parts(None)

    def preview():
        parts = get_parts()
        entries = combine_parts_detailed([p["chapters_text"] for p in parts])
        any_ts = any(parse_timestamps(p["chapters_text"]) for p in parts)
        log("-" * 50)
        n = 0
        for pi in range(len(parts)):
            if len(parts) > 1:
                rows = [e for e in entries if e["part"] == pi]
                log(f"Part {pi + 1}:" + ("" if rows and any_ts else
                                         "  (no timestamps - continues the previous chapter)" if any_ts else ""))
            for e in (e for e in entries if e["part"] == pi):
                if e["joined"]:
                    log(f"      {seconds_to_ts(e['ms'] / 1000):>9}  {e['title']}   ← same chapter as before, joined")
                else:
                    n += 1
                    log(f"{n:>4}. {seconds_to_ts(e['ms'] / 1000):>9}  {e['title']}")
        if len(parts) > 1:
            log("(Times are per video; they are shifted automatically when the parts are joined.)")
        errs = check_parts(parts)
        log(f"Total: {n} chapters" + ("" if not errs else "\n⚠ " + "\n⚠ ".join(errs)))

    def set_fetching(tab, busy):
        for b in (tab["fetch_btn"], tab["comments_btn"]):
            b.configure(state="disabled" if busy else "normal")

    def fetch_info(tab, with_comments=False):
        url = tab["url"].get().strip()
        if not url:
            messagebox.showwarning("Missing", "Paste a YouTube link first.")
            return
        if "playlist?list=" in url:
            if messagebox.askyesno("Playlist", "This is a playlist link.\nAdd every video in it as a part?"):
                import_playlist(url)
            return
        set_fetching(tab, True)
        log("Searching the comments for timestamps (this can take a minute)..." if with_comments
            else "Fetching video info...")

        def work():
            try:
                ui_q.put(("info", tab, fetch_video_info(url, with_comments), with_comments))
            except Exception as e:
                ui_q.put(("info_error", tab, str(e)))
        threading.Thread(target=work, daemon=True).start()

    def import_playlist(url=None):
        if url is None:
            guess = next((t["url"].get() for t in tabs if "list=" in t["url"].get()), "")
            url = simpledialog.askstring("From playlist", "YouTube playlist link:", initialvalue=guess,
                                         parent=root)
            if not url:
                return
        has_content = any((t["url"].get().strip() and t["url"].get().strip() != url.strip()) or tab_ts_text(t)
                          for t in tabs)
        if has_content and not messagebox.askyesno(
                "From playlist", "Replace the current parts with the videos from the playlist?"):
            return
        log("Reading playlist...")

        def work():
            try:
                ui_q.put(("playlist", *fetch_playlist(url)))
            except Exception as e:
                ui_q.put(("error", f"Could not read the playlist:\n{e}"))
        threading.Thread(target=work, daemon=True).start()

    def autofill_parts(targets):
        """Fetch timestamps from the description/chapters of each part, one after another."""
        def work():
            for tab, url in targets:
                try:
                    ui_q.put(("info_auto", tab, fetch_video_info(url)))
                except Exception as e:
                    log(f"Could not fetch info for {url}: {e}")
            ui_q.put(("log", "Finished checking the parts. Parts without timestamps: use 'Find in comments' "
                             "or leave them empty to continue the previous chapter."))
        threading.Thread(target=work, daemon=True).start()

    def pick_candidate(info, on_choose):
        """Dialog listing the timestamp lists found, best first."""
        cands = info["candidates"]
        dur = info["duration_ms"]
        win = tk.Toplevel(root)
        win.title("Choose timestamps")
        root.update_idletasks()
        win.geometry(f"860x620+{root.winfo_x() + max((root.winfo_width() - 860) // 2, 0)}"
                     f"+{root.winfo_y() + 60}")
        win.transient(root)
        win.grab_set()
        top = ttk.Frame(win, padding=10)
        top.pack(fill="both", expand=True)
        top.columnconfigure(0, weight=1)
        top.rowconfigure(1, weight=1)
        top.rowconfigure(3, weight=2)
        ttk.Label(top, text=f"Found {len(cands)} timestamp lists (best match first). "
                            f"Video length: {seconds_to_ts(dur / 1000) if dur else '?'}").grid(
            row=0, column=0, sticky="w", pady=(0, 6))
        lst = ttk.Treeview(top, columns=("src", "author", "likes", "count", "cov", "first"),
                           show="headings", height=8, selectmode="browse")
        for col, text, w, st in (("src", "Source", 110, False), ("author", "By", 150, False),
                                 ("likes", "Likes", 60, False), ("count", "Chapters", 70, False),
                                 ("cov", "Covers", 70, False), ("first", "Preview", 300, True)):
            lst.heading(col, text=text)
            lst.column(col, width=w, stretch=st, anchor="w" if st else "center")
        lst.grid(row=1, column=0, sticky="nsew")
        for i, c in enumerate(cands):
            titles = [t for _, t in parse_timestamps(c["text"])]
            lst.insert("", "end", iid=str(i), values=(
                c["source"], c["author"], "" if c["likes"] is None else c["likes"], c["count"],
                "" if c["coverage"] is None else f"{c['coverage']:.0%}",
                " | ".join(titles[:4]) + (" ..." if len(titles) > 4 else "")))
        ttk.Label(top, text="Preview (you can still edit it after choosing):").grid(
            row=2, column=0, sticky="w", pady=(8, 2))
        prev = scrolledtext.ScrolledText(top, height=12, wrap="none", font=("Consolas", 10))
        prev.grid(row=3, column=0, sticky="nsew")

        def show(_=None):
            sel = lst.selection()
            prev.configure(state="normal")
            prev.delete("1.0", "end")
            if sel:
                c = cands[int(sel[0])]
                chapters = parse_timestamps(c["text"])
                lines = [f"{seconds_to_ts(ms / 1000):>9}  {t}" for ms, t in chapters]
                errs = validate_chapters(chapters, dur)
                prev.insert("1.0", "\n".join(lines) + ("\n\n⚠ " + "\n⚠ ".join(errs) if errs else ""))
            prev.configure(state="disabled")

        def use(_=None):
            sel = lst.selection()
            if not sel:
                return
            c = cands[int(sel[0])]
            on_choose(c)
            win.destroy()

        lst.bind("<<TreeviewSelect>>", show)
        lst.bind("<Double-1>", use)
        b = ttk.Frame(top)
        b.grid(row=4, column=0, sticky="e", pady=(8, 0))
        ttk.Button(b, text="Cancel", command=win.destroy).pack(side="right")
        ttk.Button(b, text="Use selected", command=use).pack(side="right", padx=6)
        if cands:
            lst.selection_set("0")
            lst.focus("0")

    def add_to_queue():
        job = {k: var.get().strip() for k, var in v.items()}
        job.update(parts=get_parts(), square_cover=square.get(), keep_source=keep.get(), fast_build=fast.get())
        if not job["title"]:
            messagebox.showwarning("Missing", "Book title is required.")
            return
        errs = check_parts(job["parts"])
        if errs:
            messagebox.showerror("Check the parts", "\n".join(errs))
            return
        if job["cover"] and not Path(job["cover"]).exists():
            messagebox.showerror("Cover", f"Cover file not found:\n{job['cover']}")
            return
        save_settings()
        job.update(id=uuid.uuid4().hex[:8], status="Waiting")
        with lock:
            jobs.append(job)
        save_queue()
        refresh_tree()
        log(f"Added to queue: {job['title']}" + (f" ({len(job['parts'])} parts)" if len(job["parts"]) > 1 else ""))
        clear_form()
        wake.set()

    # ---------------- worker ----------------
    def next_waiting():
        with lock:
            for j in jobs:
                if j["status"] == "Waiting":
                    return dict(j)
        return None

    def worker():
        while True:
            job = None if state["paused"] else next_waiting()
            if not job:
                ui_q.put(("idle",))
                wake.wait()
                wake.clear()
                continue
            missing = check_tools()
            if missing:
                ui_q.put(("tools", missing))
                state["paused"] = True
                ui_q.put(("paused",))
                continue
            jid = job["id"]
            state["running_id"] = jid
            ui_q.put(("status", jid, "Running"))
            log("=" * 50)
            log(f"Starting: {job['title']}")

            def progress(frac, label, jid=jid, title=job["title"]):
                ui_q.put(("progress", frac, f"{title} — {label}"))
                short = label.split(":")[0].replace("Step ", "")
                m = re.search(r"\(part (\d+/\d+)\)", label)
                if m:
                    short += f" part {m.group(1)}"
                pct = f" {int(frac * 100)}%" if frac is not None and label != "Done!" else ""
                ui_q.put(("status", jid, f"Running {short}{pct}"))

            try:
                final = make_audiobook(job, log, progress)
                log(f"✔ Created: {final}")
                ui_q.put(("status", jid, "Done"))
                ui_q.put(("done", str(final)))
            except Exception as e:
                log(f"✖ Failed: {job['title']}\n{e}")
                ui_q.put(("status", jid, "Failed"))
            state["running_id"] = None
            ui_q.put(("save",))

    # ---------------- UI loop ----------------
    def apply_title(video_title):
        if not v["title"].get():
            v["title"].set(book_title_from_video(video_title))

    def poll():
        try:
            while True:
                kind, *data = ui_q.get_nowait()
                if kind == "log":
                    write_log(data[0])
                elif kind == "progress":
                    frac, label = data
                    status.set(label)
                    if frac is None:
                        bar.configure(mode="indeterminate")
                        bar.start(15)
                    else:
                        bar.stop()
                        bar.configure(mode="determinate", value=frac)
                elif kind == "status":
                    set_status(*data)
                elif kind == "save":
                    save_queue()
                elif kind == "idle":
                    bar.stop()
                    bar.configure(mode="determinate", value=0)
                    status.set("Paused" if state["paused"] else "Idle — add a book to the queue")
                elif kind == "done":
                    if sys.platform == "win32" and not next_waiting():
                        subprocess.Popen(["explorer", "/select,", data[0]])
                elif kind == "paused":
                    pause_btn.configure(text="▶  Resume queue")
                elif kind == "tools":
                    messagebox.showerror("Missing tools", "Not found: " + ", ".join(data[0]) +
                                         "\n\nInstall them, make sure they are on PATH, then Resume.")
                elif kind == "error":
                    messagebox.showerror("Error", data[0])
                elif kind == "playlist":
                    pl_title, entries = data
                    if not entries:
                        messagebox.showwarning("From playlist", "No videos found in this playlist.")
                        continue
                    apply_title(pl_title or entries[0][1])
                    set_parts([{"url": u, "chapters_text": ""} for u, _ in entries])
                    log(f"Added {len(entries)} parts from the playlist. Looking for timestamps in each video...")
                    autofill_parts([(t, t["url"].get()) for t in tabs])
                elif kind == "info_auto":
                    tab, info = data
                    if tab not in tabs:
                        continue
                    i = tabs.index(tab) + 1
                    apply_title(info["title"])
                    if info["candidates"] and not tab_ts_text(tab):
                        best = info["candidates"][0]
                        set_tab_ts(tab, best["text"])
                        log(f"Part {i}: loaded {best['count']} timestamps from the {best['source'].lower()}.")
                    elif not info["candidates"]:
                        log(f"Part {i}: no timestamps in the video itself.")
                elif kind == "info":
                    tab, info, with_comments = data
                    if tab not in tabs:
                        continue
                    set_fetching(tab, False)
                    apply_title(info["title"])
                    cands = info["candidates"]
                    name = nb.tab(tab["frame"], "text").strip()

                    def choose(c, tab=tab, name=name):
                        set_tab_ts(tab, c["text"])
                        log(f"{name}: using timestamps from {c['source'].lower()} by "
                            f"{c['author'] or '?'} ({c['count']} chapters).")
                    if with_comments:
                        if cands:
                            pick_candidate(info, choose)
                        else:
                            log(f"{name}: no usable timestamp lists found in the comments.")
                    elif cands:
                        best = cands[0]
                        set_tab_ts(tab, best["text"])
                        log(f"{name}: loaded {best['count']} chapters from the {best['source'].lower()}. "
                            "Not right? Click 'Find in comments'.")
                    else:
                        log(f"{name}: no timestamps in the video itself - searching the comments...")
                        fetch_info(tab, True)
                elif kind == "info_error":
                    tab, msg = data
                    if tab in tabs:
                        set_fetching(tab, False)
                    messagebox.showerror("Fetch info", msg)
        except queue.Empty:
            pass
        root.after(100, poll)

    def on_close():
        if state["running_id"] and not messagebox.askyesno(
                "Quit?", "A book is being processed right now.\nQuit anyway? (it will restart next time)"):
            return
        save_queue()
        root.destroy()

    root.protocol("WM_DELETE_WINDOW", on_close)
    refresh_tree()
    if any(j["status"] == "Waiting" for j in jobs):
        log(f"Resuming saved queue ({sum(j['status'] == 'Waiting' for j in jobs)} waiting).")
    threading.Thread(target=worker, daemon=True).start()
    poll()
    root.mainloop()


if __name__ == "__main__":
    main()
