<script lang="ts">
  import { api, type HomeInfo, type Job } from "./api";
  import Icon from "./Icon.svelte";
  import { Eta, jobFraction, jobText, STAGE } from "./job";
  import { app } from "./state.svelte";

  let home = $state<HomeInfo>(app.home!);
  let job = $state<Job>(app.home!.job);
  let creating = $state(app.home!.libraries.length === 0);
  let name = $state("");
  let roots = $state<string[]>([]);
  let path = $state("");
  let analyze = $state(true);
  /** the action that is waiting for an answer, so its button cannot be pressed twice */
  let busy = $state("");
  let problem = $state("");
  let noDialog = $state(false);
  let stopped = $state(false);
  let eta = $state("");
  const est = new Eta();

  const n = (v: number) => v.toLocaleString("en-US");
  const base = (p: string) => p.split(/[\\/]/).filter(Boolean).pop() ?? "";
  const stageNo = $derived(job.stages?.indexOf(job.stage ?? "") ?? -1);
  const fraction = $derived(jobFraction(job));
  const gb = $derived((home.models_mb / 1000).toFixed(1));

  $effect(() => {
    if (!job.running) return;
    const t = setInterval(async () => {
      const s = await api.job().catch(() => null);
      if (!s) return;
      eta = est.text(s);
      const moved = !s.running || s.stage !== job.stage; // photo counts change between stages
      job = s;
      if (moved) home = await api.home().catch(() => home);
    }, 1000);
    return () => clearInterval(t);
  });

  async function act<T>(what: string, fn: () => Promise<T>): Promise<T | undefined> {
    if (busy) return;
    busy = what;
    problem = "";
    try {
      return await fn();
    } catch (e) {
      problem = e instanceof TypeError ? "cullmate is not running any more. Start it again, then reload this page." : (e as Error).message;
    } finally {
      busy = "";
    }
  }

  async function pick(): Promise<string | null> {
    const r = await act("pick", () => api.pickFolder());
    if (r && !r.supported) noDialog = true;
    return r?.path ?? null;
  }

  function addFolder(p: string | null) {
    const v = (p ?? "").trim().replace(/^"|"$/g, "");
    if (!v) return;
    if (!roots.includes(v)) roots = [...roots, v];
    if (!name.trim()) name = base(v);
  }

  async function create() {
    addFolder(path);
    path = "";
    if (!roots.length) return void (problem = "Choose at least one folder with photos.");
    await act("create", async () => {
      const lib = await api.createLibrary(name, roots);
      job = await api.runLibrary(lib.name, analyze);
      home = await api.home();
      creating = false;
      name = "";
      roots = [];
    });
  }

  async function update(lib: string, withAnalysis = true) {
    await act(`update ${lib}`, async () => (job = await api.runLibrary(lib, withAnalysis)));
  }

  async function addTo(lib: string) {
    const p = await pick();
    if (!p) return;
    const ok = await act(`update ${lib}`, () => api.addRoot(lib, p));
    if (!ok) return;
    home = await api.home();
    if (!job.running) await update(lib);
  }

  async function open(lib: string) {
    if (await act(`open ${lib}`, () => api.openLibrary(lib))) location.href = "/";
  }

  async function quit() {
    if (job.running && !confirm("cullmate is still working. Stop anyway? Finished photos are saved and it continues next time.")) return;
    if (await act("quit", () => api.quit())) stopped = true;
  }
</script>

{#if stopped}
  <div class="blank">
    <span class="glyph"><Icon name="check" size={20} /></span>
    <b>cullmate has stopped</b>
    <p>You can close this tab.</p>
  </div>
{:else}
  <div class="page">
    <div class="col">
      <header>
        <svg class="logo" viewBox="0 0 32 32" width="30" height="30" aria-hidden="true">
          <rect x="4.5" y="8.5" width="17" height="17" rx="3.5" fill="none" stroke="var(--faint)" stroke-width="2" />
          <rect x="10.5" y="4.5" width="17" height="17" rx="3.5" fill="var(--bg)" stroke="var(--fg)" stroke-width="2" />
          <path d="M14.8 13.2l3 3 5.2-5.9" fill="none" stroke="var(--accent)" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round" />
        </svg>
        <h1>cullmate</h1>
        <span class="muted">{home.version}</span>
        <span class="grow"></span>
        <button class="quiet" onclick={quit} disabled={!!busy}>Quit</button>
      </header>

      {#if problem}
        <div class="card problem" role="alert">
          <Icon name="alert" size={15} /><span>{problem}</span><span class="grow"></span>
          <button class="quiet sm" onclick={() => (problem = "")} aria-label="Dismiss"><Icon name="x" size={13} /></button>
        </div>
      {/if}

      {#if job.library}
        <section class="card" aria-live="polite">
          <h2>{job.running ? `Adding ${job.library}` : job.error ? `${job.library}: not finished` : `${job.library} is ready`}</h2>
          <ol class="stages">
            {#each job.stages ?? [] as s, i (s)}
              {@const state = !job.running && !job.error ? "done" : i < stageNo ? "done" : i === stageNo ? (job.error ? "failed" : "now") : "next"}
              <li class={state}>
                <span class="dot">
                  {#if state === "done"}<Icon name="check" size={12} stroke={3} />
                  {:else if state === "now"}<span class="spinner"></span>
                  {:else if state === "failed"}<Icon name="x" size={12} stroke={3} />{/if}
                </span>
                <span>{STAGE[s]}</span>
                {#if state === "now"}<span class="muted num">{jobText(job)}{eta ? `, ${eta}` : ""}</span>{/if}
              </li>
            {/each}
          </ol>
          {#if job.running}
            <div class="bar" class:unknown={fraction == null}><i style:width={`${(fraction ?? 0.3) * 100}%`}></i></div>
          {/if}
          {#if job.error}<p class="hint bad">{job.error}</p>{/if}
          {#if job.offline}<p class="hint bad">{job.offline} folder{job.offline === 1 ? " is" : "s are"} not connected and {job.offline === 1 ? "was" : "were"} skipped.</p>{/if}
          <div class="actions">
            {#if job.running && stageNo > 0}
              <span class="hint">{n(job.photos ?? 0)} photos found. Without a fast graphics card this can take a while; you can browse meanwhile.</span>
            {/if}
            <span class="grow"></span>
            {#if job.error}
              <button class="ghost" onclick={() => update(job.library!, (job.stages?.length ?? 0) > 1)} disabled={!!busy}>Try again</button>
            {/if}
            {#if stageNo > 0 || (!job.running && !job.error)}
              <button class="primary" onclick={() => open(job.library!)} disabled={!!busy}>{job.running ? "Browse now" : "Open library"}</button>
            {/if}
          </div>
        </section>
      {/if}

      {#if home.libraries.length}
        <section>
          <div class="head">
            <h2>Your libraries</h2>
            <span class="grow"></span>
            {#if !creating}<button class="ghost" onclick={() => (creating = true)}><Icon name="plus" /> New library</button>{/if}
          </div>
          <ul class="libs">
            {#each home.libraries as l (l.name)}
              {@const working = job.running && job.library === l.name}
              <li class="card lib">
                <div class="what">
                  <b>{l.name}</b>
                  <span class="muted">{n(l.photos)} photo{l.photos === 1 ? "" : "s"}{l.photos && !l.analyzed && !working ? ", not analyzed yet" : ""}</span>
                  {#each l.roots as r (r.path)}
                    <span class="path" class:off={!r.online} title={r.path}><Icon name="folder" size={12} /> <bdi>{r.path}</bdi>{#if !r.online}<em>not connected</em>{/if}</span>
                  {/each}
                </div>
                <button class="quiet sm" onclick={() => addTo(l.name)} disabled={!!busy || job.running}>Add folder</button>
                <button class="quiet sm" onclick={() => update(l.name)} disabled={!!busy || job.running}
                  title="Look for new and changed photos, and analyze what is not analyzed yet">Update</button>
                <button class="primary" onclick={() => open(l.name)} disabled={!!busy || (working && job.stage === "scan")}>Open</button>
              </li>
            {/each}
          </ul>
        </section>
      {/if}

      {#if creating}
        <form class="card new" onsubmit={(e) => { e.preventDefault(); create(); }}>
          <h2>{home.libraries.length ? "New library" : "Add your photos"}</h2>
          <p class="hint">Choose every folder of a shoot: memory cards, cameras, drives. Photos stay where they are; cullmate
            only reads them, and nothing is ever uploaded.</p>

          {#each roots as r (r)}
            <div class="root"><Icon name="folder" /> <bdi title={r}>{r}</bdi>
              <button type="button" class="quiet sm" onclick={() => (roots = roots.filter((x) => x !== r))} aria-label={`Remove ${r}`}><Icon name="x" size={12} /></button>
            </div>
          {/each}
          <div class="add">
            <button type="button" class={roots.length ? "ghost" : "primary"} onclick={async () => addFolder(await pick())} disabled={!!busy}>
              <Icon name="folder" /> {busy === "pick" ? "Choosing..." : roots.length ? "Add another folder" : "Choose folder"}
            </button>
            <input type="text" bind:value={path} placeholder="or paste a folder path and press Enter" aria-label="Folder path"
              onkeydown={(e) => { if (e.key === "Enter" && path.trim()) { e.preventDefault(); addFolder(path); path = ""; } }} />
          </div>
          {#if noDialog}<p class="hint bad">This system has no folder dialog: paste the path of the folder instead.</p>{/if}

          <label class="field">Name <input type="text" bind:value={name} maxlength="64" placeholder="for example Goa-2026" /></label>

          <label class="check"><input type="checkbox" bind:checked={analyze} />
            <span>Find people, closed eyes, blurry photos, scenes and bursts
              <small>{home.models_ready ? "The AI models are on this computer already." : `Downloads AI models once (about ${gb} GB); after that everything runs offline on this computer.`}
                The face recognition models are licensed for non-commercial use only.</small></span>
          </label>

          <div class="actions">
            <span class="grow"></span>
            {#if home.libraries.length}<button type="button" class="ghost" onclick={() => (creating = false)}>Cancel</button>{/if}
            <button class="primary" disabled={!!busy || job.running || (!roots.length && !path.trim())}
              title={job.running ? "Wait until the current library is done" : ""}>Add photos</button>
          </div>
        </form>
      {/if}
    </div>
  </div>
{/if}

<style>
  .page {
    height: 100vh;
    overflow-y: auto;
    padding: 40px 24px 60px;
  }
  .col {
    width: min(720px, 100%);
    margin: 0 auto;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 20px;
  }
  header,
  .head,
  .actions,
  .problem {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  h1 {
    margin: 0;
    font-size: 20px;
    font-weight: 650;
  }
  h2 {
    margin: 0;
    font-size: 15px;
    font-weight: 600;
  }
  .grow {
    flex: 1;
  }
  .muted {
    color: var(--muted);
  }
  .num {
    font-variant-numeric: tabular-nums;
  }
  .card {
    background: var(--panel);
    border: 1px solid var(--line);
    border-radius: var(--r-lg);
    padding: 18px 20px;
  }
  .problem {
    padding: 10px 12px 10px 16px;
    border-color: color-mix(in srgb, var(--reject) 55%, transparent);
  }
  .problem :global(.icon) {
    color: var(--reject);
  }
  .hint {
    margin: 0;
    color: var(--muted);
    font-size: 12.5px;
  }
  .bad {
    color: var(--warn);
  }
  .stages {
    list-style: none;
    margin: 14px 0;
    padding: 0;
    display: grid;
    gap: 9px;
  }
  .stages li {
    display: flex;
    align-items: center;
    gap: 10px;
  }
  .stages .next {
    color: var(--muted);
  }
  .stages .now {
    font-weight: 600;
  }
  .stages .num {
    font-weight: 400;
    margin-left: auto;
  }
  .dot {
    width: 18px;
    height: 18px;
    border-radius: 50%;
    display: grid;
    place-items: center;
    flex: none;
    border: 1px solid var(--line-strong);
  }
  .done .dot {
    background: var(--pick-bg);
    border-color: transparent;
    color: var(--pick);
  }
  .now .dot {
    border-color: transparent;
    color: var(--accent);
  }
  .failed .dot {
    background: var(--reject-bg);
    border-color: transparent;
    color: var(--reject);
  }
  .bar {
    height: 4px;
    border-radius: 2px;
    background: var(--active);
    overflow: hidden;
    margin-bottom: 14px;
  }
  .bar i {
    display: block;
    height: 100%;
    background: var(--accent);
    border-radius: 2px;
    transition: width 400ms linear;
  }
  .bar.unknown i {
    animation: slide 1.4s ease-in-out infinite alternate;
  }
  @keyframes slide {
    to {
      transform: translateX(233%);
    }
  }
  .libs {
    list-style: none;
    margin: 12px 0 0;
    padding: 0;
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 8px;
  }
  .lib {
    display: flex;
    align-items: center;
    gap: 6px;
    padding: 14px 16px;
  }
  .what {
    flex: 1;
    min-width: 0;
    display: grid;
    gap: 3px;
    margin-right: 8px;
  }
  .what b {
    font-size: 14px;
    font-weight: 600;
    overflow: hidden;
    text-overflow: ellipsis;
  }
  .path,
  .root {
    display: flex;
    align-items: center;
    gap: 6px;
    color: var(--muted);
    font-size: 12px;
    min-width: 0;
  }
  bdi {
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
  .path em {
    color: var(--warn);
    font-style: normal;
    white-space: nowrap;
  }
  .new {
    display: grid;
    grid-template-columns: minmax(0, 1fr);
    gap: 14px;
  }
  .root {
    font-size: 13px;
    color: var(--fg);
    background: var(--raised);
    border: 1px solid var(--line);
    border-radius: var(--r-sm);
    padding: 4px 4px 4px 10px;
  }
  .root bdi {
    flex: 1;
  }
  .add {
    display: flex;
    gap: 10px;
  }
  .add input {
    flex: 1;
    min-width: 0;
  }
  .field {
    display: grid;
    gap: 6px;
    color: var(--fg-2);
  }
  .check {
    display: flex;
    gap: 10px;
    align-items: flex-start;
    cursor: pointer;
  }
  .check input {
    margin-top: 2px;
  }
  .check small {
    display: block;
    margin-top: 3px;
    color: var(--muted);
    font-size: 12px;
  }
</style>
