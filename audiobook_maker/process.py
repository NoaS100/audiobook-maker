"""
Running external programs (yt-dlp, ffmpeg, ffprobe) and reading their output.
"""
import os
import shutil
import subprocess
import sys


NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# make yt-dlp (a Python program) print UTF-8 on Windows, so "you're" isn't garbled
CHILD_ENV = dict(os.environ, PYTHONIOENCODING="utf-8", PYTHONUTF8="1")


def run_streaming(cmd, on_line, explain=None):
    """
    Run a program and call on_line(line) for every line it prints, while it runs.
    On failure raises RuntimeError with the last lines of output. If explain(text) is
    given and returns a message, that friendlier message is used instead.
    """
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
        raise RuntimeError((explain and explain(text)) or f"Command failed ({cmd[0]}):\n" + text)


def check_tools():
    missing = [t for t in ("ffmpeg", "ffprobe") if not shutil.which(t)]
    if not shutil.which("yt-dlp"):
        try:
            subprocess.run([sys.executable, "-m", "yt_dlp", "--version"], capture_output=True,
                           check=True, creationflags=NO_WINDOW, env=CHILD_ENV)
        except Exception:
            missing.append("yt-dlp")
    return missing


def format_duration(sec):
    m, s = divmod(int(sec), 60)
    return f"{m}m {s:02d}s" if m else f"{s}s"
