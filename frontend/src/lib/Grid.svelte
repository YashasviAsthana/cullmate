<script lang="ts">
  import { thumbUrl } from "./api";
  import Icon from "./Icon.svelte";
  import { app } from "./state.svelte";

  const GAP = 6;
  const BUFFER_ROWS = 3;

  let el: HTMLDivElement | undefined = $state();
  let width = $state(0);
  let height = $state(0);
  let scrollTop = $state(0);

  const cols = $derived(Math.max(1, Math.floor((width - GAP) / (app.cellSize + GAP))));
  const cell = $derived(Math.max(40, Math.floor((width - GAP) / cols) - GAP));
  const rowH = $derived(cell + GAP);
  const rowCount = $derived(Math.ceil(app.view.length / cols));
  const first = $derived(Math.max(0, Math.floor(scrollTop / rowH) - BUFFER_ROWS));
  const last = $derived(Math.min(rowCount, Math.ceil((scrollTop + height) / rowH) + BUFFER_ROWS));
  const indices = $derived.by(() => {
    const out: number[] = [];
    const end = Math.min(app.view.length, last * cols);
    for (let i = first * cols; i < end; i++) out.push(i);
    return out;
  });

  $effect(() => {
    app.cols = cols;
    app.pageRows = Math.max(1, Math.floor(height / rowH));
  });

  // Keep the cursor row on screen when it moves by keyboard.
  $effect(() => {
    const i = app.cursor;
    if (!el || !height) return;
    const top = GAP + Math.floor(i / cols) * rowH;
    if (top < el.scrollTop) el.scrollTop = top - GAP;
    else if (top + rowH > el.scrollTop + height) el.scrollTop = top + rowH - height;
  });

  function open(i: number) {
    app.cursor = i;
    app.loupe = true;
  }
</script>

<div
  class="grid"
  bind:this={el}
  bind:clientWidth={width}
  bind:clientHeight={height}
  onscroll={() => (scrollTop = el?.scrollTop ?? 0)}
>
  {#if !app.loading && app.view.length === 0}
    <div class="blank empty">
      {#if app.cullReview}
        <span class="glyph"><Icon name="check" size={20} /></span>
        <b>All suggestions reviewed</b>
        <p>Each one is rejected, kept or picked. <kbd>Ctrl+Z</kbd> undoes the last one.</p>
      {:else}
        <span class="glyph"><Icon name="image" size={20} /></span>
        <b>No photos match these filters</b>
        <p>Loosen a filter in the bar above, or pick another folder or event on the left.</p>
      {/if}
    </div>
  {/if}
  <div class="spacer" style="height:{rowCount * rowH + GAP}px">
    {#each indices as i (app.view[i].id)}
      {@const s = app.view[i]}
      <!-- svelte-ignore a11y_click_events_have_key_events -->
      <div
        class="cell"
        class:cursor={i === app.cursor}
        class:selected={app.selection.has(s.id)}
        class:rejected={s.flag === -1}
        class:insel={app.inSel.has(s.id)}
        role="gridcell"
        tabindex="-1"
        title={s.name}
        style="transform:translate({GAP + (i % cols) * (cell + GAP)}px,{GAP + Math.floor(i / cols) * rowH}px);width:{cell}px;height:{cell}px"
        onclick={(e) => app.clickCell(i, e)}
        ondblclick={() => open(i)}
      >
        {#if s.kind === "video"}
          <div class="video"><Icon name="play" size={22} filled />Video</div>
        {:else if s.thumb === 2}
          <div class="video"><Icon name="alert" size={20} />Could not render</div>
        {:else}
          <img src={app.thumbOf(s)} alt="" loading="lazy" decoding="async" draggable="false" />
        {/if}
        {#if s.flag === 1}<span class="flag pick" title="Pick"><Icon name="check" size={12} stroke={3} /></span>{/if}
        {#if s.flag === -1}<span class="flag reject" title="Reject"><Icon name="x" size={12} stroke={3} /></span>{/if}
        <div class="badges">
          {#if app.edits.has(s.id)}<span class="b edit" title={app.showEdited ? "Showing the retouched copy (saved next to the original in its retouched folder)" : "Has a retouched copy (showing the original)"}>retouched</span>{/if}
          {#if s.raw && s.jpeg}<span class="b">RAW+JPG</span>{:else if s.raw}<span class="b raw">RAW</span>{/if}
          {#if s.dup}<span class="b dup" title="Exact duplicate files on disk">&times;{s.dup + 1}</span>{/if}
          {#if s.closed && !app.reviewSel}<span class="b closed" title="A main face has eyes closed">eyes closed</span>{/if}
          {#if s.cv > 0 && !s.ck && s.flag === 0 && !(app.reviewSel && app.inSel.has(s.id))}
            <span class="b cull" class:hard={s.cv === 2} title={`Suggested reject: ${app.issueSummary(s)}${s.cb ? ". A better frame of this moment exists." : ""} (K keeps it)`}>
              {s.cv === 2 ? "unusable?" : "weaker"}
            </span>
          {/if}
        </div>
        {#if app.reviewSel && app.upgradeById.has(s.id)}
          {@const up = app.upgradeById.get(s.id)!}
          <button class="why up" onclick={(e) => { e.stopPropagation(); app.setCursor(i); app.chooseFor(s.id); }}
            title="Open Choose the frame: yours next to the better frames (C)">
            {up.options} better frame{up.options === 1 ? "" : "s"} &middot; {up.why.join(", ")}
          </button>
        {:else if app.cullReview && s.cv > 0}
          {@const better = s.cb != null ? app.shotById.get(s.cb) : undefined}
          {#if better}
            <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_noninteractive_element_interactions -->
            <img class="better" src={thumbUrl(better)} alt="" title="The better frame of this moment: click to compare (B)" draggable="false"
              onclick={(e) => { e.stopPropagation(); app.setCursor(i); app.toggleBetter(); }} />
          {/if}
          <div class="why">{app.issueSummary(s)}</div>
        {/if}
        {#if app.activeSel && s.kind === "photo" && !app.cullReview}
          {@const inside = app.inSel.has(s.id)}
          <button class="mem" class:in={inside}
            title={inside ? `In "${app.activeSel.name}"${app.lockedSel.has(s.id) ? " (locked)" : ""}: click to remove (S)` : `Add to "${app.activeSel.name}" (S)`}
            aria-label={inside ? "In selection: remove" : "Add to selection"}
            onclick={(e) => { e.stopPropagation(); void (inside ? app.removeFromSel([s.id]) : app.addToSel([s.id])); }}>
            <Icon name={inside ? (app.lockedSel.has(s.id) ? "lock" : "check") : "plus"} size={14} stroke={2.6} />
          </button>
        {/if}
        {#if app.collapseStacks && app.stackFilter == null && s.st != null && s.sn > 1}
          <button class="stackb" title="Show all frames of this burst" onclick={(e) => { e.stopPropagation(); app.stackFilter = s.st; app.setCursor(0); }}>
            +{s.sn - 1}
          </button>
        {/if}
        {#if s.rating}<div class="stars" title={`${s.rating} star${s.rating === 1 ? "" : "s"}`}>{"★".repeat(s.rating)}</div>{/if}
      </div>
    {/each}
  </div>
</div>

<style>
  .grid {
    position: relative;
    overflow-y: auto;
    overflow-x: hidden;
    height: 100%;
    contain: strict;
  }
  .spacer {
    position: relative;
  }
  .empty {
    position: absolute;
    inset: 0;
  }
  .cell {
    position: absolute;
    top: 0;
    left: 0;
    background: var(--cell);
    border-radius: var(--r-sm);
    overflow: hidden;
    cursor: default;
    outline: 2px solid transparent;
    outline-offset: -2px;
    contain: layout paint;
    transition: background var(--fast) var(--ease);
  }
  .cell:hover {
    background: var(--hover);
  }
  .cell img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
    user-select: none;
  }
  .cell.selected {
    background: var(--sel-bg);
    outline-color: var(--sel);
  }
  .cell.cursor {
    outline-color: var(--accent);
  }
  .cell.rejected img {
    opacity: 0.28;
  }
  .video {
    display: grid;
    place-items: center;
    align-content: center;
    gap: 6px;
    height: 100%;
    color: var(--muted);
    font-size: 12px;
  }
  .flag {
    position: absolute;
    top: 6px;
    left: 6px;
    width: 20px;
    height: 20px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    color: #fff;
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.5);
  }
  .flag.pick {
    background: var(--pick);
  }
  .flag.reject {
    background: var(--reject);
  }
  .badges {
    position: absolute;
    top: 6px;
    right: 6px;
    display: flex;
    gap: 3px;
  }
  .b {
    font-size: 10px;
    font-weight: 500;
    line-height: 16px;
    padding: 0 6px;
    border-radius: var(--r-pill);
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: #dcdcdc;
  }
  .b.raw {
    color: #f3c969;
  }
  .b.edit {
    color: var(--edit);
  }
  .b.dup {
    color: #9ad0ff;
  }
  .b.closed {
    color: #ff9a9a;
  }
  .b.cull {
    color: #ffc58a;
  }
  .b.cull.hard {
    color: #ff8a8a;
    font-weight: 600;
  }
  .why {
    position: absolute;
    left: 0;
    right: 0;
    bottom: 0;
    padding: 4px 8px;
    font-size: 11px;
    color: #ffd7b0;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    white-space: nowrap;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .why.up {
    border: 0;
    font: inherit;
    font-size: 11px;
    font-weight: 500;
    text-align: left;
    color: var(--good);
    cursor: pointer;
    padding-right: 36px;
  }
  .why.up:hover {
    background: rgba(0, 0, 0, 0.9);
    text-decoration: underline;
  }
  .cell img.better:hover {
    transform: scale(1.06);
  }
  .cell img.better {
    cursor: pointer;
    transition: transform var(--fast) var(--ease);
    position: absolute;
    left: 6px;
    bottom: 26px;
    width: 34%;
    height: auto;
    max-height: 40%;
    object-fit: cover;
    border: 2px solid var(--pick);
    border-radius: var(--r-xs);
    box-shadow: 0 2px 8px rgba(0, 0, 0, 0.6);
  }
  /* in the open selection: violet frame (the gold cursor outline sits inside it) and a filled check */
  .cell.insel::after {
    content: "";
    position: absolute;
    inset: 0;
    border: 4px solid var(--insel);
    border-radius: var(--r-sm);
    pointer-events: none;
    z-index: 1;
  }
  .cell.cursor.insel::after {
    box-shadow: inset 0 0 0 3px var(--accent);
  }
  .mem {
    position: absolute;
    bottom: 6px;
    right: 6px;
    width: 26px;
    height: 26px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    padding: 0;
    cursor: pointer;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: #fff;
    border: 1.5px solid rgba(255, 255, 255, 0.7);
    opacity: 0;
    transition:
      opacity var(--fast) var(--ease),
      transform var(--fast) var(--ease);
    z-index: 2;
  }
  .mem:hover {
    transform: scale(1.1);
  }
  .cell:hover .mem,
  .cell.cursor .mem,
  .mem:focus-visible {
    opacity: 1;
  }
  .mem.in {
    opacity: 1;
    background: var(--insel);
    color: var(--on-insel);
    border-color: var(--insel);
    box-shadow: 0 1px 4px rgba(0, 0, 0, 0.5);
  }
  .stackb {
    position: absolute;
    bottom: 9px;
    right: 38px;
    height: 20px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: #fff;
    border: 1px solid rgba(255, 255, 255, 0.3);
    border-radius: var(--r-pill);
    font-size: 11px;
    font-weight: 500;
    padding: 0 7px;
    cursor: pointer;
  }
  .stackb:hover {
    border-color: #fff;
  }
  .stars {
    position: absolute;
    bottom: 5px;
    left: 7px;
    font-size: 11px;
    letter-spacing: 1px;
    color: var(--star);
    text-shadow: 0 1px 3px #000;
  }
  /* a reason strip along the bottom: the stars sit above it */
  .cell:has(.why) .stars {
    bottom: 27px;
  }
</style>
