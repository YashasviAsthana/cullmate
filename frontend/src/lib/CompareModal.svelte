<script lang="ts">
  import { onDestroy, onMount } from "svelte";
  import { api, faceUrl, personLabel, previewUrl, type BestFace } from "./api";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  interface Pair {
    a: number;
    b: number;
    sim?: number;
  }

  let { pairs, start = 0, onclose }: { pairs: Pair[]; start?: number; onclose: () => void } = $props();

  let idx = $state(0);
  let facesA = $state.raw<BestFace[]>([]);
  let facesB = $state.raw<BestFace[]>([]);
  let bigA = $state<number | null>(null);
  let bigB = $state<number | null>(null);
  let context = $state<BestFace | null>(null);
  let ctxNat = $state<{ w: number; h: number } | null>(null);
  let ctxW = $state(0);
  let ctxH = $state(0);
  let busy = $state(false);
  let done = $state(0);
  let rejected = $state.raw<Set<string>>(new Set());

  onMount(() => {
    idx = start;
    app.modalOpen = true;
  });
  onDestroy(() => {
    app.modalOpen = false;
  });

  /** pairs still open: both people exist (merges remove some) and not answered "different" */
  const live = $derived(
    pairs.filter((p) => app.personById.has(p.a) && app.personById.has(p.b) && !rejected.has(`${p.a}-${p.b}`)),
  );
  const pair = $derived<Pair | undefined>(live[idx]);
  const A = $derived(pair ? app.personById.get(pair.a) : undefined);
  const B = $derived(pair ? app.personById.get(pair.b) : undefined);

  $effect(() => {
    const p = pair;
    facesA = [];
    facesB = [];
    context = null;
    if (!p) return;
    let cancelled = false;
    Promise.all([api.bestFaces(p.a, 9), api.bestFaces(p.b, 9)]).then(([fa, fb]) => {
      if (cancelled) return;
      facesA = fa;
      facesB = fb;
      bigA = fa[0]?.id ?? null;
      bigB = fb[0]?.id ?? null;
    });
    return () => {
      cancelled = true;
    };
  });

  const ctxRect = $derived.by(() => {
    if (!ctxNat || !ctxW || !ctxH) return null;
    const sc = Math.min(ctxW / ctxNat.w, ctxH / ctxNat.h);
    const w = ctxNat.w * sc, h = ctxNat.h * sc;
    return { x: (ctxW - w) / 2, y: (ctxH - h) / 2, w, h };
  });

  /** after a merge or "different" the answered pair leaves `live`, so the same index shows the next one */
  function advance() {
    done += 1;
  }

  async function same() {
    if (!pair || !A || !B || busy) return;
    busy = true;
    const into = [A, B].sort((x, y) => Number(!!y.name) - Number(!!x.name) || y.key - x.key || y.shots - x.shots)[0].id;
    const res = await app.runBusy("Merge", () => api.merge([pair.a, pair.b], into));
    if (res) {
      await app.reloadPeople();
      app.flash(`Merged into ${personLabel(app.personById.get(into))}`);
      advance();
    }
    busy = false;
  }

  async function different() {
    if (!pair || busy) return;
    busy = true;
    const res = await app.runBusy("Save", () => api.notSame(pair.a, pair.b));
    if (res) {
      rejected = new Set([...rejected, `${pair.a}-${pair.b}`]);
      advance();
    }
    busy = false;
  }

  function skip() {
    idx += 1;
  }

  function back() {
    if (idx > 0) idx -= 1;
  }

  function onKey(e: KeyboardEvent) {
    if ((e.target as HTMLElement)?.closest("input, textarea, select")) return;
    const k = e.key.toLowerCase();
    if (k === "escape") context ? (context = null) : onclose();
    else if (k === "y" || k === "enter") same();
    else if (k === "d" || k === "n") different();
    else if (k === "arrowright" || k === "s") skip();
    else if (k === "arrowleft") back();
    else return;
    e.preventDefault();
    e.stopPropagation();
  }

  function showContext(f: BestFace) {
    ctxNat = null;
    context = f;
  }
</script>

<svelte:window onkeydown={onKey} />

<!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
<div class="scrim overlay" onclick={onclose}>
  <div class="dialog box" onclick={(e) => e.stopPropagation()}>
    {#if !pair || !A || !B}
      <div class="blank empty">
        <span class="glyph"><Icon name="check" size={20} /></span>
        <b>No more suggestions</b>
        {#if done}<p>You reviewed {done}.</p>{/if}
        <button class="primary" onclick={onclose}>Close</button>
      </div>
    {:else}
      <header>
        <h2>Same person?</h2>
        <span class="muted">{idx + 1} of {live.length}{pair.sim ? ` · similarity ${Math.round(pair.sim * 100)}%` : ""}</span>
        <span class="grow"></span>
        <button class="quiet sm" onclick={onclose}><kbd>Esc</kbd> Close</button>
      </header>

      <div class="sides">
        {#each [{ p: A, faces: facesA, big: bigA, setBig: (v: number) => (bigA = v) }, { p: B, faces: facesB, big: bigB, setBig: (v: number) => (bigB = v) }] as side, si (si)}
          <section class="side">
            <div class="who">
              <span class="pname">{personLabel(side.p)}</span>
              <span class="muted">{side.p.shots} photos</span>
            </div>
            <button class="big" onclick={() => { const f = side.faces.find((x) => x.id === side.big); if (f) showContext(f); }} title="Click to see the whole photo">
              {#if side.big}<img src={faceUrl(side.big, true)} alt="" />{/if}
            </button>
            <div class="grid">
              {#each side.faces as f (f.id)}
                <button class="thumb" class:on={f.id === side.big} onclick={() => side.setBig(f.id)} ondblclick={() => showContext(f)}
                  title="Click: show large. Double-click: whole photo">
                  <img src={faceUrl(f.id)} alt="" loading="lazy" />
                </button>
              {/each}
            </div>
          </section>
        {/each}
      </div>

      <footer>
        <button class="primary" disabled={busy} onclick={same}>Same person, merge <kbd>Y</kbd></button>
        <button class="ghost danger" disabled={busy} onclick={different}>Different people <kbd>D</kbd></button>
        <button class="quiet" disabled={busy} onclick={skip}>Not sure, skip <kbd>&rarr;</kbd></button>
        <span class="grow"></span>
        <span class="muted small">Click a face to enlarge it, click the big face (or double-click a small one) to see the whole photo.</span>
      </footer>
    {/if}

    {#if context}
      {@const sh = app.shotById.get(context.shot_id)}
      <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
      <div class="ctx" onclick={() => (context = null)}>
        <div class="ctxbox" bind:clientWidth={ctxW} bind:clientHeight={ctxH}>
          {#if sh}
            <img src={previewUrl(sh)} alt="" onload={(e) => { const i = e.currentTarget as HTMLImageElement; ctxNat = { w: i.naturalWidth, h: i.naturalHeight }; }} />
            {#if ctxRect}
              <div class="fbox" style="left:{ctxRect.x + context.x * ctxRect.w}px;top:{ctxRect.y + context.y * ctxRect.h}px;width:{context.w * ctxRect.w}px;height:{context.h * ctxRect.h}px"></div>
            {/if}
          {/if}
        </div>
        <span class="ctxhint">Click anywhere or press Esc to go back</span>
      </div>
    {/if}
  </div>
</div>

<style>
  .overlay {
    z-index: 45;
  }
  .box {
    position: relative;
    width: min(1200px, 96vw);
    height: min(860px, 94vh);
    display: grid;
    grid-template-rows: auto 1fr auto;
    overflow: hidden;
  }
  header,
  footer {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 12px 18px;
  }
  header {
    border-bottom: 1px solid var(--line);
  }
  footer {
    border-top: 1px solid var(--line);
  }
  h2 {
    font-size: 16px;
  }
  .grow {
    flex: 1;
  }
  .muted {
    color: var(--muted);
  }
  .small {
    font-size: 11.5px;
  }
  .sides {
    display: grid;
    grid-template-columns: 1fr 1fr;
    min-height: 0;
  }
  .side {
    display: grid;
    grid-template-rows: auto 1fr auto;
    gap: 10px;
    padding: 14px 18px;
    min-height: 0;
  }
  .side + .side {
    border-left: 1px solid var(--line);
  }
  .who {
    display: flex;
    gap: 10px;
    align-items: baseline;
  }
  .pname {
    font-size: 15px;
    font-weight: 600;
  }
  .big {
    min-height: 0;
    border: 0;
    padding: 0;
    background: var(--loupe-bg);
    border-radius: var(--r-md);
    overflow: hidden;
    cursor: zoom-in;
  }
  .big img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
  }
  .grid {
    display: grid;
    grid-template-columns: repeat(9, 1fr);
    gap: 6px;
  }
  .thumb {
    aspect-ratio: 1;
    padding: 0;
    border: 2px solid transparent;
    border-radius: var(--r-sm);
    overflow: hidden;
    background: var(--cell);
    cursor: pointer;
    transition: border-color var(--fast) var(--ease);
  }
  .thumb:hover {
    border-color: var(--line-strong);
  }
  .thumb.on {
    border-color: var(--accent);
  }
  .thumb img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }
  footer .primary,
  footer .ghost,
  footer .quiet {
    height: 32px;
    padding: 0 14px;
  }
  .empty {
    grid-row: 1 / span 3;
  }
  .ctx {
    position: absolute;
    inset: 0;
    background: #050505;
    display: grid;
    grid-template-rows: 1fr auto;
    padding: 16px;
    cursor: zoom-out;
  }
  .ctxbox {
    position: relative;
    min-height: 0;
  }
  .ctxbox img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
  }
  .fbox {
    position: absolute;
    border: 2px solid var(--accent);
    border-radius: var(--r-sm);
    box-shadow: 0 0 0 2000px rgba(0, 0, 0, 0.25);
  }
  .ctxhint {
    text-align: center;
    color: var(--muted);
    font-size: 12px;
    padding-top: 8px;
  }
</style>
