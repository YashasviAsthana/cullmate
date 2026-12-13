# cullmate

**Thousands of frames in, the best 150 out. On your machine.**

cullmate is a fast, fully local photo culling and selection tool for event shoots such as weddings and
trips: thousands of RAW, JPEG and video files from several cameras, spread across many folders. It
pairs RAW+JPEG, groups people, flags weaker frames with a reason, drafts a balanced selection and
exports print-ready files. Nothing is uploaded, and your originals are never modified.

[![Download for Windows](https://img.shields.io/badge/Download_for_Windows-cullmate--setup.exe-e3a82b?style=for-the-badge&labelColor=171717)](https://github.com/YashasviAsthana/cullmate/releases/latest/download/cullmate-setup.exe)

Windows 10 and 11, 119 MB, free, no account. Also as a [portable zip](https://github.com/YashasviAsthana/cullmate/releases/latest/download/cullmate-windows-portable.zip).
On Linux: [one command](#linux).

[![Release](https://img.shields.io/github/v/release/YashasviAsthana/cullmate?sort=semver)](https://github.com/YashasviAsthana/cullmate/releases)
[![CI](https://github.com/YashasviAsthana/cullmate/actions/workflows/ci.yml/badge.svg)](https://github.com/YashasviAsthana/cullmate/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/github/license/YashasviAsthana/cullmate)](LICENSE)
[![Python](https://img.shields.io/python/required-version-toml?tomlFilePath=https://raw.githubusercontent.com/YashasviAsthana/cullmate/main/pyproject.toml)](pyproject.toml)
![Platform: Windows and Linux](https://img.shields.io/badge/platform-Windows%20%7C%20Linux-informational)
![Network: none after model download](https://img.shields.io/badge/network-none%20after%20model%20download-2ea44f)

![Choose the frame: your pick on the left, every other frame of that moment on the right](docs/images/choose-frame.png)
<sub>Choose the frame: your pick on the left, every other frame of the same moment on the right, with
each person's face lined up underneath. Demo photos, see <a href="docs/images/CREDITS.md">credits</a>.</sub>

## Why cullmate

After a wedding or a long trip you have a drive with 5,000+ files: RAW and JPEG in separate folders,
two or three cameras whose clocks disagree, phone videos, copies of copies. You need the best 150 to
300 for an album or a print lab, with every important person in it and nobody's eyes closed.

- **Built for the whole shoot, not one folder.** RAW+JPEG pairs are found across folders, copies are
  collapsed, camera clocks are aligned, and the day is split into events.
- **Suggestions you can check.** Weaker frames are flagged with a reason, and the better frame of the
  same moment is shown next to it. Nothing is rejected for you.
- **Selections that cover everyone.** Ask for 150 photos with at least 10 of each key person, balanced
  across events, then refine them in "Choose the frame".
- **Private by construction.** No accounts, no cloud, no telemetry. The process blocks its own network
  access after the one-time model download.

## Highlights

| | |
|---|---|
| **Ingest** | Incremental scan of many folders and drives. RAW+JPEG paired by name, camera and capture time, even across `raw/` and `jpg/` folders. Duplicate copies collapsed by content. Camera clock offsets (a body set 12 hours wrong) detected from matching scenes. Events and bursts found automatically. |
| **People** | Face detection and recognition on your GPU. People grouped across the shoot, with naming, merging and "same person?" suggestions. Filters for eyes open, sharp, smile and "no wide grins". Text scene search ("cake", "dancing", "family group photo"). |
| **Cull** | Rejects are suggested with a reason: eye focus compared with the other frames of the same moment, closed eyes, caught mid-word, blown or dark faces, accidental frames. The only photo of a moment is never flagged for a minor problem. Suggestions only, never applied. |
| **Select** | Draft N photos in under a second with rules: people quotas ("X and Y together at least 3 times"), balance across events, one per burst, no look-alikes. Lock, remove, undo, re-draft. Import a list of file names picked elsewhere. |
| **Choose the frame** | For each selected photo, every other frame of that moment in one grid: better ones first, with faces lined up per person and problems ringed. Use instead, add too, or keep yours. |
| **Retouch** (opt-in) | Click a blemish to fix just that spot, plus an optional face filter, side by side with the original. Saved as a copy in a `retouched/` folder. Camera JPEGs are spliced so every untouched 8x8 block stays bit-identical. Works on RAW-only photos. Spot suggestions learn from what you keep. |
| **Export** | Symlink folders (flat or per event) with a `manifest.csv`, or a print hand-off: full-quality files (camera JPEGs copied byte for byte), one zip and a `print-check.csv` with the largest sharp print size and colour space warnings. |

## Privacy and safety

cullmate was built for private family photos, so these are enforced in code, not just promised:

- **No network.** A Python audit hook ([`netguard.py`](src/cullmate/netguard.py)) refuses every DNS
  lookup and every non-loopback connection from the cullmate process. The only exception is the
  one-time, checksum-pinned model download, and only on the thread doing it.
- **Originals are read-only.** cullmate never deletes, renames, moves, edits or re-saves an original, and
  never writes sidecar files. "Reject" is a flag in cullmate's own database. Every write goes through a
  guard ([`safety.py`](src/cullmate/safety.py)) that refuses paths inside your library folders. The one
  exception is a retouched copy you choose to save, in a `retouched/` folder next to the original.
- **Localhost only.** The UI binds to `127.0.0.1`, rejects foreign `Host` headers, blocks cross-site
  writes and loads no external fonts, scripts or CDNs (strict CSP).
- **Redacted logs.** Files are referred to by opaque IDs, and a redacting formatter strips library
  paths and file names from every log line, so logs are safe to share in a bug report.

Want an OS-level guarantee too? Mount the drive read-only while culling; cullmate works the same:
`sudo mount -o remount,ro,noatime /media/<you>/<drive>`

## Quick start

### Windows

1. Download **[cullmate-setup.exe](https://github.com/YashasviAsthana/cullmate/releases/latest/download/cullmate-setup.exe)**
   and run it. It installs for your user only and needs no administrator password.
2. cullmate opens in your browser. Choose the folders of your shoot (cards, cameras, drives) and press
   **Add photos**.
3. The first analysis downloads the AI models once (about 1.8 GB). After that everything runs offline.

Any graphics card with DirectX 12 (NVIDIA, AMD or Intel) speeds up the analysis. Without one it runs on
the CPU, which is much slower; you can browse and rate meanwhile. Keep the small cullmate window in the
taskbar open while you work, and close it to stop.

> [!NOTE]
> cullmate is new and not code-signed yet, so Windows may say "Windows protected your PC": choose
> **More info**, then **Run anyway**. To check your download first, compare it with `SHA256SUMS` on the
> [release page](https://github.com/YashasviAsthana/cullmate/releases/latest), or run
> `gh attestation verify cullmate-setup.exe --repo YashasviAsthana/cullmate` to prove it was built from
> this repository.

### Linux

Needs x86_64 and [uv](https://docs.astral.sh/uv/) (it also fetches Python 3.12 if needed). An NVIDIA GPU is
recommended; the CUDA libraries are installed with the package.

```bash
uv tool install https://github.com/YashasviAsthana/cullmate/releases/download/v0.2.0/cullmate-0.2.0-py3-none-any.whl
cullmate            # opens the home screen: choose folders, add photos, browse
```

### Command line

Everything is also a command, on both systems (on Windows, `cullmate.exe` in
`%LOCALAPPDATA%\Programs\cullmate`):

```bash
cullmate models                                        # download the AI models now (about 1.8 GB)
cullmate init wedding --root "/media/me/SSD/Wedding"   # --root is repeatable: add every card and drive
cullmate scan wedding       # incremental: rerun any time, only changed files are processed
cullmate analyze wedding    # faces, people, eyes and smiles, sharpness, scenes, events, bursts, cull
cullmate serve wedding      # opens http://127.0.0.1:8765
```

On a test shoot of 7,600 files from three cameras on a USB SSD, the first scan took about 2.3 minutes
(I/O bound) and analysis ran at about 18 photos per second on an RTX 5070 Ti (Linux).

Optional: `ffprobe` (from ffmpeg) for video capture times, and `cullmate models --retouch` for the
retouch model (LaMa, about 200 MB).

<details>
<summary>Run from source instead</summary>

Needs [uv](https://docs.astral.sh/uv/) and Node.js 20+ (only to build the UI).

```bash
git clone https://github.com/YashasviAsthana/cullmate.git && cd cullmate
uv sync
(cd frontend && npm ci && npm run build)    # builds the UI into src/cullmate/web
uv run cullmate --help
```

</details>

## How it works

1. **Scan** walks every root, fingerprints content, reads EXIF and video dates, pairs RAW+JPEG into
   shots and renders thumbnails in parallel.
2. **Analyze** reads each photo once: sharpness, exposure, faces (SCRFD), face fingerprints (ArcFace),
   eyes and smile (MediaPipe), then groups faces into people. Your names and fixes survive every re-run.
3. **Organize** embeds scenes (SigLIP 2), matches camera clocks, splits events and stacks bursts.
4. **Cull** measures each photo against the other frames of its moment and suggests rejects with a reason.
5. **Select** drafts a selection from your rules; you review it, swap frames, lock, add and remove.
6. **Export** writes symlinks, copies or a print hand-off to a folder outside your library.

The full walkthrough, every option and all keyboard shortcuts are in the
**[user guide](docs/guide.md)**. The most used keys:

| Key | Action |
|---|---|
| P / X / K | Pick / reject / keep (dismiss a suggested reject) |
| Enter, Z | Large view, 100% zoom at a spot |
| C | Choose the frame for a selected photo |
| S / L | Add to or remove from the open selection / lock it |
| R | Retouch the current photo |
| / | Search a file name or a scene |

## Screenshots

<details open>
<summary>More views</summary>

![Review weak: suggested rejects, each with its reason and the better frame inset](docs/images/review-weak.png)
<sub>Review weak: each suggested reject with its reason and a small inset of the better frame.</sub>

![People view with named people and a same-person suggestion](docs/images/people.png)
<sub>People: named and starred people, with "same person?" suggestions to merge split groups.</sub>

![A drafted selection, every photo framed in violet](docs/images/selection.png)
<sub>A drafted selection. Violet always means "in the open selection".</sub>

![Draft rules: size, pool filters, event balance and people quotas](docs/images/selection-rules.png)
<sub>Draft rules: how many photos, what to skip, balance across events, and people quotas ("Meera + Kabir together at least 3").</sub>

![The main grid with events and cameras in the sidebar](docs/images/grid.png)
<sub>All photos with bursts stacked. The second camera's clock offset (+00:59:55) was detected automatically; for the demo it was simulated.</sub>

![Export dialog in print and sharing mode](docs/images/print-export.png)
<sub>Print export: full-quality files, one zip, and a print check that flags small or non-sRGB photos.</sub>

</details>

## How it compares

Each tool is built for something different. This is a summary from public documentation as of
November 2026; corrections are welcome.

| | cullmate | Aftershoot | Narrative Select | Facet | digiKam | Immich |
|---|---|---|---|---|---|---|
| Built for | culling and selecting one event shoot | AI culling and editing for pros | AI culling for pros | scoring and culling | managing a photo library | self-hosted photo backup |
| Analysis runs locally | yes, network blocked in-process | yes | yes (account required) | yes | yes | yes (self-hosted) |
| Open source, free | yes (MIT) | no, subscription | no, subscription | yes (MIT) | yes (GPL) | yes (AGPL) |
| RAW+JPEG paired across folders | yes | not documented | not documented | not documented | manual grouping | manual stacks |
| Face-aware culling (eyes, focus) | yes, within each moment | yes | yes | yes | quality scan | no |
| Selection with people and event quotas | yes | not documented | not documented | keeper budget | no | no |
| Writes to your library | never (only an explicit retouched copy) | XMP ratings | not documented | optional XMP | XMP and metadata | own storage |
| Platforms | Windows, Linux | macOS, Windows | macOS, Windows | Linux, macOS, Windows | Linux, macOS, Windows | server + browser |

The commercial tools have things cullmate does not: a Lightroom round trip, editing presets, and a
macOS app.

## FAQ

**Does it upload anything?** No. After the one-time model download the cullmate process cannot open a
network connection at all. There are no accounts and no telemetry.

**Can it delete or change my photos?** No. There is no delete, move or rename feature for originals,
and the write guard refuses any path inside a library folder. The only file cullmate ever writes there
is a retouched copy you explicitly save.

**Does it work with Lightroom?** Not directly: cullmate does not write XMP. Exports are folders of
symlinks or copies plus a CSV manifest, which any tool can open.

**Which cameras?** Tested mainly on Sony ARW (A7 III, A7 IV) plus JPEG and MP4. Other RAW formats go
through rawpy and should work, but are less tested. Reports are welcome.

**Videos?** Listed and dated, not analyzed yet.

**Why are exports copies on my PC, not links?** Windows only lets programs create symlinks when Developer
Mode is on (Settings, System, For developers). Without it cullmate exports copies.

**macOS?** Untested. The Python package may work from source.

**Can I use it commercially?** cullmate's code is MIT. The default face models are not: see below.

## Models and licences

The models are not part of this repository or the installer. cullmate downloads each one once from its original
publisher and checks it against a pinned SHA-256 checksum. Each keeps its own licence.

| Model | Used for | Licence | On disk |
|---|---|---|---|
| InsightFace buffalo_l (SCRFD 10G, ArcFace R50) | finding faces, grouping people | non-commercial research use only | about 185 MB |
| MediaPipe Face Landmarker | eyes closed, smile, face shape for retouch | Apache-2.0 | 4 MB |
| SigLIP 2 ViT-B/16 (ONNX export by Immich) | scene search, events, bursts, camera clock matching | Apache-2.0 | about 1.5 GB |
| LaMa (ONNX export by Carve), optional | filling tiny raised spots in the retouch editor | Apache-2.0 | about 200 MB |

> [!IMPORTANT]
> The InsightFace face models are licensed for non-commercial research purposes only. cullmate never
> bundles them; it downloads them from InsightFace's own release. If your use is commercial, read
> InsightFace's licence terms first.

## Roadmap

- Learn your taste from picks, swaps and quick "this or that" comparisons.
- Coverage rules: every guest, key moments, a mix of orientations, groups and candids.
- Windows: a signed installer, and finding a library again when its drive gets a new letter.

See the [changelog](CHANGELOG.md) for what is in each release.

## Contributing

Bug reports, camera support reports and pull requests are welcome; see [CONTRIBUTING.md](CONTRIBUTING.md).
Help is especially wanted with other RAW formats, reports from Windows PCs, and the CPU-only path. Please never attach
private photos, file names or folder paths to an issue: cullmate's logs are redacted and safe to paste.

## License

cullmate's code is released under the [MIT License](LICENSE). The downloaded models keep their own
licences (see [Models and licences](#models-and-licences)). README screenshots use freely licensed
stock photos, credited in [docs/images/CREDITS.md](docs/images/CREDITS.md).
