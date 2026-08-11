# Third-party components

This project itself is MIT licensed (see `LICENSE`). It uses the following
components, none of which are redistributed as part of this repository.

## ffmpeg — used, not bundled

The conversion is done by **ffmpeg**, which this program starts as a separate
process. No ffmpeg binary is included in this repository or in the executable
built by `build_exe.bat`; you install it yourself, or let the app fetch it via
*Tools → Download ffmpeg (Windows)*.

FFmpeg is LGPL-2.1-or-later by default, but builds configured with
`--enable-gpl` are GPL. The Windows build the app can download for you
(gyan.dev "essentials") is configured with `--enable-gpl --enable-version3`
and is therefore **GPL-3.0**.

> **If you redistribute ffmpeg, the GPL applies to you.** Shipping a release
> archive or an installer that contains `ffmpeg.exe` means you are distributing
> GPL-3.0 binaries, which obliges you to include the GPL text and to offer the
> corresponding source. Keeping ffmpeg a separate download — as this project
> does — avoids that entirely.

The in-app downloader fetches the archive over HTTPS and checks it against the
SHA-256 digest the publisher states for it
(`ffmpeg-release-essentials.zip.sha256`) before anything is unpacked. A download
that does not match is deleted and nothing is installed. The digest cannot be
pinned in this repository, because the download URL always serves the newest
build — a hard-coded hash would reject a legitimate download the day ffmpeg next
releases. Note what this does and does not buy you: it protects against a
corrupted or truncated transfer and against a tampered archive, but since the
digest comes from the same site as the archive, it is not a defence against
gyan.dev itself being compromised.

The MP3 encoder used is `libmp3lame` (LAME), which is LGPL-2.1. The MP3 patents
expired in 2017, so no patent licence is required for encoding.

## Python dependencies

| Component | License |
| --- | --- |
| [CustomTkinter](https://github.com/TomSchimansky/CustomTkinter) | MIT |
| [darkdetect](https://github.com/albertosottile/darkdetect) | BSD-3-Clause |
| [packaging](https://github.com/pypa/packaging) | Apache-2.0 / BSD-2-Clause |
| [requests](https://github.com/psf/requests) | Apache-2.0 |
| [urllib3](https://github.com/urllib3/urllib3) | MIT |
| [certifi](https://github.com/certifi/python-certifi) | MPL-2.0 |
| [charset-normalizer](https://github.com/jawah/charset_normalizer) | MIT |
| [idna](https://github.com/kjd/idna) | BSD-3-Clause |
| Python, Tkinter / Tcl-Tk | PSF / BSD-style |

## Audiobookshelf

[Audiobookshelf](https://www.audiobookshelf.org/) is GPL-3.0. This project uses
only its public HTTP API and contains none of its code, so its copyleft does not
extend to this project.

## Trademarks

*Shokz* and *OpenSwim* are trademarks of their respective owner.
*Audiobookshelf* is the name of the upstream project. They are used here only to
describe what this tool is compatible with. This project is **not affiliated
with, endorsed by, or sponsored by** Shokz or the Audiobookshelf project.
