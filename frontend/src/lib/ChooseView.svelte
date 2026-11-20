<script lang="ts">
  import { api, faceTag, faceUrl, fmtTime, issueLabel, personLabel, type Code, type Frame, type FrameFace, type Frames, type Shot } from "./api";
  import { app } from "./state.svelte";
  import Icon from "./Icon.svelte";

  /** one tile on the right: a frame of the moment, or a similar photo of the event */
  type Opt = { id: number; shot: Shot; frame?: Frame; more?: { same_stack: boolean }; earlier?: boolean };
  type Section = { key: string; title: string; hint: string; items: Opt[] };

  let data = $state.raw<Frames | null>(null);
  let loadErr = $state<string | null>(null);
  /** the option shown next to yours on the left */
  let compare = $state<number | null>(null);
  /** keyboard focus among the options */
  let focus = $state(0);
  let showMore = $state(false);
  /** synced magnifier over both photos: the spot under the mouse, as a fraction of the photo box */
  let zoom = $state<{ x: number; y: number } | null>(null);
  let finished = $state(false);
  /** the list of other frames put away, so your photo gets the whole width (remembered) */
  let panelHidden = $state(readHidden());
  function readHidden(): boolean {
    try {
      return localStorage.getItem("cullmate.chooseHidePanel") === "1";
    } catch {
      return false;
    }
  }
  function setPanel(hidden: boolean) {
    panelHidden = hidden;
    try {
      localStorage.setItem("cullmate.chooseHidePanel", hidden ? "1" : "0");
    } catch {
      /* storage unavailable: the choice just is not remembered */
    }
  }
  let rightEl: HTMLElement | undefined = $state();
  let addedIds = $state.raw(new Set<number>());
  let removedIds = $state.raw(new Set<number>());
  let keptIds = $state.raw(new Set<number>());

  const ch = $derived(app.choose);
  const sel = $derived(app.activeSel);
  const anchorId = $derived(ch ? ch.ids[ch.i] : null);
  const anchor = $derived(anchorId != null ? app.shotById.get(anchorId) : undefined);
  const anchorIn = $derived(anchorId != null && app.inSel.has(anchorId));
  const anchorLocked = $derived(anchorId != null && app.lockedSel.has(anchorId));
  const earlierId = $derived(ch && anchorId != null ? ch.was[anchorId] : undefined);
  /** frames of the photo on the left (null while the next photo loads) */
  const cur = $derived(data && data.shot_id === anchorId ? data : null);

  // Fetch the frames whenever the photo on the left changes, and after every change to the selection.
  $effect(() => {
    const id = anchorId;
    const s = sel;
    if (id == null || !s) return;
    let cancelled = false;
    loadErr = null;
    api.frames(s.id, id)
      .then((d) => { if (!cancelled) data = d; })
      .catch((e) => { if (!cancelled) loadErr = (e as Error).message; });
    return () => { cancelled = true; };
  });

  const sections = $derived.by((): Section[] => {
    const d = cur;
    if (!d) return [];
    const opt = (f: Frame): Opt | null => {
      const shot = app.shotById.get(f.shot_id);
      return shot ? { id: f.shot_id, shot, frame: f } : null;
    };
    const pick = (fn: (f: Frame) => boolean) =>
      d.frames.filter((f) => f.shot_id !== earlierId && fn(f)).map(opt).filter((o): o is Opt => o !== null);
    const out: Section[] = [];
    const earlier = earlierId != null ? d.frames.find((f) => f.shot_id === earlierId) : undefined;
    const eo = earlier ? opt(earlier) : null;
    if (eo) out.push({ key: "earlier", title: "Your earlier pick", hint: "Use it instead to swap back", items: [{ ...eo, earlier: true }] });
    out.push(
      { key: "better", title: "Better frames", hint: "Same people, no closed eyes or blur, and better than yours", items: pick((f) => f.group === "better") },
      { key: "close", title: "About as good", hint: "Clean frames of the same moment, close to yours", items: pick((f) => f.group === "close") },
      { key: "insel", title: "Also in your selection", hint: "Frames of this moment you already have", items: pick((f) => f.group === "insel") },
      { key: "other", title: "Other frames of this moment", hint: "Not suggested: the reason is under each one", items: pick((f) => f.group === "other") },
    );
    if (showMore || !d.frames.length) {
      const items = d.more
        .map((m) => ({ m, shot: app.shotById.get(m.shot_id) }))
        .filter((x): x is { m: (typeof d.more)[number]; shot: Shot } => !!x.shot)
        .map(({ m, shot }) => ({ id: m.shot_id, shot, more: { same_stack: m.same_stack } }));
      out.push({ key: "more", title: "More from this event", hint: "Similar people or scene, not the same moment", items });
    }
    return out.filter((s) => s.items.length);
  });

  const flat = $derived(sections.flatMap((s) => s.items));
  const cmpOpt = $derived(compare != null ? flat.find((o) => o.id === compare) : undefined);
  const nFrames = $derived(cur ? cur.frames.length : 0);
  const nBetter = $derived(cur ? cur.frames.filter((f) => f.group === "better").length : 0);

  const summary = $derived({
    swapped: ch ? Object.keys(ch.was).length : 0,
    added: [...addedIds].filter((id) => app.inSel.has(id)).length,
    removed: [...removedIds].filter((id) => !app.inSel.has(id)).length,
    kept: [...keptIds].filter((id) => sel?.upgrade_skipped.includes(id)).length,
  });

  // keep the keyboard focus inside the list and on screen
  $effect(() => {
    if (focus >= flat.length) focus = Math.max(0, flat.length - 1);
  });

  /** "eyes closed (Priya), face out of focus" */
  function consText(codes: Code[]): string {
    const by = new Map<string, string[]>();
    for (const [code, pid] of codes) {
      const who = pid != null ? personLabel(app.personById.get(pid)) : "";
      const list = by.get(code) ?? [];
      if (who && !list.includes(who)) list.push(who);
      by.set(code, list);
    }
    if (by.has("allsoft") || by.has("blurry")) by.delete("soft");
    if (by.has("soft") || by.has("allsoft") || by.has("blurry")) by.delete("softer");
    return [...by].map(([code, who]) => issueLabel(code, who.join(", ") || undefined)).join(", ");
  }

  /** an option's faces lined up under the people of your photo (unknown faces in order) */
  function aligned(mine: FrameFace[], theirs: FrameFace[]): (FrameFace | null)[] {
    const used = new Set<number>();
    return mine.map((m) => {
      const f = theirs.find((t) => !used.has(t.face_id) && (m.person_id != null ? t.person_id === m.person_id : t.person_id == null));
      if (f) used.add(f.face_id);
      return f ?? null;
    });
  }

  function who(f: FrameFace): string {
    return f.person_id != null ? personLabel(app.personById.get(f.person_id)) : "Someone";
  }

  function nameOf(id: number): string {
    return app.shotById.get(id)?.name ?? "the frame";
  }

  // -- actions (every one is undoable with Ctrl+Z or the Undo button in the toast) ------------

  async function useInstead(id: number) {
    if (!ch || anchorId == null) return;
    if (!anchorIn) return addToo(id);
    const i = ch.i, from = anchorId, before = { ...ch.was };
    const ok = await app.swap(from, id, `Swapped in ${nameOf(id)}`, () => app.replaceChooseId(i, id, from, before));
    if (!ok) return;
    app.replaceChooseId(i, from, id);
    compare = null;
    zoom = null;
    focus = 0;
  }

  async function addToo(id: number) {
    if (await app.addToSel([id])) addedIds = new Set(addedIds).add(id);
  }

  async function removeOpt(id: number) {
    if (compare === id) compare = null;
    if (await app.removeFromSel([id])) removedIds = new Set(removedIds).add(id);
  }

  async function removeAnchor() {
    if (anchorId == null) return;
    const id = anchorId;
    if (await app.removeFromSel([id])) removedIds = new Set(removedIds).add(id);
  }

  async function putBack() {
    if (anchorId != null) await app.addToSel([anchorId]);
  }

  async function keep() {
    if (anchorId == null) return;
    const id = anchorId;
    await app.keepMine(id);
    keptIds = new Set(keptIds).add(id);
  }

  function toggleCompare(id: number) {
    compare = compare === id ? null : id;
    const i = flat.findIndex((o) => o.id === id);
    if (i >= 0) focus = i;
  }

  function go(delta: number) {
    if (!ch) return;
    const i = ch.i + delta;
    if (i < 0) return;
    if (i >= ch.ids.length) {
      finished = true;
      return;
    }
    app.choose = { ...ch, i };
    compare = null;
    zoom = null;
    focus = 0;
    showMore = false;
    finished = false;
    rightEl?.scrollTo({ top: 0 });
  }

  function moveFocus(d: number) {
    if (!flat.length) return;
    focus = Math.max(0, Math.min(flat.length - 1, focus + d));
    const o = flat[focus];
    if (o) document.getElementById(`opt-${o.id}`)?.scrollIntoView({ block: "nearest" });
  }

  function backToSelection(exportToo = false) {
    app.closeChooser();
    app.reviewSel = false;
    app.loupe = false;
    app.mode = "selections";
    if (exportToo) app.wantExport = true;
  }

  function zoomAt(e: MouseEvent) {
    const r = (e.currentTarget as HTMLElement).getBoundingClientRect();
    return { x: Math.min(1, Math.max(0, (e.clientX - r.left) / r.width)), y: Math.min(1, Math.max(0, (e.clientY - r.top) / r.height)) };
  }

  function toggleZoom(e: MouseEvent) {
    zoom = zoom ? null : zoomAt(e);
  }

  function onKey(e: KeyboardEvent) {
    if (app.modalOpen || !ch) return;
    const t = e.target as HTMLElement | null;
    if (t instanceof HTMLInputElement || t instanceof HTMLTextAreaElement) return;
    const k = e.key;
    if ((e.ctrlKey || e.metaKey) && k.toLowerCase() === "z") {
      e.preventDefault();
      void app.undo();
      return;
    }
    if (e.ctrlKey || e.metaKey || e.altKey) return;
    const o = flat[focus];
    switch (k) {
      case "ArrowRight": go(1); break;
      case "ArrowLeft": go(-1); break;
      // option keys bring the list back first: nothing is swapped or added while you cannot see what
      case "ArrowDown": if (panelHidden) setPanel(false); else moveFocus(1); break;
      case "ArrowUp": if (panelHidden) setPanel(false); else moveFocus(-1); break;
      case " ": if (o) toggleCompare(o.id); break;
      case "Enter":
        if (panelHidden && compare !== o?.id) setPanel(false);
        else if (o && !app.inSel.has(o.id)) void useInstead(o.id);
        break;
      case "a": case "A":
        if (panelHidden && compare !== o?.id) setPanel(false);
        else if (o && !app.inSel.has(o.id)) void addToo(o.id);
        break;
      case "h": case "H": setPanel(!panelHidden); break;
      case "Delete": case "Backspace":
        if (o && compare === o.id && app.inSel.has(o.id)) void removeOpt(o.id);
        else if (anchorIn) void removeAnchor();
        break;
      case "k": case "K": if (anchorIn) void (cur?.skipped ? app.keepMine(anchorId!, false) : keep()); break;
      case "l": case "L": if (anchorIn && anchorId != null) void app.setLock([anchorId], !anchorLocked); break;
      case "m": case "M": if (cur?.frames.length) showMore = !showMore; break;
      case "r": case "R": if (anchor) app.openRetouch(anchor); break;
      case "Escape":
        if (zoom) zoom = null;
        else if (compare != null) compare = null;
        else if (finished) finished = false;
        else app.closeChooser();
        break;
      default: return;
    }
    e.preventDefault();
    e.stopPropagation();
  }
</script>

<svelte:window onkeydown={onKey} />

{#snippet faceRow(mine: FrameFace[], faces: (FrameFace | null)[], big: boolean)}
  <div class="frow" class:big>
    {#each faces as f, k (k)}
      {#if f}
        <figure class="fc" class:bad={f.issues.length > 0} title={`${who(f)}: ${f.issues.length ? f.issues.map(faceTag).join(", ") : "looks fine"}`}>
          <img src={faceUrl(f.face_id, big)} alt="" />
          {#if big}<figcaption>{f.issues.length ? f.issues.map(faceTag).join(", ") : "fine"}</figcaption>{/if}
        </figure>
      {:else}
        <figure class="fc none" title={`${mine[k] ? who(mine[k]) : "This person"} is not in this frame`}><span>?</span></figure>
      {/if}
    {/each}
  </div>
{/snippet}

{#snippet photo(s: Shot, label: string, inside: boolean, labelled: boolean)}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="ph" class:zoomed={zoom} onclick={toggleZoom} onmousemove={(e) => { if (zoom) zoom = zoomAt(e); }}
    title={zoom ? "Click to zoom out" : "Click to zoom in (both photos zoom together)"}>
    <img src={app.previewOf(s)} alt={label} draggable="false"
      style={zoom ? `transform-origin:${zoom.x * 100}% ${zoom.y * 100}%;transform:scale(3)` : ""} />
    {#if labelled}<span class="phl" class:in={inside}>{#if inside}<Icon name="check" size={12} stroke={3} />{/if}{label}</span>{/if}
    {#if app.showsEdit(s)}<span class="phr">retouched</span>{/if}
  </div>
{/snippet}

{#if ch && sel}
  <div class="choose" role="dialog" aria-label="Choose the frame">
    <header class="chead">
      <button class="ghost" onclick={() => app.closeChooser()} title="Back (Esc)"><Icon name="back" /> Back</button>
      <div class="ttl">
        <b>Choose the frame</b>
        <span class="muted">{ch.queue === "upgrades" ? "photos with a better frame" : `photos of "${sel.name}"`}</span>
      </div>
      <div class="nav">
        <button class="ghost" onclick={() => go(-1)} disabled={ch.i === 0} title="Previous photo (Left arrow)"><Icon name="left" size={13} stroke={2.2} /> Previous</button>
        <span class="pos">{ch.i + 1} of {ch.ids.length}</span>
        <button class="primary" onclick={() => go(1)} title="Next photo (Right arrow)">{ch.i + 1 === ch.ids.length ? "Finish" : "Next"} <Icon name="right" size={13} stroke={2.4} /></button>
      </div>
      <div class="prog" aria-hidden="true"><div class="fill" style="width:{((ch.i + 1) / ch.ids.length) * 100}%"></div></div>
      {#if ch.queue === "upgrades"}
        <span class="left" class:done={!sel.upgrades.length}>
          {sel.upgrades.length ? `${sel.upgrades.length} still have a better frame` : "All better frames handled"}
        </span>
      {/if}
      <span class="grow"></span>
      <span class="selpill" title="Photos in this selection"><span class="dot"><Icon name="check" size={11} stroke={3} /></span>{sel.name} <b>{sel.items.length}</b></span>
    </header>

    <div class="body" class:wide={panelHidden}>
      <section class="leftpane">
        {#if anchor}
          <div class="lhead">
            {#if anchorIn}
              <span class="inbadge"><Icon name="check" size={12} stroke={3} /> In your selection</span>
              {#if anchorLocked}<span class="tag"><Icon name="lock" size={11} stroke={2.2} /> locked</span>{/if}
            {:else}
              <span class="outbadge">Not in your selection</span>
            {/if}
            <span class="fname" title={anchor.name}>{anchor.name}</span>
            <span class="muted">{fmtTime(anchor.te ?? anchor.t)}</span>
            {#if earlierId != null}
              <span class="swapped">swapped in for {nameOf(earlierId)}
                <button class="link" onclick={() => useInstead(earlierId)} title="Put your earlier pick back">Swap back</button></span>
            {/if}
            <span class="grow"></span>
            {#if app.edits.has(anchor.id)}
              <button class="ghost sm edt" onclick={() => app.toggleEdited()}
                title="Your photo has a retouched copy, saved next to the original in its retouched folder">
                {app.showEdited ? "Showing retouched · show original" : "Showing original · show retouched"}
              </button>
            {/if}
            {#if cur?.skipped}
              <span class="muted">You kept this one</span>
              <button class="ghost sm" onclick={() => anchorId != null && app.keepMine(anchorId, false)}>Suggest again</button>
            {/if}
          </div>

          <div class="stage" class:split={!!cmpOpt}>
            <div class="pane">
              {@render photo(anchor, anchorIn ? "Yours, in selection" : "Yours, not in selection", anchorIn, !!cmpOpt)}
              {#if cur}
                <div class="pinfo">
                  {#if cur.issues.length}<span class="bad">{consText(cur.issues)}</span>{:else}<span class="muted">No problems found</span>{/if}
                </div>
                {#if cur.faces.length}{@render faceRow(cur.faces, cur.faces, true)}{/if}
              {/if}
            </div>
            {#if cmpOpt}
              {@const inside = app.inSel.has(cmpOpt.id)}
              <div class="pane cmp">
                {@render photo(cmpOpt.shot, inside ? "In selection" : cmpOpt.earlier ? "Your earlier pick" : "Option, not in selection", inside, true)}
                <div class="pinfo">
                  {#if cmpOpt.frame?.why.length && cmpOpt.frame.group !== "other"}<span class="good">{cmpOpt.frame.why.join(", ")}</span>{/if}
                  {#if cmpOpt.frame?.cons.length}<span class="bad">{consText(cmpOpt.frame.cons)}</span>{/if}
                  {#if cmpOpt.more}<span class="muted">{cmpOpt.more.same_stack ? "same burst" : "similar photo of this event"}</span>{/if}
                  <span class="grow"></span>
                  {#if inside}
                    <button class="ghost sm" onclick={() => removeOpt(cmpOpt.id)}>Remove from selection</button>
                  {:else}
                    {#if anchorIn}<button class="primary sm" onclick={() => useInstead(cmpOpt.id)} title="Swap it in for yours (Enter)">Use instead</button>{/if}
                    <button class="ghost sm" onclick={() => addToo(cmpOpt.id)} title="Keep yours and add this one too (A)"><Icon name="plus" size={12} stroke={2.4} /> {anchorIn ? "Add too" : "Add"}</button>
                  {/if}
                  <button class="ghost sm" onclick={() => app.openRetouch(cmpOpt.shot)} disabled={!cmpOpt.shot.jpeg && !cmpOpt.shot.raw}
                    title="Retouch this frame (saves a copy next to its original)">Retouch</button>
                  <button class="quiet sm" onclick={() => (compare = null)} title="Stop comparing (Esc)" aria-label="Stop comparing"><Icon name="x" size={13} /></button>
                </div>
                {#if cur?.faces.length && cmpOpt.frame}{@render faceRow(cur.faces, aligned(cur.faces, cmpOpt.frame.faces), true)}{/if}
              </div>
            {/if}
          </div>

          <div class="lacts">
            {#if anchorIn}
              <button class="ghost" onclick={removeAnchor} title="Take this photo out of the selection (Delete)">Remove from selection</button>
              <button class="ghost" onclick={() => anchorId != null && app.setLock([anchorId], !anchorLocked)}
                title="Locked photos stay on every re-draft (L)"><Icon name="lock" size={13} /> {anchorLocked ? "Unlock" : "Lock"} <kbd>L</kbd></button>
              <button class="ghost" onclick={() => anchor && app.openRetouch(anchor)} disabled={!anchor.jpeg && !anchor.raw}
                title={anchor.jpeg ? "Fix blemishes or smooth skin (R). Saves a copy with the same name in a retouched folder next to the original" : anchor.raw ? "Fix blemishes or smooth skin on this RAW photo (R). Saves a JPEG with the same name in a retouched folder next to the RAW" : "Only JPEG and RAW photos can be retouched"}>
                {app.edits.has(anchor.id) ? "Edit retouch" : "Retouch"} <kbd>R</kbd>
              </button>
              {#if nFrames && !cur?.skipped}
                <button class="ghost" onclick={keep} title="Keep yours and stop suggesting other frames for it (K)">Keep mine, stop suggesting <kbd>K</kbd></button>
              {/if}
            {:else}
              <button class="primary" onclick={putBack}>Put it back in the selection</button>
            {/if}
            <span class="grow"></span>
            <span class="muted">{cmpOpt ? "Click a photo to zoom both" : panelHidden ? "Other frames are hidden: press H to show them" : "Click an option on the right to compare it here"}</span>
          </div>
        {/if}
      </section>

      {#if panelHidden}
        <button class="rail" onclick={() => setPanel(false)} title="Show the other frames (H)" aria-label="Show the other frames">
          <Icon name="left" size={14} stroke={2.2} />
          <span class="rtxt">
            {cur ? (nFrames ? `${nFrames} other frame${nFrames === 1 ? "" : "s"}` : "No other frames") : "Other frames"}
            {#if cur && nBetter}<span class="good">&middot; {nBetter} better</span>{/if}
          </span>
          <kbd>H</kbd>
        </button>
      {:else}
      <aside class="rightpane" bind:this={rightEl}>
        {#if loadErr}
          <p class="bad">Could not load the other frames: {loadErr}</p>
        {:else if !cur}
          <div class="blank"><span class="spinner"></span><p>Loading frames</p></div>
        {:else}
          <div class="rhead">
            <b>{nFrames ? `${nFrames} other frame${nFrames === 1 ? "" : "s"} of this moment` : "No other frames of this moment"}</b>
            {#if nBetter}<span class="good">{nBetter} better</span>{/if}
            <span class="grow"></span>
            <button class="quiet sm" onclick={() => setPanel(true)} title="Put this list away so your photo gets the full width (H)">
              Hide <kbd>H</kbd> <Icon name="right" size={13} stroke={2.2} />
            </button>
          </div>
          {#each sections as sec (sec.key)}
            <h4>{sec.title} <span class="n">{sec.items.length}</span></h4>
            <p class="hint">{sec.hint}</p>
            <div class="ogrid">
              {#each sec.items as o (o.id)}
                {@const inside = app.inSel.has(o.id)}
                {@const fi = flat.indexOf(o)}
                <div class="opt" id={`opt-${o.id}`} class:insel={inside} class:cmp={compare === o.id} class:kf={fi === focus}>
                  <button class="oimg" onclick={() => toggleCompare(o.id)} title={compare === o.id ? "Stop comparing (Space)" : "Compare with yours (Space)"}>
                    <img src={app.thumbOf(o.shot)} alt="" loading="lazy" draggable="false" />
                    {#if app.edits.has(o.id)}<span class="rb">{app.showEdited ? "retouched" : "has retouch"}</span>{/if}
                    {#if inside}<span class="inb"><Icon name="check" size={11} stroke={3} /> In selection</span>{:else if o.earlier}<span class="eb">your earlier pick</span>{/if}
                    {#if compare === o.id}<span class="cb">comparing</span>{/if}
                  </button>
                  <div class="ometa">
                    <span class="oname" title={o.shot.name}>{o.shot.name}</span>
                    {#if o.frame?.why.length && o.frame.group !== "other"}<span class="good">{o.frame.why.join(", ")}</span>{/if}
                    {#if o.frame?.cons.length}<span class="bad">{consText(o.frame.cons)}</span>{/if}
                    {#if o.more}<span class="muted">{o.more.same_stack ? "same burst" : "similar photo"}</span>{/if}
                  </div>
                  {#if o.frame?.faces.length && cur.faces.length}
                    {@render faceRow(cur.faces, aligned(cur.faces, o.frame.faces), false)}
                  {/if}
                  <div class="oacts">
                    {#if inside}
                      <button class="ghost sm" onclick={() => removeOpt(o.id)} title="Take it out of the selection">Remove</button>
                    {:else}
                      {#if anchorIn}
                        <button class="sm" class:primary={o.earlier || o.frame?.group === "better" || o.frame?.group === "close"} class:ghost={!(o.earlier || o.frame?.group === "better" || o.frame?.group === "close")}
                          onclick={() => useInstead(o.id)} title="Swap it in for yours (Enter)">Use instead</button>
                      {/if}
                      <button class="ghost sm" onclick={() => addToo(o.id)} title="Keep yours and add this one too (A)"><Icon name="plus" size={12} stroke={2.4} /> {anchorIn ? "Add too" : "Add"}</button>
                    {/if}
                  </div>
                </div>
              {/each}
            </div>
          {/each}
          {#if cur.frames.length && cur.more.length}
            <button class="ghost more" onclick={() => (showMore = !showMore)}>
              {showMore ? "Hide" : "Show"} {cur.more.length} similar photos from this event <kbd>M</kbd>
            </button>
          {/if}
        {/if}
      </aside>
      {/if}
    </div>

    <footer class="cfoot">
      <span><kbd>&larr;</kbd><kbd>&rarr;</kbd> photo</span>
      <span><kbd>&uarr;</kbd><kbd>&darr;</kbd> option</span>
      <span><kbd>Space</kbd> compare</span>
      <span><kbd>Enter</kbd> use instead</span>
      <span><kbd>A</kbd> add too</span>
      <span><kbd>K</kbd> keep mine</span>
      <span><kbd>L</kbd> lock</span>
      <span><kbd>H</kbd> {panelHidden ? "show" : "hide"} other frames</span>
      <span><kbd>R</kbd> retouch</span>
      <span><kbd>Delete</kbd> remove</span>
      <span><kbd>Ctrl+Z</kbd> undo</span>
      <span><kbd>Esc</kbd> back</span>
    </footer>

    {#if finished}
      <div class="scrim done">
        <div class="dialog dcard">
          <span class="okdot"><Icon name="check" size={18} stroke={2.6} /></span>
          <h2>{ch.queue === "upgrades" ? "Better frames reviewed" : "That was the last photo"}</h2>
          <p>
            <b>{summary.swapped}</b> swapped &middot; <b>{summary.added}</b> added &middot; <b>{summary.removed}</b> removed
            &middot; <b>{summary.kept}</b> kept as yours
          </p>
          <p class="muted">"{sel.name}" now has {sel.items.length} photos.
            {#if sel.upgrades.length}{sel.upgrades.length} still have a better frame.{/if}</p>
          <div class="dacts">
            <button class="primary" onclick={() => backToSelection()}>Back to the selection</button>
            <button class="ghost" onclick={() => backToSelection(true)}><Icon name="export" /> Export</button>
            <button class="quiet" onclick={() => { finished = false; if (ch) app.choose = { ...ch, i: 0 }; }}>Go through again</button>
          </div>
        </div>
      </div>
    {/if}
  </div>
{/if}

<style>
  .choose {
    position: fixed;
    inset: 0;
    z-index: 30;
    background: var(--loupe-bg);
    display: grid;
    grid-template-rows: auto minmax(0, 1fr) auto;
    font-size: 13px;
  }
  .chead {
    display: flex;
    align-items: center;
    gap: 14px;
    min-height: 50px;
    padding: 8px 14px;
    background: var(--panel);
    border-bottom: 1px solid var(--line);
    flex-wrap: wrap;
  }
  .ttl {
    display: flex;
    flex-direction: column;
    line-height: 1.25;
  }
  .ttl b {
    font-size: 14px;
    font-weight: 600;
  }
  .ttl .muted {
    font-size: 12px;
  }
  .nav {
    display: flex;
    align-items: center;
    gap: 8px;
    margin-left: 10px;
  }
  .pos {
    font-variant-numeric: tabular-nums;
    font-weight: 500;
    min-width: 64px;
    text-align: center;
  }
  .prog {
    width: 140px;
    height: 4px;
    border-radius: 2px;
    background: var(--raised);
    overflow: hidden;
  }
  .fill {
    height: 100%;
    border-radius: 2px;
    background: var(--accent);
    transition: width 240ms var(--ease);
  }
  .left {
    color: var(--good);
    font-size: 12px;
  }
  .left.done {
    font-weight: 600;
  }
  .grow {
    flex: 1;
  }
  .selpill {
    display: inline-flex;
    align-items: center;
    gap: 7px;
    height: var(--ctl-h);
    border: 1px solid color-mix(in srgb, var(--insel) 60%, transparent);
    background: var(--insel-bg);
    border-radius: var(--r-pill);
    padding: 0 11px 0 5px;
    font-weight: 500;
    white-space: nowrap;
  }
  .selpill .dot {
    width: 18px;
    height: 18px;
    border-radius: 50%;
    background: var(--insel);
    color: var(--on-insel);
    display: grid;
    place-items: center;
  }
  .selpill b {
    color: var(--insel);
    font-variant-numeric: tabular-nums;
  }
  .body {
    display: grid;
    grid-template-columns: minmax(0, 1fr) minmax(400px, 42%);
    min-height: 0;
  }
  .body.wide {
    grid-template-columns: minmax(0, 1fr) auto;
  }
  /* the list of other frames, put away: a slim strip that brings it back */
  .rail {
    display: flex;
    flex-direction: column;
    align-items: center;
    gap: 12px;
    width: 38px;
    padding: 14px 0;
    background: var(--panel);
    border: 0;
    border-left: 1px solid var(--line);
    color: var(--fg-2);
    font: inherit;
    font-size: 12px;
    font-weight: 500;
    cursor: pointer;
    transition:
      background var(--fast) var(--ease),
      color var(--fast) var(--ease);
  }
  .rail:hover {
    background: var(--hover);
    color: var(--fg);
  }
  .rtxt {
    writing-mode: vertical-rl;
    white-space: nowrap;
  }
  .leftpane {
    display: grid;
    grid-template-rows: auto minmax(0, 1fr) auto;
    min-height: 0;
    min-width: 0;
    padding: 12px 14px;
    gap: 10px;
  }
  .lhead {
    display: flex;
    align-items: center;
    gap: 10px;
    flex-wrap: wrap;
    min-width: 0;
    min-height: 26px;
  }
  .fname {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .inbadge,
  .outbadge {
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 24px;
    border-radius: var(--r-pill);
    padding: 0 11px 0 9px;
    font-weight: 600;
    font-size: 12px;
    white-space: nowrap;
  }
  .inbadge {
    background: var(--insel);
    color: var(--on-insel);
  }
  .outbadge {
    border: 1px dashed var(--line-strong);
    color: var(--muted);
    padding: 0 11px;
  }
  .tag {
    display: inline-flex;
    align-items: center;
    gap: 4px;
    height: 22px;
    border: 1px solid var(--line);
    border-radius: var(--r-pill);
    padding: 0 9px;
    color: var(--muted);
    font-size: 12px;
  }
  .swapped {
    color: var(--good);
  }
  .stage {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 10px;
    min-height: 0;
  }
  .stage.split {
    grid-template-columns: minmax(0, 1fr) minmax(0, 1fr);
  }
  .pane {
    display: grid;
    grid-template-rows: minmax(0, 1fr) auto auto;
    gap: 8px;
    min-height: 0;
    min-width: 0;
  }
  .ph {
    position: relative;
    overflow: hidden;
    min-height: 0;
    background: #000;
    border-radius: var(--r-md);
    cursor: zoom-in;
  }
  .ph.zoomed {
    cursor: zoom-out;
  }
  .ph img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
    user-select: none;
  }
  .phl {
    position: absolute;
    top: 10px;
    left: 10px;
    display: inline-flex;
    align-items: center;
    gap: 5px;
    height: 22px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: #ddd;
    border-radius: var(--r-pill);
    padding: 0 10px;
    font-size: 12px;
    font-weight: 500;
    pointer-events: none;
  }
  .phl.in {
    background: var(--insel);
    color: var(--on-insel);
    font-weight: 600;
    padding-left: 8px;
  }
  .phr,
  .rb {
    position: absolute;
    right: 10px;
    bottom: 10px;
    background: var(--on-photo);
    backdrop-filter: blur(6px);
    color: var(--edit);
    border-radius: var(--r-pill);
    padding: 0 8px;
    line-height: 19px;
    font-size: 11px;
    font-weight: 500;
    pointer-events: none;
  }
  .rb {
    right: 5px;
    bottom: 5px;
  }
  .edt {
    border-color: color-mix(in srgb, var(--edit) 50%, transparent);
    color: var(--edit);
  }
  .pane.cmp .ph {
    outline: 2px solid var(--accent);
    outline-offset: -2px;
  }
  .pinfo {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
    min-height: 26px;
  }
  .good {
    color: var(--good);
  }
  .bad {
    color: var(--warn);
  }
  .muted {
    color: var(--muted);
  }
  .frow {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .fc {
    margin: 0;
    display: grid;
    justify-items: center;
    gap: 3px;
  }
  .fc img {
    width: 34px;
    height: 34px;
    border-radius: 50%;
    object-fit: cover;
    border: 2px solid var(--good);
  }
  .fc.bad img {
    border-color: var(--warn);
  }
  .fc.none span {
    width: 34px;
    height: 34px;
    border-radius: 50%;
    border: 2px dashed var(--line-strong);
    color: var(--muted);
    display: grid;
    place-items: center;
  }
  .frow.big .fc img,
  .frow.big .fc.none span {
    width: 76px;
    height: 76px;
    border-radius: var(--r-md);
  }
  .fc figcaption {
    font-size: 11px;
    font-weight: 500;
    color: var(--good);
  }
  .fc.bad figcaption {
    color: var(--warn);
  }
  .lacts {
    display: flex;
    align-items: center;
    gap: 8px;
    flex-wrap: wrap;
  }
  .rightpane {
    border-left: 1px solid var(--line);
    background: var(--panel);
    overflow-y: auto;
    padding: 14px 16px 28px;
    min-height: 0;
  }
  .rhead {
    display: flex;
    gap: 10px;
    align-items: center;
    margin-bottom: 4px;
    font-size: 14px;
  }
  .rhead b {
    font-weight: 600;
  }
  .rhead .good {
    font-size: 12px;
    font-weight: 500;
  }
  h4 {
    display: flex;
    align-items: center;
    gap: 8px;
    margin: 18px 0 0;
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
  .hint {
    margin: 3px 0 10px;
    font-size: 12px;
    color: var(--muted);
  }
  .ogrid {
    display: grid;
    grid-template-columns: repeat(auto-fill, minmax(160px, 1fr));
    gap: 10px;
  }
  .opt {
    display: grid;
    gap: 6px;
    align-content: start;
    background: var(--raised);
    border: 1.5px solid var(--line);
    border-radius: var(--r-md);
    padding: 6px;
    transition: border-color var(--fast) var(--ease);
  }
  .opt:hover {
    border-color: var(--line-strong);
  }
  .opt.insel {
    border-color: var(--insel);
    background: var(--insel-bg);
  }
  .opt.kf {
    box-shadow: 0 0 0 2px var(--fg);
  }
  .opt.cmp {
    border-color: var(--accent);
  }
  .oimg {
    position: relative;
    padding: 0;
    border: 0;
    background: var(--loupe-bg);
    border-radius: var(--r-xs);
    overflow: hidden;
    aspect-ratio: 4 / 3;
    cursor: pointer;
  }
  .oimg img {
    width: 100%;
    height: 100%;
    object-fit: contain;
    display: block;
  }
  .inb,
  .eb,
  .cb {
    position: absolute;
    left: 5px;
    top: 5px;
    display: inline-flex;
    align-items: center;
    gap: 4px;
    border-radius: var(--r-pill);
    padding: 0 8px;
    line-height: 19px;
    font-size: 11px;
    font-weight: 600;
  }
  .inb {
    background: var(--insel);
    color: var(--on-insel);
    padding-left: 6px;
  }
  .eb {
    background: var(--on-photo);
    color: var(--good);
  }
  .cb {
    left: auto;
    right: 5px;
    background: var(--accent);
    color: var(--on-accent);
  }
  .ometa {
    display: grid;
    gap: 1px;
    font-size: 12px;
    min-width: 0;
    padding: 0 2px;
  }
  .oname {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .oacts {
    display: flex;
    gap: 6px;
    flex-wrap: wrap;
  }
  .more {
    margin-top: 16px;
    width: 100%;
  }
  .cfoot {
    display: flex;
    align-items: center;
    gap: 18px;
    flex-wrap: wrap;
    min-height: 34px;
    padding: 6px 14px;
    background: var(--panel);
    border-top: 1px solid var(--line);
    color: var(--muted);
    font-size: 12px;
  }
  .cfoot span {
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .done {
    position: absolute;
    z-index: 5;
  }
  .dcard {
    padding: 26px 28px 22px;
    display: grid;
    gap: 10px;
    max-width: 520px;
  }
  .dcard h2 {
    font-size: 17px;
  }
  .dcard p {
    margin: 0;
    color: var(--fg-2);
  }
  .dcard p b {
    color: var(--fg);
    font-variant-numeric: tabular-nums;
  }
  .okdot {
    width: 36px;
    height: 36px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    background: var(--pick-bg);
    color: var(--pick);
    margin-bottom: 4px;
  }
  .dacts {
    display: flex;
    gap: 8px;
    flex-wrap: wrap;
    margin-top: 10px;
  }
</style>
