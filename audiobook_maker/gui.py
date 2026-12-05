"""
The tkinter window: book form, parts tabs, queue and log.
"""
import json
import queue
import re
import subprocess
import sys
import threading
from pathlib import Path

from .builder import check_parts, job_parts, make_audiobook
from .process import check_tools
from .timestamps import combine_parts, combine_parts_detailed, parse_timestamps, seconds_to_ts, validate_chapters
from .youtube import BROWSERS, COOKIES, book_title_from_video, fetch_playlist, fetch_video_info, update_ytdlp


# queue.json and settings.json live in the project folder (one level above this package)
HERE = Path(__file__).resolve().parent.parent


SETTINGS = HERE / "settings.json"


QUEUE_FILE = HERE / "queue.json"


EXAMPLE = """0:00 Opening
1:33 Chapter 1 - Part 1: The Birthday
44:41 Chapter 2
..."""


FORM_KEYS = ("title", "author", "comment", "genre", "cover", "out_dir", "bitrate")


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

    # The timestamps box shows a grey example while it is empty ("placeholder").
    # tab["placeholder"] says whether the box currently shows the example or real text.
    def tab_ts_text(tab):
        return "" if tab["placeholder"] else tab["ts"].get("1.0", "end").strip()

    def show_placeholder(tab):
        tab["ts"].delete("1.0", "end")
        tab["ts"].insert("1.0", EXAMPLE)
        tab["ts"].configure(foreground="gray")
        tab["placeholder"] = True

    def set_tab_ts(tab, text):
        if not text:
            show_placeholder(tab)
            return
        tab["ts"].delete("1.0", "end")
        tab["ts"].insert("1.0", text)
        tab["ts"].configure(foreground="black")
        tab["placeholder"] = False

    def on_ts_focus_in(tab):
        if tab["placeholder"]:          # clicking into the box removes the example
            tab["ts"].delete("1.0", "end")
            tab["ts"].configure(foreground="black")
            tab["placeholder"] = False

    def on_ts_focus_out(tab):
        if not tab["ts"].get("1.0", "end").strip():   # left empty: show the example again
            show_placeholder(tab)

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
        tab["ts"].bind("<FocusIn>", lambda e: on_ts_focus_in(tab))
        tab["ts"].bind("<FocusOut>", lambda e: on_ts_focus_out(tab))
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
