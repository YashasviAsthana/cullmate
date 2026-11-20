<script lang="ts">
  import { api, cameraName, eventLabel, faceUrl, fmtOffset, fmtTime, parseOffset, personLabel, type Camera, type EventInfo, type Folder } from "./api";
  import Icon from "./Icon.svelte";
  import { app } from "./state.svelte";

  let renaming = $state<number | null>(null);
  let renamingPerson = $state<number | null>(null);

  async function finishPersonRename(pid: number, value: string) {
    if (renamingPerson !== pid) return;
    renamingPerson = null;
    await app.namePerson(pid, value);
  }
  let editingCam = $state<string | null>(null);
  let camText = $state("");

  function chooseEvent(id: number | null) {
    app.eventFilter = app.eventFilter === id ? null : id;
    app.stackFilter = null;
    app.mode = "grid";
    app.setCursor(0);
  }

  async function renameEvent(ev: EventInfo, name: string) {
    renaming = null;
    if ((ev.name ?? "") === name.trim()) return;
    await app.runBusy("Rename event", () => api.patchEvent(ev.id, name));
    app.events = await api.events();
  }

  function camName(c: Camera, i: number): string {
    if (c.label) return c.label;
    const parts = c.key.split("|").filter(Boolean);
    const [make, model, serial] = c.key.split("|");
    const name = cameraName(make, model);
    return parts.length ? `${name}${serial ? " #" + serial.slice(-4) : ""}` : `Camera ${i + 1}`;
  }

  async function saveCam(c: Camera) {
    const v = parseOffset(camText);
    if (v == null) return void (app.error = "Use +HH:MM or +HH:MM:SS, e.g. +12:00:00 or -00:03:20");
    editingCam = null;
    await app.runBusy("Camera clock", () => api.patchCamera({ key: c.key, offset_user: v }));
    await app.reloadOrganize();
    app.flash("Camera clock updated; events re-built");
  }

  async function resetCam(c: Camera) {
    editingCam = null;
    await app.runBusy("Camera clock", () => api.patchCamera({ key: c.key, clear_offset: true }));
    await app.reloadOrganize();
  }

  let showAllPeople = $state(false);
  const visiblePeople = $derived(
    app.people
      .filter((p) => !p.hidden)
      .sort((a, b) => b.key - a.key || Number(!!b.name) - Number(!!a.name) || b.shots - a.shots),
  );

  const ROLES: [string, string][] = [
    ["auto", "Auto"],
    ["event", "Event / ceremony"],
    ["camera", "Camera / card"],
    ["person", "Person"],
    ["none", "Name has no meaning"],
    ["ignore", "Ignore folder"],
  ];

  function rootName(f: Folder): string {
    const r = app.catalog?.roots.find((x) => x.id === f.root_id);
    if (!r) return "Library";
    const parts = r.path.split(/[\\/]/).filter(Boolean);
    return parts[parts.length - 1] ?? r.path;
  }

  function rootOnline(f: Folder): boolean {
    return app.catalog?.roots.find((x) => x.id === f.root_id)?.online ?? true;
  }

  function choose(id: number | null) {
    app.folderId = id;
    app.setCursor(0);
  }
</script>

{#snippet node(f: Folder, depth: number)}
  {@const n = app.folderCounts.get(f.id) ?? 0}
  <div
    class="row"
    class:active={app.folderId === f.id}
    class:ignored={app.ignoredFolders.has(f.id)}
    style="padding-left:{6 + depth * 14}px"
  >
    <button class="name" onclick={() => choose(f.id)} title={f.relpath || rootName(f)}>
      <span class="fi"><Icon name="folder" size={13} /></span>
      <span class="nm">{f.relpath === "" ? rootName(f) : f.name}</span>
      {#if f.relpath === "" && !rootOnline(f)}<span class="off">offline</span>{/if}
    </button>
    {#if f.role !== "auto"}<span class="role r-{f.role}">{f.role}</span>{/if}
    <span class="count">{n}</span>
    <select
      class="rolesel"
      value={f.role}
      title="What does this folder name mean?"
      onchange={(e) => app.setFolderRole(f.id, (e.currentTarget as HTMLSelectElement).value)}
    >
      {#each ROLES as [v, label] (v)}<option value={v}>{label}</option>{/each}
    </select>
  </div>
  {#each app.childrenOf.get(f.id) ?? [] as c (c.id)}
    {#if (app.folderCounts.get(c.id) ?? 0) > 0 || c.role === "ignore"}
      {@render node(c, depth + 1)}
    {/if}
  {/each}
{/snippet}

<nav class="side">
  <div class="head">Library</div>
  <div class="row" class:active={app.folderId === null}>
    <button class="name" onclick={() => choose(null)}><span class="fi"><Icon name="image" size={13} /></span> <span class="nm">All shots</span></button>
    <span class="count">{app.kindCount}</span>
  </div>
  {#if app.events.length}
    <div class="head">Events</div>
    {#each app.events as ev (ev.id)}
      <div class="row" class:active={app.eventFilter === ev.id}>
        {#if renaming === ev.id}
          <!-- svelte-ignore a11y_autofocus -->
          <input class="ren" autofocus value={ev.name ?? ""} placeholder={ev.auto_name ?? ""}
            onkeydown={(e) => { if (e.key === "Enter") renameEvent(ev, (e.currentTarget as HTMLInputElement).value); if (e.key === "Escape") renaming = null; }}
            onblur={(e) => renameEvent(ev, (e.currentTarget as HTMLInputElement).value)} />
        {:else}
          <button class="name ev" onclick={() => chooseEvent(ev.id)} ondblclick={() => (renaming = ev.id)}
            title={`${fmtTime(ev.start)} to ${fmtTime(ev.end)}. Double-click to rename.`}>
            <span class:auto={!ev.name}>{eventLabel(ev)}</span>
          </button>
        {/if}
        <span class="count">{ev.n}</span>
      </div>
    {/each}
  {/if}

  {#if visiblePeople.length}
    <div class="head">
      People
      <button class="hlink" onclick={() => (app.mode = "people")}>Manage</button>
    </div>
    {#each showAllPeople ? visiblePeople : visiblePeople.slice(0, 12) as p (p.id)}
      <div class="row prow" class:active={app.personFilter.includes(p.id)}>
        {#if renamingPerson === p.id}
          {#if p.cover_face_id}<img class="av inset" src={faceUrl(p.cover_face_id)} alt="" />{/if}
          <!-- svelte-ignore a11y_autofocus -->
          <input class="ren" autofocus value={p.name ?? ""} placeholder="Type a name"
            onkeydown={(e) => {
              if (e.key === "Enter") finishPersonRename(p.id, (e.currentTarget as HTMLInputElement).value);
              if (e.key === "Escape") renamingPerson = null;
            }}
            onblur={(e) => finishPersonRename(p.id, (e.currentTarget as HTMLInputElement).value)} />
        {:else}
          <button
            class="name person"
            onclick={(e) => app.togglePerson(p.id, e.ctrlKey || e.metaKey || e.shiftKey)}
            ondblclick={() => (renamingPerson = p.id)}
            title="Click: only this person. Ctrl+click: add (photos with everyone selected). Double-click: rename"
          >
            {#if p.cover_face_id}<img class="av" src={faceUrl(p.cover_face_id)} alt="" loading="lazy" />{:else}<span class="av"></span>{/if}
            {#if p.key}<span class="star"><Icon name="star" size={11} filled /></span>{/if}
            <span class="pname" class:unnamed={!p.name}>{personLabel(p)}</span>
          </button>
          <button class="edit" class:show={!p.name} onclick={() => (renamingPerson = p.id)} title="Name this person"><Icon name="pencil" size={12} /></button>
          <span class="count">{p.shots}</span>
        {/if}
      </div>
    {/each}
    {#if visiblePeople.length > 12}
      <button class="more" onclick={() => (showAllPeople = !showAllPeople)}>
        {showAllPeople ? "Show fewer" : `Show all ${visiblePeople.length}`}
      </button>
    {/if}
  {:else if app.analyzedCount === 0 && app.shots.length}
    <div class="head">People</div>
    <p class="tip">Run <code>cullmate analyze {app.catalog?.name}</code> to find people (runs locally on your GPU).</p>
  {/if}

  <div class="head">Folders</div>
  {#each app.childrenOf.get(null) ?? [] as r (r.id)}
    {@render node(r, 0)}
  {/each}
  {#if app.cameras.length > 1}
    <div class="head">Cameras</div>
    {#each app.cameras as c, i (c.key)}
      {@const off = c.offset_user ?? c.offset_auto}
      <div class="cam">
        <div class="camrow">
          <span class="cname" title={c.key}>{camName(c, i)}</span>
          <span class="count">{c.shots}</span>
        </div>
        {#if editingCam === c.key}
          <div class="camrow">
            <!-- svelte-ignore a11y_autofocus -->
            <input class="ren" autofocus bind:value={camText} onkeydown={(e) => { if (e.key === "Enter") saveCam(c); if (e.key === "Escape") editingCam = null; }} />
            <button class="hlink" onclick={() => saveCam(c)}>Save</button>
          </div>
        {:else}
          <div class="camrow sub">
            <span>clock {fmtOffset(off)} {c.offset_user != null ? "(you)" : off ? "(auto)" : ""}</span>
            <button class="hlink" onclick={() => { editingCam = c.key; camText = fmtOffset(off); }}>Edit</button>
            {#if c.offset_user != null}<button class="hlink" onclick={() => resetCam(c)}>Auto</button>{/if}
          </div>
        {/if}
      </div>
    {/each}
  {/if}

  <p class="tip">Tell cullmate what each folder name means with the menu on the right of each row. "Ignore" hides a folder everywhere.</p>
</nav>

<style>
  .side {
    overflow-y: auto;
    background: var(--panel);
    border-right: 1px solid var(--line);
    padding: 6px 0 20px;
    font-size: 13px;
  }
  .head {
    display: flex;
    align-items: center;
    justify-content: space-between;
    padding: 16px 14px 6px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.07em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .row {
    position: relative;
    display: flex;
    align-items: center;
    gap: 6px;
    margin: 1px 6px;
    padding: 0 8px 0 6px;
    min-height: 28px;
    border-radius: var(--r-sm);
    color: var(--fg-2);
    transition: background var(--fast) var(--ease);
  }
  .row:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .row.active {
    background: var(--active);
    color: var(--fg);
  }
  .row.active::before {
    content: "";
    position: absolute;
    left: -6px;
    top: 6px;
    bottom: 6px;
    width: 3px;
    border-radius: 0 2px 2px 0;
    background: var(--accent);
  }
  .row.ignored .name {
    text-decoration: line-through;
    opacity: 0.5;
  }
  .name {
    flex: 1;
    min-width: 0;
    display: flex;
    align-items: center;
    gap: 8px;
    text-align: left;
    background: none;
    border: 0;
    color: inherit;
    font: inherit;
    padding: 5px 2px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    cursor: pointer;
  }
  .row.active .name {
    font-weight: 500;
  }
  .nm,
  .ev span {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .fi {
    color: var(--faint);
    display: grid;
  }
  .row.active .fi {
    color: var(--accent);
  }
  .count {
    color: var(--muted);
    font-variant-numeric: tabular-nums;
    font-size: 11.5px;
  }
  .role {
    font-size: 10px;
    font-weight: 500;
    padding: 0 6px;
    line-height: 16px;
    border-radius: var(--r-pill);
    background: var(--bg);
    border: 1px solid var(--line);
    color: var(--muted);
  }
  .r-event {
    color: #f3c969;
  }
  .r-person {
    color: #9ad0ff;
  }
  .r-camera {
    color: #b9a6ff;
  }
  .off {
    flex: none;
    font-size: 10px;
    color: var(--reject);
  }
  .rolesel {
    width: 20px;
    height: 20px;
    padding: 0;
    opacity: 0;
    color: transparent;
    background-color: transparent;
    background-position: center;
    border-color: transparent;
    font-size: 12px;
  }
  .rolesel option {
    color: var(--fg);
  }
  .row:hover .rolesel,
  .rolesel:focus {
    opacity: 1;
  }
  .rolesel:hover {
    background-color: var(--active);
  }
  .ev .auto {
    color: inherit;
  }
  .ren {
    flex: 1;
    min-width: 0;
    height: 24px;
    margin: 2px 0;
    border-color: var(--accent);
  }
  .cam {
    padding: 4px 14px;
    color: var(--fg-2);
  }
  .camrow {
    display: flex;
    align-items: center;
    gap: 8px;
  }
  .camrow.sub {
    color: var(--muted);
    font-size: 11.5px;
  }
  .cname {
    flex: 1;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .edit {
    display: grid;
    place-items: center;
    width: 22px;
    height: 22px;
    background: none;
    border: 0;
    border-radius: var(--r-xs);
    color: var(--muted);
    cursor: pointer;
    padding: 0;
    opacity: 0;
  }
  .edit.show {
    opacity: 0.45;
  }
  .prow:hover .edit {
    opacity: 1;
  }
  .edit:hover {
    color: var(--fg);
    background: var(--active);
  }
  .av.inset {
    margin-left: 2px;
  }
  .person {
    gap: 9px;
    padding: 3px 2px;
  }
  .av {
    width: 24px;
    height: 24px;
    border-radius: 50%;
    object-fit: cover;
    flex: none;
    background: var(--cell);
    box-shadow: 0 0 0 1px var(--line);
  }
  .pname {
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .pname.unnamed {
    color: var(--muted);
  }
  .star {
    color: var(--star);
    display: grid;
  }
  .hlink,
  .more {
    background: none;
    border: 0;
    padding: 0;
    color: var(--muted);
    font: inherit;
    font-size: 11.5px;
    font-weight: 500;
    cursor: pointer;
    text-transform: none;
    letter-spacing: 0;
  }
  .hlink:hover,
  .more:hover {
    color: var(--accent);
  }
  .more {
    padding: 6px 14px;
  }
  .tip {
    margin: 18px 14px 0;
    padding-top: 12px;
    border-top: 1px solid var(--line);
    color: var(--muted);
    font-size: 11.5px;
    line-height: 1.5;
  }
</style>
