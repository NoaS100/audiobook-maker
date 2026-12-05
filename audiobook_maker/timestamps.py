"""
Reading timestamps, naming chapters and joining the chapters of a book split
across several videos. Pure logic: no external programs, no files.
"""
import re


TS_RE = re.compile(r"(?<![\d:])(?:(\d{1,2}):)?(\d{1,3}):(\d{2})(?:[.,](\d{1,3}))?(?![\d:])")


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


CHAPTER_WORDS = re.compile(r"\b(chapter|ch\.?|part|prologue|epilogue|opening|intro|credits|book)\b|פרק|חלק",
                           re.IGNORECASE)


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


CONTINUED_RE = re.compile(r"[\(\[]?\s*(continued|cont\.?|con't|cont'd)\s*[\)\]]?", re.IGNORECASE)


def normalize_title(title):
    t = CONTINUED_RE.sub("", title.lower())
    return re.sub(r"[^\w]+", " ", t).strip()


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
            joined = j == 0 and bool(titles) and normalize_title(title) == normalize_title(titles[-1])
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
