# Tonearm

A self-hosted music player for curators: people who keep several versions of
the same record (CD, SACD, vinyl rips, tape transfers, remasters) and care
about where each one came from, with no compromise to sound quality.

- **Core** runs on your Linux box or NAS: library, versions, provenance, web app, streaming.
- **Endpoints**: DLNA renderers (Eversolo DMP-A8), Apple TVs over AirPlay, and
  Windows PCs running **Tonearm Agent**.
- Control everything from the web app on any phone, tablet or computer.

## What reaches each endpoint

| Endpoint | PCM | DSD | Gapless | Volume |
|---|---|---|---|---|
| Eversolo / DLNA renderer | Original file, byte for byte | Original DSF/DFF, native | Yes, next track pre-loaded (SetNextAVTransportURI) | Yes, synced both ways, with mute |
| Windows (Tonearm Agent) | Bit-perfect, ASIO or WASAPI exclusive | Native DSD through ASIO (up to DSD512), otherwise DoP | Yes, within the same format | On your DAC (bit-perfect path) |
| Apple TV (AirPlay) | Converted to 16/44.1 (AirPlay's limit) | Converted to PCM | Yes, one continuous stream | Yes |

The Now Playing screen shows the full signal path and a quality lamp:
**Bit-perfect** (amber), **Lossless**, or **Converted** (any resampling, dither or DSD→PCM).

Notes:
- A renderer that doesn't advertise a format gets a FLAC repackage at the original
  rate and depth (lossless). DST-compressed DFF has no raw DSD, so it is decoded to PCM.
- A format change between tracks (e.g. 44.1 → 96 kHz, PCM → DSD) reopens the
  Windows device, as with any bit-perfect player; same-format tracks are seamless.
- AirPlay shows album-level info on the Apple TV, and pause/seek restart the
  stream (about 1-2 s), since gapless needs one continuous stream.
- Eversolo volume: Tonearm sends DLNA volume commands, the same as other control
  apps, and picks up changes made on the device. The volume is applied inside
  the Eversolo; the file still arrives untouched.
- Eversolo display: each track (including the pre-loaded next one) carries title,
  artist, album, album artist, year, genre and your chosen cover (1200 px JPEG,
  DLNA JPEG_LRG profile, cache-busted when you change it). How the screen lays
  that out is up to the Eversolo's firmware.

## Versions and provenance

Albums are assembled from **tags, not folders**. Pieces of one release spread
across folders or shares are merged when they fit together (no duplicate
disc/track numbers, same format, no conflicting catalog number, year or
MusicBrainz release). Two complete copies of the same title stay separate
versions. Versions are grouped into **works** by MusicBrainz release-group ID,
or by artist and title with edition text stripped ("2011 Remaster", "[24-96]", "SACD").

Each version can record, without touching your files:
- Source medium (CD, SACD, DVD-Audio, Blu-ray, Vinyl, Shellac, Cassette,
  Reel-to-reel, DAT, MiniDisc, Digital), auto-detected from MEDIA tags and folder names
- Lineage, generation by generation: e.g. Vinyl → Cassette, with equipment per step
- Mastering (engineer, year, notes), pressing (label, catalog, country, matrix/runout, plant)
- Transfer (who, when, playback chain, ADC, software, processing, flat transfer)
- Preferred version, notes

Lineage `.txt`/`.nfo` files, rip logs (EAC, XLD, dBpoweramp…), cue sheets and
checksum files next to the music are shown with the version.

The **Versions** tab compares versions side by side and aligns their tracks.
Each cell shows duration, DR, and the difference from the preferred version
(drift over 0.8% is flagged: speed drift in a tape transfer, or a different edit).
While a song plays, tapping it in another version switches at the same moment
for A/B listening.

**Compare by ear** (on a PC or Mac running the Tonearm player) plays up to six
versions of a song side by side: loudness matched (BS.1770, the louder ones turned
down), switching at the same moment in the music without a gap, with a loop for one
passage. **Blind test** (ABX) hides which version is playing and scores your answers
against guessing. Everything plays at one common rate, 24-bit, so only the recording differs.

**CUE sheets**: an album kept as one file with a `.cue` (or a CUESHEET tag inside it)
shows as separate tracks, cut to the sample and gapless.

**Search** covers titles, artists, composers, labels, catalog numbers, barcodes,
editions, source media, mastering-engineer tags and everything entered in
provenance, and each result says which field matched.

**Verify integrity** decodes FLAC files and compares the audio with the MD5
stored in the file when it was encoded; other formats get a full decode test.

**Cover art** prefers local images over embedded art. Every image in the
album's folders and subfolders (Scans/, Artwork/…) is offered in the picker;
the default is folder/cover/front.jpg, then a front-looking or largest square
image. Your choice survives rescans.

**Waveforms and dynamic range** are measured in the background (DR-meter method
on a 44.1 kHz decode, so hi-res/DSD values are close estimates). Measurement
never affects what is streamed.

**Themes**: System, Dark, Light, Vintage (1970s keycaps), OLED Black, in Settings.

## Find release: MusicBrainz, Discogs, AcoustID

On any album, **Find release** searches MusicBrainz and Discogs by catalog
number or barcode (exact edition), falling back to title and artist. Pick a
release to see, field by field, what it would add to this version's provenance:
label, catalog, country, year, **matrix / runout**, **pressing plant**,
**mastering engineer**, lacquer-cut and mastering notes, release notes and a
reference link. Tick what you want and Apply. Nothing is written to your files.

- **Track timings:** the release's printed timings appear beside each file's
  measured music length (silence excluded), which is how you spot edits, speed
  errors and wrong jacket timings.
- **Covers:** front, back and other scans from Cover Art Archive or Discogs can be
  added to the cover picker, or used as the cover. They're stored in Tonearm's
  data folder, not your music folder.
- **Identify by audio:** for untagged rips, Tonearm fingerprints the first tracks
  (skipping tape leader) and asks AcoustID which MusicBrainz release they're from.
- **Grouping:** "Remember this match" links the version to its MusicBrainz release
  group or Discogs master, so versions group correctly even without tags.

Setup, in Settings → Metadata sources (all free):
- MusicBrainz works with no account; add a contact email, as MusicBrainz asks.
- Discogs needs a personal access token (discogs.com → Settings → Developers).
- AcoustID needs an application key (acoustid.org/new-application) and Chromaprint:
  the Linux/Docker ffmpeg includes it; on Windows/Mac install Chromaprint's `fpcalc`
  if Settings says fingerprinting is unavailable.

Requests are rate-limited to each service's rules and cached for a day. Keys are
stored in the data folder (`settings.json`, owner-only permissions) and never sent
to the web app.

## Install the Core

The Core runs on **Windows, macOS, Linux or Docker**. Pick one machine that is
on whenever you listen; it needs to see your music folders.

### Windows or Mac (one click)

1. Install Python 3.11+ from python.org (on Windows, tick "Add python.exe to PATH").
2. Double-click **Start Tonearm.bat** (Windows) or **Start Tonearm.command** (Mac).
   The first run sets itself up (a minute or two), then Tonearm opens in your browser.
3. Choose your music folders in the welcome screen's folder browser. Tonearm scans
   them and albums appear as they're found. Add or remove folders later in Settings.
4. To play to a DAC on that Windows PC, open the zone menu (speaker button), pick the
   PC, and choose your DAC under "Output device". It's remembered from then on.

Keep the Tonearm window open while listening; closing it stops Tonearm (and the PC's
player with it). ffmpeg comes bundled. Windows asks once to allow Tonearm through the
firewall: allow it on private networks so the Eversolo and Apple TVs can reach it.
On a Mac, give it Full Disk Access if your music is on an external drive.

On Windows the launcher also starts Tonearm's player for that PC in a minimized
window. On another PC that only plays (no server), double-click **Start Player.bat**:
it finds the Tonearm server on your network by itself.

Start at boot: on Windows, create a Task Scheduler task "At log on" running
`Start Tonearm.bat`. On a Mac, edit and load `com.tonearm.core.plist` (instructions inside).

### Docker (NAS / Linux server)

1. Edit `docker-compose.yml`: point `/path/to/your/music` at your music.
   For several locations, mount each and set `TONEARM_MUSIC=/music1:/music2`.
2. `docker compose up -d --build`
3. Open `http://SERVER-IP:8686` on your phone or computer.

Host networking is required for DLNA and AirPlay discovery. If the Eversolo
doesn't appear (VLANs, multicast filtering), set `TONEARM_RENDERERS` to its
description URL. Docker Desktop on Windows/Mac doesn't support host networking
well, so use the one-click launcher there instead.

### Linux without Docker

Python 3.11+ and ffmpeg, then run `./"Start Tonearm.command"`, or see
`tonearm.service` for systemd.

### Settings

Music folders, metadata keys, themes and output devices are set in the app.
Everything else goes in `tonearm.conf` (template: `tonearm.conf.example`) or
environment variables, which take priority. Music folders set by an environment
variable (as in Docker) are shown read-only in the app. Defaults: music in your Music folder; data in
`%LOCALAPPDATA%\Tonearm` (Windows), `~/Library/Application Support/Tonearm` (Mac),
`~/.local/share/tonearm` (Linux), `/data` (Docker). Keep data on an SSD.

| Variable | Default | Meaning |
|---|---|---|
| `TONEARM_MUSIC` | Music folder | Music folders, separated by `\|` (or `:` / `;` on Windows) |
| `TONEARM_DATA` | per OS | Database, artwork cache |
| `TONEARM_PORT` | `8686` | Web/API/streaming port |
| `TONEARM_HOST` | auto | LAN address endpoints use to fetch audio |
| `TONEARM_RENDERERS` | | Extra DLNA renderer description URLs |
| `TONEARM_RESCAN` | `3600` | Seconds between automatic rescans (0 = off) |
| `TONEARM_SCAN_WORKERS` | auto | Parallel tag readers: one per core, 4 to 12. About 2 per hard drive is a good number |
| `TONEARM_ANALYSIS_WORKERS` | auto | Parallel waveform/DR jobs: half the cores, up to 8 (0 = only analyse what's playing) |
| `TONEARM_DB_CACHE_MB` | `512` | SQLite page cache; the database is also memory-mapped |
| `TONEARM_RAM_CACHE_MB` | auto | Memory for the queue: a quarter of what's free at start, up to 32 GB (0 = off) |

### Performance at your scale (9 TB, 60k tracks)

Tested against a simulated 60,000-track, 6,000-album library: assembling all
versions and works takes under 2 s, album lists return in under 50 ms (gzipped
for the phone), and search and album pages are near-instant.

- Keep `/data` on the SSD (database, artwork cache). Music stays read-only on the HDDs.
- First tag scan reads headers only: expect tens of minutes. Later scans re-read only changed files.
- Waveform/DR analysis decodes every file once, so it reads the full 9 TB in the
  background: roughly a day, limited by the drives. The playing track and the
  next two jump the queue, so their waveforms appear within seconds anyway.
- The queue is read into memory in playing order: the next two tracks at once, the
  rest after a few seconds of listening, as far as `TONEARM_RAM_CACHE_MB` goes. A
  seeking or spun-down drive can't delay a gapless transition, and the drives can
  sleep while an album plays. Served bytes are identical to the files.
- An unmounted drive or offline share is detected and its albums (and their
  provenance) are kept, not deleted. Settings shows which folders were missing.
- Network: DSD512 needs about 6 MB/s, a small fraction of a gigabit link.

**Why Python, not Rust, for the Core:** decoding is done by ffmpeg (C), DoP
packing is vectorised, and the Eversolo pulls original files straight from
disk, so the Core is limited by the drives rather than the language. The one
place a native rewrite would add robustness is the Windows agent's real-time
audio callback; that's the natural candidate for Rust if you ever hear glitches
under heavy PC load.

## Phone app

Tonearm has an app for iPhone and Android (`mobile/`). It finds the server on
your Wi-Fi by itself. Android builds are published automatically on the repo's
Releases page; the iPhone app is built with Xcode. See `mobile/README.md`.

## Running the server on Unraid

The server is published as a Docker image, `ghcr.io/globadyne/tonearm:latest`
(amd64 and arm64). Two ways to run it on Unraid:

- **Compose Manager plugin:** Apps → install "Compose Manager"; Docker tab →
  Compose → Add New Stack → paste [`unraid/docker-compose.yml`](unraid/docker-compose.yml),
  set your music share paths, Compose Up.
- **Docker template:** copy [`unraid/tonearm.xml`](unraid/tonearm.xml) to
  `/boot/config/plugins/dockerMan/templates-user/my-tonearm.xml`, then Docker →
  Add Container → Template: tonearm.

Either way: host networking (needed for the Eversolo, Apple TVs and player
discovery), appdata at `/mnt/user/appdata/tonearm`, music mounted read-only,
running as nobody:users (99:100). Open `http://YOUR-UNRAID-IP:8686`.

While this repository is private, its image is private too. Either make the
package public (GitHub → your profile → Packages → tonearm → Package settings →
Change visibility), or sign Unraid in once from its terminal:
`docker login ghcr.io -u globadyne` with a personal access token that has
`read:packages`.

## The desktop apps: Windows and Mac

Both run this computer's player (for its DAC) and the Tonearm window. The
library server runs wherever you choose:

- **Another computer** (Unraid, a NAS, Linux): on first start the app finds a
  Tonearm server on the network and uses it, so this computer never hosts a
  library of its own. If none answers, it asks.
- **This computer:** pick "This computer" when asked, or later in the menu.

Change it any time: tray / menu-bar icon → **Library server** → pick a server,
or **Choose or enter a server…** to type an address (for a server on another
subnet).

**Mac:** download **Tonearm.dmg** from Releases ("Tonearm for Mac"), drag it to
Applications, and the first time right-click it → Open (it isn't notarised yet).
It lives in the menu bar; your DAC plays bit-perfect through Core Audio (the
app sets the DAC to each track's sample rate and refuses any conversion). DSD
goes as DoP; native DSD and upsampling to DSD are for the Windows ASIO player.

## Installing on Windows

Download **TonearmSetup.exe** from the repo's Releases page ("Tonearm for
Windows") and run it. Nothing else is needed: no Python, no command prompt.

- Tonearm opens in its own window (no browser needed) and keeps running in
  the tray (by the clock) when you close it. Click the tray icon to bring the
  window back; right-click for **Open in browser**, **Start with Windows**,
  **Show logs**, **Restart** and **Quit**.
- The server and this PC's player both run in the background, and restart by
  themselves if either stops.
- It installs for your Windows user only (no administrator prompt). Your
  library data stays in `%LOCALAPPDATA%\Tonearm`, so reinstalling or updating
  keeps everything.

- **Library on another computer** (Unraid, a Linux box, NAS or Docker): install the
  same app on the PC. On first start it finds the Tonearm server on your
  network and uses it, so the PC only runs its player (for its DAC) and the
  window, which controls every zone in the house. Switch between that server
  and "This PC" under **Library server** in the tray menu.

`Start Tonearm.bat` still works for running from the source code.

## Windows player (Tonearm Agent)

The player plays bit-perfect through your DAC's ASIO driver, if it has one, or
WASAPI exclusive mode. Both bypass the Windows mixer: no resampling, volume or
effects.

DSD goes to the DAC as **native DSD** when its ASIO driver has a DSD mode (as
the Gustard, Topping, SMSL, RME and most XMOS/Thesycon-based DACs do). That is
the same path Roon and foobar2000 use, and it's the only way to reach DSD256 and
DSD512 on most DACs. The player asks the driver which DSD rates it takes when
you choose the device. Otherwise, DSD is sent as DoP, which nearly every
DSD-capable USB DAC accepts. If neither works at a file's rate, the track is
converted to the best PCM rate the DAC takes, and the signal path says so.
(TONEARM_NO_NATIVE_DSD=1 turns native DSD off.)
ASIO entries are listed first in the Output device menu; if a DAC offers both,
try ASIO first. (If a faulty ASIO driver causes trouble, set TONEARM_NO_ASIO=1.)

- On the PC running Tonearm, `Start Tonearm.bat` starts it automatically.
- On any other PC, `Start Player.bat` sets it up and finds the server on the network.
- It starts on Windows' default output; choose your DAC in the app (zone menu or
  Settings → Zones → Output device).
- ASIO and exclusive mode need the DAC to themselves. Browsers hold the Windows default
  output even when silent, so set the default playback device to something other than
  the DAC (Sound settings → Output) and Tonearm can use it while Chrome stays open.
- Before playing, close other apps using the DAC (exclusive mode needs it to itself)
  and check Sound settings → your DAC → Properties → Advanced → "Allow applications
  to take exclusive control" is on (the default).
- Command line, if you prefer: `python agent/tonearm_agent.py --list`,
  `--server HOST:PORT`, `--device NAME`, `--name NAME`.

## Layout

```
server/        Core (FastAPI)
  library.py   scanning, versions/works, provenance, cover art, search
  stream.py    decoding, gapless programs, signal paths
  dsd.py       DSF/DSDIFF readers, DoP encoder
  analysis.py  waveform, DR, lead-in, tuning, integrity verification
  compare.py   version alignment: relative speed, pitch, drift
  metadata.py  MusicBrainz, Discogs, Cover Art Archive, AcoustID
  zones/       upnp.py (Eversolo), airplay.py (Apple TV), agent.py (Windows)
  static/      web app
agent/         Windows endpoint
tests/         fixtures and local stand-ins for the metadata services
```

## License and disclaimer

Tonearm is free software, released under the [GNU General Public License v3.0](LICENSE).
You may use, study, change and share it. If you share a changed version, it must
stay under the same license with its source available.

**Use at your own risk.** Tonearm is provided "as is", without warranty of any
kind. It sends audio straight to DACs, amplifiers and speakers, at volumes and in
formats (including DSD) that the software sets. Set volume limits for your zones,
start quietly, and check that each device handles a format before playing loudly.
The authors aren't liable for any damage to equipment, hearing or files (see
sections 15 and 16 of the license).

Tonearm only reads your music library; it never changes or deletes music files.

Tonearm includes or uses other open-source software under its own licenses,
among them FFmpeg (LGPL/GPL), FastAPI, Uvicorn, mutagen, NumPy, pyatv,
sounddevice/PortAudio, pywebview, pystray, PyInstaller, React Native, Expo and
react-native-track-player.

Copyright (C) 2026 globadyne and Tonearm contributors.

