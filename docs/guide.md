# cullmate user guide

Everything cullmate does, in detail. For an overview, screenshots and install steps see the
[README](../README.md). The design notes and measurements behind the features are in
[RESEARCH.md](RESEARCH.md) and [RETOUCH_RESEARCH.md](RETOUCH_RESEARCH.md).

## Originals are never touched

cullmate never deletes, renames, moves, edits or re-saves an original, and never writes sidecar files.
"Reject" is just a flag in cullmate's own database. Every write goes through a guard
(`src/cullmate/safety.py`) that refuses any path inside a library folder, in the main process and in all
worker processes.

The one exception is a retouched copy you save yourself: it goes next to its original, in a folder named
`retouched` inside the photo's own folder, with the original's file name (so `Day1/DSC01234.JPG` gets
`Day1/retouched/DSC01234.JPG`). The guard allows only a JPEG directly inside a `retouched` folder, cullmate
never overwrites a file there that it did not create, and the scan skips these copies so they never
show up as extra photos.

For an OS-level guarantee you can mount the drive read-only while culling; cullmate works the same:
`sudo mount -o remount,ro,noatime /media/<you>/<drive>`

## Privacy guarantees

- All indexing and analysis runs on this machine. No cloud APIs, accounts, or telemetry.
- The web UI binds to `127.0.0.1` only, rejects foreign `Host` headers, blocks cross-site writes,
  and loads no external fonts, scripts, or CDNs (strict CSP).
- Source folders are never modified. The catalog, thumbnails, and logs live in the data dir
  (`~/.local/share/cullmate` on Linux, `%LOCALAPPDATA%\cullmate` on Windows, override with `CULLMATE_HOME`).
- Logs reference files by opaque IDs. A redacting formatter also strips library paths and media
  filenames from every log line and traceback, so logs are safe to share for troubleshooting.
- No outgoing network at all: a Python audit hook (`src/cullmate/netguard.py`) refuses every DNS lookup and
  every connection to a non-loopback address from the cullmate process. The only exception is the one-time,
  checksum-pinned model download (the first analysis, `cullmate models`, or the model button in the retouch editor), and only on the thread
  doing it. The hook cannot be removed once installed.

## The home screen

Start cullmate without a command (or double-click it on Windows) and it opens its home screen in the browser.

- **New library**: choose every folder of a shoot, give it a name, press Add photos. One library is one shoot.
- **Progress**: reading, the one-time model download, the analysis, the grouping. Once reading is done, "Browse now"
  opens the library; rate and pick while the analysis goes on, then reload when the bar says it is done.
- **Update** looks for new and changed photos and continues an analysis that was stopped. **Add folder** adds
  another card or drive to the same library.
- The library name at the top left leads back to the home screen. **Quit** (or closing the cullmate window) stops
  cullmate; everything finished so far is saved.

A second start finds the running cullmate and opens it. If port 8765 is taken, the next free one is used.

## Windows

- The installer puts the app in `%LOCALAPPDATA%\Programs\cullmate`, for your user only. Libraries, thumbnails, models
  and logs are in `%LOCALAPPDATA%\cullmate`; uninstalling keeps them, so delete that folder too if you want them gone.
- The portable zip is the same app without an installer: unpack it and start `cullmate.exe`.
- The AI models run on the graphics card through DirectML (any DirectX 12 GPU: NVIDIA, AMD, Intel). If the card or its
  driver fails, cullmate continues on the CPU; `logs\cullmate.log` says which one is used ("engine ready on").
- A library remembers the drive letter. If a drive comes back under another letter, its folders show as "not
  connected": give the drive its old letter in Disk Management.
- To build the app yourself, see [CONTRIBUTING.md](../CONTRIBUTING.md#the-windows-app).

## Quick start from source

```bash
uv sync
(cd frontend && npm install && npm run build)   # builds the UI into src/cullmate/web

uv run cullmate init wedding --root "/media/me/SSD/Wedding"   # --root is repeatable
uv run cullmate scan wedding     # incremental: rerun any time, only changed files are processed
uv run cullmate analyze wedding  # local GPU: faces, people, eyes/smiles, sharpness, scenes, events, bursts
uv run cullmate stats wedding    # privacy-safe counts
uv run cullmate serve wedding    # opens http://127.0.0.1:8765
```

## What the scan does

1. Walks every root (skips dotfiles, macOS `._*` AppleDouble junk, recycle bins).
2. Fingerprints content (size + 3 sampled chunks, verified by full hash on collision). Exact
   duplicate copies collapse into one asset; files with the same name but different content stay separate.
3. Reads EXIF locally (capture time, camera, lens, exposure) and MP4 creation time via ffprobe.
4. Builds shots: RAW + JPEG of the same capture are paired by name + camera + capture time, even
   across folders (e.g. `raw/` and `jpg/` subfolders). Name-only pairing is used only when a file has no capture time.
5. Renders thumbnails in parallel (JPEG DCT draft decoding, RAW embedded previews).

## Analysis (all local)

`cullmate analyze` reads each photo once and:
- writes a large preview to the cache (instant large view),
- measures sharpness and exposure,
- finds faces (SCRFD, two scales so tiny group faces and full-frame portraits both work),
  computes face fingerprints (ArcFace), and reads eyes-closed / smile (MediaPipe),
- groups faces into people. Your names, merges, and "not this person" fixes are kept on every re-run.

Models are downloaded once with pinned checksums (`cullmate models`); after that nothing touches
the network. InsightFace weights are licensed for non-commercial use.

## People

- Naming, from anywhere; it always names the person in all their photos:
  - large view: press N (or click a face) and type a name, Enter,
  - sidebar: pencil (or double-click) next to a person,
  - People tab: the "Add a name" field under each face, or the name in the person panel.
  Typing a name another person already has offers to merge the two (same person split in two groups).
- People tab: star key people (couple, parents), hide strangers, tick cards to merge, open a person to
  remove wrong faces or move them.
- "Same person?" suggestions: click one (or "Review side by side") to compare both people with large
  faces and their 9 clearest faces; click a face to enlarge, click the big face to see the whole photo.
  Keys: Y same (merge), D different, Right arrow skip, Esc close. "Different" is remembered: the pair is
  never suggested or auto-merged again. Ticking exactly two people also offers "Compare side by side".
- Sidebar: click a person to see their photos; Ctrl+click several to see photos with all of them together.
- Large view: face boxes (F). Click a face to name it, fix it, or "Find photos of this face".
- Filters: Eyes open, Sharp (hides blurriest 20%), and "Best first" sorting.

## Events, cameras, bursts (`cullmate organize`, also run by analyze)

<img src="images/sidebar.png" width="230" align="right" alt="Sidebar with events, people, folders and cameras, including a detected clock offset">

- Camera clocks: photos of the same moment from different cameras are matched by scene similarity to
  detect clock offsets (e.g. a camera set 12 hours wrong, AM/PM). Detected offsets are applied
  automatically when the evidence is strong; edit or reset them in the sidebar (Cameras).
- Events: long pauses split the day; inside long continuous stretches, clear scene changes split
  ceremonies. Names come from meaningful folder names (e.g. "Haldi"), else a local scene guess, else
  the time range. Rename (double-click), "Split at this photo", "Merge with next": your edits are kept
  on every re-run. Folders you mark as "Event" always form their own event.
- Bursts: frames of the same moment from one camera are stacked; "Stack bursts" shows only the best
  frame (sharpest, eyes open, smiling) with a +N badge to expand.
- Scene search: type "dancing", "cake", "stage", "family group photo"... (SigLIP 2, on this machine).

## Auto-cull: suggested rejects (`cullmate cull`, also run by analyze)

cullmate measures each photo's objective quality and suggests rejects with a reason. It never rejects
anything by itself: you review, and a reject is only a flag in cullmate (files are never touched).

What it measures, on the *main* faces only (at least half the size of the largest face; named or
starred people count down to 30%), so a guest blinking in the background does not count:
- **eye focus**: sharpness of the eye area at a fixed face scale, compared with the same person in the
  other frames of the same moment (frames a few seconds apart showing the same scene),
- **eyes closed** (a closed-eyes laugh is not counted), **caught mid-word** (jaw open without a smile),
- **face exposure**: blown to white or far too dark, lenient when a RAW exists (RAW can be recovered),
- **frame problems**: blurry frame with no sharp face, accidental frames (black, featureless),
- notes only, never a reason: looking away (profiles are often the nice ones), face touching the edge.

Two kinds of suggestion:
- **unusable**: accidental frame, blurry frame, every main face out of focus,
- **weaker**: has a problem AND another frame of the same moment shows the same people without it.
  The only photo of a moment is never suggested for a minor problem; its notes are still shown.

Review: **Review weak** in the top bar shows only suggestions, each with its reason and a small inset
of the better frame. In the large view, "See the better frame" swaps it in. **K** keeps a photo (never
suggested again), **X** rejects, "Reject all shown" rejects the rest (Ctrl+Z undoes). **Hide weak**
hides open suggestions while browsing, and new selection drafts skip them by default.

Calibration: thresholds were set on public portraits with synthetic blur and on public closed-eye and
smiling photos, then checked against counts on a real shoot (see docs/RESEARCH.md). If you cull an
event by hand, the agreement can be measured from counts alone.

## Expression filter

"Any expression" menu: **No smile**, **Normal smile** (teeth are fine), **No wide grins**, **Wide grins
only**. "Wide" means a very wide open grin: lips pulled far back with the lower teeth showing or the
mouth open. Where "wide" starts is a slider next to the menu (remembered).

## Finding a file

The status line under the grid shows the selected photo's file name and folder, with **Copy path**
(all files of the shot: JPEG, RAW and duplicate copies) and **Open folder** (your file manager). The
large view shows the same at the top. Type a file name, or part of it such as `1234`, into the search
box (or press **/**) to jump to it: one match opens it directly, several show just those.

## Selections

Create a selection with a size (e.g. 150) and cullmate drafts it in well under a second:
- rules: skip rejects / closed eyes / blurry / suggested rejects, only picks, minimum rating, some events,
- people: "at least N photos of X" (starred people get this automatically) and "X and Y together at least M times",
- balance across events (balanced, proportional, equal), one photo per burst, avoid look-alikes.

Opening a selection shows its photos right away, each with a violet frame and check: violet means "in
the open selection" everywhere in cullmate (the grid, the large view, Choose the frame). Every photo has
Remove and Lock (locked photos stay on every re-draft); filters show the ones with a better frame, locked,
kept as yours, or removed by you (with Put back). To add more, "+ Add photos" goes to all photos: the ones
already in carry the violet check, + or S adds, the check or S removes. The rules (and Re-draft) live in a
separate tab, and for an imported or hand-picked list they only matter if you choose "Fill up".
Adding, removing, swapping and "keep mine" are all undoable (Ctrl+Z, or Undo in the message that appears).
Export creates symlinks (or copies, only if you choose) in a folder outside your library, flat or one
subfolder per event, with a manifest.csv. Re-exporting replaces only what cullmate created there.

### Send for print or sharing

In the export dialog, "As: For print / sharing" makes real files to hand to a print lab or album designer,
in their own folder (`<selection>-print`):

- **Best version of each photo, at full quality.** The retouched copy when there is one, otherwise the
  camera JPEG, copied byte for byte (never re-saved). A RAW-only photo becomes a full-size JPEG exactly as
  the retouch editor sees it: the camera's own full-size JPEG stored inside the RAW when it has one (A7 IV),
  otherwise developed and matched to the camera's look, saved once at quality 95, 4:4:4, sRGB (A7 III,
  about 2 to 3 s each). A PNG, TIFF, WebP or BMP is converted once at quality 95. Videos are left out.
- **Nothing is resized, cropped or sharpened.** The album designer crops to each page layout and the lab
  sharpens for its printer; doing either earlier only loses quality.
- **One zip to send** (optional, on by default): photos only, stored without compression (JPEGs do not
  shrink), unzips into one folder. The manifest stays out of it because it holds your local paths.
- **Print check.** `print-check.csv` lists, per photo, where it came from, its size, the largest print
  that stays sharp at 300 dpi (inches and cm), and its colour space. The dialog flags photos under 3000 px
  on the long side (soft as a full page), under 1800 px (keep them small), and anything not in sRGB
  (for example Adobe RGB camera JPEGs), which most labs expect.
- Free space is checked first (the zip needs the space twice). Files are numbered in time order
  (`0001_DSC01037.JPG`), so the order survives and the original name stays searchable.

### Import a list of files

Already picked photos elsewhere? Paste the list in "Import a list of files" (Selections tab): file
names or full paths, one per line, e.g. from Windows "Copy as path" (select files, Shift+right-click).
Only the file name counts, so paths to copies on another drive work. JPEG and RAW of one shot match the
same photo. Cameras reuse file names; when a name fits several photos, cullmate takes the one in the same
folders (then the same time) as the rest of the list. Renamed copies ("_DSC0012_1", "_DSC00121") match
the closest real name. The report lists names not found and every guessed match (click to check it).
Imported photos count as your own picks: re-drafting never drops them.

### Better frames

For every photo in a selection cullmate looks at the other frames of the same moment (burst or
consecutive look-alike frames) and suggests the ones that are clearly better: same people, none of them
with closed eyes, soft focus, mid-word, blown out or too dark, and either fixing a problem of your photo,
swapping a very wide grin for a normal smile, or clearly higher scored for a stated reason (sharper,
smiling, face not cut off, your pick). After the better ones, clean frames that are about as good are
offered too, so you can choose. The selection page says how many photos have one.

**Choose the frame** ("Choose frames" on the selection page, a click on any of its photos, or C on a
selected photo anywhere) shows your photo on the left and every other frame of its moment on the right,
in a scrollable grid: better frames first, then about as good, frames already in the selection, and the
rest with the reason they are not suggested (eyes closed, someone missing, removed by you...). A
"similar photos from this event" section is one click away. Under each frame its faces are lined up with
the people in your photo, ringed amber when something is wrong (closed eyes, soft, too dark). Click a
frame to see it next to yours, both large with the faces close up; click a photo to zoom both together.
"Use instead" swaps it in (your earlier pick stays at the top of the list, one click swaps back),
"+ Add too" keeps both, "Remove" takes a frame out, and "Keep mine" stops the suggestions for that photo.
Previous / Next (or the arrow keys) go through the photos, with a summary at the end. Nothing changes until
you act, and every change can be undone.

## Skin retouch (opt-in, one photo at a time, all local)

Nothing is retouched unless you ask for it on that photo. Nothing is detected or fixed automatically, so a
tika, bindi, mole or beauty mark is never touched unless you click it.

1. Open a photo in the large view and press **R** (or the **Retouch** button under it).
2. The editor shows the full-size original and the retouched version side by side. Both panes zoom and pan
   together: wheel to zoom at the cursor, drag (left or middle button) to pan, **1** for 100%, **0** to fit
   the faces, **9** for the whole photo.
3. **Spot fix:** click a blemish on a face. cullmate snaps to the spot under the cursor and corrects only that
   spot: redness and darkness go back to the range of the skin around it, pores and shading stay, and a
   raised head gets a tiny fill with real skin texture from nearby. Click a circle again to remove it;
   **[ ]** or Shift+wheel resize the selected circle, **H** hides the circles, **Ctrl+Z** undoes.
   Looks: **Light**, **Natural** (default), **Strong**.
4. **Face filter** (optional, **F**): a phone-camera style skin evening for all faces in the photo, with a
   strength slider. It softens blotchy colour and fine unevenness but keeps pores, wrinkles, the face's
   light and shape. Eyes, brows, lips, beard and hair are never touched.
5. **Save copy** (**Ctrl+S**) writes a NEW JPEG next to the original, in its `retouched` folder, with the
   same file name, so it is easy to find. Your draft is kept if you close without saving. **remove copy**
   deletes only that file (and only if cullmate made it).

Wherever a photo has a retouched copy, cullmate shows that version (grid, large view, selection page,
Choose the frame) with a "retouched" badge; "show original" switches back, everywhere at once. Export uses
the retouched copy by default (a checkbox in the export dialog turns that off). Retouch is also a button
on every photo of a selection and in Choose the frame (**R**).

Spots you saved are remembered per person, at their place on the face. On that person's other photos the
editor offers them ("fix all" or "ignore"); they are never applied on their own.

The suggestions learn from what you keep. Each time you save, every suggested spot is answered: kept (one
of your final marks is on it) or skipped. From then on:

- remembered spots that land on the same blemish are shown as one circle;
- a spot you keep skipping goes quiet (skips on photos taken around the same time count most, since a
  blemish comes and goes and makeup changes per event); fixing it yourself brings it back;
- the faint end is cut where you skip more than you keep (a contrast bar learned from your answers).

Hidden ones are one click away ("N more hidden"). "Ignore" on a photo you do not save counts as skipping
what was shown. Saves made before this existed are replayed once in the background when cullmate starts
(about half a second per photo). On a real wedding catalog with 55 saved photos this went from 16 circles a photo, 24%
of them kept, to 4, 61% kept, while still showing 90% of the spots you went on to fix.

Camera JPEGs are written by DCT splicing: only the 8x8 blocks around the edits are re-encoded with the
camera's own quantization, every other block (and the EXIF/ICC metadata) is bit-identical to the original.
Copies saved before this change stay where they were and are still shown; saving again moves the copy
next to its original.

RAW-only photos can be retouched too. A RAW is sensor data, so the copy is always a JPEG (same name, `.jpg`
in place of the RAW's extension, in the `retouched` folder next to the RAW); the RAW itself is only read.
cullmate picks the source per file:

- If the RAW holds the camera's own full-size JPEG (Sony A7 IV and many newer cameras), the retouch works
  on that picture, so colour, contrast, lens corrections and noise reduction are exactly the camera's. It
  is saved by the same DCT splice, bit-identical outside the edits, also for upright (portrait) shots.
- If the RAW only holds a small preview (Sony A7 III: 1616x1080), the RAW is developed at full size and
  matched to the camera's look: a colour table is fitted to that photo's own embedded preview, starting from
  a table fitted once per camera on a few of its RAWs. It is saved once at quality 95, 4:4:4, sRGB.

Either way the capture time, camera, lens and exposure are copied from the RAW into the new JPEG. Opening a
RAW in the editor takes about half a second (embedded) or two to three seconds (developed). Models: MediaPipe
Face Landmarker (already used) and LaMa (208 MB, Apache-2.0, `cullmate models --retouch` or the button in the
editor). Details and evidence: `docs/RETOUCH_RESEARCH.md`.

## UI keys

| Key | Action |
|---|---|
| Arrows | Move (Shift extends selection) |
| Enter / Space | Large view |
| P / X / U | Pick / reject / clear |
| K | Keep: not a reject (dismisses an auto-cull suggestion) |
| R | Retouch the current photo (opt-in editor: spot fix, face filter, before / after) |
| B | Better frame of a weak photo (B again or Esc goes back) |
| C | Choose the frame: a selected photo next to every other frame of its moment |
| / | Search: a file name (jumps to it) or a scene |
| 1-5, 0 | Rating |
| Z or click | 100% zoom at that spot (kept while flipping frames, handy for comparing focus) |
| Drag / middle-drag | Pan while zoomed; the middle button also zooms in where pressed; a plain click goes back |
| I | Details (camera, every file on disk for this shot) |
| F | Face boxes in the large view |
| N | Name the person in this photo |
| S / L / Delete | Add or remove from the open selection / lock / remove |
| Ctrl+A, Ctrl+Z | Select all, undo (flags, ratings, keeps, adding, removing, swapping, keep mine) |

The bar under the grid always shows the keys for what you are doing (browsing, reviewing suggested
rejects, reviewing a selection), and "? all keys" (or the ? key) lists everything.

The large view always acts on the photo you are looking at. When it shows another photo (the better
frame of a weak one, or a swap alternative from a selection) a banner says so, every key applies to that
photo, and B or Esc goes back. Swap alternatives: click to look, double-click (or "Swap into selection")
to swap; photos auto-cull suggests rejecting are never offered. Menus, checkboxes and buttons hand the
keyboard back to the photos after use, and changing a filter or the sort keeps you on the same photo.

Folder roles (sidebar menu per folder): tell cullmate whether a folder name is an event/ceremony,
a camera/card, a person, meaningless, or should be ignored entirely.

Videos are listed but not analyzed yet.

## Symlinks and exFAT

exFAT drives cannot store symlinks or hardlinks. cullmate never writes to source drives anyway:
selection folders are created on an internal disk and point at the originals. On Windows,
creating symlinks requires Developer Mode (Settings > System > For developers) or admin rights; without
it, exports are copies by default.
