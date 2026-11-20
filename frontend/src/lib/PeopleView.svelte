<script lang="ts">
  import { api, faceUrl, personLabel, type Person, type PersonFace } from "./api";
  import CompareModal from "./CompareModal.svelte";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  let showHidden = $state(false);
  let query = $state("");
  let selected = $state.raw<Set<number>>(new Set());
  let open = $state<Person | null>(null);
  let faces = $state.raw<PersonFace[]>([]);
  let faceSel = $state.raw<Set<number>>(new Set());
  let moveTo = $state<string>("");
  let suggestions = $state.raw<{ a: number; b: number; sim: number }[]>([]);
  let skipped = $state.raw<Set<string>>(new Set());
  let busy = $state(false);
  let compare = $state<{ pairs: { a: number; b: number; sim?: number }[]; start: number } | null>(null);

  const list = $derived(
    app.people
      .filter((p) => (showHidden || !p.hidden) && (!query || personLabel(p).toLowerCase().includes(query.toLowerCase())))
      .sort((a, b) => b.key - a.key || Number(!!b.name) - Number(!!a.name) || b.shots - a.shots),
  );
  const openSuggestions = $derived(
    suggestions.filter((s) => !skipped.has(`${s.a}-${s.b}`) && app.personById.has(s.a) && app.personById.has(s.b)),
  );
  const pending = $derived(openSuggestions.slice(0, 8));

  async function markDifferent(a: number, b: number) {
    skipped = new Set([...skipped, `${a}-${b}`]);
    await app.runBusy("Save", () => api.notSame(a, b));
  }

  function closeCompare() {
    compare = null;
    loadSuggestions();
  }

  async function loadSuggestions() {
    try {
      suggestions = await api.suggestions();
    } catch {
      suggestions = [];
    }
  }
  loadSuggestions();

  async function run(label: string, fn: () => Promise<unknown>) {
    busy = true;
    try {
      await fn();
      await app.reloadPeople();
      if (open) {
        open = app.personById.get(open.id) ?? null;
        faces = open ? await api.personFaces(open.id) : [];
        faceSel = new Set();
      }
    } catch (e) {
      app.error = `${label} failed: ${(e as Error).message}`;
    } finally {
      busy = false;
    }
  }

  async function rename(p: Person, name: string) {
    if (await app.namePerson(p.id, name)) {
      if (open) {
        open = app.personById.get(open.id) ?? null;
        faces = open ? await api.personFaces(open.id) : [];
      }
      loadSuggestions();
    }
  }
  const toggleKey = (p: Person) => run("Update", () => api.patchPerson(p.id, { key: !p.key }));
  const toggleHidden = (p: Person) => run("Update", () => api.patchPerson(p.id, { hidden: !p.hidden }));

  function mergeTarget(ids: number[]): number {
    const ps = ids.map((id) => app.personById.get(id)!).filter(Boolean);
    ps.sort((a, b) => Number(!!b.name) - Number(!!a.name) || b.key - a.key || b.shots - a.shots);
    return ps[0].id;
  }

  async function mergeSelected() {
    const ids = [...selected];
    if (ids.length < 2) return;
    const into = mergeTarget(ids);
    await run("Merge", () => api.merge(ids, into));
    selected = new Set();
    app.flash(`Merged ${ids.length} into ${personLabel(app.personById.get(into))}`);
    loadSuggestions();
  }

  async function acceptSuggestion(a: number, b: number) {
    const into = mergeTarget([a, b]);
    await run("Merge", () => api.merge([a, b], into));
    loadSuggestions();
  }

  async function openPerson(p: Person) {
    open = p;
    faceSel = new Set();
    moveTo = "";
    faces = await api.personFaces(p.id);
  }

  function toggleSel(id: number) {
    const s = new Set(selected);
    if (s.has(id)) s.delete(id);
    else s.add(id);
    selected = s;
  }

  function toggleFace(id: number, e: MouseEvent) {
    const s = new Set(faceSel);
    if (e.shiftKey && faceSel.size) {
      const ids = faces.map((f) => f.id);
      const last = ids.indexOf([...faceSel].pop()!);
      const cur = ids.indexOf(id);
      for (let i = Math.min(last, cur); i <= Math.max(last, cur); i++) s.add(ids[i]);
    } else if (s.has(id)) s.delete(id);
    else s.add(id);
    faceSel = s;
  }

  async function clearFaces() {
    const ids = [...faceSel];
    await run("Update", () => api.assign(ids, { person_id: null }));
    app.flash(`${ids.length} face${ids.length > 1 ? "s" : ""} removed from this person`);
  }

  async function moveFaces() {
    const ids = [...faceSel];
    if (!ids.length || !moveTo) return;
    if (moveTo === "new") await run("Move", () => api.assign(ids, { new_person: true }));
    else await run("Move", () => api.assign(ids, { person_id: Number(moveTo) }));
    moveTo = "";
  }

  async function recluster() {
    await run("Re-group", () => api.recluster());
    loadSuggestions();
    app.flash("Faces re-grouped (your names and fixes were kept)");
  }
</script>

<div class="people" class:withdetail={!!open}>
  <section class="main">
    <div class="bar">
      <div class="search"><Icon name="search" /><input type="text" placeholder="Search names" bind:value={query} aria-label="Search names" /></div>
      <label class="chk"><input type="checkbox" bind:checked={showHidden} /> Show hidden</label>
      <span class="grow"></span>
      {#if selected.size === 2}
        {@const [a, b] = [...selected]}
        <button class="ghost" onclick={() => (compare = { pairs: [{ a, b }], start: 0 })}>Compare side by side</button>
      {/if}
      {#if selected.size > 1}
        <button class="primary" disabled={busy} onclick={mergeSelected}>Merge {selected.size} into one person</button>
      {/if}
      {#if selected.size}<button class="ghost" onclick={() => (selected = new Set())}>Clear selection</button>{/if}
      <button class="ghost" disabled={busy} onclick={recluster} title="Re-run grouping; your names, merges and fixes are kept">Re-group faces</button>
    </div>

    <p class="intro">
      <Icon name="info" size={14} />
      <span>Type a name under a face and press <kbd>Enter</kbd> to name that person in all their photos (typing a name that
      already exists offers to merge them). Star the key ones (couple, parents). Tick several cards to merge
      duplicates; hide strangers. Everything stays on this computer.</span>
    </p>

    {#if pending.length}
      <div class="sugg">
        <div class="shead">
          <h3>Same person? {openSuggestions.length} to check</h3>
          <button class="primary sm" onclick={() => (compare = { pairs: openSuggestions, start: 0 })}>Review side by side</button>
          <span class="hint">Click a pair to compare large faces and whole photos.</span>
        </div>
        <div class="srow">
          {#each pending as sg, si (`${sg.a}-${sg.b}`)}
            {@const a = app.personById.get(sg.a)}
            {@const b = app.personById.get(sg.b)}
            <div class="pair">
              <button class="pairbtn" onclick={() => (compare = { pairs: openSuggestions, start: si })} title="Compare large">
                {#if a?.cover_face_id}<img src={faceUrl(a.cover_face_id)} alt="" />{/if}
                {#if b?.cover_face_id}<img src={faceUrl(b.cover_face_id)} alt="" />{/if}
                <div class="pn">{personLabel(a)}<br />{personLabel(b)}</div>
              </button>
              <div class="pacts">
                <button class="primary sm" disabled={busy} onclick={() => acceptSuggestion(sg.a, sg.b)}>Same</button>
                <button class="ghost sm" onclick={() => markDifferent(sg.a, sg.b)}>Different</button>
              </div>
            </div>
          {/each}
        </div>
      </div>
    {/if}

    {#if !list.length}
      <div class="blank empty">
        <span class="glyph"><Icon name="users" size={20} /></span>
        {#if app.analyzedCount}
          <b>No people match</b>
          <p>Try another name, or tick Show hidden.</p>
        {:else}
          <b>No faces analyzed yet</b>
          <p>Run <code>cullmate analyze {app.catalog?.name ?? ""}</code> to find people. It runs locally on this computer.</p>
        {/if}
      </div>
    {/if}

    <div class="cards">
      {#each list as p (p.id)}
        <div class="card" class:sel={selected.has(p.id)} class:hid={p.hidden} class:active={open?.id === p.id}>
          <input class="tick" type="checkbox" checked={selected.has(p.id)} onchange={() => toggleSel(p.id)} title="Select to merge" />
          <button class="avbtn" onclick={() => openPerson(p)} title="Review faces">
            {#if p.cover_face_id}<img src={faceUrl(p.cover_face_id)} alt="" loading="lazy" />{/if}
          </button>
          <input
            class="name"
            class:unnamed={!p.name}
            value={p.name ?? ""}
            placeholder="Add a name"
            title={p.name ? "Rename" : `Person ${p.id}: type a name and press Enter`}
            onkeydown={(e) => e.key === "Enter" && (e.currentTarget as HTMLInputElement).blur()}
            onchange={(e) => rename(p, (e.currentTarget as HTMLInputElement).value)}
          />
          <div class="meta">
            <button class="icon" class:on={!!p.key} onclick={() => toggleKey(p)} title={p.key ? "Key person: click to unstar" : "Mark as a key person"} aria-label="Key person"><Icon name="star" size={14} filled={!!p.key} /></button>
            <button class="photos" onclick={() => app.togglePerson(p.id, false)}>{p.shots} photos</button>
            <button class="icon small" onclick={() => toggleHidden(p)} title={p.hidden ? "Unhide" : "Hide (stranger)"}>
              {p.hidden ? "Unhide" : "Hide"}
            </button>
          </div>
        </div>
      {/each}
    </div>
  </section>

  {#if open}
    <aside class="detail">
      <div class="dhead">
        {#if open.cover_face_id}<img src={faceUrl(open.cover_face_id)} alt="" />{/if}
        <div>
          <input class="dname" value={open.name ?? ""} placeholder={`Person ${open.id}: add a name`}
            onkeydown={(e) => { if (e.key === "Enter") (e.currentTarget as HTMLInputElement).blur(); }}
            onchange={(e) => open && rename(open, (e.currentTarget as HTMLInputElement).value)} />
          <div class="dsub">{faces.length} faces in {open.shots} photos</div>
        </div>
        <button class="quiet sm close" onclick={() => (open = null)} aria-label="Close"><Icon name="x" size={14} /></button>
      </div>
      <div class="dbar">
        <span>{faceSel.size ? `${faceSel.size} selected` : "Click faces that are not this person"}</span>
        <span class="grow"></span>
        <button class="ghost sm" disabled={!faceSel.size || busy} onclick={clearFaces}>Not this person</button>
        <select bind:value={moveTo} disabled={!faceSel.size || busy} onchange={moveFaces}>
          <option value="">Move to...</option>
          <option value="new">New person</option>
          {#each app.people.filter((p) => p.id !== open?.id && !p.hidden) as p (p.id)}
            <option value={String(p.id)}>{personLabel(p)}</option>
          {/each}
        </select>
      </div>
      <div class="faces">
        {#each faces as f (f.id)}
          <button class="face" class:sel={faceSel.has(f.id)} class:manual={f.assign === "manual"} onclick={(e) => toggleFace(f.id, e)}
            title={f.assign === "manual" ? "Confirmed by you" : `Similarity ${f.sim?.toFixed(2) ?? ""}`}>
            <img src={faceUrl(f.id)} alt="" loading="lazy" />
          </button>
        {/each}
      </div>
      <button class="primary wide" onclick={() => open && app.togglePerson(open.id, false)}>Show all photos of {personLabel(open)}</button>
    </aside>
  {/if}
</div>

{#if compare}
  <CompareModal pairs={compare.pairs} start={compare.start} onclose={closeCompare} />
{/if}

<style>
  .people {
    display: grid;
    grid-template-columns: 1fr;
    height: 100%;
    min-height: 0;
  }
  .people.withdetail {
    grid-template-columns: 1fr 400px;
  }
  .main {
    overflow-y: auto;
    padding: 14px 18px 28px;
    min-width: 0;
  }
  .bar {
    display: flex;
    gap: 8px;
    align-items: center;
  }
  .search {
    position: relative;
    display: flex;
    align-items: center;
    width: 240px;
    color: var(--muted);
  }
  .search :global(.icon) {
    position: absolute;
    left: 10px;
    pointer-events: none;
  }
  .search input {
    width: 100%;
    padding-left: 31px;
  }
  .chk {
    display: flex;
    gap: 7px;
    align-items: center;
    margin-left: 6px;
    color: var(--fg-2);
    cursor: pointer;
  }
  .grow {
    flex: 1;
  }
  .intro {
    display: flex;
    gap: 9px;
    align-items: flex-start;
    color: var(--muted);
    font-size: 12px;
    line-height: 1.55;
    margin: 12px 0 16px;
    padding: 9px 12px;
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--r-md);
  }
  .intro :global(.icon) {
    margin-top: 2px;
  }
  .sugg {
    margin-bottom: 18px;
    padding: 12px 14px;
    background: var(--accent-bg);
    border: 1px solid color-mix(in srgb, var(--accent) 35%, transparent);
    border-radius: var(--r-md);
  }
  .sugg h3 {
    font-size: 13px;
    color: var(--fg);
    margin: 0;
    font-weight: 600;
  }
  .srow {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
  }
  .pair {
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--r-md);
    padding: 6px 8px 6px 6px;
  }
  .hint {
    color: var(--muted);
    font-size: 11.5px;
  }
  .shead {
    display: flex;
    align-items: center;
    gap: 10px;
    margin-bottom: 10px;
  }
  .pairbtn {
    display: flex;
    align-items: center;
    gap: 6px;
    background: none;
    border: 0;
    color: inherit;
    font: inherit;
    padding: 0;
    cursor: zoom-in;
  }
  .pair img {
    width: 52px;
    height: 52px;
    border-radius: var(--r-sm);
    object-fit: cover;
  }
  .pairbtn:hover img {
    outline: 2px solid var(--accent);
  }
  .pacts {
    display: grid;
    gap: 4px;
  }
  .pn {
    font-size: 11.5px;
    color: var(--muted);
    margin: 0 4px;
    text-align: left;
  }
  .empty {
    height: auto;
    padding: 70px 24px;
  }
  .cards {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(148px, 1fr));
    gap: 10px;
  }
  .card {
    position: relative;
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--r-lg);
    padding: 16px 10px 8px;
    display: grid;
    justify-items: center;
    gap: 8px;
    transition:
      border-color var(--fast) var(--ease),
      background var(--fast) var(--ease);
  }
  .card:hover {
    border-color: var(--line-strong);
    background: var(--raised);
  }
  .card.sel {
    border-color: var(--sel);
    background: var(--sel-bg);
  }
  .card.active {
    border-color: var(--accent);
  }
  .card.hid {
    opacity: 0.5;
  }
  /* the merge tick stays out of the way until you point at a card or have ticked one */
  .tick {
    position: absolute;
    top: 9px;
    left: 9px;
    opacity: 0;
    transition: opacity var(--fast) var(--ease);
  }
  .card:hover .tick,
  .tick:checked,
  .tick:focus-visible,
  .cards:has(.tick:checked) .tick {
    opacity: 1;
  }
  .avbtn {
    border: 0;
    padding: 0;
    background: var(--cell);
    width: 92px;
    height: 92px;
    border-radius: 50%;
    overflow: hidden;
    cursor: pointer;
    box-shadow: 0 0 0 1px var(--line);
    transition: box-shadow var(--fast) var(--ease);
  }
  .avbtn:hover {
    box-shadow: 0 0 0 2px var(--accent);
  }
  .avbtn img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }
  .name {
    width: 100%;
    height: 26px;
    text-align: center;
    background: none;
    border-color: transparent;
    font-weight: 600;
    padding: 0 4px;
  }
  .name:hover,
  .name:focus {
    border-color: var(--line-strong);
    background: var(--bg);
  }
  .name.unnamed {
    font-weight: 400;
  }
  .name::placeholder {
    color: var(--muted);
  }
  .name.unnamed:hover::placeholder {
    color: var(--fg-2);
  }
  .meta {
    display: flex;
    align-items: center;
    justify-content: space-between;
    width: 100%;
    padding-top: 6px;
    border-top: 1px solid var(--line);
    font-size: 11.5px;
  }
  .icon,
  .photos {
    display: inline-flex;
    align-items: center;
    height: 22px;
    padding: 0 5px;
    background: none;
    border: 0;
    border-radius: var(--r-xs);
    font: inherit;
    font-size: 11.5px;
    cursor: pointer;
    color: var(--muted);
  }
  .icon:hover,
  .photos:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .icon {
    color: var(--faint);
  }
  .icon.on,
  .icon.on:hover {
    color: var(--star);
  }
  .icon.small {
    color: var(--muted);
  }
  .photos {
    color: var(--fg-2);
    font-variant-numeric: tabular-nums;
  }
  .detail {
    border-left: 1px solid var(--line);
    background: var(--panel);
    display: grid;
    grid-template-rows: auto auto 1fr auto;
    min-height: 0;
  }
  .dhead {
    display: flex;
    align-items: center;
    gap: 12px;
    padding: 14px;
    border-bottom: 1px solid var(--line);
  }
  .dhead img {
    width: 48px;
    height: 48px;
    border-radius: 50%;
    object-fit: cover;
  }
  .dname {
    font-weight: 600;
    font-size: 14px;
    background: none;
    border-color: transparent;
    padding: 0 6px;
    margin-left: -6px;
    width: 210px;
  }
  .dname:hover,
  .dname:focus {
    border-color: var(--line-strong);
    background: var(--bg);
  }
  .dsub {
    color: var(--muted);
    font-size: 12px;
  }
  .close {
    margin-left: auto;
    align-self: flex-start;
  }
  .dbar {
    display: flex;
    gap: 6px;
    align-items: center;
    padding: 10px 14px;
    font-size: 12px;
    color: var(--muted);
  }
  .dbar select {
    height: var(--ctl-h-sm);
    font-size: 12px;
    max-width: 130px;
  }
  .faces {
    overflow-y: auto;
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(72px, 1fr));
    gap: 6px;
    padding: 4px 14px 14px;
    align-content: start;
  }
  .face {
    border: 2px solid transparent;
    padding: 0;
    background: var(--cell);
    border-radius: var(--r-sm);
    overflow: hidden;
    aspect-ratio: 1;
    cursor: pointer;
    transition: border-color var(--fast) var(--ease);
  }
  .face:hover {
    border-color: var(--line-strong);
  }
  .face img {
    width: 100%;
    height: 100%;
    object-fit: cover;
    display: block;
  }
  .face.manual {
    border-color: var(--pick);
  }
  .face.sel {
    border-color: var(--reject);
    opacity: 0.6;
  }
  .wide {
    margin: 12px 14px 14px;
  }
</style>
