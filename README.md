<img src="assets/logo.svg" alt="" width="72" align="left" hspace="12">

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
* Dark and light theme, following your Windows setting by default.

![screenshot](docs/screenshot.png)

<sub>Light theme: [docs/screenshot-light.png](docs/screenshot-light.png)</sub>

## Two ways to run it

* **Windows app** - the original. Plug the player into your PC.
* **Web app in Docker** - prepare chapters on your server, then write them to
  the player from your phone. See [Running it on a server](#running-it-on-a-server).

## Download

Grab **AudiobookshelfShokz.exe** from the
[latest release](../../releases/latest) and run it - no Python needed. Each
release is built on a Windows runner by
[the release workflow](.github/workflows/release.yml) and ships a SHA256
checksum next to the executable.

The build is not code-signed, so Windows SmartScreen may warn about an unknown
publisher; choose *More info -> Run anyway*, or check the checksum first.

## Install from source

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

The download is checked against the SHA-256 digest published for it before
anything is unpacked, and only `ffmpeg.exe` and `ffprobe.exe` are taken out of
the archive. If the checksum cannot be fetched or does not match, nothing is
installed - see [`NOTICE.md`](NOTICE.md) for what that check is and is not worth.

### Optional: build a standalone .exe

```
pip install pyinstaller
build_exe.bat
```

The result is `dist\AudiobookshelfShokz.exe`, which runs without a Python
installation.

## Using it

1. **Connect** — enter your server address (e.g. `abs.example.com`, or
   `nas.local:13378`) and sign in. See [Signing in](#signing-in) below.
2. **Pick the book** — the list shows the books you have in progress. The search
   box finds any other book in your libraries.
3. **Check the plan** — the right-hand panel lists exactly which chapters will be
   written, how much playback time that is and how much has to be downloaded.
   Change *Playback time (h)* to get more or less.
4. **Choose the output folder** — point it straight at the Shokz drive (e.g.
   `E:\`) or at a folder on your PC.
5. **Download & convert** — the log shows every file as it is written.

## Signing in

Two options, selectable with *Sign in with*:

* **API key** (recommended). In Audiobookshelf go to *Settings → Users → API
  Keys*, create a key, and paste it in. Nothing else is stored, the key can be
  revoked from the server at any time, and it does not expire on its own.
* **Password.** Your password is used once to sign in and is never written to
  disk. Audiobookshelf 2.26+ hands out a short-lived access token plus a refresh
  token; the app renews the access token in the background, so you stay signed
  in between sessions without re-entering anything.

*Tools → Sign out* deletes the stored key and tokens from this computer.

### About the connection

* An address without a scheme is treated as **`https://`**. There is no
  automatic fallback to plain HTTP — that is how passwords end up on the wire in
  the clear.
* If you deliberately type `http://`, the app warns you once before sending
  anything and shows *unencrypted HTTP* in the status bar while connected.
* TLS certificates are always verified. For a server with a private or
  self-signed certificate use *Tools → Server certificate…* and select its CA
  file, rather than turning verification off.
* Credentials are only ever sent in the `Authorization` header, never in the
  URL, so they cannot show up in server or proxy access logs.

### Options

| Option | What it does |
| --- | --- |
| Playback time (h) | How much listening material to prepare. Default 2 h. Chapters are added whole until the target is reached. |
| kbit/s | MP3 bitrate. 64 kbit/s mono is plenty for speech and keeps the 4 GB player roomy. |
| Mono | Downmix to one channel (halves the file size; audiobooks are near-mono anyway). |
| Start at current position | Cuts the *first* chapter at your exact progress instead of starting it from the beginning. |
| Sub-folder per book | Writes into `<output>\<Book title>\` instead of directly into the output folder. |
| Delete old mp3s first | Removes the `.mp3` files already in the target folder before writing (asks first). Handy for wiping last week's session off the player. |
| Loudness | Brings every book to the same perceived level. See [Loudness matching](#loudness-matching). |
| Appearance | *System* follows your Windows light/dark setting; *Light* and *Dark* force one. |

### Tips for the OpenSwim

* The player sorts by the order files were written to the FAT file system, which
  is exactly the order this app writes them — so `001…` plays first.
* Copy to the player with the app itself (set the output folder to the drive) so
  the order is preserved. Copying a whole folder in Explorer can scramble it.
* Keep *Sub-folder per book* on if you want to keep several books apart; turn it
  off to write straight into the player's root.

## Running it on a server

The web version does the downloading and converting on your NAS and lets a
phone write the finished chapters straight onto the player - plug the Shokz
into the phone with a USB-C adapter on the way to the pool.

### From the TrueNAS Apps UI

The published image means no shell is needed. In **Datasets**, add a dataset
for the data (say `apps/shokz-sync`) and set its owner to the `apps` user.
Then **Apps → Discover Apps → Custom App → Install via YAML** and paste:

```yaml
services:
  shokz-sync:
    image: ghcr.io/krfritsch/audiobookshelf-for-shokzopenswim:latest
    restart: unless-stopped
    user: "568:568"          # the TrueNAS apps user, which owns the dataset
    ports:
      - "8777:8000"
    volumes:
      - /mnt/YOURPOOL/apps/shokz-sync:/data
    environment:
      ABS_URL: "https://audiobookshelf.example.com"
      ABS_API_KEY: "paste-an-api-key"
      APP_PASSWORD: "something-long"
```

The image is tested on every build under both uid 1000 and uid 568, against a
volume owned by that user.

### Or from a shell

```bash
git clone https://github.com/krFritsch/Audiobookshelf-for-ShokzOpenSwim
cd Audiobookshelf-for-ShokzOpenSwim
# edit docker-compose.yml: ABS_URL, ABS_API_KEY, APP_PASSWORD, and the volume
docker compose up -d
```

On TrueNAS SCALE, point the volume at a dataset (`/mnt/tank/apps/shokz-sync`)
and publish port 8000. One volume holds the settings, the download cache and
the prepared exports, so upgrades keep them.

The container runs as UID 1000, so give it the dataset:
`chown -R 1000:1000 /mnt/tank/apps/shokz-sync`. If you forget, the app says so
on start-up rather than failing later with a write error.

| Variable | What it does |
| --- | --- |
| `ABS_URL` | Your Audiobookshelf address. Omit to configure it in the page instead. |
| `ABS_API_KEY` | An API key from *Settings → Users → API Keys*. |
| `APP_PASSWORD` | A shared password for the page. **Set this** unless nothing but you can reach the port. |
| `ABS_HOURS`, `ABS_BITRATE`, `ABS_NORMALIZE`, `ABS_LOUDNESS_TARGET` | Defaults for the options. |

### Writing to the player from a phone

The page writes files onto the player through the browser's File System Access
API. Two conditions, and both are worth knowing before you set this up:

* **Chrome on Android.** Firefox and iOS Safari do not implement the API.
* **A secure context** - `https://`, or `http://localhost`. A plain
  `http://192.168.x.x` address will *not* work, and the button will be
  disabled. Reaching the server through Tailscale (which issues real
  certificates) solves this and remote access at the same time.

When those are not met the page falls back to **Download as ZIP**; extract it
onto the player with a file manager. That path works in any browser, but the
order the files land in is then up to the extractor, and the OpenSwim plays in
the order files were written rather than by name.

Writing goes one file at a time, in order, which is what keeps the chapter
sequence right.

> **Keep it off the open internet.** The server holds an Audiobookshelf API
> key. Put it behind a VPN, and set `APP_PASSWORD`.

## Choosing where to start

The start point comes from your Audiobookshelf progress by default. Tap
**Start at** to pick any chapter instead - useful when you want to re-listen,
or to skip ahead. Your choice overrides the position held on the server; it
does not change anything stored there.

## Loudness matching

Audiobooks arrive mastered at very different levels. On a bone-conduction
player underwater - quiet to begin with, in a noisy pool, with the buttons out
of reach - that difference is the difference between comfortable and unusable.

Each export is measured once (EBU R128 / ITU-R BS.1770, in LUFS) and brought to
a target, **-16 LUFS** by default:

| Target | Why |
| --- | --- |
| -14 LUFS | Loudest. Streaming level - for noisy pools. |
| **-16 LUFS** | **Default.** The Apple Books audiobook level. |
| -18 LUFS | Gentle, close to the Audible/ACX range. |
| -23 LUFS | Broadcast EBU R128. Usually too quiet to swim to. |

**One gain per book, not per chapter.** The whole export is measured once and
every chapter is moved by that same amount. Normalising each chapter on its own
would drag a whispered chapter up and push a loud one down, flattening the
contrast the narrator intended and making it sound as though someone nudged the
volume knob between tracks. So a loud chapter still lands above the target and a
quiet one below it - it is the *book* that hits the target, which is what makes
two different books match.

Measurement samples the export rather than decoding all of it - a few minutes
spread across it, which matches an exhaustive measurement to within about
0.01 LU on speech and keeps the wait at a couple of seconds however much audio
you asked for.

Peaks that the boost would push past -1.5 dBTP are caught by a limiter. That
headroom is deliberate: MP3 encoding overshoots the decoded waveform, so
normalising right up to 0 dB reintroduces clipping after encoding.

Turn the switch off to keep each book at the level its publisher mastered it at.

## Books without chapter marks

If a book has no chapters at all, the app falls back to:

* one file = one chapter, when the book consists of several audio files, or
* fixed 15-minute parts, when the book is a single unchaptered file.

## Where things are stored

| Path | Contents |
| --- | --- |
| `%APPDATA%\AbsShokz\settings.json` | Server, username, API key or tokens, options |
| `%LOCALAPPDATA%\AbsShokz\cache` | Downloaded source files (*Tools → Clear download cache*) |
| `%LOCALAPPDATA%\AbsShokz\tools` | ffmpeg, if downloaded by the app |

Credentials are stored unencrypted in your user profile, like most desktop
clients, but the file is created readable by your account only (`0600`, and
`0700` on the folder). On Windows it additionally sits inside `%APPDATA%`, which
is already restricted to your user. Use *Tools → Sign out* to remove it.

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
| `abs_shokz/gui.py` | CustomTkinter window |
| `abs_shokz/widgets.py` | List, table, card and dialog widgets CustomTkinter lacks |

## License

MIT — see [`LICENSE`](LICENSE). Do what you like with it.

ffmpeg is **not** bundled with this project; it is started as a separate
program. If you build a release that includes `ffmpeg.exe`, note that the common
Windows builds are GPL-3.0 and that redistributing them carries obligations —
see [`NOTICE.md`](NOTICE.md) for the details, the licenses of the Python
dependencies, and the trademark notice.

Not affiliated with, endorsed by, or sponsored by Shokz or the Audiobookshelf
project.
