# Audiobook Maker 🎧

Turns YouTube videos with timestamps into M4B audiobooks with chapters and a cover, ready for Apple Books.
A book split across several videos is joined into one file with one set of chapters.
Add as many books as you want to the queue. They are processed one after another.

## Setup (once)
1. Install Python if you don't have it:  `winget install Python.Python.3.12`
2. yt-dlp and ffmpeg must be on PATH:   `winget install yt-dlp.yt-dlp Gyan.FFmpeg`
3. Get the code: `git clone https://github.com/NoaS100/audiobook-maker.git`. To update later, run `git pull` inside the folder.

## Usage
1. Double-click **Audiobook Maker.bat**
2. Under **Audio**, paste the YouTube link and click **Fetch info**. This pulls the title and the timestamps from the video's chapters or description. If there are none, it searches the comments automatically.
   - **🔍 Find in comments** searches the comments anytime. It shows the timestamp lists it found, best first, with likes, chapter count and how much of the video each one covers. Random comments ("3:45:12 this part made me cry"), out-of-order lists, lists that run past the end of the video and duplicates are filtered out.
   - Or paste the timestamps manually.
3. Book in several videos? See *Books in several parts* below.
4. Fill in the title, author and comment. Pick a cover, or leave it empty to use the YouTube thumbnail.
5. **Check chapters** to preview, then **Add to queue**. The form clears, so you can add the next book right away.
6. The queue starts automatically and moves to the next book when one finishes.

### Books in several parts
- **➕ Add part** adds a tab for the next video. Each tab has its own link and its own timestamps, written as they appear in *that* video (starting from 0:00).
- **📃 From playlist...** (or paste a playlist link and click Fetch info) creates one tab per video and fills in timestamps from each video's description.
- When the book is built, the parts are downloaded, joined in order, and every part's timestamps are shifted by the length of the parts before it.
- A chapter that continues into the next video (for example `0:00 Chapter 5 (continued)` at the start of part 2) stays **one** chapter.
- A part with no timestamps continues the previous chapter. If no part has timestamps, each part becomes one chapter (`Part 1`, `Part 2`, ...).
- **Check chapters** shows how the parts will be combined.

### Queue controls
- **▲ / ▼** change the order
- **Edit** moves a waiting or failed book back into the form
- **Remove**, **Retry failed**, **Clear finished**
- **Pause queue** lets the current book finish, then stops
- The queue is saved in `queue.json`. If you close the app, it picks up where it stopped next time.

## Fast mode
**Fast (no re-encoding)** is on by default. The app downloads YouTube's AAC audio, the same format Apple Books uses, and packs it into the M4B as is. A 20-hour book is built in about a minute instead of an hour. Quality is whatever YouTube provides (about 128k).
If a video has no AAC version, the app converts it automatically, which is slower.
Turn fast mode off only if you want a smaller file (e.g. Quality 64k). This converts the audio and takes much longer.

## "Sign in to confirm you're not a bot"
YouTube sometimes blocks downloads that aren't from a logged-in user. To fix it:
1. In **YouTube login**, choose a browser where you are logged in to YouTube. **Firefox** works best on Windows.
   Chrome and Edge on Windows often block other programs from reading their cookies. If you use them, close the browser completely before downloading.
2. Click **Update yt-dlp**. YouTube changes often, and old yt-dlp versions get blocked more.
3. If neither works: export a `cookies.txt` file from your browser (e.g. with the "Get cookies.txt LOCALLY" extension, while on youtube.com) and choose **cookies.txt file...**.

The choice is saved and used for every download.

## Timestamp format
```
0:00 Opening
1:33 Chapter 1 - Part 1: The Birthday
44:41 Chapter 2
12:42:17 Epilogue
```
- The last chapter's end is set automatically from the audio length.
- Two lines with the same time are merged into one chapter (`Part 1: X` + `Chapter 1` → `Chapter 1 - Part 1: X`).
- Lines without a time are ignored, so you can paste the whole video description.

## For developers: code layout
```
audiobook_maker/
  __main__.py    start the app:  python -m audiobook_maker
  gui.py         the tkinter window
  server.py      the web API (FastAPI) for the coming React frontend
  jobqueue.py    the book queue: saved list + background worker (no GUI code)
  builder.py     make_audiobook: YouTube links -> finished M4B
  youtube.py     yt-dlp: video info, comments, playlists, login, error messages
  media.py       ffprobe/ffmpeg helpers: duration, codec, chapters file
  timestamps.py  reading timestamps and building the chapter list (pure logic)
  process.py     running external programs and reading their output
tests/           pytest tests
```
Dependencies only point down the list: `gui` and `server` use `jobqueue` and `builder`, which use `youtube`/`media`, which use `timestamps`/`process`.

## For developers: the web API
The same queue, reachable over HTTP, for the React frontend we are building.
```
pip install -r requirements.txt
python -m audiobook_maker.server
```
Open http://127.0.0.1:8000/docs to see every endpoint and try it in the browser.
Stop the server with Ctrl+C. Don't run the server and the window at the same time: they share `queue.json`.

## For developers: tests
The tests check the timestamp parsing, the chapter logic, the queue and the web API (no YouTube or ffmpeg needed).
```
pip install -r requirements.txt
python -m pytest
```
