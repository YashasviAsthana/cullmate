<script lang="ts">
  import { api, cameraName, fmtTime, personLabel, thumbUrl, type ShotDetail, type ShotFace } from "./api";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  let detail = $state<ShotDetail | null>(null);
  let faces = $state.raw<ShotFace[]>([]);
  let fitW = $state(0);
  let fitH = $state(0);
  let nat = $state<{ w: number; h: number } | null>(null);
  let pop = $state<ShotFace | null>(null);
  let newName = $state("");
  let faceQuery = $state("");
  let nameInput: HTMLInputElement | undefined = $state();
  let wantName = false;
  let lastNameReq = app.nameRequest;
  let zoomBox: HTMLDivElement | undefined = $state();
  let zoomAt = { x: 0.5, y: 0.5 };

  const s = $derived(app.current);
  const idx = $derived(app.view.findIndex((v) => v.id === s?.id));
  const better = $derived(s?.cb != null ? app.shotById.get(s.cb) : undefined);
  /** better-frame suggestion for a photo of the open selection */
  const up = $derived(s && !app.showing && app.inSel.has(s.id) ? app.upgradeById.get(s.id) : undefined);
  const inSel = $derived(!!s && app.inSel.has(s.id));
  const showingFrom = $derived(app.showing ? app.shotById.get(app.showing.from) : undefined);

  // Prefetch neighbours so arrowing through the loupe feels instant.
  $effect(() => {
    if (idx < 0) return;
    for (const d of [1, 2, -1]) {
      const n = app.view[idx + d];
      if (n && n.kind !== "video") new Image().src = app.previewOf(n);
    }
  });

  $effect(() => {
    const cur = s;
    if (!app.info || !cur) return;
    let cancelled = false;
    api.shot(cur.id).then((d) => {
      if (!cancelled) detail = d;
    }).catch(() => {
      if (!cancelled) detail = null;
    });
    return () => {
      cancelled = true;
    };
  });

  async function loadFaces(id: number) {
    try {
      const f = await api.shotFaces(id);
      if (app.current?.id === id) {
        faces = f;
        if (wantName) openNameBox();
      }
    } catch {
      faces = [];
    }
  }

  $effect(() => {
    const cur = s;
    faces = [];
    pop = null;
    nat = cur?.w && cur?.h ? { w: cur.w, h: cur.h } : null;
    if (cur && cur.an && cur.nf && app.showFaces) loadFaces(cur.id);
  });

  // Rendered image rectangle inside the fit box (object-fit: contain).
  const rect = $derived.by(() => {
    if (!nat || !fitW || !fitH) return null;
    const sc = Math.min(fitW / nat.w, fitH / nat.h);
    const w = nat.w * sc, h = nat.h * sc;
    return { x: (fitW - w) / 2, y: (fitH - h) / 2, w, h };
  });

  const popPeople = $derived(
    app.people
      .filter((p) => !p.hidden && (!faceQuery || personLabel(p).toLowerCase().includes(faceQuery.toLowerCase())))
      .sort((a, b) => b.key - a.key || Number(!!b.name) - Number(!!a.name) || b.shots - a.shots)
      .slice(0, 12),
  );

  /** N key: open the name box on the main face (largest unnamed one, else the largest). */
  function openNameBox() {
    wantName = false;
    if (!faces.length) return app.flash("No faces found in this photo");
    const bySize = [...faces].sort((a, b) => b.size_px - a.size_px);
    pop = bySize.find((f) => !f.name) ?? bySize[0];
    setTimeout(() => nameInput?.focus(), 30);
  }

  $effect(() => {
    const req = app.nameRequest;
    const onOpen = app.nameOnOpen;
    if (req === lastNameReq && !onOpen) return;
    lastNameReq = req;
    if (onOpen) app.nameOnOpen = false;
    if (!app.showFaces) {
      app.showFaces = true;
      app.persist();
    }
    if (faces.length) openNameBox();
    else if (s?.nf) {
      wantName = true;
      loadFaces(s.id);
    } else app.flash("No faces found in this photo");
  });

  async function saveName(f: ShotFace, value: string) {
    const ok = f.person_id ? await app.namePerson(f.person_id, value) : await app.nameFace(f.id, value);
    if (ok) {
      pop = null;
      if (s) await loadFaces(s.id);
    }
  }

  async function assignFace(f: ShotFace, opts: { person_id?: number | null; new_person?: boolean; name?: string }) {
    try {
      await api.assign([f.id], opts);
      pop = null;
      newName = "";
      faceQuery = "";
      if (s) await loadFaces(s.id);
      await app.reloadPeople();
    } catch (e) {
      app.error = `Could not update face: ${(e as Error).message}`;
    }
  }

  // -- zoom and pan: click zooms to that spot; drag (left or middle) pans; a plain click goes back.
  // The middle button also zooms in where pressed and pans while held. The zoomed spot is kept while
  // flipping between frames (arrows, B), which makes comparing focus across a burst easy.
  let zoomNat = { w: 0, h: 0 };
  let drag: { x: number; y: number; dist: number } | null = null;
  let dragged = false;
  let dragging = $state(false);

  /** click position as a fraction of the photo itself (not of the letterboxed stage) */
  function zoomPoint(e: MouseEvent): { x: number; y: number } {
    const box = (e.currentTarget as HTMLElement).getBoundingClientRect();
    if (!rect) return { x: 0.5, y: 0.5 };
    const clamp = (v: number) => Math.min(1, Math.max(0, v));
    return { x: clamp((e.clientX - box.left - rect.x) / rect.w), y: clamp((e.clientY - box.top - rect.y) / rect.h) };
  }

  function startZoom(e: MouseEvent) {
    if (pop) {
      pop = null; // the first click outside an open face card just closes it
      return;
    }
    zoomAt = zoomPoint(e);
    app.zoom = true;
  }

  /** Esc closes an open face card before it closes anything else */
  function capKey(e: KeyboardEvent) {
    if (e.key === "Escape" && pop) {
      pop = null;
      e.stopPropagation();
      e.preventDefault();
    }
  }

  function fitDown(e: MouseEvent) {
    if (e.button !== 1) return;
    e.preventDefault(); // no browser autoscroll
    zoomAt = zoomPoint(e);
    app.zoom = true;
    beginDrag(e);
  }

  function zoomDown(e: MouseEvent) {
    if (e.button !== 0 && e.button !== 1) return;
    e.preventDefault();
    beginDrag(e);
  }

  function beginDrag(e: MouseEvent) {
    drag = { x: e.clientX, y: e.clientY, dist: 0 };
    dragged = false;
    dragging = true;
    window.addEventListener("mousemove", dragMove);
    window.addEventListener("mouseup", dragEnd, { once: true });
  }

  function dragMove(e: MouseEvent) {
    if (!drag) return;
    const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
    drag.dist += Math.abs(dx) + Math.abs(dy);
    if (drag.dist > 4) dragged = true;
    if (zoomBox) {
      zoomBox.scrollLeft -= dx;
      zoomBox.scrollTop -= dy;
    }
    drag.x = e.clientX;
    drag.y = e.clientY;
  }

  function dragEnd() {
    window.removeEventListener("mousemove", dragMove);
    drag = null;
    dragging = false;
    rememberZoomSpot();
  }

  function zoomClick() {
    if (dragged) {
      dragged = false;
      return;
    }
    app.zoom = false;
  }

  function rememberZoomSpot() {
    if (!zoomBox || !zoomNat.w) return;
    zoomAt = {
      x: (zoomBox.scrollLeft + zoomBox.clientWidth / 2) / zoomNat.w,
      y: (zoomBox.scrollTop + zoomBox.clientHeight / 2) / zoomNat.h,
    };
  }

  function placeZoom(e: Event) {
    const img = e.currentTarget as HTMLImageElement;
    zoomNat = { w: img.naturalWidth, h: img.naturalHeight };
    if (!zoomBox) return;
    zoomBox.scrollLeft = img.naturalWidth * zoomAt.x - zoomBox.clientWidth / 2;
    zoomBox.scrollTop = img.naturalHeight * zoomAt.y - zoomBox.clientHeight / 2;
  }

  function fmtExposure(v: unknown): string {
    const n = Number(v);
    if (!n) return "";
    return n >= 1 ? `${n}s` : `1/${Math.round(1 / n)}s`;
  }

  function fmtSize(b: number): string {
    return b > 1e6 ? `${(b / 1e6).toFixed(1)} MB` : `${Math.round(b / 1e3)} KB`;
  }
</script>

<svelte:window onkeydowncapture={capKey} />

{#if s}
  <div class="loupe">
    <div class="cap">
      <span class="fname" title={s.name}>{s.name || "(no file name)"}</span>
      <span class="loc" title={app.location(s, true)}>{app.location(s)}</span>
      {#if s.folders.length > 1}<span class="also">also in {s.folders.length - 1} other folder{s.folders.length > 2 ? "s" : ""}</span>{/if}
      <span class="spacer"></span>
      <button class="quiet sm" onclick={() => app.copyPath(s)} title="Copy the full path of every file of this photo"><Icon name="copy" size={13} /> Copy path</button>
      <button class="quiet sm" onclick={() => app.reveal(s)} title="Show this folder in your file manager"><Icon name="folder" size={13} /> Open folder</button>
      <button class="ghost sm" class:on={app.info} onclick={() => { app.info = !app.info; app.persist(); }} title="Camera settings and every file path (I)"><Icon name="info" size={13} /> Details <kbd>I</kbd></button>
      <button class="ghost sm" onclick={() => app.openRetouch(s)} disabled={!s.jpeg && !s.raw}
        title={s.jpeg ? "Fix blemishes you click, or smooth skin, with a full-size before and after (R). Saves a new copy" : s.raw ? "Fix blemishes you click, or smooth skin, on this RAW photo (R). Saves a new JPEG; the RAW is never changed" : "Only JPEG and RAW photos can be retouched"}><Icon name="wand" size={13} /> Retouch <kbd>R</kbd></button>
      <button class="ghost sm" onclick={() => { app.loupe = false; app.zoom = false; }} title="Back to the grid (Enter or Esc)"><Icon name="x" size={13} /> Close</button>
    </div>
    <div class="stage">
      {#if app.showing && showingFrom}
        <div class="sideban">
          <span class="sbl">Better frame</span>
          <span class="sbt">of the photo you came from</span>
          <img src={thumbUrl(showingFrom)} alt="" title={showingFrom.name} />
          <span class="grow"></span>
          <span class="sbh">keys act on this photo</span>
          <button class="ghost sm danger" onclick={() => app.rejectWeaker()} title="Reject the photo you came from and continue">Reject the weaker one</button>
          <button class="ghost sm" onclick={() => app.backFromShowing()}>Back <kbd>B</kbd></button>
        </div>
      {/if}
      {#if s.kind === "video"}
        <div class="msg">Videos are listed but not analyzed in this version.</div>
      {:else if app.zoom}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="zoom" class:dragging bind:this={zoomBox} onmousedown={zoomDown} onclick={zoomClick}
          onauxclick={(e) => e.preventDefault()} onscroll={() => { if (!drag) rememberZoomSpot(); }}>
          <img src={app.fullOf(s)} alt="" onload={placeZoom} draggable="false"
            onerror={() => { app.zoom = false; app.error = "The full-size photo cannot be reached: the folder that holds your library is not connected. Plug in or mount the drive to zoom to 100%."; }} />
        </div>
      {:else}
        <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
        <div class="fit" onclick={startZoom} onmousedown={fitDown} onauxclick={(e) => e.preventDefault()}
          bind:clientWidth={fitW} bind:clientHeight={fitH}>
          {#key s.id}
            <img class="lo" src={app.thumbOf(s)} alt="" draggable="false"
              onload={(e) => { const i = e.currentTarget as HTMLImageElement; if (!nat) nat = { w: i.naturalWidth, h: i.naturalHeight }; }} />
            <img class="hi" src={app.previewOf(s)} alt="" draggable="false" />
          {/key}
          {#if app.showFaces && rect}
            {#each faces as f (f.id)}
              <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
              <div
                class="fbox"
                class:named={f.person_id && f.name}
                class:closed={f.closed}
                class:manual={f.assign === "manual"}
                style="left:{rect.x + f.x * rect.w}px;top:{rect.y + f.y * rect.h}px;width:{f.w * rect.w}px;height:{f.h * rect.h}px"
                onclick={(e) => { e.stopPropagation(); pop = pop?.id === f.id ? null : f; }}
              >
                <span class="flabel">
                  {f.person_id ? (f.name || `Person ${f.person_id}`) : "?"}{f.closed ? " · eyes closed" : ""}
                </span>
              </div>
            {/each}
          {/if}
          {#if pop && rect}
            <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
            <div class="pop" style="left:{Math.min(rect.x + (pop.x + pop.w) * rect.w + 8, fitW - 250)}px;top:{Math.max(0, rect.y + pop.y * rect.h)}px"
              onclick={(e) => e.stopPropagation()}>
              {#if pop.person_id}
                {@const pp = app.personById.get(pop.person_id)}
                <label class="plbl" for="pname">Name</label>
                <input id="pname" class="pin pname" bind:this={nameInput} value={pp?.name ?? ""}
                  placeholder={`Person ${pop.person_id}: type a name`}
                  onkeydown={(e) => { if (e.key === "Enter" && pop) saveName(pop, (e.currentTarget as HTMLInputElement).value); if (e.key === "Escape") pop = null; }} />
                <div class="pmeta">Enter names this person in all {pp?.shots ?? 0} photos</div>
              {:else}
                <label class="plbl" for="pname">Who is this?</label>
                <input id="pname" class="pin pname" bind:this={nameInput} placeholder="Type a name"
                  onkeydown={(e) => { if (e.key === "Enter" && pop) saveName(pop, (e.currentTarget as HTMLInputElement).value); if (e.key === "Escape") pop = null; }} />
                <div class="pmeta">An existing name adds this face to that person</div>
              {/if}
              <div class="pmeta">
                {#if pop.smile != null}smile {Math.round(pop.smile * 100)}%{/if}
                {#if pop.blink_l != null} &middot; eyes {pop.closed ? "closed" : "open"}{/if}
              </div>
              <button class="primary sm" onclick={() => pop && app.findSimilar(pop.id)}><Icon name="search" size={13} /> Find photos of this face</button>
              <details class="wrong">
                <summary>{pop.person_id ? "Wrong person? Move this face" : "Pick from people"}</summary>
                <input class="pin" placeholder="Search people" bind:value={faceQuery} />
                <div class="plist">
                  {#each popPeople as p (p.id)}
                    <button class="pbtn" class:cur={p.id === pop.person_id} onclick={() => pop && assignFace(pop, { person_id: p.id })}>
                      {personLabel(p)}
                    </button>
                  {/each}
                </div>
                <div class="prow">
                  <input class="pin" placeholder="New person (this face only)" bind:value={newName}
                    onkeydown={(e) => e.key === "Enter" && pop && assignFace(pop, { new_person: true, name: newName })} />
                  <button class="ghost sm" onclick={() => pop && assignFace(pop, { new_person: true, name: newName })}>Add</button>
                </div>
              </details>
              {#if pop.person_id}
                <button class="quiet sm danger" onclick={() => pop && assignFace(pop, { person_id: null })}>Not {personLabel(app.personById.get(pop.person_id))}</button>
              {/if}
            </div>
          {/if}
        </div>
      {/if}
      {#if s.ci.length && !app.showing && !inSel}
        {@const suggested = s.cv > 0 && !s.ck && s.flag === 0}
        <div class="cullbar" class:suggested>
          <span class="cl">{suggested ? (s.cv === 2 ? "Looks unusable" : "Suggested reject") : s.ck ? "Kept by you" : "Notes"}</span>
          <span class="cwhy">{app.issueSummary(s)}</span>
          {#if better && s.cv === 1}
            <button class="bt" onclick={() => app.toggleBetter()} title="Show the better frame of this moment; keys then act on it (B)">
              <img src={thumbUrl(better)} alt="" />
              <span>See the better frame</span> <kbd>B</kbd>
            </button>
          {/if}
          <span class="grow"></span>
          {#if suggested}
            <button class="ghost sm" onclick={() => app.keepCull()} title="Not a reject: never suggest it again (K)">Keep <kbd>K</kbd></button>
            <button class="ghost sm danger" onclick={() => app.mark({ flag: -1 })} title="Mark rejected in cullmate (files untouched)">Reject <kbd>X</kbd></button>
          {:else if s.ck}
            <button class="ghost sm" onclick={() => app.keepCull()} title="Suggest it again (K)">Undo keep</button>
          {/if}
        </div>
      {/if}
    </div>

    {#if app.info}
      <aside class="info">
        <h3>Details</h3>
        <dl>
          <dt>Taken</dt><dd>{fmtTime(s.t)}</dd>
          {#if s.w}<dt>Size</dt><dd>{s.w} &times; {s.h}</dd>{/if}
        </dl>
        {#if detail && detail.shot.id === s.id}
          {#each detail.assets as a (a.asset.id)}
            <h4>{a.role.toUpperCase()}</h4>
            <dl>
              {#if a.asset.camera_model}<dt>Camera</dt><dd>{cameraName(a.asset.camera_make, a.asset.camera_model)}</dd>{/if}
              {#if a.asset.lens}<dt>Lens</dt><dd>{a.asset.lens}</dd>{/if}
              {#if a.asset.exposure}
                <dt>Exposure</dt>
                <dd>{fmtExposure(a.asset.exposure)} f/{a.asset.fnumber} ISO {a.asset.iso} {a.asset.focal ? `${a.asset.focal}mm` : ""}</dd>
              {/if}
            </dl>
            {#each a.files as f (f.id)}
              <div class="file" class:missing={f.missing} title={f.path}>
                <span class="path">{f.path}</span>
                <span class="sz">{fmtSize(f.size)}{f.missing ? " (missing)" : ""}</span>
              </div>
            {/each}
          {/each}
        {/if}
      </aside>
    {/if}

    <div class="bar">
      <span class="pos">{app.showing ? "better frame" : `${idx + 1} / ${app.view.length}`}</span>
      <span>{fmtTime(s.t)}</span>
      {#if s.raw && s.jpeg}<span class="tag">RAW+JPG</span>{:else if s.raw}<span class="tag">RAW</span>{/if}
      {#if s.dup}<span class="tag">{s.dup + 1} copies on disk</span>{/if}
      {#if app.edits.has(s.id)}
        <button class="ghost sm edt" onclick={() => app.toggleEdited()}
          title="This photo has a retouched copy (next to the original, in its retouched folder). Click to switch between it and the original.">
          {app.showEdited ? "Retouched · show original" : "Original · show retouched"}
        </button>
      {/if}
      {#if s.flag !== 0}
        <span class="flagtxt" class:pick={s.flag === 1} class:reject={s.flag === -1}>
          <Icon name={s.flag === 1 ? "check" : "x"} size={12} stroke={3} /> {s.flag === 1 ? "Picked" : "Rejected"}
        </span>
      {/if}
      <span class="stars">{"★".repeat(s.rating)}<span class="dim">{"★".repeat(5 - s.rating)}</span></span>
      <span class="spacer"></span>
      <label class="auto" title="After a pick, reject or rating, move to the next photo"><input type="checkbox" bind:checked={app.autoAdvance} onchange={() => app.persist()} /> Auto-advance</label>
      {#if s.nf}<span>{s.nf} face{s.nf > 1 ? "s" : ""}</span>{/if}
      {#if s.ev != null}<span class="tag">{app.eventById.get(s.ev)?.name || app.eventById.get(s.ev)?.auto_name || ""}</span>{/if}
      {#if app.activeSel && s.kind === "photo"}
        {#if inSel}
          <span class="selin" title={`In "${app.activeSel.name}"${app.lockedSel.has(s.id) ? " (locked)" : ""}`}><Icon name="check" size={12} stroke={3} /> In "{app.activeSel.name}"{app.lockedSel.has(s.id) ? " · locked" : ""}</span>
          <button class="ghost sm" class:good-btn={!!up} onclick={() => s && app.chooseFor(s.id)}
            title="Your photo next to every other frame of this moment: swap, add, or keep yours (C)">
            {up ? `${up.options} better frame${up.options === 1 ? "" : "s"}: choose` : "Other frames"} <kbd>C</kbd>
          </button>
          <button class="ghost sm" class:on={app.lockedSel.has(s.id)} onclick={() => app.toggleLock()} title="Locked photos stay on every re-draft (L)">
            <Icon name="lock" size={12} /> {app.lockedSel.has(s.id) ? "Unlock" : "Lock"} <kbd>L</kbd>
          </button>
          <button class="ghost sm" onclick={() => app.toggleInSelection()} title="Take it out of the selection (S)">Remove <kbd>S</kbd></button>
        {:else}
          <span class="selout">Not in "{app.activeSel.name}"</span>
          <button class="primary sm" onclick={() => app.toggleInSelection()} title="Add it to the selection (S)"><Icon name="plus" size={13} stroke={2.4} /> Add <kbd>S</kbd></button>
        {/if}
      {/if}
      <button class="quiet sm" onclick={() => (app.help = true)} title="All keyboard shortcuts (?)"><kbd>?</kbd> Keys</button>
    </div>
  </div>
{/if}

<style>
  .loupe {
    position: fixed;
    inset: 0;
    background: var(--loupe-bg);
    display: grid;
    grid-template-columns: 1fr auto;
    grid-template-rows: auto 1fr auto;
    z-index: 20;
  }
  .cap {
    grid-column: 1;
    grid-row: 1;
    display: flex;
    align-items: center;
    gap: 6px;
    height: 42px;
    padding: 0 10px 0 14px;
    font-size: 12px;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
    white-space: nowrap;
    min-width: 0;
  }
  .fname {
    font-weight: 600;
    font-size: 13px;
    overflow: hidden;
    text-overflow: ellipsis;
    flex-shrink: 0;
    max-width: 40%;
    margin-right: 6px;
  }
  .loc {
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    direction: rtl;
    text-align: left;
    min-width: 0;
  }
  .also {
    color: var(--muted);
    margin-left: 6px;
  }
  .stage {
    grid-column: 1;
    grid-row: 2;
    position: relative;
    overflow: hidden;
    min-width: 0;
  }
  .fit {
    position: absolute;
    inset: 12px;
    cursor: zoom-in;
  }
  .fit img {
    position: absolute;
    inset: 0;
    width: 100%;
    height: 100%;
    object-fit: contain;
    user-select: none;
  }
  .cullbar {
    position: absolute;
    left: 12px;
    right: 12px;
    bottom: 12px;
    display: flex;
    gap: 10px;
    align-items: center;
    min-height: 40px;
    padding: 6px 8px 6px 14px;
    background: var(--on-photo);
    backdrop-filter: blur(10px);
    border: 1px solid rgba(255, 255, 255, 0.08);
    border-radius: var(--r-md);
    font-size: 12px;
    color: #ddd;
    z-index: 4;
  }
  .cullbar.suggested .cl {
    color: #ffb36b;
  }
  .cl {
    font-weight: 600;
    white-space: nowrap;
  }
  .cwhy {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
    min-width: 0;
  }
  .cullbar .grow {
    flex: 1;
  }
  .bt {
    display: flex;
    align-items: center;
    gap: 7px;
    background: var(--pick-bg);
    border: 1px solid color-mix(in srgb, var(--pick) 60%, transparent);
    color: var(--fg);
    border-radius: var(--r-sm);
    padding: 2px 8px 2px 2px;
    font: inherit;
    font-weight: 500;
    cursor: pointer;
    flex-shrink: 0;
  }
  .bt:hover {
    border-color: var(--pick);
  }
  .bt img {
    height: 30px;
    border-radius: var(--r-xs);
  }
  .selin {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 22px;
    background: var(--insel);
    color: var(--on-insel);
    border-radius: var(--r-pill);
    padding: 0 10px 0 8px;
    font-weight: 600;
    white-space: nowrap;
  }
  .selout {
    display: inline-flex;
    align-items: center;
    height: 22px;
    border: 1px dashed var(--line-strong);
    color: var(--muted);
    border-radius: var(--r-pill);
    padding: 0 10px;
    white-space: nowrap;
  }
  .edt {
    border-color: color-mix(in srgb, var(--edit) 50%, transparent);
    color: var(--edit);
  }
  .fbox {
    position: absolute;
    border: 1.5px solid rgba(255, 255, 255, 0.6);
    border-radius: var(--r-sm);
    cursor: pointer;
    box-shadow: 0 0 0 1px rgba(0, 0, 0, 0.35);
    transition: border-color var(--fast) var(--ease);
  }
  .fbox:hover {
    border-color: #fff;
  }
  .fbox.named {
    border-color: var(--sel);
  }
  .fbox.manual {
    border-color: var(--pick);
  }
  .fbox.closed {
    border-color: var(--reject);
  }
  .flabel {
    position: absolute;
    left: -1.5px;
    top: 100%;
    margin-top: 4px;
    white-space: nowrap;
    font-size: 11px;
    font-weight: 500;
    line-height: 17px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    padding: 0 6px;
    border-radius: var(--r-xs);
    pointer-events: none;
  }
  .pop {
    position: absolute;
    width: 250px;
    background: var(--raised);
    border: 1px solid var(--line-strong);
    border-radius: var(--r-md);
    padding: 12px;
    display: grid;
    gap: 7px;
    z-index: 5;
    cursor: default;
    box-shadow: var(--shadow-pop);
    animation: pop 140ms var(--ease);
  }
  .plbl {
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.05em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .pin {
    min-width: 0;
    flex: 1;
    font-size: 12px;
    background: var(--bg);
  }
  .pname {
    height: 32px;
    font-size: 14px;
    font-weight: 600;
  }
  .wrong summary {
    cursor: pointer;
    color: var(--muted);
    font-size: 12px;
    margin: 2px 0 6px;
  }
  .wrong summary:hover {
    color: var(--fg);
  }
  .wrong {
    display: grid;
    gap: 6px;
  }
  .pmeta {
    color: var(--muted);
    font-size: 11.5px;
  }
  .plist {
    display: grid;
    gap: 1px;
    max-height: 200px;
    overflow-y: auto;
    margin: 6px 0;
  }
  .prow {
    display: flex;
    gap: 4px;
  }
  /* one person in the "move this face" list */
  .pbtn {
    text-align: left;
    background: none;
    border: 0;
    color: var(--fg-2);
    border-radius: var(--r-xs);
    padding: 4px 7px;
    font: inherit;
    font-size: 12px;
    cursor: pointer;
  }
  .pbtn:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .pbtn.cur {
    background: var(--sel-bg);
    color: var(--fg);
  }
  .zoom {
    position: absolute;
    inset: 0;
    overflow: auto;
    cursor: grab;
  }
  .zoom.dragging {
    cursor: grabbing;
  }
  .sideban {
    position: absolute;
    top: 0;
    left: 0;
    right: 0;
    z-index: 6;
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 6px 12px;
    background: rgba(16, 52, 32, 0.92);
    backdrop-filter: blur(8px);
    border-bottom: 1px solid var(--pick);
    font-size: 12px;
    color: #e8f5ec;
  }
  .sbl {
    font-weight: 600;
  }
  .sbt,
  .sbh {
    opacity: 0.75;
  }
  .sideban img {
    height: 32px;
    border-radius: var(--r-xs);
    outline: 1px solid rgba(255, 255, 255, 0.3);
  }
  .sideban .grow {
    flex: 1;
  }
  .zoom img {
    display: block;
    max-width: none;
  }
  .msg {
    display: grid;
    place-items: center;
    height: 100%;
    color: var(--muted);
  }
  .info {
    grid-row: 1 / span 3;
    grid-column: 2;
    width: 320px;
    overflow-y: auto;
    background: var(--panel);
    border-left: 1px solid var(--line);
    padding: 14px 16px;
    font-size: 12px;
  }
  .info h3 {
    margin: 0 0 12px;
    font-size: 13px;
    font-weight: 600;
  }
  .info h4 {
    margin: 18px 0 8px;
    padding-top: 14px;
    border-top: 1px solid var(--line);
    font-size: 11px;
    font-weight: 600;
    color: var(--muted);
    letter-spacing: 0.07em;
  }
  dl {
    display: grid;
    grid-template-columns: 72px 1fr;
    gap: 5px 8px;
    margin: 0;
  }
  dt {
    color: var(--muted);
  }
  dd {
    margin: 0;
    word-break: break-word;
    font-variant-numeric: tabular-nums;
  }
  .file {
    margin-top: 8px;
    padding: 8px 9px;
    background: var(--bg);
    border: 1px solid var(--line);
    border-radius: var(--r-sm);
    display: grid;
    gap: 3px;
  }
  .file .path {
    word-break: break-all;
    font-family: var(--mono);
    font-size: 11px;
    color: var(--fg-2);
    user-select: all;
  }
  .file .sz {
    color: var(--muted);
  }
  .file.missing {
    opacity: 0.5;
  }
  .bar {
    grid-column: 1;
    grid-row: 3;
    display: flex;
    align-items: center;
    gap: 12px;
    height: 42px;
    padding: 0 10px 0 14px;
    font-size: 12px;
    color: var(--fg-2);
    background: var(--panel);
    border-top: 1px solid var(--line);
    white-space: nowrap;
    overflow: hidden;
  }
  .pos {
    font-variant-numeric: tabular-nums;
    color: var(--fg);
    font-weight: 500;
  }
  .tag {
    padding: 0 8px;
    line-height: 20px;
    border-radius: var(--r-pill);
    background: var(--raised);
    border: 1px solid var(--line);
    color: var(--fg-2);
  }
  .flagtxt {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 22px;
    padding: 0 9px 0 7px;
    border-radius: var(--r-pill);
    font-weight: 600;
  }
  .flagtxt.pick {
    color: var(--pick);
    background: var(--pick-bg);
  }
  .flagtxt.reject {
    color: var(--reject);
    background: var(--reject-bg);
  }
  .stars {
    color: var(--star);
    letter-spacing: 1.5px;
  }
  .stars .dim {
    color: var(--line-strong);
  }
  .spacer {
    flex: 1;
  }
  .auto {
    color: var(--muted);
    display: flex;
    gap: 7px;
    align-items: center;
    cursor: pointer;
  }
  .auto:hover {
    color: var(--fg);
  }
</style>
