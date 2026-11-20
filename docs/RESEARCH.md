# cullmate: landscape research and design notes

Date: 2026-11-14

## Hard constraints (from the user)

- 100% local analysis. No cloud APIs, no telemetry, no remote model calls.
- The assistant building this must never view photos or read their metadata. Logs must be
  privacy-safe (opaque IDs, counts, timings, errors only; no paths, names, EXIF, pixels).
- Never copy originals by default. Selections are materialized as links.
- Mixed RAW (Sony ARW) + JPEG + MP4, multiple folders, folder names sometimes meaningful,
  overlapping filenames that are different photos.

## Sample dataset shape (counts only, no names read)

- 503 GB, 7,675 files, 29 dirs, max depth 5
- 2,993 jpg, 2,874 arw, 1,804 mp4, 4 other
- 540 basenames occur more than once (case-insensitive), so identity must be content-based
- Filesystem: **exFAT** (cannot hold symlinks or hardlinks)

## Machine

- Ryzen 9 9950X (32 threads), 30 GB RAM, RTX 5070 Ti 16 GB (Blackwell, needs CUDA 12.8+ builds)
- Python 3.12, uv, Node 20, Rust 1.94, ffmpeg 6.1. exiftool not installed (not needed).

## Existing tools

| Tool | Local | Faces/people | Culling (blur, blink, bursts) | RAW+JPEG pairing | Video | Link export | Notes |
|---|---|---|---|---|---|---|---|
| Facet (ncoevoet/facet, MIT) | yes | yes, clustering, merge suggestions | yes, strong: bursts, blink, 9 quality axes, TOPIQ/LIQE, SigLIP2 | not mentioned | not mentioned | no (XMP, CSV, download) | Closest match. Docker, FastAPI + Angular 22, single dev. MCP endpoint on by default, optional remote VLM. InsightFace + pyiqa weights are non-commercial. |
| Pickframe (GPL-3) | yes | detection only, no identity | yes: YuNet + MediaPipe blendshapes, Laplacian tiles | uses embedded previews | no | no (XMP) | PySide6 desktop, very early (11 commits). Good reference for blink method. |
| culld, PixCull, phaicull | yes (PixCull can call a cloud LLM) | no identity | partial | no | no | no | Small or early projects. |
| Immich | yes (server) | best-in-class OSS clustering, CLIP search | no culling | stacks, partial | yes | no | Heavy server stack, ingest-oriented, read-only external libraries. |
| PhotoPrism | yes (server) | weaker clustering (YuNet in 2026 builds) | no | yes (stacks) | yes | no | Folder-native library. |
| digiKam 9.0 | yes (desktop) | YuNet + SFace, manual confirm workflow | Image Quality Sorter (blur/noise/exposure/aesthetic) | grouping possible | thumbnails | no | Powerful but slow and complex UI for this task. |
| Aftershoot, Narrative Select, Excire, FilterPixel | mostly local, paid | yes | yes, mature | yes | no | no | Commercial. Closed source, so "local only" cannot be verified. |

**No tool covers all of these together:** person-based aggregation, print-quota selection, video
indexing by person, RAW+JPEG pairing with colliding names, and symlink output.
Facet is the best reference implementation for scoring ideas.

## Symlinks: facts that shape the design

- exFAT (this SSD) supports neither symlinks nor hardlinks, on Linux or Windows. Link folders
  must live on another filesystem (ext4 home on Linux, NTFS on Windows) and point at the SSD.
- Windows: symlinks work on NTFS. Creating them needs admin or **Developer Mode** (Win10 1703+);
  Python's os.symlink handles the unprivileged flag. Explorer and most apps follow them, and
  copying a symlink in Explorer copies the real file (handy for a print-lab handoff).
- Hardlinks: no admin on Windows, but same volume only (not usable across SSD to internal disk).
- Fallbacks: `.lnk` shortcuts (many apps will not follow), manifest (CSV/TXT), or an
  explicit "copy for print lab" step at the very end.
- Drive paths differ per OS (/media/... vs E:\). Store library-relative paths plus a volume ID in
  the DB, and regenerate link folders per machine.

## Candidate local models

- Faces: InsightFace buffalo_l (SCRFD detection + ArcFace R50, best accuracy, non-commercial
  weights). Permissive fallback: YuNet + SFace (OpenCV Zoo). AuraFace (claims Apache-2.0, verify).
- Eyes/expression: MediaPipe Face Landmarker blendshapes (eyeBlink, smile), or EAR on 106-pt landmarks.
- Sharpness: Laplacian variance on face/eye crops plus tiled global measure.
- Aesthetic/IQA: TOPIQ / LIQE / MUSIQ via pyiqa (non-commercial weights for some), or a LAION
  aesthetic head on CLIP embeddings (cheap, reuses embeddings).
- Semantic search and scene/ceremony tags: SigLIP 2 or OpenCLIP, zero-shot labels.
- Near-duplicates/bursts: capture time + perceptual hash + embedding similarity.
- Clustering: HDBSCAN or agglomerative on cosine distance, then user merge/split.
- Runtime: ONNX Runtime CUDA EP (call `disable_telemetry_events()`), HF_HUB_OFFLINE=1 at runtime.

## Proposed architecture (draft, pending requirements)

- Core: Python, SQLite (WAL), ONNX Runtime GPU, rawpy (embedded ARW previews), ffmpeg for video frames.
- Identity: size + xxhash of head/tail, full hash on collision. Exact duplicates collapse to one asset.
- Shot model: RAW+JPEG grouped by (dir, stem, capture time, camera serial), never by name alone.
- Cache: thumbnails (~400px) and previews (~2048px) on internal disk, never on the source drive.
- Events: capture-time gap clustering, per-camera clock offset correction, folder-name hints
  (user can mark each folder as event / camera / person / meaningless), CLIP scene labels.
- UI: FastAPI on 127.0.0.1 only, bundled SPA (no CDN, strict CSP), virtualized grid, keyboard culling.
- Selection: basket with target count X, coverage rules (people, events), auto-draft + manual swap.
- Export: symlink tree (default), copy (opt-in, to a non-library destination), CSV manifest. Never XMP
  sidecars or any other file inside library folders (originals are read-only).

## Measured on the sample library (2026-11-14, counts only)

- Scan: 7,600 media files (75 macOS junk skipped), 0 exact duplicates, 2,127 RAW+JPEG pairs, 800 JPEG-only,
  746 RAW-only, 1,800 videos, 3 cameras, 0 missed pairs. First scan ~2.3 min, I/O bound at ~550 MB/s (USB SSD).
- Analyze: 3,673 photos in 209 s (17.6/s), 17,392 faces, 322 person groups, 80% of faces assigned.
- LFW validation (25 identities + 150 one-off guests): 25 clusters, recall 99.8%, purity 100%, 0 false attachments.
- Detector lesson: SCRFD misses faces when the image is upscaled ~5x; never upscale, run 1280 + 640 canvases.

## Phase 3/4 calibration (2026-11-14, counts only)

- SigLIP 2 ViT-B/16 (Immich ONNX, batch 1): 708 img/s embedding, text query 1-17 ms after a ~1 s model load.
- Same-wedding random pairs score ~0.75; consecutive burst frames ~0.965 (<=1 s). Union-find chaining
  over-stacked (79%, max 48); anchored stacking (burst <=2 s & >=0.95, repeat <=20 s & >=0.97, dHash<=5) gives 40%.
- Camera #1 was 12 h off (AM/PM): offset histogram peak at 720 min, 100% time overlap after correction vs 56%.
- 45-min gaps left 7-9.5 h events; scene change-points (window 40, peak >= 4x median, >= 60 photos & 20 min
  per side) split them into 9 events.
- Face clusters split by a change of look (two days, outfits) had centroid sim 0.88-0.91 and zero shared
  photos; auto-merge (sim >= 0.75, co-occurrence <= 1%) fixed 14 splits; LFW purity unchanged (0 merges).
- Drafting 150 photos: 0.19-0.25 s; people/together minimums met; events within +16% of share.

## Auto-cull calibration (2026-11-14)

Public data only for thresholds; the real shoot contributed counts and percentiles, never pixels or names.

- Eye focus (log10 Laplacian variance of the eye band, eyes scaled to 64 px apart): sharp public
  portraits 1.36 to 3.25. Gaussian sigma 1 px drops 0.2 to 0.8, sigma 3 px about 1.0 to 1.4. Faces differ
  too much in texture for a good absolute cutoff, so "very soft" is only below 0.75 (real shoot: 1st pct
  0.71, 5th 1.05 of main faces) and the main check compares frames of the same face.
- Same face in near-identical burst frames on the real shoot (5,258 pairs): |difference| median 0.10,
  90th pct 0.41, 95th 0.57, 99th 0.94. "Softer" needs 0.6 below the upper quartile of the person's other
  frames in the moment. Comparing with the sharpest frame flagged 47% of photos; the median missed a soft
  frame when two of three frames were soft.
- Closed eyes vs looking down (public photos): closed eyes read eyeBlink 0.55 to 0.73 with eyeLookDown 0.73
  to 0.84; people looking down mostly stay under 0.35 blink. eyeLookDown cannot excuse a blink (on the real
  shoot it was above 0.45 for 87% of blink faces). Rule: both eyes blink >= 0.55, unless laughing (smile >= 0.6).
- Blown faces: "any channel >= 250" flagged a third of well-exposed public portraits (warm skin saturates
  red). Now all channels >= 245.
- Wide grin (public smiling portraits, labelled by eye): jawOpen stays near 0 for most grins. Width =
  max(smile, upper lip up) + lower lip down + jaw open + 0.5 * mouth stretch, scaled to 0..1. Normal toothy
  smiles 0.28 to 0.48, broad full-teeth smiles 0.54 to 0.61, wide open grins and laughs 0.66 to 1.0.
  Default cutoff 0.55, adjustable in the UI. Real shoot: 467 of 2,610 smiling photos at 0.55.
- Real shoot result: 3,673 photos, 350 suggestions (8 unusable, 342 weaker): softer 272, eyes closed 77,
  out of focus 31, mid-word 8. Enrich (in place, from the preview cache) 61 s for 17,392 faces on CPU.
