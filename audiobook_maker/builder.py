"""
make_audiobook: the whole process from YouTube links to a finished M4B file.
"""
import re
import time
from pathlib import Path

from .media import build_ffmetadata, can_copy_audio, probe_duration_ms
from .process import format_duration, run_streaming
from .timestamps import combine_parts, parse_timestamps, seconds_to_ts, validate_chapters
from .youtube import explain_ytdlp_error, ytdlp_cmd


BAD_FILENAME_CHARS = re.compile(r'[<>:"/\\|?*]')


def safe_name(text):
    return BAD_FILENAME_CHARS.sub("", text).strip().rstrip(".")


def glob_escape(text):
    return re.sub(r"([\[\]*?])", r"[\1]", text)


def job_parts(job):
    """Parts of a job: [{'url', 'chapters_text'}]. Supports old single-link jobs."""
    if job.get("parts"):
        return job["parts"]
    return [{"url": job.get("url", ""), "chapters_text": job.get("chapters_text", "")}]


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
        run_streaming(cmd + [part["url"]], on_dl, explain=explain_ytdlp_error)
        found = [p for p in out_dir.glob(f"{glob_escape(stem)}.*")
                 if p.suffix.lower() not in (".part", ".jpg", ".webp", ".png", ".ytdl")]
        if not found:
            raise RuntimeError(f"Download finished but the audio file was not found ({stem}).")
        audios.append(found[0])
        mb = found[0].stat().st_size / 1e6
        log(f"Audio: {found[0].name} ({mb:.0f} MB)")
    log(f"Download took {format_duration(time.time() - t0)}.")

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
    run_streaming(cmd, on_ff)
    log(f"Building the M4B took {format_duration(time.time() - t1)}.")

    if not job.get("keep_source"):
        for p in audios + [chapters_file, temp_cover, list_file]:
            if p and p.exists():
                p.unlink()
        log("Temporary files deleted.")
    progress(1, "Done!")
    return final
