<script lang="ts">
  import { eventLabel, type Shot } from "./api";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  type Filter = "all" | "better" | "retouched" | "locked" | "kept" | "removed";
  let filter = $state<Filter>("all");
  let q = $state("");

  const sel = $derived(app.activeSel);
  const skipped = $derived(new Set(sel?.upgrade_skipped ?? []));
  const byTime = (a: Shot, b: Shot) => (a.te ?? a.t ?? 0) - (b.te ?? b.t ?? 0);
  const items = $derived(
    (sel?.items ?? []).map((i) => app.shotById.get(i.shot_id)).filter((s): s is Shot => !!s).sort(byTime),
  );
  const removed = $derived(
    (sel?.excluded ?? []).map((id) => app.shotById.get(id)).filter((s): s is Shot => !!s && !app.inSel.has(s.id)).sort(byTime),
  );
  const counts = $derived({
    all: items.length,
    better: items.filter((s) => app.upgradeById.has(s.id)).length,
    retouched: items.filter((s) => app.edits.has(s.id)).length,
    locked: items.filter((s) => app.lockedSel.has(s.id)).length,
    kept: items.filter((s) => skipped.has(s.id)).length,
    removed: removed.length,
  });
  const FILTERS: [Filter, string, string][] = [
    ["all", "All", "Every photo in this selection"],
    ["better", "Better frame available", "Photos with a clearly better frame of the same moment"],
    ["retouched", "Retouched", "Photos with a retouched copy (saved next to the original, in its retouched folder)"],
    ["locked", "Locked", "Kept on every re-draft"],
    ["kept", "Kept as yours", "You chose to keep these over the suggested frames"],
    ["removed", "Removed by you", "Taken out of the selection: put them back if you change your mind"],
  ];

  const shown = $derived.by(() => {
    let list: Shot[];
    if (filter === "removed") list = removed;
    else if (filter === "better") list = items.filter((s) => app.upgradeById.has(s.id));
    else if (filter === "retouched") list = items.filter((s) => app.edits.has(s.id));
    else if (filter === "locked") list = items.filter((s) => app.lockedSel.has(s.id));
    else if (filter === "kept") list = items.filter((s) => skipped.has(s.id));
    else list = items;
    const n = q.trim().toLowerCase();
    return n ? list.filter((s) => s.name.toLowerCase().includes(n)) : list;
  });

  /** consecutive photos of one event under one heading */
  const groups = $derived.by(() => {
    const out: { key: string; label: string; shots: Shot[] }[] = [];
    for (const s of shown) {
      const last = out[out.length - 1];
      if (last && last.shots[0].ev === s.ev) last.shots.push(s);
      else out.push({ key: `${s.ev}-${s.id}`, label: eventLabel(s.ev != null ? app.eventById.get(s.ev) : null), shots: [s] });
    }
    return out;
  });

  // a filter that empties itself (last better frame handled) falls back to all photos
  $effect(() => {
    if (filter !== "all" && counts[filter] === 0) filter = "all";
  });

  function open(s: Shot) {
    if (filter === "removed") return;
    app.openChooser(shown.map((x) => x.id), s.id, filter === "better" ? "upgrades" : "list");
  }
</script>

{#if sel}
  <div class="bar">
    <div class="filters" role="group" aria-label="Show">
      {#each FILTERS as [f, label, tip] (f)}
        {#if f === "all" || counts[f] > 0}
          <button class:on={filter === f} class:up={f === "better"} onclick={() => (filter = f)} title={tip}>
            {label} <span class="n">{counts[f]}</span>
          </button>
        {/if}
      {/each}
    </div>
    <div class="find"><Icon name="search" /><input type="text" placeholder="Find a file name" bind:value={q} aria-label="Find a file name" /></div>
    {#if counts.retouched}
      <label class="edt" title="Retouched copies are saved next to the original, in its retouched folder, under the same name">
        <input type="checkbox" checked={app.showEdited} onchange={() => app.toggleEdited()} /> Show retouched versions
      </label>
    {/if}
  </div>

  {#if !items.length && filter !== "removed"}
    <div class="blank empty">
      <span class="glyph"><Icon name="image" size={20} /></span>
      <b>This selection is empty</b>
      <p>Use <strong>Add photos</strong>, then press <kbd>S</kbd> or click <kbd>+</kbd> on any photo.</p>
    </div>
  {:else if !shown.length}
    <div class="blank empty"><p>Nothing matches.</p></div>
  {:else}
    <p class="lead">
      {#if filter === "removed"}
        These are <b>not</b> in the selection. Put one back to add it again.
      {:else}
        Every photo here is <span class="inword">in "{sel.name}"</span>. Click a photo to see the other frames of its
        moment, swap it, or add more.
      {/if}
    </p>
    {#each groups as g (g.key)}
      {#if groups.length > 1 || g.label !== "No event"}<h4>{g.label} <span class="n">{g.shots.length}</span></h4>{/if}
      <div class="tiles" style="grid-template-columns:repeat(auto-fill,minmax({Math.min(260, Math.max(140, app.cellSize - 20))}px,1fr))">
        {#each g.shots as s (s.id)}
          {@const up = app.upgradeById.get(s.id)}
          {@const locked = app.lockedSel.has(s.id)}
          {@const out = filter === "removed"}
          <div class="tile" class:out>
            <button class="timg" onclick={() => open(s)} disabled={out}
              title={out ? s.name : `${s.name}: see other frames, swap or add (opens Choose the frame)`}>
              <img src={app.thumbOf(s)} alt="" loading="lazy" draggable="false" />
              {#if !out}<span class="inb" title={`In "${sel.name}"`}><Icon name="check" size={12} stroke={3} /></span>{/if}
              {#if up}<span class="upb">{up.options} better frame{up.options === 1 ? "" : "s"}</span>{/if}
              <span class="tl">
                {#if locked}<span class="lk"><Icon name="lock" size={10} stroke={2.2} /> locked</span>{/if}
                {#if app.edits.has(s.id)}<span class="lk ed" title={app.showEdited ? "Showing the retouched copy" : "Has a retouched copy (showing the original)"}>{app.showEdited ? "retouched" : "original"}</span>{/if}
              </span>
            </button>
            <div class="tmeta">
              <span class="tname" title={s.name}>{s.name}</span>
              {#if skipped.has(s.id)}<span class="muted">kept as yours</span>{:else if up}<span class="good">{up.why.join(", ")}</span>{/if}
            </div>
            <div class="tacts">
              {#if out}
                <button class="ghost sm" onclick={() => app.addToSel([s.id])}>Put back</button>
              {:else}
                <button class="quiet sm" onclick={() => app.removeFromSel([s.id])} title="Take it out of the selection (undo with Ctrl+Z)">Remove</button>
                <button class="quiet sm" onclick={() => app.setLock([s.id], !locked)} title="Locked photos stay on every re-draft">{locked ? "Unlock" : "Lock"}</button>
                <button class="quiet sm" onclick={() => app.openRetouch(s)} disabled={!s.jpeg && !s.raw}
                  title={s.jpeg ? "Fix blemishes or smooth skin; saves a copy with the same name in a retouched folder next to the original" : s.raw ? "Fix blemishes or smooth skin on this RAW photo; saves a JPEG with the same name in a retouched folder next to the RAW" : "Only JPEG and RAW photos can be retouched"}>Retouch</button>
              {/if}
            </div>
          </div>
        {/each}
      </div>
    {/each}
  {/if}
{/if}

<style>
  .bar {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    margin-bottom: 10px;
  }
  .filters {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .filters button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: var(--ctl-h);
    background: var(--raised);
    border: 1px solid var(--line);
    color: var(--fg-2);
    border-radius: var(--r-pill);
    padding: 0 12px;
    font: inherit;
    font-weight: 500;
    cursor: pointer;
    transition:
      background var(--fast) var(--ease),
      border-color var(--fast) var(--ease);
  }
  .filters button:hover {
    border-color: var(--line-strong);
    color: var(--fg);
  }
  .filters button.on {
    border-color: var(--insel);
    background: var(--insel-bg);
    color: var(--fg);
  }
  .filters button.up {
    color: var(--good);
  }
  .filters .n {
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    font-size: 11.5px;
  }
  .find {
    position: relative;
    display: flex;
    align-items: center;
    width: 220px;
    color: var(--muted);
  }
  .find :global(.icon) {
    position: absolute;
    left: 10px;
    pointer-events: none;
  }
  .find input {
    width: 100%;
    padding-left: 31px;
  }
  .lead {
    margin: 4px 0 12px;
    color: var(--muted);
  }
  .inword {
    color: var(--insel);
    font-weight: 500;
  }
  .empty {
    height: auto;
    padding: 70px 24px;
  }
  h4 {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 22px 0 10px;
    font-size: 13px;
    font-weight: 600;
  }
  h4 .n {
    color: var(--muted);
    font-weight: 500;
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    background: var(--raised);
    border-radius: var(--r-pill);
    padding: 1px 7px;
  }
  .tiles {
    display: grid;
    gap: 12px;
  }
  .tile {
    display: grid;
    gap: 6px;
    align-content: start;
    background: var(--insel-bg);
    border: 1.5px solid var(--insel);
    border-radius: var(--r-md);
    padding: 6px 6px 4px;
    min-width: 0;
    transition: background var(--fast) var(--ease);
  }
  .tile:hover {
    background: color-mix(in srgb, var(--insel) 20%, transparent);
  }
  .tile.out {
    background: var(--panel);
    border: 1.5px dashed var(--line-strong);
  }
  .tile.out img {
    opacity: 0.55;
  }
  .timg {
    position: relative;
    padding: 0;
    border: 0;
    background: var(--loupe-bg);
    border-radius: var(--r-xs);
    overflow: hidden;
    aspect-ratio: 1;
    cursor: pointer;
  }
  .timg:disabled {
    cursor: default;
    opacity: 1;
  }
  .timg img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
  }
  .inb {
    position: absolute;
    top: 6px;
    right: 6px;
    width: 22px;
    height: 22px;
    border-radius: 50%;
    background: var(--insel);
    color: var(--on-insel);
    display: grid;
    place-items: center;
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.5);
  }
  .upb {
    position: absolute;
    left: 6px;
    bottom: 6px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: var(--good);
    border: 1px solid color-mix(in srgb, var(--good) 60%, transparent);
    border-radius: var(--r-pill);
    padding: 0 8px;
    line-height: 19px;
    font-size: 11px;
    font-weight: 600;
  }
  .tl {
    position: absolute;
    top: 6px;
    left: 6px;
    display: flex;
    gap: 4px;
  }
  .lk {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: #ddd;
    border-radius: var(--r-pill);
    padding: 0 8px;
    line-height: 19px;
    font-size: 11px;
    font-weight: 500;
  }
  .lk.ed {
    color: var(--edit);
  }
  .edt {
    display: flex;
    align-items: center;
    gap: 7px;
    color: var(--fg-2);
    cursor: pointer;
  }
  .tmeta {
    display: grid;
    font-size: 12px;
    min-width: 0;
    padding: 0 3px;
  }
  .tname {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .tmeta span:not(.tname) {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .good {
    color: var(--good);
  }
  .muted {
    color: var(--muted);
  }
  .tacts {
    display: flex;
    gap: 2px;
    flex-wrap: wrap;
    margin: 0 -2px;
  }
  .tacts .quiet {
    padding: 0 7px;
  }
</style>
