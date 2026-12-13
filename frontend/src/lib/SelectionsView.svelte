<script lang="ts">
  import { api, eventLabel, faceUrl, personLabel, type ExportResult, type ImportReport, type SelectionRules } from "./api";
  import Icon from "./Icon.svelte";
  import SelectionPhotos from "./SelectionPhotos.svelte";
  import { app } from "./state.svelte";

  let newName = $state("");
  let newTarget = $state(100);
  let rules = $state<SelectionRules | null>(null);
  let target = $state(0);
  let name = $state("");
  let dirty = $state(false);
  let addPerson = $state("");
  let groupPick = $state<number[]>([]);
  let groupMin = $state(10);
  let showExport = $state(false);
  let exp = $state({ dest: "", files: "jpeg", layout: "flat", mode: "symlink", edited: true, zip: true });
  let exported = $state<ExportResult | null>(null);
  let importText = $state("");
  let importName = $state("");
  let report = $state<ImportReport | null>(null);
  let tab = $state<"photos" | "rules" | "coverage">("photos");
  const importCount = $derived(importText.split(/\r?\n/).filter((l) => l.trim()).length);

  const sel = $derived(app.activeSel);
  const nRetouched = $derived(sel ? sel.items.filter((i) => app.edits.has(i.shot_id)).length : 0);
  /** every photo was put in by hand (imported or added): rules only matter for filling up */
  const handPicked = $derived(!!sel && sel.items.every((i) => i.source === "manual"));
  const peopleChoices = $derived(
    app.people
      .filter((p) => !p.hidden)
      .sort((a, b) => b.key - a.key || Number(!!b.name) - Number(!!a.name) || b.shots - a.shots),
  );

  // Keep the editable copy in sync when another selection is opened or the server returns new rules.
  $effect(() => {
    const s = app.activeSel;
    if (s && !dirty) {
      rules = JSON.parse(JSON.stringify(s.rules));
      target = s.target;
      name = s.name;
      exp.dest = s.default_dest;
      if (exp.mode === "symlink" && app.catalog?.links === false) exp.mode = "copy";
    }
  });

  // "Export..." asked from elsewhere (the end of Choose the frame)
  $effect(() => {
    if (app.wantExport && app.activeSel) {
      app.wantExport = false;
      exported = null;
      showExport = true;
    }
  });

  async function create() {
    if (!newName.trim() || newTarget < 1) return;
    const d = await app.runBusy("Create selection", () => api.createSelection(newName.trim(), newTarget));
    if (!d) return;
    newName = "";
    dirty = false;
    tab = "photos";
    app.activeSel = d;
    await app.refreshSelections();
    app.openSelection(d.id);
    app.flash(`Drafted ${d.items.length} photos`);
  }

  async function doImport(into: boolean) {
    if (!importText.trim()) return;
    const target = into && sel ? sel.id : undefined;
    const r = await app.runBusy("Import list", () => api.importSelection(importText, importName.trim() || undefined, target));
    if (!r) return;
    dirty = false;
    tab = "photos";
    importText = "";
    importName = "";
    app.activeSel = r.selection;
    await app.refreshSelections();
    await app.openSelection(r.selection.id);
    report = r.report;
  }

  /** go through the photos that have a better frame, one by one: yours on the left, the choices on the right */
  function chooseUpgrades() {
    report = null;
    const ids = sel?.upgrades.map((u) => u.shot_id) ?? [];
    if (ids.length) app.openChooser(ids, ids[0], "upgrades");
  }

  /** look at one photo (e.g. a guessed match from an import) in Choose the frame */
  function openOne(id: number) {
    report = null;
    app.openChooser([id], id, "list");
  }

  const upReasons = $derived.by(() => {
    const n = new Map<string, number>();
    for (const u of sel?.upgrades ?? []) for (const w of u.why) n.set(w, (n.get(w) ?? 0) + 1);
    return [...n.entries()].sort((a, b) => b[1] - a[1]).slice(0, 5);
  });

  async function saveAndDraft() {
    if (!sel || !rules) return;
    const s1 = await app.runBusy("Save rules", () => api.patchSelection(sel.id, { name, target, rules: rules! }));
    if (!s1) return;
    dirty = false;
    const d = await app.runBusy("Draft", () => api.draft(sel.id));
    app.setSelection(d);
    if (d) {
      const st = d.draft_stats as { chosen?: number; unmet_people?: Record<string, number> } | undefined;
      const unmet = st?.unmet_people ? Object.keys(st.unmet_people).length : 0;
      app.flash(`Drafted ${st?.chosen ?? d.items.length} photos${unmet ? `, ${unmet} people short of their minimum` : ""}`);
      tab = "photos";
    }
  }

  async function rename() {
    if (!sel || !name.trim() || name.trim() === sel.name) return;
    const d = await app.runBusy("Rename", () => api.patchSelection(sel.id, { name: name.trim() }));
    app.setSelection(d);
  }

  function touch() {
    dirty = true;
  }

  function addPersonRule() {
    if (!rules || !addPerson) return;
    const id = Number(addPerson);
    if (!rules.people.some((p) => p.id === id)) rules.people = [...rules.people, { id, min: Math.max(1, Math.round(target * 0.05)) }];
    addPerson = "";
    touch();
  }

  function addGroup() {
    if (!rules || groupPick.length < 2) return;
    rules.together = [...rules.together, { ids: [...groupPick], min: groupMin }];
    groupPick = [];
    touch();
  }

  /** A print export goes to its own folder by default, so it never replaces a links export. */
  function modeChanged() {
    if (!sel) return;
    const printDest = `${sel.default_dest}-print`;
    if (exp.mode === "print" && exp.dest === sel.default_dest) exp.dest = printDest;
    else if (exp.mode !== "print" && exp.dest === printDest) exp.dest = sel.default_dest;
  }

  const size = (b: number) => (b >= 1e9 ? `${(b / 1e9).toFixed(1)} GB` : `${Math.max(1, Math.round(b / 1e6))} MB`);

  async function doExport() {
    if (!sel) return;
    const id = sel.id;
    const label = exp.mode === "print" ? "Preparing for print" : "Export";
    // RAW-only photos take a few seconds each: show how far the export is
    const timer = setInterval(async () => {
      try {
        const p = await api.exportProgress(id);
        if (!p.idle && p.total && app.busy) app.busy = `${label} ${p.done}/${p.total}`;
      } catch {
        /* progress is best effort */
      }
    }, 1000);
    try {
      const r = await app.runBusy(label, () => api.exportSelection(id, { ...exp, dest: exp.dest || undefined }));
      if (r) exported = r;
    } finally {
      clearInterval(timer);
    }
  }

  async function remove() {
    if (!sel || !confirm(`Delete selection "${sel.name}"? Exported folders are not touched.`)) return;
    await app.runBusy("Delete", () => api.deleteSelection(sel.id));
    await app.openSelection(null);
    await app.refreshSelections();
  }

  /** back to the Photos tab to add more: tiles show what is already in, S or + adds */
  function addPhotos() {
    if (!sel) return;
    app.reviewSel = false;
    app.mode = "grid";
    app.flash(`Press S or click + on a photo to add it to "${sel.name}"`);
  }

  /** the selection's photos in the Photos tab, with the large view and every key */
  function review() {
    app.reviewSel = true;
    app.upgradesOnly = false;
    app.mode = "grid";
    app.eventFilter = null;
    app.personFilter = [];
    app.search = null;
    app.similar = null;
    app.stackFilter = null;
    app.flagFilter = "all";
    app.setCursor(0);
  }

  function pct(have: number, need: number) {
    return need > 0 ? Math.min(100, Math.round((have / need) * 100)) : 100;
  }
</script>

<div class="wrap">
  <aside class="list">
    <h3>Selections</h3>
    {#each app.selections as s (s.id)}
      <button class="item" class:on={sel?.id === s.id} onclick={() => { dirty = false; tab = "photos"; app.openSelection(s.id); }}>
        <span class="idot"><Icon name="stack" size={13} /></span>
        <span class="iname">{s.name}</span>
        <span class="count">{s.n}</span>
      </button>
    {/each}
    {#if !app.selections.length}<p class="hint">No selections yet. Create one, or import a list of files you already picked.</p>{/if}
    <details class="new" open={!app.selections.length}>
      <summary><Icon name="plus" size={13} stroke={2.2} /> New selection</summary>
      <form onsubmit={(e) => { e.preventDefault(); create(); }}>
        <input type="text" placeholder="Name, e.g. Album, Family prints" bind:value={newName} aria-label="Selection name" />
        <label class="frow">How many photos <input type="number" min="1" max="100000" bind:value={newTarget} /></label>
        <button class="primary" disabled={!newName.trim() || !!app.busy}>Create and draft</button>
        <p class="hint">cullmate drafts a first pick you then edit. Starred people (People tab) get minimums automatically.</p>
      </form>
    </details>
    <details class="new" open={!app.selections.length}>
      <summary><Icon name="copy" size={13} /> Import a list of files</summary>
      <form onsubmit={(e) => { e.preventDefault(); doImport(false); }}>
        <textarea rows="5" bind:value={importText} spellcheck="false"
          placeholder={'Paste file names or full paths, one per line.\nWindows: select the files, Shift+right-click, "Copy as path".'}></textarea>
        <input type="text" placeholder="Name, e.g. Album" bind:value={importName} aria-label="Selection name" />
        <button class="primary" disabled={!importText.trim() || !!app.busy}>Import as new selection{importCount ? ` (${importCount})` : ""}</button>
        {#if sel}
          <button type="button" class="ghost" disabled={!importText.trim() || !!app.busy} onclick={() => doImport(true)}>Add to "{sel.name}"</button>
        {/if}
        <p class="hint">Matched by file name anywhere in this catalog (JPEG or RAW); the folders in the paths are ignored.
          cullmate then points out photos that have a better frame of the same moment.</p>
      </form>
    </details>
  </aside>

  <section class="main">
    {#if !sel || !rules}
      <div class="blank">
        <span class="glyph"><Icon name="stack" size={20} /></span>
        <b>{app.selections.length ? "Open a selection" : "Make your first selection"}</b>
        <p>A selection is a set of photos for one purpose: the album, prints for family, a share folder.
          {app.selections.length ? "Open one on the left, create another, or import a list of files." : "Create one on the left and cullmate drafts a first pick, or import a list of files you already chose."}</p>
      </div>
    {:else}
      <div class="head">
        <div class="hrow">
          <input class="title" bind:value={name} onblur={rename} onkeydown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()}
            title="Click to rename" aria-label="Selection name" />
          <span class="count"><b>{sel.items.length}</b> photo{sel.items.length === 1 ? "" : "s"}{!handPicked && sel.target ? ` of ${sel.target}` : ""}</span>
          <span class="grow"></span>
          <button class="ghost" onclick={addPhotos} title="Go to all photos: what is already in is marked, S or + adds"><Icon name="plus" stroke={2.2} /> Add photos</button>
          <button class="ghost" onclick={review} title="These photos in the Photos tab, with the large view and all keys"><Icon name="open" /> Open in Photos</button>
          <button class="primary" onclick={() => { exported = null; showExport = true; }}><Icon name="export" stroke={2.2} /> Export</button>
          <button class="quiet danger" onclick={remove} title="Delete this selection. Exported folders are not touched." aria-label="Delete selection"><Icon name="trash" /></button>
        </div>
        {#if !handPicked && sel.target}
          <div class="prog">
            <div class="bar"><div class="fill" style="width:{pct(sel.items.length, sel.target)}%"></div></div>
            <span>{sel.items.filter((i) => i.locked).length} locked &middot; {sel.excluded.length} removed by you</span>
          </div>
        {/if}
        {#if sel.upgrades.length || sel.upgrade_skipped.length}
          <div class="upcard">
            <span class="upicon"><Icon name="sparkle" size={16} /></span>
            <div class="uptext">
              {#if sel.upgrades.length}
                <b>{sel.upgrades.length} photo{sel.upgrades.length === 1 ? " has" : "s have"} a better frame of the same moment</b>
                <span class="hint">
                  {sel.upgrades.filter((u) => u.fix).length} fix a problem (eyes closed, soft focus...)
                  {#if upReasons.length}&middot; {upReasons.map(([w, n]) => `${w} ${n}`).join(", ")}{/if}
                </span>
              {:else}
                <b>No better frames left to look at</b>
              {/if}
            </div>
            {#if sel.upgrades.length}
              <button class="primary" onclick={chooseUpgrades} title="Yours on the left, every other frame on the right: swap, add, or keep yours">Choose frames</button>
            {/if}
            {#if sel.upgrade_skipped.length}
              <button class="ghost sm" onclick={() => app.restoreSkipped()} disabled={!!app.busy}
                title="Photos you chose to keep as they are: suggest their better frames again">
                {sel.upgrade_skipped.length} kept as yours: suggest again
              </button>
            {/if}
          </div>
        {/if}
        <div class="tabs" role="tablist">
          <button role="tab" aria-selected={tab === "photos"} class:on={tab === "photos"} onclick={() => (tab = "photos")}>Photos <span class="n">{sel.items.length}</span></button>
          <button role="tab" aria-selected={tab === "rules"} class:on={tab === "rules"} onclick={() => (tab = "rules")}>{handPicked ? "Auto-fill" : "Draft rules"}</button>
          <button role="tab" aria-selected={tab === "coverage"} class:on={tab === "coverage"} onclick={() => (tab = "coverage")}>Coverage</button>
        </div>
      </div>

      {#if tab === "photos"}
        <SelectionPhotos />
      {:else if tab === "rules"}
        <p class="note">
          {#if handPicked}
            You picked these photos yourself, so no rules are in use. Auto-fill keeps every photo you picked and adds
            more by these rules until the selection has the number of photos below.
          {:else}
            cullmate drafted this selection with these rules. Re-drafting keeps the photos you added or locked, and never
            brings back ones you removed.
          {/if}
        </p>
        <div class="cols">
          <div class="card">
            <h4>Rules</h4>
            <label class="row">How many photos <input type="number" min="1" bind:value={target} oninput={touch} /></label>
            <div class="sub">Pool</div>
            <label class="row"><input type="checkbox" bind:checked={rules.pool.exclude_rejects} onchange={touch} /> Skip rejected</label>
            <label class="row"><input type="checkbox" bind:checked={rules.pool.picks_only} onchange={touch} /> Only my picks</label>
            <label class="row"><input type="checkbox" bind:checked={rules.pool.eyes_open} onchange={touch} /> Skip closed eyes</label>
            <label class="row"><input type="checkbox" bind:checked={rules.pool.skip_blurry} onchange={touch} /> Skip blurry / out of focus</label>
            <label class="row" title="Photos auto-cull suggests rejecting (a better frame of the same moment exists, or unusable). Ones you kept are allowed.">
              <input type="checkbox" checked={rules.pool.skip_culled ?? true} onchange={(e) => { if (rules) rules.pool.skip_culled = (e.currentTarget as HTMLInputElement).checked; touch(); }} /> Skip suggested rejects
            </label>
            <label class="row">Minimum rating
              <select bind:value={rules.pool.min_rating} onchange={touch}>
                {#each [0, 1, 2, 3, 4, 5] as r (r)}<option value={r}>{r ? "★".repeat(r) + "+" : "Any"}</option>{/each}
              </select>
            </label>
            <div class="sub">Events</div>
            <label class="row">Balance
              <select bind:value={rules.event_balance} onchange={touch}>
                <option value="balanced">Balanced (small events still covered)</option>
                <option value="proportional">Proportional to event size</option>
                <option value="equal">Equal per event</option>
                <option value="ignore">Ignore events</option>
              </select>
            </label>
            <div class="evpick">
              {#each app.events as ev (ev.id)}
                <label class="pill" class:on={rules.pool.events.length === 0 || rules.pool.events.includes(ev.id)}>
                  <input type="checkbox" checked={rules.pool.events.includes(ev.id)}
                    onchange={(e) => { const on = (e.currentTarget as HTMLInputElement).checked; rules!.pool.events = on ? [...rules!.pool.events, ev.id] : rules!.pool.events.filter((x) => x !== ev.id); touch(); }} />
                  {eventLabel(ev)}
                </label>
              {/each}
              <span class="hint">{rules.pool.events.length ? "Only ticked events" : "All events (tick to limit)"}</span>
            </div>
            <div class="sub">Variety</div>
            <label class="row"><input type="checkbox" bind:checked={rules.one_per_stack} onchange={touch} /> One photo per burst</label>
            <label class="row">Avoid look-alikes
              <input type="range" min="0" max="2" step="0.25" bind:value={rules.diversity} oninput={touch} />
            </label>
            <div class="actions">
              <button class="primary" onclick={saveAndDraft} disabled={!!app.busy}>
                {handPicked ? `Fill up to ${target} photos` : dirty ? "Save rules and re-draft" : "Re-draft"}
              </button>
            </div>
          </div>

          <div class="card">
            <h4>People</h4>
            {#each rules.people as pr, i (pr.id)}
              {@const p = app.personById.get(pr.id)}
              {@const cov = sel.coverage.people.find((c) => c.id === pr.id)}
              <div class="prow">
                {#if p?.cover_face_id}<img src={faceUrl(p.cover_face_id)} alt="" />{/if}
                <span class="pname">{personLabel(p)}</span>
                <span class="cov" class:short={cov && cov.have < pr.min}>{cov?.have ?? 0}</span>
                <span class="hint">at least</span>
                <input type="number" min="0" bind:value={pr.min} oninput={touch} />
                <button class="x" onclick={() => { rules!.people = rules!.people.filter((_, j) => j !== i); touch(); }} aria-label="Remove rule"><Icon name="x" size={13} /></button>
              </div>
            {/each}
            <div class="prow">
              <select bind:value={addPerson}>
                <option value="">Add a person...</option>
                {#each peopleChoices.filter((p) => !rules!.people.some((r) => r.id === p.id)) as p (p.id)}
                  <option value={String(p.id)}>{personLabel(p)} ({p.shots})</option>
                {/each}
              </select>
              <button class="ghost sm" onclick={addPersonRule} disabled={!addPerson}>Add</button>
            </div>

            <div class="sub">Together in the same photo</div>
            {#each rules.together as g, i (i)}
              {@const cov = sel.coverage.together[i]}
              <div class="prow">
                {#each g.ids as pid (pid)}
                  {@const p = app.personById.get(pid)}
                  {#if p?.cover_face_id}<img src={faceUrl(p.cover_face_id)} alt="" title={personLabel(p)} />{/if}
                {/each}
                <span class="pname">{g.ids.map((id) => personLabel(app.personById.get(id))).join(" + ")}</span>
                <span class="cov" class:short={cov && cov.have < g.min}>{cov?.have ?? 0}</span>
                <span class="hint">at least</span>
                <input type="number" min="0" bind:value={g.min} oninput={touch} />
                <button class="x" onclick={() => { rules!.together = rules!.together.filter((_, j) => j !== i); touch(); }} aria-label="Remove group"><Icon name="x" size={13} /></button>
              </div>
            {/each}
            <div class="grp">
              <select multiple size="4" bind:value={groupPick}>
                {#each peopleChoices.slice(0, 40) as p (p.id)}<option value={p.id}>{personLabel(p)}</option>{/each}
              </select>
              <div>
                <label class="row">at least <input type="number" min="1" bind:value={groupMin} /></label>
                <button class="ghost sm" onclick={addGroup} disabled={groupPick.length < 2}>Add group</button>
                <p class="hint">Ctrl+click to pick 2 or more people.</p>
              </div>
            </div>
          </div>
        </div>
      {:else}
        <div class="cols">
          <div class="card">
            <h4>Coverage by event</h4>
            {#each sel.coverage.events as ce (ce.id)}
              <div class="evrow">
                <span class="ename">{eventLabel(app.eventById.get(ce.id))}</span>
                <div class="bar small"><div class="fill" style="width:{pct(ce.have, ce.quota)}%"></div></div>
                <span class="count">{ce.have}<span class="hint"> / ~{Math.round(ce.quota)}</span></span>
              </div>
            {/each}
            {#if !sel.coverage.events.length}<p class="hint">No events yet (run organize).</p>{/if}
          </div>
          <div class="card">
            <h4>Most featured</h4>
            <div class="faces">
              {#each sel.coverage.top_people as [pid, n] (pid)}
                {@const p = app.personById.get(pid)}
                <div class="fc" title={personLabel(p)}>
                  {#if p?.cover_face_id}<img src={faceUrl(p.cover_face_id)} alt="" />{/if}
                  <span>{n}</span>
                </div>
              {/each}
            </div>
          </div>
        </div>
      {/if}
    {/if}
  </section>
</div>

{#if report}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="scrim" onclick={() => (report = null)}>
    <div class="dialog dlg" onclick={(e) => e.stopPropagation()}>
      <h3>Imported {report.photos} photo{report.photos === 1 ? "" : "s"}{sel ? ` into "${sel.name}"` : ""}</h3>
      <p>{report.matched} of {report.names} names found{report.same_photo ? `; ${report.same_photo} named a photo already in the list (RAW and JPEG of one shot)` : ""}.</p>
      {#if report.several}
        <p class="hint">{report.several} name{report.several === 1 ? " belongs" : "s belong"} to more than one photo (cameras reuse file names).
          cullmate picked the one from the same folders and time as the rest of your list.</p>
      {/if}
      {#if report.guessed.length}
        <p class="warn">Please check {report.guessed.length} guessed match{report.guessed.length === 1 ? "" : "es"}:</p>
        <ul class="gl">
          {#each report.guessed as g (g.name)}
            <li>
              <code>{g.name}</code> &rarr;
              <button class="link" onclick={() => openOne(g.shot_id)} title="Look at it">{g.as ?? `photo ${g.shot_id}`}</button>
              <span class="hint">{g.how === "renamed" ? "renamed copy, closest real name" : `${g.options} photos have this name`}</span>
            </li>
          {/each}
        </ul>
      {/if}
      {#if report.not_found.length}
        <p class="warn">Not in this catalog ({report.not_found.length}):</p>
        <div class="nf">{report.not_found.join(", ")}</div>
      {/if}
      {#if sel?.upgrades.length}
        <p><b>{sel.upgrades.length}</b> of these have a better frame of the same moment
          ({sel.upgrades.filter((u) => u.fix).length} fix a problem like closed eyes or soft focus).</p>
      {/if}
      <div class="actions end">
        <button class="ghost" onclick={() => (report = null)}>Close</button>
        {#if sel?.upgrades.length}
          <button class="primary" onclick={chooseUpgrades}>Choose frames</button>
        {/if}
      </div>
    </div>
  </div>
{/if}

{#if showExport && sel}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="scrim" onclick={() => (showExport = false)}>
    <div class="dialog dlg" onclick={(e) => e.stopPropagation()}>
      <h3>Export "{sel.name}"</h3>
      {#if exported?.print}
        {@const p = exported.print}
        <p class="okline"><span class="okdot"><Icon name="check" size={13} stroke={3} /></span>
          Ready to print: {exported.created} photo{exported.created === 1 ? "" : "s"}, {size(p.bytes)}{exported.edited ? `, ${exported.edited} retouched` : ""}</p>
        {#if p.zip}
          <p>Send this one file ({size(p.zip_bytes)}) to the lab or album designer:</p>
          <code class="dest">{p.zip}</code>
          <p class="hint">The same photos, unzipped, are in:</p>
        {/if}
        <code class="dest">{exported.dest}</code>
        <p class="hint">{Object.entries(p.versions).map(([k, n]) => `${n} ${k}`).join(" · ")}</p>
        {#if p.flagged_total}
          <details class="flags" open={p.flagged_total <= 6}>
            <summary class="warn">{p.flagged_total} photo{p.flagged_total === 1 ? "" : "s"} to check before printing</summary>
            <ul>
              {#each p.flagged as f (f.file)}<li><code>{f.file}</code> {f.issues.join("; ")}</li>{/each}
            </ul>
            {#if p.flagged_total > p.flagged.length}<p class="hint">The rest are listed in print-check.csv.</p>{/if}
          </details>
        {:else}
          <p>No problems found: every photo prints sharp at 10 in (25 cm) or larger at 300 dpi, in sRGB colours.</p>
        {/if}
        {#if p.failed}<p class="warn">{p.failed} photo{p.failed === 1 ? "" : "s"} could not be written; see print-check.csv.</p>{/if}
        {#if exported.missing}<p class="warn">{exported.missing} originals were offline and skipped.</p>{/if}
        {#if p.videos_skipped}<p class="hint">{p.videos_skipped} video{p.videos_skipped === 1 ? " was" : "s were"} left out (photos only).</p>{/if}
        <p class="hint">print-check.csv lists each photo's largest sharp print size. Nothing was resized, cropped or
          sharpened: the designer crops to the layout and the lab sharpens for its printer.</p>
        <div class="actions end">
          <button class="primary" onclick={() => (showExport = false)}>Done</button>
        </div>
      {:else if exported}
        <p class="okline"><span class="okdot"><Icon name="check" size={13} stroke={3} /></span>
          Created {exported.created} {exported.mode === "copy" ? "copies" : "links"}{exported.edited ? ` (${exported.edited} retouched)` : ""} in</p>
        <code class="dest">{exported.dest}</code>
        {#if exported.missing}<p class="warn">{exported.missing} originals were offline and skipped.</p>{/if}
        <p class="hint">A manifest.csv with events, people and source paths is in the same folder.</p>
        <div class="actions end">
          <button class="primary" onclick={() => (showExport = false)}>Done</button>
        </div>
      {:else}
        <label class="row form">Folder <input type="text" class="wide" bind:value={exp.dest} /></label>
        <label class="row form">As
          <select bind:value={exp.mode} onchange={modeChanged}>
            <option value="symlink" disabled={app.catalog?.links === false}>Symlinks (no copies, no extra space){app.catalog?.links === false ? ": needs Windows Developer Mode" : ""}</option>
            <option value="copy">Copies of the original files</option>
            <option value="print">For print / sharing: full-quality JPEGs</option>
          </select>
        </label>
        {#if exp.mode !== "print"}
          <label class="row form">Files
            <select bind:value={exp.files}>
              <option value="jpeg">JPEG (RAW only when there is no JPEG)</option>
              <option value="raw">RAW (JPEG only when there is no RAW)</option>
              <option value="both">Both RAW and JPEG</option>
            </select>
          </label>
        {/if}
        <label class="row form">Layout
          <select bind:value={exp.layout}>
            <option value="flat">One folder, in time order</option>
            <option value="by_event">A subfolder per event</option>
          </select>
        </label>
        {#if exp.mode === "print"}
          <label class="row form chk"><span></span>
            <input type="checkbox" bind:checked={exp.zip} /> Also make one zip to send (needs the space twice)
          </label>
          <p class="hint">Real files, best version of each photo: the retouched copy or the camera JPEG, copied
            byte for byte. RAW-only photos become full-size JPEGs; videos are left out. A print check flags
            low-resolution photos and non-sRGB colours.</p>
        {/if}
        {#if nRetouched && (exp.files !== "raw" || exp.mode === "print")}
          <label class="row form chk" title="Retouched copies are saved next to the original, in its retouched folder"><span></span>
            <input type="checkbox" bind:checked={exp.edited} /> Use the retouched version of {nRetouched} photo{nRetouched === 1 ? "" : "s"}
          </label>
        {/if}
        <p class="hint">Originals are never moved or changed. The folder must be outside your library; re-exporting
          to the same folder replaces only what cullmate created there.</p>
        <div class="actions end">
          <button class="ghost" onclick={() => (showExport = false)}>Cancel</button>
          <button class="primary" onclick={doExport} disabled={!!app.busy}>Export</button>
        </div>
      {/if}
    </div>
  </div>
{/if}

<style>
  .wrap {
    display: grid;
    grid-template-columns: 264px 1fr;
    height: 100%;
    min-height: 0;
  }
  .list {
    border-right: 1px solid var(--line);
    overflow-y: auto;
    padding: 6px 6px 20px;
    background: var(--panel);
  }
  .list h3 {
    margin: 0;
    padding: 16px 8px 6px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .list > .hint {
    padding: 2px 8px 8px;
  }
  h3 {
    margin: 0 0 8px;
    font-size: 13px;
  }
  h4 {
    margin: 0 0 6px;
    font-size: 13px;
    font-weight: 600;
  }
  .item {
    position: relative;
    display: flex;
    width: 100%;
    gap: 8px;
    align-items: center;
    min-height: 30px;
    margin-bottom: 1px;
    background: none;
    border: 0;
    color: var(--fg-2);
    padding: 0 8px;
    border-radius: var(--r-sm);
    font: inherit;
    cursor: pointer;
    text-align: left;
    transition: background var(--fast) var(--ease);
  }
  .item:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .item.on {
    background: var(--active);
    color: var(--fg);
    font-weight: 500;
  }
  .item.on::before {
    content: "";
    position: absolute;
    left: -6px;
    top: 7px;
    bottom: 7px;
    width: 3px;
    border-radius: 0 2px 2px 0;
    background: var(--insel);
  }
  .idot {
    color: var(--faint);
    display: grid;
  }
  .item.on .idot {
    color: var(--insel);
  }
  .iname {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .count {
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    font-size: 11.5px;
  }
  .new {
    margin: 10px 2px 0;
    border: 1px solid var(--line);
    border-radius: var(--r-md);
    background: var(--bg);
  }
  .new summary {
    display: flex;
    align-items: center;
    gap: 8px;
    cursor: pointer;
    font-weight: 500;
    color: var(--fg-2);
    padding: 8px 10px;
    border-radius: var(--r-md);
    list-style: none;
  }
  .new summary::-webkit-details-marker {
    display: none;
  }
  .new summary:hover {
    color: var(--fg);
    background: var(--hover);
  }
  .new[open] summary {
    color: var(--fg);
    border-radius: var(--r-md) var(--r-md) 0 0;
    border-bottom: 1px solid var(--line);
  }
  .new form {
    display: grid;
    gap: 8px;
    padding: 10px;
  }
  .new form input[type="text"],
  .new form textarea {
    width: 100%;
    min-width: 0;
    background: var(--panel);
  }
  .new form .primary,
  .new form .ghost {
    width: 100%;
  }
  .frow {
    display: flex;
    align-items: center;
    justify-content: space-between;
    gap: 8px;
    color: var(--fg-2);
  }
  .frow input {
    background: var(--panel);
  }
  .hrow {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .hrow .count {
    color: var(--muted);
    font-size: 13px;
    margin-left: 4px;
  }
  .hrow .count b {
    color: var(--insel);
    font-weight: 600;
  }
  .grow {
    flex: 1;
  }
  .tabs {
    display: flex;
    gap: 4px;
    margin-top: 6px;
    border-bottom: 1px solid var(--line);
  }
  .tabs button {
    background: none;
    border: 0;
    border-bottom: 2px solid transparent;
    margin-bottom: -1px;
    color: var(--muted);
    font: inherit;
    font-size: 13px;
    font-weight: 500;
    padding: 8px 12px;
    cursor: pointer;
    transition: color var(--fast) var(--ease);
  }
  .tabs button:hover {
    color: var(--fg);
  }
  .tabs button.on {
    color: var(--fg);
    border-bottom-color: var(--insel);
  }
  .tabs .n {
    margin-left: 4px;
    color: var(--muted);
    font-size: 11px;
    font-variant-numeric: tabular-nums;
    background: var(--raised);
    border-radius: var(--r-pill);
    padding: 1px 6px;
  }
  .note {
    color: var(--muted);
    margin: 0 0 14px;
    max-width: 760px;
    line-height: 1.55;
  }
  textarea {
    min-height: 84px;
  }
  .upcard {
    display: flex;
    align-items: center;
    gap: 12px;
    flex-wrap: wrap;
    background: var(--pick-bg);
    border: 1px solid color-mix(in srgb, var(--pick) 45%, transparent);
    border-radius: var(--r-md);
    padding: 10px 12px 10px 14px;
  }
  .upicon {
    color: var(--good);
    display: grid;
  }
  .uptext {
    display: grid;
    gap: 2px;
    flex: 1;
    min-width: 240px;
  }
  .uptext b {
    font-weight: 600;
  }
  .gl {
    margin: 0;
    padding-left: 18px;
    display: grid;
    gap: 5px;
    font-size: 12px;
    max-height: 30vh;
    overflow-y: auto;
  }
  .gl .hint {
    margin-left: 6px;
  }
  .nf {
    font: 12px var(--mono);
    color: var(--muted);
    max-height: 20vh;
    overflow-y: auto;
    word-break: break-all;
    padding: 8px 10px;
    background: var(--bg);
    border: 1px solid var(--line);
    border-radius: var(--r-sm);
  }
  input[type="number"] {
    width: 72px;
    font-variant-numeric: tabular-nums;
  }
  .hint {
    color: var(--muted);
    font-size: 11.5px;
    line-height: 1.5;
    margin: 0;
  }
  .main {
    overflow-y: auto;
    padding: 18px 22px 32px;
    min-width: 0;
  }
  .head {
    display: grid;
    gap: 10px;
    margin-bottom: 16px;
  }
  .title {
    height: 34px;
    font-size: 20px;
    font-weight: 650;
    letter-spacing: -0.02em;
    background: none;
    border-color: transparent;
    padding: 0 6px;
    margin-left: -7px;
    max-width: 480px;
    field-sizing: content;
    min-width: 80px;
  }
  .title:hover,
  .title:focus {
    border-color: var(--line-strong);
    background: var(--panel);
  }
  .prog {
    display: flex;
    align-items: center;
    gap: 12px;
    color: var(--muted);
    font-size: 12px;
  }
  .bar {
    width: 240px;
    height: 6px;
    background: var(--raised);
    border-radius: 3px;
    overflow: hidden;
  }
  .bar.small {
    width: auto;
    flex: 1;
    height: 6px;
  }
  .fill {
    height: 100%;
    border-radius: 3px;
    background: var(--insel);
    transition: width 240ms var(--ease);
  }
  .actions {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 8px;
  }
  .actions.end {
    justify-content: flex-end;
    margin-top: 6px;
  }
  .cols {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(340px, 1fr));
    gap: 14px;
    align-items: start;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--r-lg);
    padding: 16px 18px;
    display: grid;
    gap: 8px;
    align-content: start;
  }
  .sub {
    margin-top: 12px;
    padding-top: 12px;
    border-top: 1px solid var(--line);
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    text-transform: uppercase;
    letter-spacing: 0.07em;
  }
  .row {
    display: flex;
    align-items: center;
    gap: 9px;
    color: var(--fg-2);
  }
  label.row:has(input[type="checkbox"]) {
    cursor: pointer;
  }
  label.row:has(input[type="checkbox"]:checked) {
    color: var(--fg);
  }
  .row input[type="range"] {
    width: 160px;
  }
  .evpick {
    display: flex;
    flex-wrap: wrap;
    align-items: center;
    gap: 6px;
  }
  .pill {
    display: flex;
    gap: 6px;
    align-items: center;
    height: 26px;
    font-size: 12px;
    border: 1px solid var(--line);
    border-radius: var(--r-pill);
    padding: 0 10px 0 7px;
    color: var(--muted);
    cursor: pointer;
    transition: border-color var(--fast) var(--ease);
  }
  .pill:hover {
    border-color: var(--line-strong);
  }
  .pill.on {
    color: var(--fg);
  }
  .prow {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .prow select {
    flex: 1;
    min-width: 0;
  }
  .prow img {
    width: 26px;
    height: 26px;
    border-radius: 50%;
    object-fit: cover;
  }
  .pname {
    flex: 1;
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .cov {
    font-variant-numeric: tabular-nums;
    font-weight: 600;
    color: var(--pick);
    min-width: 24px;
    text-align: right;
  }
  .cov.short {
    color: var(--reject);
  }
  .x {
    display: grid;
    place-items: center;
    width: 24px;
    height: 24px;
    padding: 0;
    background: none;
    border: 0;
    border-radius: var(--r-xs);
    color: var(--muted);
    cursor: pointer;
  }
  .x:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .grp {
    display: flex;
    gap: 12px;
    align-items: flex-start;
  }
  .grp > div {
    display: grid;
    gap: 8px;
    justify-items: start;
  }
  .grp select {
    min-width: 180px;
  }
  .evrow {
    display: flex;
    align-items: center;
    gap: 10px;
    font-size: 12.5px;
    min-height: 24px;
  }
  .ename {
    width: 190px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    color: var(--fg-2);
  }
  .evrow .count {
    min-width: 64px;
    text-align: right;
    color: var(--fg);
  }
  .faces {
    display: flex;
    flex-wrap: wrap;
    gap: 10px;
  }
  .fc {
    display: grid;
    justify-items: center;
    gap: 3px;
    font-size: 11.5px;
    font-variant-numeric: tabular-nums;
    color: var(--muted);
  }
  .fc img {
    width: 40px;
    height: 40px;
    border-radius: 50%;
    object-fit: cover;
    box-shadow: 0 0 0 1px var(--line);
  }
  .dlg {
    padding: 20px 22px;
    width: min(560px, 92vw);
    display: grid;
    gap: 12px;
  }
  .dlg p {
    margin: 0;
    color: var(--fg-2);
    line-height: 1.5;
  }
  .dlg h3 {
    margin-bottom: 4px;
  }
  /* dialog form rows: label column, then the control */
  .row.form {
    display: grid;
    grid-template-columns: 64px minmax(0, 1fr);
    color: var(--muted);
  }
  .row.form.chk {
    grid-template-columns: 64px auto minmax(0, 1fr);
    color: var(--fg-2);
  }
  .wide {
    min-width: 0;
    font-family: var(--mono);
    font-size: 12px;
  }
  .okline {
    display: flex;
    align-items: center;
    gap: 9px;
  }
  .okdot {
    width: 22px;
    height: 22px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--pick);
    color: #fff;
    flex: none;
  }
  .dest {
    word-break: break-all;
    padding: 8px 10px;
    user-select: all;
  }
  .warn {
    color: var(--warn) !important;
  }
  .flags summary {
    cursor: pointer;
    font-weight: 600;
  }
  .flags ul {
    margin: 8px 0 0;
    padding-left: 18px;
    max-height: 220px;
    overflow: auto;
    display: grid;
    gap: 4px;
    color: var(--fg-2);
    font-size: 12.5px;
    line-height: 1.45;
  }
  .flags code {
    margin-right: 4px;
  }
</style>
