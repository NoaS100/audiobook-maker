"""
Tests for reading timestamps and building the chapter list.

Run from the project folder:
    python -m pytest
"""
from audiobook_maker import timestamps as abm


def titles(text):
    """Only the chapter names, in order."""
    return [t for _, t in abm.parse_timestamps(abm.extract_timestamp_lines(text))]


def times(text):
    """Only the start times in seconds, in order."""
    return [ms // 1000 for ms, _ in abm.parse_timestamps(abm.extract_timestamp_lines(text))]


# ---------------------------------------------------------------------------
# Things that already work - these protect them from breaking
# ---------------------------------------------------------------------------

def test_basic_lines():
    text = "0:00 Opening\n1:33 Chapter 1\n1:02:03 Chapter 2"
    assert abm.parse_timestamps(text) == [(0, "Opening"), (93_000, "Chapter 1"), (3_723_000, "Chapter 2")]


def test_part_name_on_same_time_is_merged_after_chapter():
    text = "1:33 Part 1: The Birthday\n1:33 Chapter 1"
    assert titles(text) == ["Chapter 1 - Part 1: The Birthday"]


def test_brackets_around_time_are_removed_but_real_brackets_stay():
    text = "(2:10) - Chapter 3\n3:00 Chapter 2 (continued)"
    assert titles(text) == ["Chapter 3", "Chapter 2 (continued)"]


def test_line_with_time_only_gets_next_chapter_number():
    text = "0:00 Chapter 4\n10:00"
    assert titles(text) == ["Chapter 4", "Chapter 5"]


def test_inline_catalog_with_titles_after_times():
    text = "0:00 Opening 1:33 Chapter 1 44:41 Chapter 2"
    assert titles(text) == ["Opening", "Chapter 1", "Chapter 2"]


def test_split_book_continued_chapter_is_joined():
    parts = ["0:00 Opening\n0:30 Chapter 1", "0:00 Chapter 1 (continued)\n0:40 Chapter 2"]
    assert abm.combine_parts(parts, [100_000, 80_000]) == [
        (0, "Opening"), (30_000, "Chapter 1"), (140_000, "Chapter 2")]


# ---------------------------------------------------------------------------
# Bug 1: a chapter name that is only a number ("9") should become "Chapter 9"
# ---------------------------------------------------------------------------

def test_number_only_title_becomes_chapter_n():
    text = "0:00 1\n25:10 2\n3:25:49 9"
    assert titles(text) == ["Chapter 1", "Chapter 2", "Chapter 9"]


def test_number_with_punctuation_becomes_chapter_n():
    text = "0:00 1.\n10:00 #2\n20:00 3)\n30:00 - 4 -"
    assert titles(text) == ["Chapter 1", "Chapter 2", "Chapter 3", "Chapter 4"]


def test_number_inside_a_real_title_is_left_alone():
    text = "0:00 Part 1\n10:00 1984 begins\n20:00 Chapter 12"
    assert titles(text) == ["Part 1", "1984 begins", "Chapter 12"]


# ---------------------------------------------------------------------------
# Bug 2: chapters disappear when two chapters are written on one line
# (only the first time on a line was read)
# ---------------------------------------------------------------------------

def test_two_chapters_on_one_line_are_both_kept():
    text = "15 5:41:38\n16 6:10:44 17 6:39:50\n18 7:06:38"
    assert times(text) == [20498, 22244, 23990, 25598]


def test_time_range_on_one_line_is_one_chapter():
    # "start - end" is a range, not two chapters
    text = "0:00 - 1:33 Opening\n1:33 - 44:41 Chapter 1"
    assert titles(text) == ["Opening", "Chapter 1"]
    assert times(text) == [0, 93]


# ---------------------------------------------------------------------------
# Bug 3: inline catalog where the name comes BEFORE the time
# ("Chapter 1: 0:00 | Chapter 2: 45:12") gave each time the next chapter's name
# ---------------------------------------------------------------------------

def test_inline_catalog_with_titles_before_times():
    text = "Chapter 1: 0:00 | Chapter 2: 45:12 | Chapter 3: 1:30:00"
    assert abm.parse_timestamps(abm.extract_timestamp_lines(text)) == [
        (0, "Chapter 1"), (2_712_000, "Chapter 2"), (5_400_000, "Chapter 3")]
