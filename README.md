# Audiobookshelf for Shokz OpenSwim

A small Windows GUI that takes the audiobook you are currently listening to on
[Audiobookshelf](https://www.audiobookshelf.org/), grabs the chapter you stopped
at plus the following ones — enough for a set amount of playback time (2 hours by
default) — and writes them out as **one mp3 per chapter**, ready to drop onto a
Shokz OpenSwim.

* The current chapter is taken from your **listening progress on the server**;
  you never pick it by hand.
* **m4b books are split automatically.** A chapter that spans several source
  files is stitched back together into a single mp3.
* Files are named `001 - Chapter title.mp3`, so the player keeps them in order.
* Downloaded source files are cached, so preparing the next 2 hours of the same
  book costs no extra download.

![screenshot](docs/screenshot.png)

## Install

1. Install [Python 3.9+](https://www.python.org/downloads/windows/) (tick
   *Add python.exe to PATH* in the installer).
2. Download or clone this repository.
3. Open a command prompt in the folder and run:

   ```
   pip install -r requirements.txt
   python main.py
   ```

You also need **ffmpeg**. If it is not on your PATH, the app can fetch it for
you: *Tools → Download ffmpeg (Windows)*. It is stored in
`%LOCALAPPDATA%\AbsShokz\tools` and used automatically from then on.

### Optional: build a standalone .exe

```
pip install pyinstaller
build_exe.bat
```

The result is `dist\AudiobookshelfShokz.exe`, which runs without a Python
installation.

## Using it

1. **Connect** — enter your server address (e.g. `http://nas.local:13378`), your
   username and password, then press *Connect*. The access token is stored in
   `%APPDATA%\AbsShokz\settings.json`, so the password is only needed once.
2. **Pick the book** — the list shows the books you have in progress. The search
   box finds any other book in your libraries.
3. **Check the plan** — the right-hand panel lists exactly which chapters will be
   written, how much playback time that is and how much has to be downloaded.
   Change *Playback time (h)* to get more or less.
4. **Choose the output folder** — point it straight at the Shokz drive (e.g.
   `E:\`) or at a folder on your PC.
5. **Download & convert** — the log shows every file as it is written.

### Options

| Option | What it does |
| --- | --- |
| Playback time (h) | How much listening material to prepare. Default 2 h. Chapters are added whole until the target is reached. |
| kbit/s | MP3 bitrate. 64 kbit/s mono is plenty for speech and keeps the 4 GB player roomy. |
| Mono | Downmix to one channel (halves the file size; audiobooks are near-mono anyway). |
| Start at current position | Cuts the *first* chapter at your exact progress instead of starting it from the beginning. |
| Sub-folder per book | Writes into `<output>\<Book title>\` instead of directly into the output folder. |
| Delete old mp3s first | Removes the `.mp3` files already in the target folder before writing (asks first). Handy for wiping last week's session off the player. |

### Tips for the OpenSwim

* The player sorts by the order files were written to the FAT file system, which
  is exactly the order this app writes them — so `001…` plays first.
* Copy to the player with the app itself (set the output folder to the drive) so
  the order is preserved. Copying a whole folder in Explorer can scramble it.
* Keep *Sub-folder per book* on if you want to keep several books apart; turn it
  off to write straight into the player's root.

## Books without chapter marks

If a book has no chapters at all, the app falls back to:

* one file = one chapter, when the book consists of several audio files, or
* fixed 15-minute parts, when the book is a single unchaptered file.

## Where things are stored

| Path | Contents |
| --- | --- |
| `%APPDATA%\AbsShokz\settings.json` | Server, username, access token, options |
| `%LOCALAPPDATA%\AbsShokz\cache` | Downloaded source files (*Tools → Clear download cache*) |
| `%LOCALAPPDATA%\AbsShokz\tools` | ffmpeg, if downloaded by the app |

The access token is stored in plain text in your user profile — the same as most
desktop clients. Use *Tools* → delete `settings.json` if you want it gone.

## Running the tests

```
python -m unittest discover -s tests
```

The chapter-selection tests run anywhere; the conversion tests are skipped
automatically when ffmpeg is not installed.

## Layout

| File | Purpose |
| --- | --- |
| `abs_shokz/absclient.py` | Audiobookshelf REST calls (login, books, progress, file download) |
| `abs_shokz/planning.py` | Picks the chapters and maps them onto source-file time ranges |
| `abs_shokz/ffmpeg_tools.py` | Finds/installs ffmpeg, cuts and encodes the mp3s |
| `abs_shokz/pipeline.py` | Download + convert job with progress reporting |
| `abs_shokz/gui.py` | Tkinter window |
