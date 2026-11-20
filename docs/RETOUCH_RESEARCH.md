# Skin retouch for one person: research, prototype results and plan

Date: 2026-11-14. All tests used public images (Wikimedia Commons, raw.pixls.us) and synthetic blemishes.
No photo of the real library was opened. Prototype code: `scratchpad/retouch/scripts/` (see its README),
running log with every number: `scratchpad/retouch/NOTES.md`.

## 1. Decision

**Pipeline, per person (the person comes from cullmate's face clusters):**

1. **Canonical face map.** For every face of the person run MediaPipe FaceLandmarker (478 points) on a full
   resolution face crop and map every face pixel to (u, v) on the MediaPipe canonical face mesh texture
   (898 triangles, barycentric, nearest surface wins, back-facing triangles dropped). A fixed canonical
   skin mask removes eyes, brows, lips, nostrils/alar creases and the hairline/jaw edge. Measured: the same
   spot lands within 0.007 IOD (median) across re-framed copies and within 0.02 IOD (median) across 10
   different real photos of one person taken years apart (IOD = inter-ocular distance, about 63 mm).
2. **Per-photo spot detection** in that skin mask: CIE Lab residuals against a masked smooth background,
   multi-scale scale-normalized LoG on a* (red spots) and on -L* (dark spots), z-scored against the
   photo's own skin texture, then physical gates (disk-vs-ring contrast: a* >= 3.5 for red, L* <= -7 for
   dark; surrounding ring >= 70% usable skin; dark lines with Hessian elongation > 4 are wrinkles and are
   dropped). Beards, hair, deep shadow and specular highlights are excluded using statistics from a
   reference zone (forehead, upper cheeks). Appearance class: **red** (inflamed: pimple, scratch, fresh
   mark) or **dark** (pigmented: mole, freckle, birthmark, scab). Measured on 21 public faces with synthetic
   spots: red-type recall 0.79 (papules 0.88), mole recall 0.84, 99% of synthetic pimples classed red and
   100% of synthetic moles classed dark, 167 ms per face on CPU.
3. **Permanent vs transient on the map.** Cluster the person's spots in canonical space (radius 0.06 IOD).
   For each cluster count photos and days where the location was visible usable skin at sufficient
   resolution, and photos/days where the spot is present. "Present" includes a **forced re-measurement**:
   if the detector did not fire in a photo, the contrast at the same (u, v) is read from that photo's
   canonical residual map; at least half the cluster's contrast counts as present. Rules: dark spots are
   never suggested (moles, freckles, birthmarks stay); red spots present on >= 2/3 of the visible days and
   >= 50% of visible photos are "persistent" (kept, shown with a "remove anyway" option); other red spots
   are "transient" (suggested). With evidence from one day only, red spots are "transient?" (suggested,
   lower confidence). The user's "this is a mole, keep it" / "remove" labels override and are stored per
   cluster.
   Measured on a simulated 3-day shoot: 24/24 synthetic moles kept, ~42/48 one-day pimples labelled
   transient, per-photo recall of those pimples 0.78.
   **Limit:** within a single day a pimple is in every photo, exactly like a mole. Persistence only helps
   across days (haldi, mehndi, wedding, reception). On one day the appearance class plus the user decide.
4. **Benefit score** per photo of the person:
   `benefit = 100 x Q x min(1, sum(w_spot) / 2)`, where `Q` = eyes open x eye-region sharpness measured at
   display scale (cullmate already stores blink and focus per face; picked/selected photos can be boosted)
   and `w_spot` = size term x contrast term for each suggested spot: its diameter when the image is shown
   at 3,600 px on the long side (12x18 in print at 200 dpi, or a 4K screen), 0 below 3 px and 1 from 15 px,
   times its colour contrast, 0 below dE 3 and 1 from dE 12. Suggested spots also need a* >= 5 and radius
   >= 0.015 IOD (about 1 mm), max 12 per face, outside the facial-hair zone of a stubbled face.
   Measured ranking (derived test set): sharp big face with 3 pimples 100, small face (IOD 128 px) 89,
   one small pimple 32, the same 3 pimples on a blurred copy 8.
5. **Correction: LaMa (big-lama, ONNX, Apache-2.0) on a 512x512 window at native resolution** around each
   spot, with an **adaptive spot mask** (lesion score = a* excess + half the L* darkening over a plane fitted
   on the surrounding ring, > 0.35 x peak, connected to the centre, capped at 4x the detected radius,
   feathered) followed by a **colour-only halo removal** (lowers only the low-frequency a* excess around the
   spot, max 6 units, never on pixels darker than their surroundings, never in the inpainted core) and a
   **strength** slider (blend with the original). LaMa only fills a few millimetres of skin, so identity
   cannot change; it keeps pores, hairs and creases (texture ratio 0.93, the closest of all methods on
   colour/tone, dE 1.87 vs 2.38 to 3.15 for the others). 40 ms per window on the RTX 5070 Ti, 1.2 s on CPU.
   **Fallback** (no GPU, or LaMa unavailable): frequency-separated heal (Poisson clone from a matched nearby
   skin donor for texture, harmonic inpainting for the low band), 27 ms per spot, natural on flat skin but
   it can copy a fold or a neighbouring spot near creases, so it is offered with review.
   **Not used:** OpenCV Telea/Navier-Stokes and FSR (plastic disks on textured skin), face restoration
   models GFPGAN/CodeFormer (they regenerate the whole face, documented identity drift, non-commercial or
   mixed licenses).
6. **Source file and output.**
   - Shot with a camera JPEG (RAW+JPEG pairs and JPEG-only, about 2,900 shots): **correct the camera JPEG and
     splice it at the DCT block level**: only the 8x8 blocks of the MCUs touched by the edit are re-encoded,
     with the camera's own quantization tables and chroma subsampling; every other block keeps its original
     coefficients, so the rest of the photo is bit-identical to the camera file (measured: 0 pixels differ
     outside the edited MCUs, edit area PSNR 44 dB, EXIF/ICC/XMP copied, file size unchanged). This keeps the
     delivered look identical to all other photos of the wedding. RAW latitude is not needed for a local
     skin fix.
   - RAW-only shots (about 750): render with rawpy (AHD, camera WB, no auto bright, 16-bit linear sRGB),
     apply a **look LUT fitted to that file's own embedded camera preview** (regularized by a per-camera
     LUT fitted on the shoot's RAW+JPEG pairs), retouch in float32, quantize once, write JPEG quality 95,
     4:4:4, sRGB ICC, EXIF copied from the ARW with Orientation=1 and a new thumbnail. Measured: fitted LUT
     reaches dE2000 1.25 (tone) vs 15 to 21 for plain rawpy renders.
   - Output folder: `~/Pictures/cullmate/<catalog>/retouched/<person>/` (next to the selection export, outside
     every library root, through `safety.py`), file names `<stem>_<shot id>_retouch.jpg` (the library has 540
     repeated base names), plus `manifest.csv`. Originals are only read.

## 2. Evidence

### 2.1 Canonical face map

- Mapping: `facemap.py`. MediaPipe's `canonical_face_model.obj` gives UV coordinates for the 468 mesh vertices
  (the OBJ face list maps vertex to vt indices). Per-pixel (u, v) by per-triangle affine maps; triangles drawn
  far to near by landmark depth, back-facing ones (signed area flips vs UV) are not visible.
- Synthetic multi-photo test (8 public faces x 12 copies with scale 0.55 to 1.0, rotation +-10 degrees, keystone,
  exposure/white balance, noise, JPEG q90): localisation error of the same spot median **0.007 IOD**, p90 0.020 to
  0.027 IOD; cluster spread median 0.005 IOD.
- Real photos: 10 public photos of one public figure, 2009 to 2020, different lighting and expressions. The
  median of the 10 unwrapped textures is sharp (eyes, nose, mouth line up). Spread of spots seen in >= 3 photos:
  median **0.020 IOD**, p90 0.030 IOD. A clustering radius of 0.06 IOD covers both.
- The most persistent "dark spot" on the real person was the alar crease shadow (9 of 10 photos): correctly kept,
  and a hint to widen the nostril exclusion to the alar-facial groove.

### 2.2 Per-photo detection (synthetic ground truth)

21 public colour portraits (IOD 114 to 436 px), 3 trials each with 8 synthetic transient spots (papule, pustule,
faint, reddish-brown mark, scratch; radius 0.02 to 0.065 IOD) and 2 synthetic moles. Spots already present in
the clean photo (real moles, freckles, real red marks) are excluded from precision.

| configuration | transient recall | papule | pustule | mark | scratch | faint (a* 4 to 7) | mole recall | precision of new detections | false pos / face | ms / face |
|---|---|---|---|---|---|---|---|---|---|---|
| z-scores only (v1) | 0.92 | 1.00 | 0.98 | 0.98 | 1.00 | 0.50 | 0.96 | 0.36 | 16.1 | 162 |
| with gates (default, z 4, a* >= 3.5) | **0.79** | 0.88 | 0.80 | 0.82 | 0.99 | 0.34 | **0.84** | **0.68** | 3.7 | 167 |
| stricter (z 5, a* >= 5) | 0.64 | 0.84 | 0.47 | 0.74 | 0.94 | 0.04 | 0.84 | 0.77 | 2.1 | 168 |
| default, faces x0.5 (IOD 57 to 218) | 0.73 | 0.93 | 0.66 | 0.74 | 0.90 | 0.29 | 0.88 | 0.77 | 2.3 | 41 |
| default, faces x0.3 (IOD 34 to 131) | 0.67 | 0.71 | 0.76 | 0.76 | 0.75 | 0.22 | 0.64 | 0.86 | 1.1 | 16 |

v1 (z-scores without physical gates) found 150 to 390 "spots" on every clean face (pores, wrinkles, jaw edge).
Appearance class with gates: synthetic papules, pustules and scratches 100% red, marks 98% red, faint spots 96%
red, moles 100% dark.

Known weak spots of the detector: light stubble is not reliably excluded (dot density and texture ratio do not
separate stubble from pores; mitigated by the stubble rule in the facial-hair zone and by review); older,
ruddy skin has many small red specks (on the real 10-photo person: 31 suggestions per photo at a* >= 5, 9 at
a* >= 5 and r >= 0.015 IOD, 5 at a* >= 6 and r >= 0.015 IOD).

### 2.3 Permanent vs transient

Simulated 3 days x 4 photos per person, 8 public base faces, 3 synthetic moles at fixed canonical positions in
every photo, 6 synthetic pimples/marks each present on one day. Real features of each base face are persistent by
construction, so any of them labelled transient would be a wrong suggestion.

| | result |
|---|---|
| synthetic moles labelled permanent | 24 / 24 |
| one-day spots labelled transient | about 42 / 48 (3 persistent, 1 to 2 marks classed dark, 1 to 3 missed) |
| per-photo recall of one-day spots (suggested in the photos where present) | 0.78 |
| wrong suggestions per photo, no re-measurement | 5.5 (weak real spots flicker around the threshold) |
| wrong suggestions per photo, forced re-measurement | 3.9 |
| ... plus suggest only a* >= 5 | recall 0.75, **0.59** wrong per photo |
| ... a* >= 6 | recall 0.66, 0.25 wrong per photo |
| ... a* >= 8 | recall 0.43, 0.02 wrong per photo |

Default: a* >= 5 with a "show fainter spots" control. Every suggestion is reviewed before rendering anyway.

### 2.4 Benefit score

Derived set from two public photos: synthetic pimples, Gaussian blur sigma 4 px, a 4x smaller face on a canvas.

| photo | Q | spots (weights) | benefit |
|---|---|---|---|
| sharp, big face, 3 pimples | 1.00 | 5 (1.0, 1.0, 0.76, 0.64, 0.58) | 100 |
| same photo, no synthetic pimples | 1.00 | 3 real red marks (1.0, 1.0, 1.0) | 100 |
| small face (IOD 128 px), 3 pimples | 1.00 | 5 (0.8, 0.44, 0.31, 0.14, 0.09) | 89 |
| other photo, 3 pimples | 0.79 | 4 (1.0, 0.69, 0.63, 0.63) | 79 |
| other photo, 1 small pimple | 0.64 | 1 (1.0) | 32 |
| blurred copy, 3 pimples | 0.10 | 3 (0.55, 0.54, 0.51) | 8 |

The second row shows the single-day limit: the photo's own real red marks are suggested until the user marks
them "keep" or other days prove them persistent. In cullmate, `Q` should reuse the stored blink, eye focus
(focus_n) and cull suggestions, and multiply by 1.2 for picked or selected shots (the photos that get printed).

### 2.5 Correction methods

84 synthetic spots on 21 public faces (clean truth known). Fill radius 1.2x the spot radius plus feather,
colour-only halo removal for all methods. Metrics inside the filled disk: dE_lo = CIEDE2000 between blurred
result and blurred truth (tone and colour restored), texture = band-pass energy ratio vs truth (1.0 ideal,
below 0.7 looks plastic), seam = gradient ratio on the edge ring. Visual check: `out/corr2_sheet.jpg`,
`out/corr3_sheet.jpg` (10 cases x 10 methods, looked at).

| method | dE_lo | residual a* | texture (p10 to p90) | seam | ms (512 window) | visual verdict |
|---|---|---|---|---|---|---|
| uncorrected | 4.37 | 5.73 | 1.06 | 1.00 | 0 | |
| OpenCV Telea | 2.38 | -0.17 | **0.43** (0.20 to 1.29) | 0.65 | 15 | smooth plastic disk on textured skin |
| OpenCV Navier-Stokes | 2.40 | -0.03 | **0.51** (0.27 to 1.16) | 0.66 | 15 | same, star-shaped smears |
| Poisson clone from donor | 2.41 | 0.60 | 1.05 (0.80 to 1.72) | 0.99 | 17 | natural on flat skin, copies folds and neighbouring spots |
| frequency separation (donor texture) | 2.51 | -0.19 | 0.98 (0.69 to 1.73) | 0.91 | 24 | as clone, a bit softer |
| heal (clone texture + harmonic low band) | 2.38 | -0.03 | 1.00 (0.72 to 1.71) | 0.96 | 27 | best classical, still copies structure near creases |
| xphoto shiftmap (PatchMatch-like) | 3.15 | -0.45 | 1.01 (0.64 to 1.45) | 0.93 | 616 | visible circular edges, wrong patches |
| xphoto FSR fast | 2.50 | -0.39 | **0.38** (0.18 to 0.79) | 0.70 | 45 | blurry, one catastrophic white blob |
| **LaMa (big-lama ONNX)** | **1.87** | 0.31 | 0.93 (0.75 to 1.22) | 0.88 | 57 GPU | natural in all cases, continues creases and pores |

Earlier run with a wide mask (1.8x radius): every classical method crossed facial structure and only LaMa beat
the uncorrected spot (dE_lo 1.97 vs 2.84). Lesson: masks must be tight, so the mask follows the lesion.

Real acne photo (public, CC BY-SA 4.0, severe acne, 3/4 view; `out/acne_c03c/`): with a fixed disk mask large
lesions left a ghost; the adaptive mask removed them. A first halo removal that also shifted b* turned one dark
red lesion into a grey-brown "bruise"; the final rule (only lower positive a*, never on darker-than-surround
pixels) fixed it. In the final crops, pores, hairs and skin texture are intact and no edges are visible.

### 2.6 Models and libraries

| name | source | size | license | sha256 (downloaded) | speed / notes |
|---|---|---|---|---|---|
| LaMa big-lama ONNX `lama_fp32.onnx` | https://huggingface.co/Carve/LaMa-ONNX/resolve/main/lama_fp32.onnx | 208,044,816 B | Apache-2.0 (repo card; upstream advimman/lama code Apache-2.0) | 1faef5301d78db7dda502fe59966957ec4b79dd64e16f03ed96913c7a4eb68d6 | fixed 512x512, inputs image 0..1 and mask, output 0..255; RTX 5070 Ti CUDA EP 40 ms (batch 4: 36 ms/window, first call 257 ms; needs `ort.preload_dlls()` like cullmate), CPU 1.15 to 1.27 s |
| MediaPipe `canonical_face_model.obj` | https://raw.githubusercontent.com/google-ai-edge/mediapipe/master/mediapipe/modules/face_geometry/data/canonical_face_model.obj | 45,999 B | Apache-2.0 | 8bac80443397e113f41a8b565ea72c59390bc031d9defab289dba7bc0c54e618 | UV map of the 468-vertex mesh |
| MediaPipe FaceLandmarker | already in cullmate | 3.8 MB | Apache-2.0 | (pinned in cullmate) | 478 landmarks + blendshapes; run on a full-res face crop, not the 256 px crop cullmate uses for blendshapes |
| MI-GAN (Picsart) | github.com/Picsart-AI-Research/MI-GAN | about 6M params | MIT | not downloaded | lighter LaMa alternative (512 ONNX pipeline published); candidate if CPU speed matters |
| MAT | github.com/fenglinglwb/MAT | large | research only (built on StyleGAN2-ADA) | not downloaded | not suitable (license, large holes focus) |
| GFPGAN v1.4 | github.com/TencentARC/GFPGAN | about 350 MB (not verified) | Apache-2.0 (code) | not downloaded | regenerates the aligned face; README itself lists "a slight change on identity" for v1.3; plastic skin; rejected |
| CodeFormer | github.com/sczhou/CodeFormer | about 370 MB (not verified) | S-Lab License 1.0 (non-commercial) | not downloaded | fidelity weight trades identity for quality; whole-face regeneration; rejected |
| opencv-contrib xphoto | pip `opencv-contrib-python-headless` | | Apache-2.0 | | shiftmap / FSR, tested and rejected; conflicts with cullmate's `opencv-python-headless` in one venv |
| jpeglib | pip `jpeglib` 1.0.2 | | MPL-2.0 | | read/write DCT coefficients and quant tables (bundles libjpeg 6b to 9e, turbo, mozjpeg) |
| piexif | pip `piexif` | | MIT | | EXIF read (also from ARW) and write |
| rawpy / LibRaw | already in cullmate (rawpy 0.28, LibRaw 0.22.2) | | MIT / LGPL-2.1 or CDDL-1.0 | | see 2.7 |
| darktable-cli, rawtherapee-cli | system packages | | GPL-3.0 | | optional external renderers (process call, no linking); not needed |

Face parsing networks (BiSeNet on CelebAMask-HQ) would give hair/beard masks, but the dataset is research-only,
so the landmark mask plus colour/texture rules was preferred.

### 2.7 RAW to JPEG

Test files: raw.pixls.us (CC0) Sony ILCE-7M3 x3 (2 scenes) and ILCE-7RM3 x4 (one scene in 4 bit-depth and
compression variants). Sony ARWs contain only a 1616x1080 camera JPEG preview (no full-size JPEG), which is the
camera's own rendering and served as the reference. dE2000 vs the camera rendering, first value over all usable
pixels (1 px blur), second "tone" value at 6 px blur on the central 60% (insensitive to sharpening, demosaic
detail, lens distortion and vignetting corrections):

| rendering | dE2000 | tone dE2000 |
|---|---|---|
| rawpy camera WB, no_auto_bright, BT.709 gamma (default curve) | 20.2 | 21.0 |
| rawpy sRGB gamma (2.4, 12.92) | 15.3 | 15.8 |
| rawpy with auto bright (default) | 10.2 | 10.4 (3.2 on one camera, 22 on the other: scene dependent) |
| linear 16-bit + plain sRGB OETF | 15.2 | 15.7 |
| linear + fitted per-channel curves (leave one image out) | 2.83 | 1.41 |
| linear + fitted 17^3 3D LUT (leave one image out) | **2.64** | **1.25** |
| 3D LUT fitted on the same image (upper bound; also "fit to its own embedded preview") | 2.57 | 1.17 |

The one truly different-scene leave-one-out case gave tone dE 2.34 (bound 1.97). The remaining gap is local
processing (DRO, sharpening, noise reduction, lens corrections), which a global LUT cannot copy. Fitting a LUT
takes about 0.2 s (150k samples), so a per-image LUT fitted to the file's own embedded preview is cheap and also
follows that shot's creative style and DRO setting; regularize it toward the per-camera LUT for colours the
preview does not contain.

External renderers: RawTherapee (GPL-3.0, `rawtherapee-cli`) has an "auto-matched tone curve" that derives a
tone curve from the embedded JPEG (its default raw profile since 5.4; it fails when the preview is tiny and does
not match colour); darktable (GPL-3.0, `darktable-cli`) uses per-maker base curves or filmic/sigmoid. Both would
be separate installs called as processes (no linking, so no license impact on cullmate), are slower than rawpy,
and match the camera look less closely than a LUT fitted on the camera's own JPEGs. Not recommended.

Recommended rawpy parameters (timings on 24 MP, Ryzen 9 9950X):

| parameter | value | why |
|---|---|---|
| demosaic_algorithm | AHD (0.25 to 0.5 s); DHT (0.35 to 0.43 s) if more detail is wanted | AAHD 3.0 s and DCB 1.45 s bring nothing visible for skin; AMaZE needs the GPL demosaic pack, not in rawpy wheels |
| use_camera_wb | True | same white balance as the camera JPEG |
| no_auto_bright | True | auto bright is histogram dependent (above: 3 vs 22 dE) |
| output_bps, gamma | 16, (1, 1) | linear 16-bit; the look LUT applies the tone curve once, in float |
| output_color | sRGB (linear primaries) | output is sRGB; ProPhoto only if the look is fitted there |
| highlight_mode | Clip (0) | camera JPEG highlights are clipped too; Blend (2) or Reconstruct (3 to 9) only for a recovery feature |
| exp_shift | none | exposure already matched by the LUT |
| user_flip | default (camera orientation) | pixels upright, then write Orientation=1 |
| half_size | only for previews (0.04 s) | |

JPEG output, measured on a real Sony JPEG (4:2:2, luma quant tables 1 to 7, EXIF) with 6 retouched spots:

| writer | untouched area | edit area PSNR | bytes vs original | time |
|---|---|---|---|---|
| **DCT block splice** (camera quant tables and subsampling, only edited MCUs re-encoded) | **bit-identical** (0 px differ) | 44.4 dB | 1,150,501 vs 1,151,491 | 97 ms (1.7 MP), 1.07 s (24 MP) |
| full re-encode q95 4:4:4 | PSNR 43.7 dB (every pixel shifts) | 43.8 dB | +4% | 0.1 s (24 MP) |
| full re-encode q95 4:2:0 | 41.4 dB | 43.0 dB | -10% | |
| full re-encode q100 4:4:4 | 55.6 dB | 50.7 dB | x2.0 | |

Splice details: APPn segments (EXIF, ICC, XMP) are copied byte for byte; MPF (multi-picture index of the
camera's appended preview) is dropped because the appended image is not carried over; the EXIF thumbnail should
be regenerated (it still shows the blemish). If the camera JPEG needs EXIF rotation, the splice still works
because blocks are stored unrotated: the edit must be mapped back to stored orientation (the prototype falls back
to a q95 4:4:4 re-encode in that case). The RAW-only writer (`raw_render.py`) produced a 6024x4024 JPEG with 40 EXIF
tags (MakerNote dropped, its offsets would be stale), Orientation=1, a new thumbnail and an sRGB ICC: render 0.4 s, numpy LUT 3.7 s (a vectorized or GPU
LUT brings this under 0.3 s), encode 0.2 s.

## 3. Risks and open questions

- **Single-day shoots:** pimples persist all day. Mitigation: appearance class, lower-confidence label, user
  "keep" labels; across a multi-day wedding the day split works. Optional: keep a per-person map across catalogs
  so known moles are remembered next time.
- **False suggestions on ruddy or older skin, stubble, rosacea:** many small red specks; thresholds (a* >= 5,
  r >= 0.015 IOD, top 12 by visibility) keep it to a handful per face, but users should see a sensitivity control.
  Rosacea and broken capillaries are persistent and therefore kept, which is right for identity but may surprise
  users who want them reduced: offer a separate "reduce redness" (colour-only) tool rather than inpainting.
- **Permanent red features** (cherry angioma, red birthmark, scar): kept only if seen on >= 2 days; on one day
  they look like pimples. Review and labels needed.
- **Detector blind spots:** faint spots (a* 4 to 7) recall 0.34 by design; profiles beyond about 60 degrees yaw
  lose landmarks; close-ups without eyes are skipped (MediaPipe needs a face); black-and-white photos carry no a*.
- **Masks:** the alar-facial groove and nasolabial folds produce persistent dark "spots" (kept, harmless); beard
  edges can leak into the skin mask.
- **LaMa limits:** fixed 512 input; very large lesions (more than about 1/4 of the window) or spots touching
  lips/eyes may need a larger window or manual review; GPU path needs cuDNN through `ort.preload_dlls()` (as in
  cullmate). CPU path 1.2 s per spot.
- **Look match for RAW-only shots:** dE about 1 to 2.5 vs camera JPEGs; DRO, lens vignetting and distortion
  correction are not modelled. Faces at 85 mm are rarely affected. Validate on the user's own pairs by counts only
  (cullmate can compute dE locally and log just the number).
- **Test data:** synthetic blemishes are smooth additive colour changes; real acne has more 3D structure. The
  real-person sets were small (10 photos; Commons thumbnails, already resampled). The A7R III samples are one
  scene. Numbers vary a little between runs because spot placement is random.
- **Licenses:** LaMa ONNX Apache-2.0 (check the upstream LICENSE once more before shipping); cullmate already ships
  non-commercial InsightFace weights, so the product stays non-commercial in any case.

## 4. Integration plan for cullmate

### 4.1 New modules

- `retouch.py`: face map, detection, aggregation, benefit (from the prototype `facemap.py`, `blemish.py`,
  `aggregate.py`), all sizes in IOD units, logging counts and timings only.
- `retouch_render.py`: LaMa session (shared with `faces._session`), correction, DCT splice writer, RAW path.
- `api_retouch.py`: endpoints below. Models: add LaMa (pinned sha256) and the canonical OBJ to `models.py`
  bundles, downloaded only when the user opens the retouch feature.
- Dependencies: `jpeglib` (MPL-2.0), `piexif` (MIT). No opencv-contrib.

### 4.2 Database (catalog.db)

```sql
CREATE TABLE IF NOT EXISTS skin_face(
  face_id INTEGER PRIMARY KEY REFERENCES faces(id),
  version INTEGER NOT NULL,
  iod REAL, scale REAL, skin_frac REAL, beard_tex REAL,
  lm BLOB,
  resid_path TEXT,
  analyzed_at REAL
);
CREATE TABLE IF NOT EXISTS skin_spot(
  id INTEGER PRIMARY KEY,
  face_id INTEGER NOT NULL REFERENCES faces(id),
  x REAL, y REAL, r REAL,
  u REAL, v REAL, r_iod REAL,
  kind TEXT NOT NULL,
  da REAL, dl REAL, db REAL, z REAL, beard INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS idx_skin_spot_face ON skin_spot(face_id);
CREATE TABLE IF NOT EXISTS skin_cluster(
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL REFERENCES persons(id),
  u REAL, v REAL, r_iod REAL, kind TEXT,
  n_det INTEGER, n_vis INTEGER, days_det INTEGER, days_vis INTEGER,
  label TEXT,
  user_label TEXT,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS skin_cluster_spot(cluster_id INTEGER, spot_id INTEGER, PRIMARY KEY(cluster_id, spot_id));
CREATE TABLE IF NOT EXISTS retouch_plan(
  id INTEGER PRIMARY KEY,
  person_id INTEGER NOT NULL, shot_id INTEGER NOT NULL, face_id INTEGER NOT NULL,
  benefit REAL, q REAL,
  status TEXT NOT NULL DEFAULT 'suggested',
  strength REAL NOT NULL DEFAULT 1.0,
  method TEXT NOT NULL DEFAULT 'lama',
  edits TEXT,
  updated_at REAL
);
CREATE TABLE IF NOT EXISTS retouch_render(
  plan_id INTEGER PRIMARY KEY REFERENCES retouch_plan(id),
  source_asset_id INTEGER NOT NULL,
  mode TEXT NOT NULL,
  out_relpath TEXT NOT NULL,
  settings_hash TEXT, sha256 TEXT, rendered_at REAL
);
```

Column notes: `skin_face.version` is the detector version (re-run when it changes); `lm` holds the 478x3
landmarks (float16, oriented image); `resid_path` points to the canonical residual map in the cache dir
(512x512x2 int8, compressed). `skin_spot.x, y, r` are oriented-image pixels, `u, v, r_iod` canonical; `kind` is
red or dark. `skin_cluster.label` is permanent, persistent, transient or transient?; `user_label` is keep, remove
or NULL and survives re-runs (matched by (u, v)). `retouch_plan.status` is suggested, accepted, skipped or
rendered; `edits` is JSON with spots removed from or added to the suggestion. `retouch_render.source_asset_id`
is the camera JPEG asset, or the RAW asset for RAW-only shots; `mode` is dct-splice, reencode or raw-render;
`out_relpath` is relative to the retouch output root.

Days come from cullmate's events (or capture date); shots already know `jpeg_asset_id` / `raw_asset_id`.

### 4.3 API

| method and path | purpose |
|---|---|
| `POST /api/retouch/people/{pid}/analyze` | background job: landmarks + spots for every face of the person (progress like recluster) |
| `GET /api/retouch/people/{pid}/map` | clusters with labels and counts, plus `GET .../map.jpg` (median canonical face texture, local only) |
| `GET /api/retouch/clusters/{cid}/faces?n=9` | crops of one canonical spot in several photos (to decide "mole or pimple") |
| `PATCH /api/retouch/clusters/{cid}` | `{user_label: keep, remove or null}` |
| `GET /api/retouch/people/{pid}/suggestions?min_benefit=30&only_picked=1` | ranked photos with spots and benefit |
| `GET /api/retouch/plans/{id}/preview.jpg?side=after&strength=0.8` | face crop before/after, rendered on demand (GPU about 0.2 s for 5 spots), cached |
| `PATCH /api/retouch/plans/{id}` | strength, status, add/remove spots |
| `POST /api/retouch/render` | `{plan_ids or person_id, dest}`: batch job writing NEW JPEGs to `~/Pictures/cullmate/<catalog>/retouched/<person>/` with `manifest.csv`; refuses library roots via `safety.py` |
| `GET /api/retouch/jobs/{id}` | progress, counts, errors (no paths in logs) |

### 4.4 UI flow

1. People tab, person panel: "Skin retouch". First run asks to download the LaMa model (208 MB), then analyses
   the person's faces with a progress bar.
2. **Face map**: the person's median canonical face with markers: dark spots blue (kept), persistent red purple
   ("seen on 3 of 3 days", kept), transient red orange (suggested). Clicking a marker shows that spot in up to 9
   photos with buttons **This is a mole/mark, keep it** (K) and **Remove when visible** (R).
3. **Suggested photos**: grid sorted by benefit, filters "picked/selected only" (default on) and "minimum
   benefit", sensitivity slider (a* threshold). Each card: face crop with a before/after hover.
4. **Review** (large view): split or hold-to-compare before/after, spot markers (click to drop one, click on
   skin to add one), strength slider (default 100% for pimples, remembered), keys: arrows next/previous,
   A accept, S skip, Z zoom 100%.
5. **Render accepted (N)**: chooses the output folder (default above), writes new files, opens the folder.
   Re-rendering replaces only cullmate's own files there (as the symlink export does).

### 4.5 Performance estimate: 1,500 photos of one person (24 MP JPEG or RAW), this machine

| step | per item | total |
|---|---|---|
| decode full-res JPEG + landmarks + detection + residual map | 0.12 + 0.03 + 0.17 s per face, CPU | 8 min on one core, about 1 min with cullmate's process pool |
| clustering, re-measurement, benefit | grid hash in canonical space, about 45k spots | under 5 s |
| interactive preview | 5 spots x 40 ms GPU | about 0.2 s per photo |
| correction of suggested photos (say 300 photos x 5 spots) | 36 to 57 ms per spot on GPU (CPU 1.2 s) | about 1.5 min GPU (30 min CPU; heal fallback 40 s) |
| write camera JPEGs (DCT splice) | 1.1 s each, CPU, parallel | about 40 s with 8 workers |
| RAW-only renders (say 60 of the 300) | render 0.4 s + LUT 0.3 s (vectorized) + LUT fit 0.5 s + encode 0.2 s | about 15 s with 8 workers |
| **total** | | **about 4 minutes** for analysis plus rendering; storage: about 150 KB per face of residual maps (225 MB) in the cache dir |

## 5. Reproduce

All prototype scripts are in `scratchpad/retouch/scripts/` (paths in `scratchpad/retouch/README.md`), run with
`python -I` and a test `CULLMATE_HOME`. Key outputs: `out/det3/` (detection), `out/corr3_metrics.json` and
`out/corr3_sheet.jpg` (correction), `out/multiday/` (permanent vs transient), `out/biden/` (real multi-photo),
`out/benefit/report.json`, `out/jpeg/splice_result.json`, `out/raw_look/raw_look.json`, `out/acne_c03c/`
(real acne before/after).

## 6. Fixes from the first real photo (2026-11-14)

The user reviewed six variants on one of their own photos: the main pimple and the mark below it were not
removed by any of them. Causes and fixes (prototype in `scratchpad/retouch/scripts`, originals kept as `.bak`):

1. **Spot size came from the strongest scale, not the real size.** The detector peaked on the smallest scale
   (the dark-red head), so only the head was filled. Now each candidate is measured at 1, 1.5, 2.2 and 3.2x
   its radius and keeps the size where it stands out most (a bigger size must be 15% better to win), and
   red spots are sized by how far their redness spreads (until below 30% of the centre, at most 4x).
2. **Inflamed swellings were kept as moles.** The swelling under the pimple measured a* +4.2, L -10.8,
   b* -2.2: more dark than red, so it was classed "dark" and never touched. Red-purple (a* >= 3.5 with
   b* <= 0) is blood, not melanin; moles are brown (b* +2 to +8 in the synthetic set). Such spots are now red.
3. **The stubble rule covered the whole lower cheek.** On a face with stubble anywhere, every red spot in the
   beard zone needed twice the contrast, which dropped a pimple on clear skin above the beard line. The rule
   now looks at texture in a ring around the spot only.
4. **Broad swellings need a tone fix, not inpainting.** LaMa on a large hole drifted grey; colour-matching
   its output left hard-edged ovals. Spots of at least 0.03 eye distances now get a texture-preserving tone
   fix: only the low frequencies (Gaussian sigma 0.18 r) inside 1.1 r are replaced by a plane fitted on the
   surrounding skin, faded with a raised cosine to 1.9 r. Pores and hairs are untouched, no seams. LaMa is
   kept for small lesions (pimple heads), with the mask cap shrinking as the spot grows.
5. **The "Balanced" filter used redness only.** Spots now pass on redness OR overall contrast (dE >= 2x the
   redness threshold), since a dark-red swelling is more dark than red.

Result on the user's photo (checked visually with the user's permission): head, swelling and the mark below
are gone in Balanced, Thorough and Maximum, with texture and beard intact.

Synthetic regression, same 29 public faces, 2 trials, old vs new: transient recall 0.769 to 0.780, pustules
0.66 to 0.76, papules 0.87 to 0.89, precision 0.54 to 0.58, false positives per face 6.4 to 5.7, moles
classed red (the dangerous error) 4/76 to 5/87 (5.3% to 5.7%). Faint spots dropped 0.42 to 0.33.

## 7. Natural look (2026-11-14, second round on the same photo)

User feedback on section 6: "doesn't feel natural, it feels something was dabbed on it". Measured without
viewing the photo (scratchpad `tools/natural_metrics.py`: for each edited region, texture and colour spread
inside vs the skin ring around it, compared with untouched patches of the same shape nearby):

| | fine grain | mid detail | colour spread (a*) |
|---|---|---|---|
| natural skin nearby | 1.00 | 0.82 | 0.52 |
| section 6 Balanced | 0.90 | 0.81 | 0.34 |

Texture was fine; the colour inside each fix was a flat, uniform disk (a third less variation than real skin),
which reads as concealer. Causes: `fix_tone` replaced all low frequencies with a plane, `dehalo` flattened a*
to a plane, and LaMa fills carry no pores.

New default (`RETOUCH_MODE=natural`, `correct.even_tone` + `correct.head_mask` + `correct.retexture_fill`):
1. **Colour evening, not replacement.** Background = quadratic fit on a 1.8r..3.2r ring with asymmetric
   outlier rejection (follows clean skin); natural spread = 35th percentile of |residual| / 0.454. Inside the
   spot's own shape, 90% of the excess above `knee` x spread is removed with a smooth hinge; values inside
   the natural range are untouched, so normal blotchiness stays. The correction is itself smoothed
   (sigma 0.3r) so pores keep their contrast. Highlights are never lowered.
2. **Redness defines the spot.** Darkness and hue cast are corrected only where the skin is also redder than
   its surroundings. Beard, stubble and shadow are dark but not red, so they cannot be lightened (an earlier
   try without this lightened 13k dark pixels on the bearded cheek; now ~0 beyond mask edges).
3. **Wider second pass** for big swellings (1.8x radius, so the reference ring sits outside the diffuse
   redness).
4. **Raised heads only get filled**: DoG blobs near the centre that are brighter+yellower (whitehead) or
   darker+clearly redder (core), inside skin. Fill = LaMa for shape, then the fine band (pores, micro relief)
   copied from the best matching clean patch nearby (healing-brush style). Donor found for 6/6 heads.

Result on the user's photo (numbers only), colour spread inside the fixes now matches nearby skin
(0.44 to 0.65 per region vs 0.43 to 0.70), mid detail 0.78 vs 0.80. On public photo c16 (pustule with
swelling) all four measures match untouched skin and, viewed at 160%, the swelling, its head and the pink
haze are gone with hairs and pores continuous. Knobs: `RETOUCH_KNEE` (1.0 default, 0.6 cleaner),
`RETOUCH_HEADS`, `RETOUCH_RETEX`, `RETOUCH_BROAD`; old behaviour: `RETOUCH_MODE=split RETOUCH_TONE=plane
RETOUCH_SMALL=fill+dehalo`.

## 8. In cullmate (2026-11-14)

Integrated as `src/cullmate/retouch/` (facemap, detect, aggregate, correct, engine, service, jpeg_splice),
`api_retouch.py`, the Retouch tab, `cullmate retouch` CLI and schema v7 (`retouch_face`, `retouch_keep`,
`retouch_choice`, `retouch_output`). Only the natural mode of section 7 was ported. Changes from the
prototype:
- Landmarks run on cullmate's face box and are cross-checked against the detector's 5 keypoints (iris centres
  and nose tip within 0.25 eye distances, else other crops are tried, else the face is skipped). On the 10
  public multi-photo faces the agreement is 0.02 to 0.06 eye distances. An extreme close-up with the eyes
  outside the frame produced landmarks off by about 230 px in both crops, which is why the check exists;
  cullmate's detector never yields such faces.
- Speed: the colour correction field is smooth, so it is computed on a reduced copy of the window
  (factor r/10) and scaled back up; the skin mask is built at up to 520 px eye distance. A 12-spot close-up
  went from 8.5 s to 2.2 s (preview), 99% of pixels within 2.8 Lab units of the full-resolution result.
- Raised-head detection additionally needs the blob to be absolutely brighter (whitehead) or redder and darker
  (core) than the ring's median, so the bright fringe a band-pass filter draws beside a dark hair is never filled.
- The canonical face mesh OBJ is vendored (Apache-2.0), so the only download is LaMa (FileSet `retouch-lama`).
- `netguard.py`: audit hook that blocks all non-loopback DNS and connections except checksum-pinned downloads.

Real catalog, person in the user's test photo (counts only): 1,449 faces, 303 RAW-only (skipped), 13 too
small, 116 without a reliable face map, 1,017 analysed in 140 s (0.12 s/face, 8 workers), 974 photos with
something to fix, 663 with benefit >= 50. The test photo rendered through cullmate matches the approved Natural
render within mean 1.05 / p95 2.4 Lab units over the edited area (9 spots instead of 7: better landmarks).
Tests: `tests/test_retouch.py` (synthetic images only: redness removed with texture kept, never outside skin,
dark-but-not-red untouched, highlights kept, whitehead found but not hair, network guard, output folder safety).

## 9. Opt-in editor (2026-11-14, replaces the person-wide flow of section 8)

The automatic person-wide flow was rejected: it sometimes removed a tika, and a general detector cannot know
which marks matter to the people in the photo. The user asked for something fully opt-in instead: open one
photo, point at the blemishes, see the full-size before and after side by side, and optionally apply a
phone-camera style face filter. What changed:
- Removed: `detect.py`, `aggregate.py`, the Retouch tab, `cullmate retouch`, the batch analysis and the
  keep/choice tables. Schema v8 drops `retouch_face`, `retouch_keep` and `retouch_choice` (cullmate's own data)
  and adds `retouch_edit` (draft spec per shot), `retouch_target` (remembered spots per person, in canonical
  face coordinates) and keeps `retouch_output`. The skin mask moved to `skin.py`.
- Spot fix by click: a click inside a face box is snapped to the reddest / darkest point within 0.03 eye
  distances (redness plus half the darkness, against the skin around it, in Lab units). The correction is `even_tone(dark=True)`: since the
  user chose the spot, darkness alone may define it (a scab or dark mark), not just redness. Raised heads are
  filled as before. Only the clicked spots are edited; everything else stays bit-identical.
- Face filter (`correct.face_filter`, strength 0..1): a band split in Lab with scales tied to the eye
  distance (s1 = 0.008 iod, s2 = 0.04 iod, s3 = 0.12 iod). Mid-band brightness is softened by up to 75% except
  strong structure (wrinkles, nose edges keep their contrast), mid-band colour by up to 85%, broad colour
  patches up to s3 by up to 50%, the finest band (pores) by at most 25%. Low-band brightness (the face's light
  and shape) is never touched. Weight is the eroded, feathered skin mask, so eyes, brows, lips, beard and
  hair are untouched and pixels outside the weight stay bit-identical. About 0.13 s per face.
- Remembered spots: a saved spot is stored at its canonical face position (per person, merged within 0.04
  eye distances). On the person's other photos it is projected back through the face map and offered only if
  the image there still has a spot (contrast >= 2 Lab units by the same measure); the user accepts or ignores.
- Preview: the server renders only the edited region and returns it as a full-resolution JPEG patch that
  the browser lays over the original. The patch embeds the source ICC profile (some camera JPEGs are Adobe
  RGB; without it the patch showed as a coloured rectangle). First preview about 2.2 s, cached about 0.2 s.

Checked on public test photos only (the user's photos were not viewed): face filter at 0.5 and 1.0 evens red
patches while wrinkles and pores stay. Tests (synthetic): dark-mode spot evened while auto mode leaves it,
face filter keeps pores (high-pass energy ratio 0.6..1.0), evens a blotch (< 75%), never edits outside skin,
strength 0 is the identity; spec validation.

## 10. RAW-only photos (2026-11-16)

Asked for by the user ("we need a way to retouch raw photos as well"); they chose a JPEG as the result
(delivered as it is, no 16-bit TIFF). Implemented in `retouch/raw_render.py`, wired into `service.py`
(`_shot` returns the RAW for a RAW-only shot, `_image` loads it, `base_jpeg` serves the "before" picture
at `/img/retouch-base/{shot}`).

What the user's own files showed (counts and measurements only, no photo was viewed): 746 RAW-only shots,
715 from the A7 IV and 31 from the A7 III.

- **A7 IV ARWs hold a full-size 7008x4672 camera JPEG** (4:2:2, quantization about quality 80, 3 to 6 MB),
  not just the 1616x1080 preview the A7 III stores. So for these the camera's own rendering is the source
  ("embedded" mode): no colour matching, lens corrections and noise reduction included. Saved by DCT splice
  in the orientation the camera stored it (the upright edit is rotated back by LibRaw's flip, EXIF
  orientation says how to show it), so portrait shots are bit-identical outside the edits too.
- **A7 III ARWs are developed** ("developed" mode) with the section 2.7 parameters, then matched to the
  camera. The reference is the file's own embedded preview, not the RAW+JPEG pairs: on this shoot many
  paired JPEGs are not the camera's rendering (tone dE 3.5 to 4 between preview and JPEG on 3 of 8 sampled
  A7 III pairs; the A7 IV pair JPEGs are 4:4:4 re-exports, PSNR 17 to 26 dB against the embedded JPEG), while
  every RAW carries its preview. The per-camera table is fitted the same way, on 12 RAWs spread over the
  shoot (3 s), and cached in `cache/retouch/look_<camera>_v1.npy`.

Look table: 33^3, input is the sRGB-encoded linear RGB, output display sRGB. Fit: per-channel monotone curves
(128 bins, isotonic) on top of the prior table, then two passes of a 17^3 colour residual (trilinear splat,
[1,2,1] smoothing, prior strength 20 samples). Samples are weighted toward locally even areas so that the
small misalignment between the RAW and the camera's rendering (crop, lens corrections) does not pair up
different colours. Tone dE2000 against the embedded preview, 14 A7 III RAWs not used for the camera table:

| rendering | mean | median | max |
|---|---|---|---|
| linear + plain sRGB encoding | 10.62 | 10.83 | 14.52 |
| camera table only | 2.63 | 1.99 | 7.20 |
| fitted to its own preview, no camera table | 1.44 | 1.37 | 1.97 |
| **fitted to its own preview, on top of the camera table** | **1.27** | **1.23** | **1.69** |

Against the full-size camera JPEG, where the pair's JPEG really is the camera's (preview to JPEG tone dE
0.15 to 0.18, 5 pairs): 0.92 to 1.58. The camera table alone is not enough (max 7.2: exposure compensation
and DRO differ per shot), the per-photo fit is what closes the gap.

Sharpness: the developed picture has 0.68 (median, 14 true camera pairs, ISO 640 to 2000) of the camera
JPEG's fine-detail energy (luma high-pass, sigma 1 px). A luma unsharp mask of amount 0.5, radius 1.0 brings
it to 0.91 (0.89 at sigma 3); 0.8 would reach 1.05 but the spread is wide (one shot 2.06), so it is kept a
little under the camera. Not copied: the camera's noise reduction, distortion, vignetting and chromatic
aberration corrections.

Timings (24 MP, this machine): embedded 0.13 to 0.23 s to open, splice save 0.75 to 1.0 s. Developed:
develop 0.3 s, fit 0.3 to 0.7 s, table 1.5 s (numpy, 16 threads), sharpen 0.2 s; save 0.12 s. The editor
works on 8-bit pixels after the table, so the edited area is quantized twice and everything else once.

EXIF: read from the ARW with piexif (PIL does not open ARW), camera, lens, exposure and time tags kept,
MakerNote dropped, pixel size and orientation set for the new file, a 160 px thumbnail of the retouched
picture added. Output name: the RAW's stem with `.JPG`/`.jpg`; `_raw` is appended if another photo's copy
already has that name.

Also fixed on the way: `service._oriented_size` swapped width and height a second time for camera JPEGs
with EXIF orientation 5 to 8 (the catalog already stores the upright size), which gave the editor a
landscape canvas for portrait JPEGs; and `preview` failed with "No such file or directory" when the first
click on a fresh catalog landed off every face (the cache folder was only made when something was drawn).

Checked: 17 pytest tests (look fit on synthetic camera looks, table precision, dE2000 reference values,
splice for flips 0/3/5/6, RAW shot resolution); the user's real RAWs of both cameras and both orientations
through `load` + `write` into a scratch folder (sizes, EXIF, bit-identity, RAW bytes and modified time
unchanged); the full open, preview, save, remove flow and the editor in headless Chrome on a demo catalog
with two CC0 sample ARWs from raw.pixls.us.

## 11. Suggestions that learn from what you keep (2026-11-18)

User: "the automatic retouch selector should keep recalibrating based on my final selection that I keep.
If I am ignoring all the suggestions that means you're doing something wrong."

Before: every remembered spot of a person was placed on their other photos and offered when its contrast
(engine.snap, Lab units) was at least 2.0. Replayed on a real wedding catalog's 55 saved photos (offers each
photo would have had from the spots remembered before it was saved, against the marks it was saved with;
counts only, no photo viewed): 48 remembered spots, all on one person; a median of 16 circles per photo;
521 of 848 offers sat on top of another offer (several remembered spots snap onto the same blemish);
24% of what was shown was kept. Contrast hardly separates kept from skipped (median 4.8 vs 4.0,
AUC 0.67; spot size 0.46), while the per-spot record does: 13 of 48 spots were never kept.

Online simulation in save order (each photo decided only from answers before it):

| rule | circles / photo | kept of shown | shown of kept |
|---|---|---|---|
| before (no merge, bar 2) | 16 | 0.24 | 1.00 |
| merge spots on the same blemish | 8 | 0.42 | 0.96 |
| + per-spot record, p(keep) >= 0.3, 12 h time weighting | 5 | 0.59 | 0.96 |
| + contrast bar learned (missing a kept spot costs 2 circles) | 4 | 0.61 | 0.90 |
| fixed bar 4 instead | 3 | 0.70 | 0.69 |

(The last two columns are precision and recall of the shown circles; 6 of the kept-but-hidden spots are
below the old bar of 2 and were never shown before either.) Built as the fourth row (`retouch/learn.py`):
Beta(1, 1) record per remembered spot, answers weighted 0.25 + 0.75 exp(-|dt| / 12 h) by capture time,
shown while p >= 0.3; bar = argmin over answered spots of skipped-above + 2 x kept-below, after 30 answers,
between 2 and 15; at most 12 circles. Every measured spot on the photo is answered at save (shown or not),
so a hidden spot you fix by hand counts as kept and comes back. A re-save replaces the photo's answers.
Earlier saves are replayed once at startup (`service.learn_from_history`, about 0.5 s a photo); on a copy
of that real wedding catalog: 55 replayed, 629 answers, bar 2.9, 23 spots quiet; on 12 unsaved photos of that
person the median went from about 10 distinct spots (16 circles before merging) to 4 shown.

Checked: 8 pytest tests (merging, one answer per mark, quiet and back, time weighting, bar, re-save and
Ignore, summary, history replay with an offline photo); the module itself replayed on the real answers
(numbers above); server start with the v9 schema on a demo catalog.
