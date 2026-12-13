<script lang="ts">
  import { api, eventLabel, faceUrl, issueText, personLabel } from "./api";
  import Icon from "./Icon.svelte";
  import { app, type FlagFilter } from "./state.svelte";

  let q = $state("");

  async function splitHere() {
    const cur = app.current;
    if (!cur) return;
    await app.runBusy("Split event", () => api.splitEvent(cur.id));
    await app.reloadOrganize();
    app.eventFilter = app.shots.find((s) => s.id === cur.id)?.ev ?? null;
    app.flash("Event split at this photo");
  }

  async function home() {
    if (await app.runBusy("Close library", () => api.closeLibrary())) location.href = "/";
  }

  async function joinNext(id: number) {
    await app.runBusy("Merge events", () => api.joinNext(id));
    await app.reloadOrganize();
    app.flash("Merged with the next event");
  }

  const FLAGS: [FlagFilter, string][] = [
    ["notrejected", "Not rejected"],
    ["all", "All"],
    ["picks", "Picks"],
    ["unflagged", "Unflagged"],
    ["rejects", "Rejects"],
  ];

  /** filters and sort keep you on the photo you were looking at when it is still shown */
  function resetCursor() {
    app.followAnchor();
  }
</script>

<header class="top">
  <div class="appbar">
    <div class="brand">
      <svg class="logo" viewBox="0 0 32 32" width="22" height="22" aria-hidden="true">
        <rect x="4.500" y="8.500" width="17" height="17" rx="3.500" fill="none" stroke="var(--faint)" stroke-width="2" />
        <rect x="10.500" y="4.500" width="17" height="17" rx="3.500" fill="var(--panel)" stroke="var(--fg)" stroke-width="2" />
        <path d="M14.800 13.200l3 3 5.200-5.900" fill="none" stroke="var(--accent)" stroke-width="2.400" stroke-linecap="round" stroke-linejoin="round" />
      </svg>
      <span class="word">cullmate</span>
      {#if app.catalog?.name}
        {#if app.home}
          <button class="cat" onclick={home} title="Back to your libraries: switch, add photos, quit"><Icon name="back" size={11} /> {app.catalog.name}</button>
        {:else}
          <span class="cat" title="Catalog">{app.catalog.name}</span>
        {/if}
      {/if}
    </div>
    <div class="tabs" role="tablist">
      <button role="tab" aria-selected={app.mode === "grid"} class:on={app.mode === "grid"} onclick={() => (app.mode = "grid")}>
        <Icon name="image" /> Photos
      </button>
      <button role="tab" aria-selected={app.mode === "people"} class:on={app.mode === "people"} onclick={() => (app.mode = "people")}>
        <Icon name="users" /> People {#if app.people.length}<span class="n">{app.people.filter((p) => !p.hidden).length}</span>{/if}
      </button>
      <button role="tab" aria-selected={app.mode === "selections"} class:on={app.mode === "selections"} onclick={() => (app.mode = "selections")}>
        <Icon name="stack" /> Selections {#if app.activeSel}<span class="n">{app.activeSel.items.length}/{app.activeSel.target}</span>{/if}
      </button>
    </div>
    {#if app.mode === "grid"}
      <form class="search" onsubmit={(e) => { e.preventDefault(); (e.currentTarget.querySelector("input") as HTMLInputElement | null)?.blur(); app.runSearch(q); }}>
        <Icon name="search" />
        <input type="text" placeholder="Search a scene or a file name: dancing, cake, DSC01234" bind:value={q} aria-label="Search"
          title="Type a file name (or part of it, like 1234) to jump to it, or describe a scene for local AI search" />
        <kbd>/</kbd>
      </form>
    {/if}

    <span class="grow"></span>

    {#if app.mode === "grid" && app.activeSel && !app.reviewSel}
      <button class="selpill" onclick={() => (app.mode = "selections")}
        title={`Photos marked with a check are in "${app.activeSel.name}". S or + adds, the check removes. Click to open the selection.`}>
        <span class="dot"><Icon name="check" size={11} stroke={3} /></span>
        <span class="sname">{app.activeSel.name}</span> <b>{app.activeSel.items.length}</b>
      </button>
    {/if}
    <button class="quiet" onclick={() => (app.help = true)} title="All keyboard shortcuts (?)"><Icon name="keyboard" size={15} /> Keys</button>
  </div>

  {#if app.mode === "grid" && !app.reviewSel}
    <div class="filters">
      <div class="seg" role="group" aria-label="Flag filter">
        {#each FLAGS as [v, label] (v)}
          <button class:on={app.flagFilter === v} onclick={() => { app.flagFilter = v; resetCursor(); }}>
            {label}{#if v === "picks"}<span class="fn pk">{app.stats.picks}</span>{:else if v === "rejects"}<span class="fn rj">{app.stats.rejects}</span>{/if}
          </button>
        {/each}
      </div>

      <span class="div"></span>

      <select class="fsel" class:set={app.kindFilter !== "photo"} bind:value={app.kindFilter} onchange={resetCursor} title="Photos or videos">
        <option value="photo">Photos</option>
        <option value="video">Videos</option>
        <option value="all">Photos + videos</option>
      </select>
      <select class="fsel" class:set={app.pairFilter !== "any"} bind:value={app.pairFilter} onchange={resetCursor} title="File types">
        <option value="any">Any files</option>
        <option value="pair">RAW+JPG</option>
        <option value="jpeg">JPG only</option>
        <option value="raw">RAW only</option>
      </select>
      <select class="fsel" class:set={app.minRating > 0} bind:value={app.minRating} onchange={resetCursor} title="Minimum rating">
        <option value={0}>Any rating</option>
        {#each [1, 2, 3, 4, 5] as r (r)}<option value={r}>{"★".repeat(r)}+</option>{/each}
      </select>
      <select class="fsel" class:set={app.smileFilter !== "any"} bind:value={app.smileFilter} onchange={resetCursor} disabled={!app.analyzedCount} title="Expression of the main faces">
        <option value="any">Any expression</option>
        <option value="none">No smile</option>
        <option value="smile">Normal smile</option>
        <option value="notwide">No wide grins</option>
        <option value="wide">Wide grins only</option>
      </select>
      {#if app.smileFilter === "wide" || app.smileFilter === "notwide" || app.smileFilter === "smile"}
        <label class="grin" title="How wide a grin has to be to count as too wide. Move right to only catch the widest.">
          wide from
          <input type="range" min="0.35" max="0.9" step="0.05" bind:value={app.grinCut} oninput={resetCursor} onchange={() => app.persist()} />
          <span class="gv">{Math.round(app.grinCut * 100)}</span>
        </label>
      {/if}

      <span class="div"></span>

      <label class="chk" title="Hide photos where a clearly visible face has eyes closed">
        <input type="checkbox" bind:checked={app.hideClosed} onchange={resetCursor} disabled={!app.analyzedCount} /> Eyes open
      </label>
      <label class="chk" title="Hide photos auto-cull suggests rejecting (blurry, out of focus, eyes closed when a better frame exists...)">
        <input type="checkbox" bind:checked={app.hideCulled} onchange={resetCursor} disabled={!app.cullSummary?.computed} /> Hide weak
      </label>
      <label class="chk" title="Show only the best photo of each burst / near-duplicate group">
        <input type="checkbox" bind:checked={app.collapseStacks} onchange={() => { app.stackFilter = null; app.persist(); resetCursor(); }} /> Stack bursts
      </label>
      <label class="chk" title="Show only photos that have exact duplicate files on disk">
        <input type="checkbox" bind:checked={app.dupOnly} onchange={resetCursor} /> Duplicates
      </label>

      <div class="right">
      {#if app.cullSummary?.computed}
        <button class="ghost cullb" class:on={app.cullReview} disabled={!app.cullOpen && !app.cullReview}
          onclick={() => { app.cullReview = !app.cullReview; resetCursor(); }}
          title="Review photos auto-cull suggests rejecting. Nothing is rejected until you say so.">
          Review weak <span class="n">{app.cullOpen}</span>
        </button>
      {:else if app.analyzedCount}
        <button class="ghost cullb" onclick={() => app.runCull()} disabled={!!app.busy}
          title="Measure focus, eyes, expression and exposure, then suggest rejects (takes a minute the first time)">
          <Icon name="sparkle" /> Check quality
        </button>
      {/if}
      <span class="counts">
        <b>{app.view.length.toLocaleString()}</b> shown
        {#if app.selection.size}<span class="selc">{app.selection.size} selected</span>{/if}
      </span>
      <select class="fsel" bind:value={app.sort} onchange={resetCursor} title="Sort order">
        <option value="time">Oldest first</option>
        <option value="time-desc">Newest first</option>
        <option value="quality" disabled={!app.analyzedCount}>Best first</option>
      </select>
      </div>
    </div>
  {/if}

  {#if app.mode === "grid" && (app.personFilter.length || app.similar || app.eventFilter != null || app.stackFilter != null || app.search || app.reviewSel || app.cullReview || app.nameHits)}
    <div class="chips">
      {#if app.nameHits}
        <span class="lbl">File name</span>
        <button class="chip" onclick={() => { app.leaveNameHits(); q = ""; }} title="Back to all photos, staying on this one (Esc)">"{app.nameHits.q}" ({app.nameHits.ids.size}) <span class="x"><Icon name="x" size={11} stroke={2.4} /></span></button>
        <span class="hint">other filters are ignored while this is on</span>
      {/if}
      {#if app.cullReview}
        {@const reasons = Object.entries(app.cullSummary?.reasons ?? {}).slice(0, 5)}
        <span class="lbl">Suggested rejects</span>
        <button class="chip sel" onclick={() => { app.cullReview = false; resetCursor(); }}>{app.cullOpen} to review <span class="x"><Icon name="x" size={11} stroke={2.4} /></span></button>
        <button class="mini danger" onclick={() => app.rejectShown()} disabled={!app.view.length}>Reject all {app.view.length} shown</button>
        <button class="mini" onclick={() => app.runCull()} disabled={!!app.busy} title="Recompute suggestions">Recheck</button>
        <span class="hint">
          K keeps a photo (never suggested again) &middot; X rejects &middot; select several with Shift/Ctrl
          {#if reasons.length}&middot; {reasons.map(([c, n]) => `${issueText(c)} ${n}`).join(", ")}{/if}
        </span>
      {/if}
      {#if app.reviewSel && app.activeSel}
        {@const sel = app.activeSel}
        <button class="mini" onclick={() => { app.reviewSel = false; app.mode = "selections"; }} title="Back to the selection page"><Icon name="back" size={12} /> Back to selection</button>
        <span class="lbl">Photos in</span>
        <button class="chip insel" onclick={() => { app.reviewSel = false; resetCursor(); }} title="Show all photos again">
          {sel.name} ({sel.items.length}) <span class="x"><Icon name="x" size={11} stroke={2.4} /></span>
        </button>
        {#if sel.upgrades.length}
          <button class="mini" class:on={app.upgradesOnly} onclick={() => { app.upgradesOnly = !app.upgradesOnly; resetCursor(); }}
            title="Show only the selected photos that have a better frame of the same moment">
            {app.upgradesOnly ? "Only" : "Show only"} {sel.upgrades.length} with a better frame
          </button>
          <button class="mini go" onclick={() => app.openChooser(sel.upgrades.map((u) => u.shot_id), sel.upgrades[0].shot_id, "upgrades")}
            title="Yours on the left, every other frame on the right">Choose frames</button>
        {/if}
        <span class="hint">C other frames &middot; S remove &middot; L lock &middot; Ctrl+Z undo &middot; library filters are off while you look at a selection</span>
      {/if}
      {#if app.eventFilter != null}
        {@const ev = app.eventById.get(app.eventFilter)}
        <span class="lbl">Event</span>
        <button class="chip" onclick={() => { app.eventFilter = null; resetCursor(); }}>{eventLabel(ev)} <span class="x"><Icon name="x" size={11} stroke={2.4} /></span></button>
        <button class="mini" onclick={splitHere} disabled={!!app.busy} title="Start a new event at the selected photo">Split at this photo</button>
        <button class="mini" onclick={() => ev && joinNext(ev.id)} disabled={!!app.busy}>Merge with next</button>
      {/if}
      {#if app.stackFilter != null}
        <span class="lbl">Burst</span>
        <button class="chip" onclick={() => { app.stackFilter = null; resetCursor(); }}>all frames <span class="x"><Icon name="x" size={11} stroke={2.4} /></span></button>
      {/if}
      {#if app.search}
        <span class="lbl">Search</span>
        <button class="chip" onclick={() => { app.search = null; q = ""; resetCursor(); }}>"{app.search.q}" <span class="x"><Icon name="x" size={11} stroke={2.4} /></span></button>
        <span class="hint">best matches first</span>
      {/if}
      {#if app.personFilter.length}
        <span class="lbl">With</span>
        {#each app.personFilter as pid, i (pid)}
          {@const p = app.personById.get(pid)}
          {#if i > 0}<span class="and">and</span>{/if}
          <button class="chip" onclick={() => app.togglePerson(pid, true)} title="Remove">
            {#if p?.cover_face_id}<img src={faceUrl(p.cover_face_id)} alt="" />{/if}
            {personLabel(p)} <span class="x"><Icon name="x" size={11} stroke={2.4} /></span>
          </button>
        {/each}
        <span class="hint">Ctrl+click people in the sidebar to require several together</span>
      {/if}
      {#if app.similar}
        <span class="lbl">Similar to</span>
        <button class="chip" onclick={() => { app.similar = null; resetCursor(); }} title="Clear person finder">
          <img src={faceUrl(app.similar.faceId)} alt="" /> this face <span class="x"><Icon name="x" size={11} stroke={2.4} /></span>
        </button>
        <span class="hint">sorted by similarity</span>
      {/if}
    </div>
  {/if}
</header>

<style>
  .top {
    background: var(--panel);
    border-bottom: 1px solid var(--line);
    font-size: 12.5px;
  }
  .appbar {
    display: flex;
    align-items: center;
    gap: 14px;
    height: 46px;
    padding: 0 12px 0 14px;
    white-space: nowrap;
    min-width: 0;
  }
  .brand {
    display: flex;
    align-items: center;
    gap: 8px;
    min-width: 0;
  }
  .logo {
    flex: none;
  }
  .word {
    font-weight: 650;
    font-size: 15px;
    letter-spacing: -0.02em;
  }
  button.cat {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    background: none;
    cursor: pointer;
  }
  button.cat:hover {
    color: var(--fg);
    border-color: var(--line-strong);
  }
  .cat {
    color: var(--muted);
    font-size: 12px;
    padding: 1px 8px;
    border: 1px solid var(--line);
    border-radius: var(--r-pill);
    max-width: 160px;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .tabs {
    display: flex;
    gap: 2px;
    margin-left: 6px;
  }
  .tabs button {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: 30px;
    padding: 0 11px;
    background: none;
    border: 0;
    border-radius: var(--r-sm);
    color: var(--muted);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    cursor: pointer;
    transition:
      background var(--fast) var(--ease),
      color var(--fast) var(--ease);
  }
  .tabs button:hover {
    color: var(--fg);
    background: var(--hover);
  }
  .tabs button.on {
    color: var(--fg);
    background: var(--active);
  }
  .tabs button.on :global(.icon) {
    color: var(--accent);
  }
  .tabs .n {
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    color: var(--muted);
    background: var(--bg);
    border-radius: var(--r-pill);
    padding: 0 6px;
    line-height: 17px;
  }
  .search {
    position: relative;
    display: flex;
    align-items: center;
    flex: 0 1 420px;
    min-width: 180px;
    margin-left: 8px;
    color: var(--muted);
  }
  .search :global(.icon) {
    position: absolute;
    left: 10px;
    pointer-events: none;
  }
  .search input {
    width: 100%;
    height: 30px;
    padding: 0 34px 0 31px;
    background: var(--bg);
  }
  .search kbd {
    position: absolute;
    right: 7px;
    pointer-events: none;
  }
  .search:focus-within kbd {
    display: none;
  }
  .grow {
    flex: 1;
  }
  .filters {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px 4px;
    padding: 6px 12px;
    border-top: 1px solid var(--line);
    white-space: nowrap;
    min-width: 0;
  }
  .div {
    width: 1px;
    height: 16px;
    margin: 0 6px;
    background: var(--line);
  }
  /* a filter menu: reads as text until you point at it; gold when it is narrowing the view */
  .fsel {
    border-color: transparent;
    background-color: transparent;
    color: var(--fg-2);
    padding-left: 8px;
    field-sizing: content;
  }
  .fsel:hover:not(:disabled) {
    background-color: var(--hover);
    border-color: transparent;
    color: var(--fg);
  }
  .fsel.set {
    color: var(--accent);
    background-color: var(--accent-bg);
  }
  .chk {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: var(--ctl-h);
    padding: 0 8px;
    border-radius: var(--r-sm);
    color: var(--fg-2);
    cursor: pointer;
    transition: background var(--fast) var(--ease);
  }
  .chk:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .chk:has(input:checked) {
    color: var(--accent);
  }
  .chk:has(input:disabled) {
    opacity: 0.45;
    cursor: default;
  }
  .chk:has(input:disabled) input {
    opacity: 1;
  }
  .grin {
    display: flex;
    align-items: center;
    gap: 7px;
    padding: 0 8px;
    color: var(--muted);
  }
  .grin input {
    width: 84px;
  }
  .gv {
    font-variant-numeric: tabular-nums;
    min-width: 2ch;
    color: var(--fg-2);
  }
  .counts {
    display: inline-flex;
    align-items: center;
    gap: 10px;
    margin: 0 6px 0 10px;
    color: var(--muted);
    font-variant-numeric: tabular-nums;
  }
  .counts b {
    color: var(--fg);
    font-weight: 600;
  }
  .right {
    display: flex;
    align-items: center;
    gap: 4px;
    margin-left: auto;
  }
  .seg button {
    display: inline-flex;
    align-items: center;
    gap: 6px;
  }
  .fn {
    font-size: 11px;
    font-variant-numeric: tabular-nums;
  }
  .fn.pk {
    color: var(--pick);
  }
  .fn.rj {
    color: var(--reject);
  }
  .selc {
    color: var(--sel);
  }
  .cullb .n {
    font-weight: 600;
    font-variant-numeric: tabular-nums;
    color: var(--warn);
  }
  .cullb.on {
    border-color: var(--reject);
    background: var(--reject-bg);
    color: var(--reject);
  }
  .cullb.on .n {
    color: inherit;
  }
  .selpill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: var(--ctl-h);
    background: var(--insel-bg);
    border: 1px solid color-mix(in srgb, var(--insel) 60%, transparent);
    color: var(--fg);
    border-radius: var(--r-pill);
    padding: 0 11px 0 5px;
    font: inherit;
    font-weight: 500;
    cursor: pointer;
    max-width: 260px;
    transition: border-color var(--fast) var(--ease);
  }
  .selpill:hover {
    border-color: var(--insel);
  }
  .sname {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .selpill .dot {
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: var(--insel);
    color: var(--on-insel);
    display: grid;
    place-items: center;
    flex: none;
  }
  .selpill b {
    color: var(--insel);
    font-variant-numeric: tabular-nums;
  }
  .chips {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 7px 12px;
    flex-wrap: wrap;
    border-top: 1px solid var(--line);
    background: var(--bg);
  }
  .lbl,
  .and,
  .hint {
    color: var(--muted);
  }
  .lbl {
    font-weight: 500;
  }
  .hint {
    margin-left: 8px;
    font-size: 11.5px;
  }
  .chip {
    display: inline-flex;
    align-items: center;
    gap: 6px;
    height: 26px;
    background: var(--sel-bg);
    border: 1px solid color-mix(in srgb, var(--sel) 60%, transparent);
    color: var(--fg);
    border-radius: var(--r-pill);
    padding: 0 9px 0 10px;
    font: inherit;
    font-weight: 500;
    cursor: pointer;
    transition: border-color var(--fast) var(--ease);
  }
  .chip:hover {
    border-color: var(--sel);
  }
  .chip:has(img) {
    padding-left: 2px;
  }
  .chip img {
    width: 20px;
    height: 20px;
    border-radius: 50%;
    object-fit: cover;
  }
  .chip .x {
    color: var(--muted);
    display: grid;
  }
  .chip:hover .x {
    color: var(--fg);
  }
  .chip.sel {
    border-color: color-mix(in srgb, var(--accent) 60%, transparent);
    background: var(--accent-bg);
  }
  .chip.insel {
    border-color: color-mix(in srgb, var(--insel) 60%, transparent);
    background: var(--insel-bg);
  }
  .mini {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 26px;
    background: var(--raised);
    border: 1px solid var(--line);
    color: var(--fg);
    border-radius: var(--r-pill);
    padding: 0 11px;
    font: inherit;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition:
      background var(--fast) var(--ease),
      border-color var(--fast) var(--ease);
  }
  .mini:hover:not(:disabled) {
    background: var(--hover);
    border-color: var(--line-strong);
  }
  .mini.on {
    border-color: var(--pick);
    color: var(--pick);
  }
  .mini.danger {
    color: var(--reject);
    border-color: color-mix(in srgb, var(--reject) 55%, transparent);
  }
  .mini.go {
    background: var(--accent);
    border-color: var(--accent);
    color: var(--on-accent);
    font-weight: 600;
  }
  .mini.go:hover:not(:disabled) {
    background: var(--accent-hi);
    border-color: var(--accent-hi);
  }
</style>
