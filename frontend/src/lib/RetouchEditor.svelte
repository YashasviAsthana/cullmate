<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import {
    api, assetOriginal, retouchImg,
    type RetouchLook, type RetouchMark, type RetouchPreview, type RetouchShot, type RetouchSpec, type RetouchSuggestion, type RetouchSuggestions,
  } from "./api";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  let { sid }: { sid: number } = $props();

  const LOOKS: [RetouchLook, string, string][] = [
    ["light", "Light", "Spots are softened, not removed"],
    ["natural", "Natural", "Spots go back to the skin's own colour; pores and texture stay"],
    ["strong", "Strong", "Evens the spots closer to the surrounding skin"],
  ];

  let info = $state.raw<RetouchShot | null>(null);
  let err = $state<string | null>(null);
  let spec = $state.raw<RetouchSpec>({ marks: [], filter: 0, look: "natural" });
  let history: RetouchSpec[] = [];
  let sel = $state<number>(-1);
  let prev = $state.raw<RetouchPreview | null>(null);
  let shown = $state.raw<{ key: string; box: [number, number, number, number] } | null>(null);
  let busy = $state(false);
  let saving = $state(false);
  let hideMarks = $state(false);
  let sugg = $state.raw<RetouchSuggestion[]>([]);
  /** suggestions the learning held back (you usually skip them here); shown on request */
  let quiet = $state.raw<RetouchSuggestion[]>([]);
  let learned = $state.raw<RetouchSuggestions["learned"] | null>(null);
  let dirty = $state(false);
  let downloading = $state(false);
  /** the full-size "before" picture has arrived (a RAW takes a few seconds: it is read, sometimes developed) */
  let baseReady = $state(false);

  // shared view: z = screen px per image px, (cx, cy) = image point at the centre of each pane
  let paneW = $state(600);
  let paneH = $state(600);
  let z = $state(0.2);
  let cx = $state(0);
  let cy = $state(0);
  let fitted = false;

  const name = $derived(app.shotById.get(sid)?.name ?? "");

  /** the full-size original did not load: almost always the drive with the library is not connected */
  async function originalFailed() {
    console.warn("retouch: the original of shot", sid, "did not load");
    if (isRaw && info) {
      // a RAW is opened by the server: ask it why (a damaged or unsupported file is not "offline")
      try {
        const r = await fetch(info.base);
        if (!r.ok) {
          const d = await r.json().catch(() => null);
          const msg = String(d?.detail ?? "");
          if (msg && !/offline/i.test(msg)) {
            err = `This RAW could not be opened: ${msg}`;
            return;
          }
        }
      } catch {
        // the server itself is unreachable: same message as an unplugged drive
      }
    }
    err = "offline";
  }
  const hasEdits = $derived(spec.marks.length > 0 || spec.filter > 0);
  const isRaw = $derived(!!info && info.source !== "jpeg");
  const rawTip = $derived(
    info?.source === "embedded"
      ? "RAW photo. The retouch works on the camera's own full-size JPEG stored inside the RAW, so colours and detail are exactly the camera's. Save copy writes a JPEG; the RAW is never changed"
      : "RAW photo. The RAW is developed at full size and matched to the camera's own colours and contrast. Save copy writes a high-quality JPEG; the RAW is never changed",
  );

  onMount(async () => {
    app.modalOpen = true;
    try {
      const i = await api.retouchShot(sid);
      info = i;
      if (i.edit) spec = { marks: i.edit.marks ?? [], filter: i.edit.filter ?? 0, look: (i.edit.look as RetouchLook) ?? "natural" };
      fit("faces");
      if (i.remembered) {
        const r = await api.retouchSuggest(sid).catch(() => null);
        // already fixed in this photo: no need to offer it again
        const open = (sg: RetouchSuggestion) => !spec.marks.some((m) => Math.hypot(m.x - sg.x, m.y - sg.y) < Math.max(m.r, sg.r) * 1.5);
        sugg = (r?.suggestions ?? []).filter(open);
        quiet = (r?.hidden ?? []).filter(open);
        learned = r?.learned ?? null;
      }
    } catch (e) {
      const msg = (e as Error).message;
      err = /offline/i.test(msg) ? "offline" : msg;
    }
  });
  onDestroy(() => {
    app.modalOpen = false;
    if (timer) clearTimeout(timer);
  });

  function close() {
    app.retouchId = null;
  }

  // -- view -------------------------------------------------------------------------------------
  function fit(what: "faces" | "all" | "100") {
    if (!info) return;
    let [x0, y0, x1, y1] = [0, 0, info.w, info.h];
    if (what === "faces" && info.faces.length) {
      const big = info.faces.filter((f) => f.box[2] - f.box[0] >= 0.5 * Math.max(...info!.faces.map((g) => g.box[2] - g.box[0])));
      x0 = Math.min(...big.map((f) => f.box[0]));
      y0 = Math.min(...big.map((f) => f.box[1]));
      x1 = Math.max(...big.map((f) => f.box[2]));
      y1 = Math.max(...big.map((f) => f.box[3]));
      const mx = 0.25 * (x1 - x0), my = 0.2 * (y1 - y0);
      [x0, y0, x1, y1] = [Math.max(0, x0 - mx), Math.max(0, y0 - my), Math.min(info.w, x1 + mx), Math.min(info.h, y1 + my)];
    }
    cx = (x0 + x1) / 2;
    cy = (y0 + y1) / 2;
    z = what === "100" ? 1 : Math.min(paneW / (x1 - x0), paneH / (y1 - y0));
    fitted = true;
  }
  $effect(() => {
    // the first measurement of the panes arrives after mount: fit again once
    void paneW;
    void paneH;
    if (info && !fitted) fit("faces");
  });

  const tf = $derived(`translate(${paneW / 2 - cx * z}px, ${paneH / 2 - cy * z}px) scale(${z})`);

  function imgPoint(e: MouseEvent, el: HTMLElement): [number, number] {
    const r = el.getBoundingClientRect();
    return [(e.clientX - r.left - paneW / 2) / z + cx, (e.clientY - r.top - paneH / 2) / z + cy];
  }

  function onWheel(e: WheelEvent) {
    e.preventDefault();
    const el = e.currentTarget as HTMLElement;
    if (e.shiftKey && sel >= 0) return resize(e.deltaY < 0 ? 1.15 : 1 / 1.15);
    const [px, py] = imgPoint(e, el);
    const nz = Math.min(8, Math.max(0.02, z * (e.deltaY < 0 ? 1.2 : 1 / 1.2)));
    const r = el.getBoundingClientRect();
    cx = px - (e.clientX - r.left - paneW / 2) / nz;
    cy = py - (e.clientY - r.top - paneH / 2) / nz;
    z = nz;
  }

  let drag: { x: number; y: number; moved: boolean; btn: number } | null = null;
  let dragging = $state(false);
  function onDown(e: MouseEvent) {
    if (e.button !== 0 && e.button !== 1) return;
    e.preventDefault();
    drag = { x: e.clientX, y: e.clientY, moved: false, btn: e.button };
    dragging = true;
  }
  function onMove(e: MouseEvent) {
    if (drag) {
      const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
      if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
      if (drag.moved) {
        cx -= dx / z;
        cy -= dy / z;
        drag.x = e.clientX;
        drag.y = e.clientY;
      }
    }
    const el = (e.target as HTMLElement).closest(".pane") as HTMLElement | null;
    hover = el ? imgPoint(e, el) : null;
  }
  function onUp(e: MouseEvent) {
    const d = drag;
    drag = null;
    dragging = false;
    if (!d || d.moved || d.btn !== 0) return;
    const el = (e.target as HTMLElement).closest(".pane") as HTMLElement | null;
    if (el) clickAt(...imgPoint(e, el));
  }
  let hover = $state<[number, number] | null>(null);

  // -- marks ------------------------------------------------------------------------------------
  function faceAt(x: number, y: number) {
    if (!info) return null;
    const hits = info.faces.filter((f) => {
      const w = f.box[2] - f.box[0], h = f.box[3] - f.box[1];
      return x >= f.box[0] - 0.15 * w && x <= f.box[2] + 0.15 * w && y >= f.box[1] - 0.25 * h && y <= f.box[3] + 0.25 * h;
    });
    return hits.sort((a, b) => (b.box[2] - b.box[0]) - (a.box[2] - a.box[0]))[0] ?? null;
  }
  function defaultR(x: number, y: number): number {
    const f = faceAt(x, y);
    return f ? Math.max(4, 0.022 * (f.box[2] - f.box[0])) : 12;
  }

  function change(next: RetouchSpec) {
    history.push(spec);
    if (history.length > 100) history.shift();
    spec = next;
    dirty = true;
    schedule();
  }

  function clickAt(x: number, y: number) {
    const tol = 6 / z;
    const hit = spec.marks.findIndex((m) => Math.hypot(m.x - x, m.y - y) <= Math.max(m.r, tol));
    if (hit >= 0) {
      change({ ...spec, marks: spec.marks.filter((_, i) => i !== hit) });
      sel = -1;
      return;
    }
    const sg = sugg.findIndex((m) => Math.hypot(m.x - x, m.y - y) <= Math.max(m.r, tol));
    if (sg >= 0) {
      const m = sugg[sg];
      sugg = sugg.filter((_, i) => i !== sg);
      change({ ...spec, marks: [...spec.marks, { x: m.x, y: m.y, r: m.r }] });
      sel = spec.marks.length - 1;
      return;
    }
    if (!faceAt(x, y)) {
      app.flash("Click on a face: spot fix works on faces");
      return;
    }
    change({ ...spec, marks: [...spec.marks, { x: Math.round(x), y: Math.round(y), r: Math.round(defaultR(x, y)) }] });
    sel = spec.marks.length - 1;
  }

  function resize(f: number) {
    if (sel < 0 || sel >= spec.marks.length) return;
    const marks = spec.marks.map((m, i) => (i === sel ? { ...m, r: Math.max(2, Math.round(m.r * f)) } : m));
    change({ ...spec, marks });
  }

  const quietTitle = $derived(
    learned
      ? `Suggestions learn from what you keep when you save: ${learned.photos} saved photo${learned.photos === 1 ? "" : "s"} so far. ` +
        "Spots you skip go quiet; fix one yourself and it comes back"
      : "",
  );

  function showQuiet() {
    sugg = [...sugg, ...quiet];
    quiet = [];
  }

  /** "Ignore": these suggestions were wrong for this photo. Counted as skipped unless you save it. */
  function ignoreSuggestions() {
    sugg = [];
    void api.retouchDismiss(sid).catch(() => undefined);
  }

  function useAllSuggestions() {
    const add: RetouchMark[] = sugg.map((m) => ({ x: m.x, y: m.y, r: m.r }));
    sugg = [];
    change({ ...spec, marks: [...spec.marks, ...add] });
  }

  function undo() {
    const p = history.pop();
    if (!p) return;
    spec = p;
    sel = -1;
    dirty = true;
    schedule();
  }

  function setFilter(v: number) {
    change({ ...spec, filter: Math.round(v * 100) / 100 });
  }

  // -- preview ----------------------------------------------------------------------------------
  let timer: ReturnType<typeof setTimeout> | null = null;
  let seq = 0;
  function schedule() {
    if (timer) clearTimeout(timer);
    timer = setTimeout(render, 250);
  }
  async function render() {
    const my = ++seq;
    const sp = spec;
    busy = true;
    try {
      const p = await api.retouchPreview(sid, sp);
      if (my !== seq) return;
      prev = p;
      if (p.box && p.key) {
        const img = new Image();
        img.onload = () => {
          if (my === seq) shown = { key: p.key!, box: p.box! };
          busy = false;
        };
        img.onerror = () => (busy = false);
        img.src = retouchImg(p.key);
      } else {
        shown = null;
        busy = false;
      }
      if (p.skipped) app.flash(`${p.skipped} click${p.skipped > 1 ? "s are" : " is"} not on a recognised face and ${p.skipped > 1 ? "were" : "was"} skipped`);
    } catch (e) {
      if (my === seq) {
        busy = false;
        app.error = `Retouch: ${(e as Error).message}`;
      }
    }
  }
  $effect(() => {
    // first render of a restored draft
    if (info && (spec.marks.length || spec.filter > 0) && !prev && !busy) render();
  });

  async function save() {
    if (!hasEdits) return;
    saving = true;
    try {
      const r = await api.retouchSave(sid, spec);
      dirty = false;
      info = await api.retouchShot(sid);
      void app.refreshEdits();
      app.flash(`Saved a retouched copy (${r.spots} spot${r.spots === 1 ? "" : "s"}${spec.filter > 0 ? ", face filter" : ""}). Your original is unchanged`);
    } catch (e) {
      app.error = `Save failed: ${(e as Error).message}`;
    } finally {
      saving = false;
    }
  }

  async function removeCopy() {
    await api.retouchRemoveCopy(sid);
    info = await api.retouchShot(sid);
    void app.refreshEdits();
    app.flash("Removed the retouched copy (the original was never changed)");
  }

  async function download() {
    downloading = true;
    try {
      await api.retouchModel();
      for (let i = 0; i < 600; i++) {
        await new Promise((r) => setTimeout(r, 1000));
        const s = await api.retouchStatus();
        if (s.model_ready) break;
        if (s.download.error) throw new Error(s.download.error);
      }
      info = await api.retouchShot(sid);
      if (spec.marks.length) render();
    } catch (e) {
      app.error = `Download: ${(e as Error).message}`;
    } finally {
      downloading = false;
    }
  }

  function onKey(e: KeyboardEvent) {
    const t = e.target as HTMLElement | null;
    if (t instanceof HTMLInputElement && t.type !== "range" && t.type !== "checkbox") return;
    const k = e.key;
    let used = true;
    if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === "z") undo();
    else if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === "s") save();
    else if (e.ctrlKey || e.metaKey || e.altKey) used = false;
    else if (k === "Escape") close();
    else if (k === "[") resize(1 / 1.15);
    else if (k === "]") resize(1.15);
    else if (k === "Delete" || k === "Backspace") {
      if (sel >= 0) {
        change({ ...spec, marks: spec.marks.filter((_, i) => i !== sel) });
        sel = -1;
      }
    } else if (k === "0") fit("faces");
    else if (k === "9") fit("all");
    else if (k === "1") fit("100");
    else if (k === "h" || k === "H") hideMarks = !hideMarks;
    else if (k === "f" || k === "F") setFilter(spec.filter > 0 ? 0 : 0.5);
    else used = false;
    if (used) {
      e.preventDefault();
      e.stopPropagation();
    }
  }
</script>

<svelte:window onkeydowncapture={onKey} onmousemove={onMove} onmouseup={onUp} />

<div class="ed" role="dialog" aria-label="Retouch this photo">
  <div class="bar">
    <span class="ttl"><Icon name="wand" size={15} /> <b>Retouch</b></span>
    <span class="fname" title={name}>{name}</span>
    {#if isRaw}<span class="rawchip" title={rawTip}>RAW</span>{/if}
    <span class="sep"></span>
    <span class="grp" title="Click each blemish on the face (either side). Click a circle again to remove it.">
      <span class="lbl">Spot fix</span>
      <span class="seg">
        {#each LOOKS as [l, label, tip] (l)}
          <button class:on={spec.look === l} title={tip} onclick={() => change({ ...spec, look: l })}>{label}</button>
        {/each}
      </span>
    </span>
    <label class="grp" title="Phone-style skin smoothing on the faces (off unless you turn it on). F toggles">
      <input type="checkbox" checked={spec.filter > 0} onchange={(e) => setFilter((e.currentTarget as HTMLInputElement).checked ? 0.5 : 0)} />
      <span class="lbl">Face filter</span>
      <input type="range" min="0.1" max="1" step="0.05" value={spec.filter || 0.5} disabled={spec.filter <= 0}
        onchange={(e) => setFilter(+(e.currentTarget as HTMLInputElement).value)} />
      {#if spec.filter > 0}<span class="num">{Math.round(spec.filter * 100)}%</span>{/if}
    </label>
    <span class="grow"></span>
    <button class="ghost" onclick={undo} title="Undo (Ctrl+Z)">Undo</button>
    <button class="ghost" onclick={() => change({ ...spec, marks: [], filter: 0 })} disabled={!hasEdits} title="Remove every spot and the filter">Clear</button>
    <button class="primary" onclick={save} disabled={!hasEdits || saving || busy} title="Write a new retouched JPEG (Ctrl+S). Your original is never changed">
      {saving ? "Saving..." : info?.output && !dirty ? "Saved" : "Save copy"}
    </button>
    <button class="ghost" onclick={close} title="Close (Esc). Your clicks are kept for next time"><Icon name="x" size={13} /> Close</button>
  </div>

  {#if info && !info.model_ready}
    <div class="note">
      <Icon name="info" size={14} />
      <span>Raised pimple heads need one local model (LaMa, 208 MB, Apache-2.0), downloaded once and checked against a fixed
      fingerprint. Nothing about your photos is sent. Without it, spots are only colour-evened.</span>
      <button class="ghost sm" onclick={download} disabled={downloading}>{#if downloading}<span class="spinner"></span> Downloading{:else}Download{/if}</button>
    </div>
  {/if}
  {#if sugg.length}
    <div class="note sug">
      {sugg.length} spot{sugg.length > 1 ? "s" : ""} you fixed before on this person {sugg.length > 1 ? "are" : "is"} visible here
      (dashed circles). Click one to fix it, or
      <button class="ghost sm" onclick={useAllSuggestions}>Fix all {sugg.length}</button>
      <button class="link" onclick={ignoreSuggestions}>Ignore</button>
      {#if quiet.length}<button class="link" onclick={showQuiet} title={quietTitle}>{quiet.length} more hidden</button>{/if}
    </div>
  {:else if quiet.length}
    <div class="note sug">
      {quiet.length} remembered spot{quiet.length > 1 ? "s are" : " is"} hidden: on earlier saves you usually left
      {quiet.length > 1 ? "them" : "it"} alone.
      <button class="link" onclick={showQuiet} title={quietTitle}>Show</button>
    </div>
  {/if}

  {#if err === "offline"}
    <div class="blank">
      <span class="glyph"><Icon name="alert" size={20} /></span>
      <b>The original photo cannot be reached</b>
      <p>Retouch works on the full-size file, and the folder that holds your library is not connected right now.
        Plug in or mount the drive, then open Retouch again. Nothing was changed.</p>
      <button class="ghost" onclick={close}>Close</button>
    </div>
  {:else if err}
    <div class="center">{err}</div>
  {:else if info}
    <div class="panes">
      {#each ["before", "after"] as side (side)}
        <div class="pane" bind:clientWidth={paneW} bind:clientHeight={paneH} onwheel={onWheel} onmousedown={onDown} role="presentation">
          <div class="canvas" style:width={`${info.w}px`} style:height={`${info.h}px`} style:transform={tf}>
            <img class="base" src={info.base ?? assetOriginal(info.asset_id)} alt="" draggable="false" onload={() => (baseReady = true)} onerror={originalFailed} />
            {#if side === "after" && shown}
              <img class="patch" src={retouchImg(shown.key)} alt="" draggable="false"
                style:left={`${shown.box[0]}px`} style:top={`${shown.box[1]}px`}
                style:width={`${shown.box[2] - shown.box[0]}px`} style:height={`${shown.box[3] - shown.box[1]}px`} />
            {/if}
            {#if !hideMarks}
              <svg class="marks" viewBox={`0 0 ${info.w} ${info.h}`} width={info.w} height={info.h}>
                {#each sugg as m (m.k)}
                  <circle cx={m.x} cy={m.y} r={m.r * 1.3} class="sg" />
                {/each}
                {#each spec.marks as m, i (i)}
                  <circle cx={m.x} cy={m.y} r={m.r * 1.3} class:on={i === sel} class="mk" />
                {/each}
                {#if hover && !dragging}
                  <circle cx={hover[0]} cy={hover[1]} r={defaultR(hover[0], hover[1]) * 1.3} class="hv" />
                {/if}
              </svg>
            {/if}
          </div>
          <span class="tag">{side === "before" ? "Original" : busy ? "Retouched (updating...)" : "Retouched"}</span>
          {#if !baseReady}
            <div class="loading"><span class="spinner"></span> {info.source === "developed" ? "Developing the RAW" : isRaw ? "Reading the RAW" : "Loading the photo"}</div>
          {/if}
        </div>
      {/each}
    </div>
  {:else}
    <div class="center"><span class="spinner"></span> Opening</div>
  {/if}

  <div class="foot">
    <span class="keys">
      <span><b>Click</b> a blemish to fix it, again to remove</span>
      <span><kbd>[</kbd><kbd>]</kbd> or <kbd>Shift</kbd>+wheel size</span>
      <span><b>Wheel</b> zoom, <b>drag</b> move</span>
      <span><kbd>0</kbd> faces <kbd>1</kbd> 100% <kbd>9</kbd> whole photo</span>
      <span><kbd>H</kbd> hide circles <kbd>F</kbd> face filter</span>
    </span>
    <span class="grow"></span>
    {#if info?.output}
      <span class="muted" title={info.output.path}>Saved next to the original: retouched/{info.output.path.split(/[\\/]/).pop()}</span>
      <button class="quiet sm" onclick={() => api.retouchReveal(sid)}><Icon name="folder" size={13} /> Open folder</button>
      <button class="link" onclick={removeCopy}>Remove copy</button>
    {:else}
      <span class="muted" title={info?.dest}>Nothing changes until you press Save copy; it saves a new {isRaw ? "JPEG" : "file"} with the same name in a "retouched" folder next to the {isRaw ? "RAW" : "original"}</span>
    {/if}
  </div>
</div>

<style>
  .ed {
    position: fixed;
    inset: 0;
    z-index: 60;
    background: var(--loupe-bg);
    display: flex;
    flex-direction: column;
    color: var(--fg);
  }
  .bar,
  .foot {
    display: flex;
    align-items: center;
    gap: 10px;
    min-height: 46px;
    padding: 8px 12px 8px 14px;
    flex-wrap: wrap;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
  }
  .foot {
    min-height: 38px;
    padding: 6px 14px;
    border-top: 1px solid var(--line);
    border-bottom: 0;
    font-size: 12px;
  }
  .ttl {
    display: inline-flex;
    align-items: center;
    gap: 8px;
    font-size: 14px;
  }
  .ttl :global(.icon) {
    color: var(--edit);
  }
  .ttl b {
    font-weight: 600;
  }
  .fname {
    color: var(--muted);
    max-width: 260px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .rawchip {
    padding: 0 7px;
    line-height: 18px;
    border-radius: var(--r-pill);
    border: 1px solid var(--line-strong);
    color: var(--fg-2);
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.06em;
    cursor: help;
  }
  .loading {
    position: absolute;
    inset: 0;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    color: var(--muted);
    pointer-events: none;
  }
  .sep {
    width: 1px;
    height: 18px;
    margin: 0 4px;
    background: var(--line);
  }
  .grow {
    flex: 1;
  }
  .grp {
    display: inline-flex;
    align-items: center;
    gap: 8px;
  }
  label.grp {
    margin-left: 10px;
    cursor: pointer;
  }
  .lbl {
    color: var(--fg-2);
  }
  .grp input[type="range"] {
    width: 120px;
  }
  .num {
    font-variant-numeric: tabular-nums;
    width: 34px;
    color: var(--fg-2);
  }
  .note {
    padding: 8px 14px;
    background: var(--accent-bg);
    border-bottom: 1px solid var(--line);
    display: flex;
    gap: 10px;
    align-items: center;
    flex-wrap: wrap;
    font-size: 12.5px;
    color: var(--fg-2);
  }
  .note :global(.icon) {
    color: var(--accent);
  }
  .note.sug {
    background: var(--sel-bg);
  }
  .panes {
    flex: 1;
    display: grid;
    grid-template-columns: 1fr 1fr;
    gap: 2px;
    min-height: 0;
    background: var(--line);
  }
  .pane {
    position: relative;
    overflow: hidden;
    background: #000;
    cursor: crosshair;
    min-height: 0;
  }
  .canvas {
    position: absolute;
    left: 0;
    top: 0;
    transform-origin: 0 0;
  }
  .canvas img {
    position: absolute;
    display: block;
    user-select: none;
    pointer-events: none;
  }
  .base {
    left: 0;
    top: 0;
    width: 100%;
    height: 100%;
  }
  .marks {
    position: absolute;
    left: 0;
    top: 0;
    pointer-events: none;
    overflow: visible;
  }
  .marks circle {
    fill: none;
    vector-effect: non-scaling-stroke;
    stroke-width: 2;
  }
  .marks .mk {
    stroke: #ff5a4f;
  }
  .marks .mk.on {
    stroke: #ffd24f;
  }
  .marks .sg {
    stroke: #4fa3ff;
    stroke-dasharray: 5 4;
  }
  .marks .hv {
    stroke: rgba(255, 255, 255, 0.45);
    stroke-width: 1;
  }
  .tag {
    position: absolute;
    top: 10px;
    left: 10px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    padding: 0 10px;
    line-height: 22px;
    border-radius: var(--r-pill);
    font-size: 12px;
    font-weight: 500;
    pointer-events: none;
  }
  .blank {
    flex: 1;
    height: auto;
  }
  .center {
    flex: 1;
    display: flex;
    align-items: center;
    justify-content: center;
    gap: 10px;
    color: var(--muted);
  }
  .keys {
    display: flex;
    gap: 6px 18px;
    flex-wrap: wrap;
    color: var(--muted);
  }
  .keys span {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .keys b {
    color: var(--fg-2);
    font-weight: 500;
  }
  .muted {
    color: var(--muted);
  }
</style>
