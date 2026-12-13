<script lang="ts">
  import ChooseView from "./lib/ChooseView.svelte";
  import Grid from "./lib/Grid.svelte";
  import Home from "./lib/Home.svelte";
  import Icon from "./lib/Icon.svelte";
  import JobBanner from "./lib/JobBanner.svelte";
  import Loupe from "./lib/Loupe.svelte";
  import PeopleView from "./lib/PeopleView.svelte";
  import RetouchEditor from "./lib/RetouchEditor.svelte";
  import SelectionsView from "./lib/SelectionsView.svelte";
  import Sidebar from "./lib/Sidebar.svelte";
  import TopBar from "./lib/TopBar.svelte";
  import { app } from "./lib/state.svelte";

  app.boot();
  if (location.hash === "#people") app.mode = "people";
  if (location.hash === "#selections") app.mode = "selections";
  // remember which photo the cursor is on, so filter changes can stay on it
  $effect(() => {
    const c = app.current;
    if (c && !app.showing) app.anchorId = c.id;
  });
  $effect(() => {
    const h = app.mode === "grid" ? "" : `#${app.mode}`;
    if (location.hash !== h) history.replaceState(null, "", h || location.pathname);
  });

  /** Every key, grouped by what you are doing. Each row: the keys, then what they do. */
  const SHORTCUTS: { title: string; rows: [string[], string][] }[] = [
    {
      title: "Move around",
      rows: [
        [["Arrows"], "Move (Shift extends selection)"],
        [["Enter", "Space"], "Open or close the large view"],
        [["/"], "Search: a file name (jumps to it) or a scene"],
        [["Ctrl+A"], "Select all shown"],
        [["Esc"], "Back / clear selection"],
      ],
    },
    {
      title: "Cull and rate",
      rows: [
        [["P", "X", "U"], "Pick / reject / clear flag"],
        [["1-5", "0"], "Star rating, 0 clears"],
        [["K"], "Keep: not a reject (dismisses an auto-cull suggestion)"],
        [["B"], "Better frame of a weak photo (B again or Esc goes back)"],
        [["Ctrl+Z"], "Undo the last change (flags, ratings, keeps, adding, removing, swapping)"],
      ],
    },
    {
      title: "Selections",
      rows: [
        [["S"], "Add to / remove from the open selection (also the + / check on each photo)"],
        [["C"], "Choose the frame: a selected photo next to every other frame of its moment (swap, add too, keep yours)"],
        [["L"], "Lock / unlock a selected photo (kept on re-draft). Works in the grid, the large view and Choose the frame"],
        [["Delete"], "Remove from the selection (while reviewing)"],
      ],
    },
    {
      title: "Look closer",
      rows: [
        [["Z", "click"], "Zoom to 100% at that spot (stays put while you flip frames)"],
        [["Drag", "middle-drag"], "Pan while zoomed (middle button also zooms in)"],
        [["I"], "Details panel (camera, files on disk)"],
        [["+", "-"], "Thumbnail size"],
      ],
    },
    {
      title: "People and retouch",
      rows: [
        [["F"], "Show / hide face boxes in the large view"],
        [["N"], "Name the person in this photo (large view)"],
        [["R"], "Retouch this photo: fix blemishes you click, optional face filter, side-by-side before and after"],
      ],
    },
  ];

  /** library folders that cannot be reached right now (an unplugged or unmounted drive) */
  const offlineRoots = $derived(app.catalog?.roots.filter((r) => !r.online).length ?? 0);
  let offlineDismissed = $state(false);

  /** Key hints for the bar under the grid: what the keys do right now, shortest first. */
  const gridHints = $derived.by((): [string, string][] => {
    const c = app.current;
    if (app.cullReview) {
      return [["Enter", "open"], ["K", "keep"], ["X", "reject"], ["B", "better frame"], ["Ctrl+A X", "reject all"], ["Ctrl+Z", "undo"]];
    }
    if (app.reviewSel && app.activeSel) {
      const lk: [string, string] = ["L", c && app.lockedSel.has(c.id) ? "unlock" : "lock"];
      if (c && app.upgradeById.has(c.id)) return [["C", "choose frame"], ["K", "keep mine"], ["Enter", "open"], ["S", "remove"], lk, ["Ctrl+Z", "undo"]];
      return [["Enter", "open"], ["C", "other frames"], ["S", "remove"], lk, ["Ctrl+Z", "undo"]];
    }
    const out: [string, string][] = [["Enter", "open"], ["P", "pick"], ["X", "reject"], ["1-5", "stars"]];
    if (c && c.cv > 0 && !c.ck) out.push(["K", "keep"]);
    if (c && c.cb != null && !app.inSel.has(c.id)) out.push(["B", "better frame"]);
    if (app.activeSel) out.push(c && app.inSel.has(c.id) ? ["S", "remove from selection"] : ["S", "add to selection"]);
    if (c && app.inSel.has(c.id)) out.push(["L", app.lockedSel.has(c.id) ? "unlock" : "lock"], ["C", "other frames"]);
    out.push(["/", "search"], ["Shift+click", "select range"], ["Ctrl+Z", "undo"]);
    return out;
  });

  /** Text fields keep their keys; everything else (buttons, checkboxes, sliders, menus after use) does not. */
  function typing(t: HTMLElement | null): boolean {
    if (!t) return false;
    if (t.isContentEditable || t instanceof HTMLTextAreaElement) return true;
    if (t instanceof HTMLInputElement) return !["checkbox", "radio", "range", "button", "submit", "reset", "color"].includes(t.type);
    return false;
  }

  /** After a click or a menu choice, hand the keyboard back to the photos: otherwise arrows change the
   * menu you just used and Space re-presses the last button. */
  function releaseFocus(e: Event) {
    const t = e.target as HTMLElement | null;
    if (!t || typing(t)) return;
    if (t instanceof HTMLSelectElement || t instanceof HTMLInputElement || t.closest("button")) {
      setTimeout(() => {
        const el = (t.closest("button") as HTMLElement | null) ?? t;
        if (document.activeElement === el) el.blur();
      }, 0);
    }
  }

  const atHome = $derived(!!app.home && !app.home.open);

  function onKey(e: KeyboardEvent) {
    if (atHome || app.modalOpen || app.choose) return;
    const t = e.target as HTMLElement | null;
    if (typing(t)) {
      if (e.key === "Escape") t?.blur();
      return;
    }
    if (t instanceof HTMLSelectElement) {
      // a menu that still has focus: let it handle its own keys only while open-ish keys are used
      if (e.key === "Escape") t.blur();
      return;
    }
    const k = e.key;
    const mod = e.ctrlKey || e.metaKey;
    // the shortcuts dialog closes first, on every screen
    if (app.help && k === "Escape") return void (e.preventDefault(), (app.help = false));
    if (mod && k.toLowerCase() === "z") return void (e.preventDefault(), app.undo());
    if (mod && k.toLowerCase() === "a") return void (e.preventDefault(), app.selectAll());
    if (mod || e.altKey) return;
    if (app.mode !== "grid" && !app.loupe) {
      if (k === "Escape") app.mode = "grid";
      return;
    }
    if ((k === "r" || k === "R") && app.current) {
      e.preventDefault();
      return void app.openRetouch(app.current);
    }
    switch (k) {
      case "ArrowRight": app.move(1, e.shiftKey); break;
      case "ArrowLeft": app.move(-1, e.shiftKey); break;
      case "ArrowDown": if (!app.loupe) app.move(app.cols, e.shiftKey); else app.move(1); break;
      case "ArrowUp": if (!app.loupe) app.move(-app.cols, e.shiftKey); else app.move(-1); break;
      case "PageDown": app.move(app.cols * app.pageRows); break;
      case "PageUp": app.move(-app.cols * app.pageRows); break;
      case "Home": app.setCursor(0); break;
      case "End": app.setCursor(app.view.length - 1); break;
      case "Enter":
      case " ":
        app.loupe = !app.loupe;
        app.zoom = false;
        break;
      case "Escape":
        if (app.help) app.help = false;
        else if (app.zoom) app.zoom = false;
        else if (app.showing) app.backFromShowing();
        else if (app.loupe) app.loupe = false;
        else if (app.selection.size) app.clearSelection();
        else if (app.nameHits) app.leaveNameHits();
        break;
      case "b": case "B": app.toggleBetter(); break;
      case "p": case "P": app.mark({ flag: 1 }); break;
      case "x": case "X": app.mark({ flag: -1 }); break;
      case "u": case "U": app.mark({ flag: 0 }); break;
      case "0": case "1": case "2": case "3": case "4": case "5": app.mark({ rating: Number(k) }); break;
      case "i": case "I": app.info = !app.info; app.persist(); break;
      case "z": case "Z": if (app.loupe) app.zoom = !app.zoom; break;
      case "f": case "F": app.showFaces = !app.showFaces; app.persist(); break;
      case "n": case "N":
        if (!app.current || app.current.kind !== "photo") break;
        if (app.loupe) app.nameRequest++;
        else {
          app.nameOnOpen = true;
          app.loupe = true;
        }
        break;
      case "k": case "K":
        // on a selected photo with a better frame, K keeps yours; otherwise it keeps a weak photo
        if (app.reviewSel && !app.showing && app.current && app.upgradeById.has(app.current.id)) app.keepMine(app.current.id);
        else app.keepCull();
        break;
      case "c": case "C": if (app.current) app.chooseFor(app.current.id); break;
      case "/": document.querySelector<HTMLInputElement>(".search input")?.focus(); break;
      case "s": case "S": app.toggleInSelection(); break;
      case "l": case "L": app.toggleLock(); break;
      case "Delete": case "Backspace":
        if (app.activeSel && app.current && app.inSel.has(app.current.id)) app.toggleInSelection();
        break;
      case "+": case "=": app.cellSize = Math.min(480, app.cellSize + 40); app.persist(); break;
      case "-": case "_": app.cellSize = Math.max(100, app.cellSize - 40); app.persist(); break;
      case "?": app.help = !app.help; break;
      default: return;
    }
    e.preventDefault();
  }
</script>

<svelte:window onkeydown={onKey} onchangecapture={releaseFocus} onclickcapture={releaseFocus} />

{#if app.retouchId != null}
  {#key app.retouchId}<RetouchEditor sid={app.retouchId} />{/key}
{/if}

{#if atHome}
  <Home />
{:else}
<div class="shell">
  <TopBar />
  {#if app.home}<JobBanner />{/if}
  {#if offlineRoots && !offlineDismissed}
    <div class="offline" role="status">
      <Icon name="alert" size={15} />
      <span><b>{offlineRoots === 1 && app.catalog?.roots.length === 1 ? "Your library folder is not connected." : `${offlineRoots} library folder${offlineRoots === 1 ? " is" : "s are"} not connected.`}</b>
        Browsing, picking and selections still work from saved previews. Zoom to 100%, Retouch and Export need the drive: plug it in or mount it, then reload.</span>
      <span class="grow"></span>
      <button class="quiet sm" onclick={() => location.reload()}>Reload</button>
      <button class="quiet sm" onclick={() => (offlineDismissed = true)} aria-label="Dismiss"><Icon name="x" size={13} /></button>
    </div>
  {/if}
  <div class="body" class:nosb={app.mode === "selections" || (app.mode === "grid" && app.reviewSel)}>
    {#if !(app.mode === "selections" || (app.mode === "grid" && app.reviewSel))}<Sidebar />{/if}
    <main>
      {#if app.loading}
        <div class="blank"><span class="spinner"></span><p>Opening catalog</p></div>
      {:else if app.mode === "people"}
        <PeopleView />
      {:else if app.mode === "selections"}
        <SelectionsView />

      {:else}
        <div class="gridwrap">
          <Grid />
          {#if app.current}
            {@const c = app.current}
            <div class="status">
              <span class="fname" title={c.name}>{c.name}</span>
              <span class="loc" title={app.location(c, true)}>{app.location(c)}</span>
              {#if app.selection.size > 1}<span class="muted">{app.selection.size} selected</span>{/if}
              <button class="quiet sm" onclick={() => app.copyPath(c)} title="Copy the full path of every file of this photo"><Icon name="copy" size={13} /> Copy path</button>
              <button class="quiet sm" onclick={() => app.reveal(c)} title="Show this folder in your file manager"><Icon name="folder" size={13} /> Open folder</button>
              <span class="grow"></span>
              <span class="keys" title="Keyboard shortcuts for what you are doing now">
                {#each gridHints as [k, what] (k)}<span class="kh"><kbd>{k}</kbd> {what}</span>{/each}
              </span>
              <button class="quiet sm" onclick={() => (app.help = true)} title="All keyboard shortcuts (?)"><kbd>?</kbd> All keys</button>
              <input class="size" type="range" min="100" max="480" step="20" bind:value={app.cellSize}
                onchange={() => app.persist()} title="Thumbnail size (+ / -)" aria-label="Thumbnail size" />
              <span class="muted pos">{app.cursor + 1} / {app.view.length}</span>
            </div>
          {/if}
        </div>
      {/if}
    </main>
  </div>
</div>

{/if}

{#if app.loupe}<Loupe />{/if}
{#if app.choose}<ChooseView />{/if}

{#if app.help}
  <!-- svelte-ignore a11y_click_events_have_key_events, a11y_no_static_element_interactions -->
  <div class="scrim help" onclick={() => (app.help = false)}>
    <div class="dialog card" role="dialog" tabindex="-1" aria-label="Keyboard shortcuts" onclick={(e) => e.stopPropagation()}>
      <header>
        <h2>Keyboard shortcuts</h2>
        <span class="grow"></span>
        <button class="quiet sm" onclick={() => (app.help = false)} aria-label="Close"><kbd>Esc</kbd> Close</button>
      </header>
      <div class="groups">
        {#each SHORTCUTS as g (g.title)}
          <section>
            <h3>{g.title}</h3>
            <dl>
              {#each g.rows as [keys, what] (what)}
                <dt>{#each keys as k (k)}<kbd>{k}</kbd>{/each}</dt>
                <dd>{what}</dd>
              {/each}
            </dl>
          </section>
        {/each}
      </div>
    </div>
  </div>
{/if}

{#if app.busy}<div class="busy" role="status"><span class="spinner"></span>{app.busy}</div>{/if}

{#if app.error}
  <div class="toast err" role="alert">
    <span class="ticon"><Icon name="alert" size={15} /></span>
    <span class="tmsg">{app.error}</span>
    <button class="quiet sm" onclick={() => (app.error = null)}>Dismiss</button>
  </div>
{:else if app.toast}
  <div class="toast" role="status" aria-live="polite">
    <span class="tmsg">{app.toast}</span>
    {#if app.toastUndo}<button class="ghost sm undo" onclick={() => app.undo()} title="Ctrl+Z">Undo</button>{/if}
  </div>
{/if}

<style>
  .shell {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    grid-template-rows: auto 1fr;
    height: 100vh;
  }
  .shell:has(> .offline),
  .shell:has(> :global(.jobbar)) {
    grid-template-rows: auto auto 1fr;
  }
  .shell:has(> .offline):has(> :global(.jobbar)) {
    grid-template-rows: auto auto auto 1fr;
  }
  .offline {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 6px 8px 6px 14px;
    background: color-mix(in srgb, var(--warn) 12%, var(--bg));
    border-bottom: 1px solid color-mix(in srgb, var(--warn) 35%, transparent);
    color: var(--fg-2);
    font-size: 12.500px;
  }
  .offline :global(.icon) {
    color: var(--warn);
  }
  .offline b {
    color: var(--fg);
    font-weight: 600;
  }
  .offline .grow {
    flex: 1;
  }
  .body {
    display: grid;
    grid-template-columns: 264px 1fr;
    min-height: 0;
  }
  .body.nosb {
    grid-template-columns: minmax(0, 1fr);
  }
  main {
    min-width: 0;
    min-height: 0;
  }
  .gridwrap {
    display: grid;
    grid-template-rows: minmax(0, 1fr) auto;
    height: 100%;
    min-height: 0;
  }
  .status {
    display: flex;
    align-items: center;
    gap: 10px;
    height: 34px;
    padding: 0 12px;
    font-size: 12px;
    background: var(--panel);
    border-top: 1px solid var(--line);
    white-space: nowrap;
    min-width: 0;
  }
  .status .fname {
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
    flex-shrink: 0;
    max-width: 40%;
  }
  .status .loc {
    color: var(--muted);
    overflow: hidden;
    text-overflow: ellipsis;
    direction: rtl;
    text-align: left;
    flex-shrink: 0;
    max-width: 35%;
  }
  .status .muted {
    color: var(--muted);
  }
  .status .pos {
    font-variant-numeric: tabular-nums;
    padding-left: 10px;
    border-left: 1px solid var(--line);
  }
  .status .size {
    width: 96px;
    flex: none;
  }
  .status .grow {
    flex: 1;
    min-width: 8px;
  }
  .keys {
    display: flex;
    gap: 14px;
    overflow: hidden;
    min-width: 0;
    flex-shrink: 1;
    color: var(--muted);
    mask-image: linear-gradient(to left, transparent 0, #000 24px);
  }
  .kh {
    flex-shrink: 0;
    display: inline-flex;
    align-items: center;
    gap: 5px;
  }
  .help .card {
    width: min(880px, 94vw);
    max-height: 88vh;
    display: grid;
    grid-template-rows: auto minmax(0, 1fr);
  }
  .help header {
    display: flex;
    align-items: center;
    padding: 14px 18px;
    border-bottom: 1px solid var(--line);
  }
  .help .grow {
    flex: 1;
  }
  .groups {
    overflow-y: auto;
    padding: 6px 18px 18px;
    columns: 2;
    column-gap: 32px;
  }
  .groups section {
    break-inside: avoid;
    padding-top: 12px;
  }
  .groups h3 {
    margin: 0 0 8px;
    font-size: 11px;
    font-weight: 600;
    letter-spacing: 0.06em;
    text-transform: uppercase;
    color: var(--muted);
  }
  .groups dl {
    display: grid;
    grid-template-columns: 112px 1fr;
    gap: 7px 12px;
    margin: 0;
  }
  .groups dt {
    display: flex;
    gap: 4px;
    flex-wrap: wrap;
    align-content: start;
  }
  .groups dd {
    margin: 0;
    color: var(--fg-2);
  }
  .toast {
    position: fixed;
    bottom: 52px;
    left: 50%;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 10px;
    max-width: min(720px, 90vw);
    background: var(--raised);
    border: 1px solid var(--line-strong);
    box-shadow: var(--shadow-pop);
    padding: 8px 10px 8px 14px;
    border-radius: var(--r-md);
    z-index: 70;
    animation: rise 180ms var(--ease);
  }
  .toast.err {
    border-color: color-mix(in srgb, var(--reject) 60%, transparent);
  }
  .ticon {
    color: var(--reject);
  }
  .toast .undo {
    border-color: var(--accent);
    color: var(--accent);
    font-weight: 600;
  }
  .busy {
    position: fixed;
    top: 10px;
    left: 50%;
    transform: translateX(-50%);
    display: flex;
    align-items: center;
    gap: 8px;
    background: var(--raised);
    border: 1px solid var(--line-strong);
    box-shadow: var(--shadow-pop);
    color: var(--fg);
    padding: 6px 14px 6px 10px;
    border-radius: var(--r-pill);
    font-size: 12px;
    font-weight: 500;
    z-index: 80;
  }
  .busy .spinner {
    color: var(--accent);
  }
  @keyframes rise {
    from {
      opacity: 0;
      transform: translate(-50%, 8px);
    }
  }
</style>
