# Changelog

All notable changes to cullmate are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and cullmate uses
[Semantic Versioning](https://semver.org/spec/v2.0.0.html). While the version is 0.x, a minor release
(0.2.0) may change CLI commands, the catalog format or export layouts; patch releases only fix bugs.

## [Unreleased]

## [0.2.0] - 2026-12-13

### Added

- Windows app for Windows 10 and 11: `cullmate-setup.exe` and a portable zip. CI builds, installs and drives it on
  Windows.
- Home screen: choose folders with the system's folder dialog, follow the progress, switch between libraries, add
  folders, update, quit. It opens when cullmate starts without a command (before, that printed the help). You can
  browse and rate while the analysis runs.
- GPU support for NVIDIA, AMD and Intel on Windows through DirectML, with the CPU as fallback.
- Exports default to copies where the system does not allow symlinks, and check the free space first.

### Fixed

- Pages of two libraries opened one after the other on the same address could show each other's cached thumbnails. A
  tab that still shows another library can no longer read from or write to the open one.
- The guard that keeps originals read-only missed a library folder with ":" in its name (";" on Windows), and now
  also recognizes a library that is reached under two names, such as a mapped network drive.
- `cullmate serve` says so when its port is in use, and the browser no longer opens before the server is ready.

## [0.1.0] - 2026-11-20

First public release.

### Added

- Incremental scan of many folders and drives: content fingerprints, duplicate copies collapsed, EXIF
  and MP4 capture times, RAW+JPEG shots paired by name, camera and capture time across folders,
  parallel thumbnails.
- Local analysis on the GPU (CPU fallback): sharpness, exposure, faces (SCRFD), face fingerprints
  (ArcFace), eyes closed and smile (MediaPipe), people grouping with names, merges, "same person?"
  suggestions and "not this person" fixes that survive every re-run.
- Camera clock offset detection between cameras, events with scene-change splits, burst stacking, text
  scene search (SigLIP 2), folder roles (event, camera, person, meaningless, ignore).
- Auto-cull suggestions with reasons: eye focus compared with other frames of the same moment, closed
  eyes, caught mid-word, face exposure, accidental frames. Review mode with keep, reject and undo.
- Expression filter (no smile, normal smile, no wide grins) with an adjustable "wide grin" threshold.
- File name search, Copy path and Open folder.
- Selections: rule-based drafting with people and event coverage, lock, remove, undo, re-draft,
  import a list of file names, better-frame suggestions and the Choose the frame view.
- Export: symlink or copy folders, flat or per event, with `manifest.csv`. Print and sharing export
  with full-quality files, one zip and `print-check.csv` (largest sharp print size, colour space).
- Opt-in skin retouch editor for camera JPEGs and RAW-only photos: spot fix, face filter, side by
  side view, DCT-spliced saves that keep untouched blocks bit-identical, spot suggestions that learn
  from what you keep.
- `cullmate models` downloads every model `analyze` needs (plus the retouch model with `--retouch`),
  so nothing is fetched later. `cullmate --version`.

### Security

- Network audit hook: no DNS lookups or non-loopback connections from the cullmate process, except the
  one-time, checksum-pinned model download.
- Write guard: no writes inside library folders, except a retouched copy in a `retouched/` folder.
- UI bound to 127.0.0.1 with Host header checks, cross-site write protection and a strict CSP.
- Redacted logs: opaque IDs, no library paths or media file names.

[Unreleased]: https://github.com/YashasviAsthana/cullmate/compare/v0.2.0...HEAD
[0.2.0]: https://github.com/YashasviAsthana/cullmate/compare/v0.1.0...v0.2.0
[0.1.0]: https://github.com/YashasviAsthana/cullmate/releases/tag/v0.1.0
