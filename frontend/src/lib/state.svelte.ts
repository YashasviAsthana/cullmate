import { api, editedUrl, issueLabel, originalUrl, previewUrl, setLibrary, thumbUrl, type Camera, type CatalogInfo, type CullSummary, type HomeInfo, type EventInfo, type Folder, type ItemsBody, type Person, type SelectionDetail, type SelectionSummary, type Shot, type Upgrade } from "./api";

export type FlagFilter = "all" | "notrejected" | "picks" | "unflagged" | "rejects";
export type KindFilter = "photo" | "video" | "all";
export type PairFilter = "any" | "pair" | "jpeg" | "raw";
export type SortMode = "time" | "time-desc" | "quality";
export type SmileFilter = "any" | "none" | "smile" | "wide" | "notwide";
export type Mode = "grid" | "people" | "selections";

interface Change {
  id: number;
  rating: number;
  flag: number;
}

/** after: runs once the undo went through (e.g. the chooser puts the old photo back on the left) */
type UndoEntry =
  | { kind: "mark"; before: Change[] }
  | { kind: "keep"; ids: number[]; on: boolean }
  | { kind: "sel"; sel: number; body: ItemsBody; msg: string; after?: () => void }
  | { kind: "skip"; sel: number; ids: number[]; on: boolean; after?: () => void };

/** a photo shown in the large view that is not the one under the cursor: every key and button acts on it */
export interface Showing {
  id: number;
  /** the photo it was opened from (the cursor's photo) */
  from: number;
  /** better: the better frame of a weak photo (auto-cull review) */
  kind: "better";
}

/** "Choose the frame": a selected photo on the left, every other frame of its moment on the right */
export interface Chooser {
  /** selected photos to go through, in order; a swap replaces the photo in place */
  ids: number[];
  i: number;
  /** upgrades: the photos that have a better frame; list: the selection's photos as shown */
  queue: "upgrades" | "list";
  /** swapped-in photo -> the photo it replaced, for "your earlier pick" and revert */
  was: Record<number, number>;
}

function loadPref<T>(key: string, fallback: T): T {
  try {
    const v = localStorage.getItem(`cullmate.${key}`);
    return v == null ? fallback : (JSON.parse(v) as T);
  } catch {
    return fallback;
  }
}

function savePref(key: string, value: unknown): void {
  try {
    localStorage.setItem(`cullmate.${key}`, JSON.stringify(value));
  } catch {
    /* storage unavailable: preference just is not remembered */
  }
}

class AppState {
  catalog = $state<CatalogInfo | null>(null);
  folders = $state.raw<Folder[]>([]);
  shots = $state.raw<Shot[]>([]);
  loading = $state(true);
  error = $state<string | null>(null);
  toast = $state<string | null>(null);
  /** the toast offers an Undo button */
  toastUndo = $state(false);
  /** open "Choose the frame" view, null when closed */
  choose = $state.raw<Chooser | null>(null);
  /** the selections page should open its export dialog (asked from elsewhere, e.g. the end of choosing) */
  wantExport = $state(false);
  /** shot id -> when its retouched copy (saved by cullmate, next to the original) was written */
  edits = $state.raw(new Map<number, number>());
  /** show the retouched copy instead of the original wherever there is one (remembered) */
  showEdited = $state<boolean>(loadPref("showEdited", true));

  flagFilter = $state<FlagFilter>("notrejected");
  kindFilter = $state<KindFilter>("photo");
  pairFilter = $state<PairFilter>("any");
  minRating = $state(0);
  dupOnly = $state(false);
  folderId = $state<number | null>(null);
  sort = $state<SortMode>("time");
  hideClosed = $state(false);
  /** hide photos auto-cull suggests rejecting (unless kept) */
  hideCulled = $state(false);
  /** show only open auto-cull suggestions, for review */
  cullReview = $state(false);
  cullSummary = $state<CullSummary | null>(null);
  smileFilter = $state<SmileFilter>("any");
  /** grin width at or above this counts as a "wide grin" (adjustable, remembered) */
  grinCut = $state<number>(loadPref("grinCut", 0.55));
  /** file-name search hits: when set, the grid shows exactly these (other filters ignored) */
  nameHits = $state.raw<{ q: string; ids: Set<number> } | null>(null);
  personFilter = $state.raw<number[]>([]);
  similar = $state.raw<{ faceId: number; sims: Map<number, number> } | null>(null);
  mode = $state<Mode>("grid");
  /** the photo open in the retouch editor (opt-in, one photo at a time), null when closed */
  retouchId = $state<number | null>(null);
  people = $state.raw<Person[]>([]);
  showFaces = $state<boolean>(loadPref("showFaces", true));
  events = $state.raw<EventInfo[]>([]);
  cameras = $state.raw<Camera[]>([]);
  eventFilter = $state<number | null>(null);
  collapseStacks = $state<boolean>(loadPref("collapseStacks", false));
  stackFilter = $state<number | null>(null);
  search = $state.raw<{ q: string; scores: Map<number, number> } | null>(null);
  busy = $state<string | null>(null);
  selections = $state.raw<SelectionSummary[]>([]);
  activeSel = $state.raw<SelectionDetail | null>(null);
  reviewSel = $state(false);
  /** while reviewing a selection: only the photos that have a better frame of the same moment */
  upgradesOnly = $state(false);
  /** bumped by the N key: the large view opens the name box for the main face */
  nameRequest = $state(0);
  nameOnOpen = $state(false);
  /** a modal owns the keyboard while open */
  modalOpen = $state(false);

  cellSize = $state<number>(loadPref("cellSize", 200));
  cols = $state(1);
  pageRows = $state(4);
  cursor = $state(0);
  anchor = 0;
  selection = $state.raw<Set<number>>(new Set());
  loupe = $state(false);
  info = $state<boolean>(loadPref("info", false));
  zoom = $state(false);
  autoAdvance = $state<boolean>(loadPref("autoAdvance", true));
  help = $state(false);
  private undoStack: UndoEntry[] = [];
  /** set while the large view shows the better frame of a weak photo, or a swap alternative */
  showing = $state.raw<Showing | null>(null);

  // -- derived ---------------------------------------------------------------------------

  childrenOf = $derived.by(() => {
    const m = new Map<number | null, Folder[]>();
    for (const f of this.folders) {
      const list = m.get(f.parent_id) ?? [];
      list.push(f);
      m.set(f.parent_id, list);
    }
    for (const list of m.values()) list.sort((a, b) => a.name.localeCompare(b.name, undefined, { numeric: true }));
    return m;
  });

  /** folder id -> set of itself and all descendants */
  subtree = (id: number): Set<number> => {
    const out = new Set<number>([id]);
    const stack = [id];
    while (stack.length) {
      for (const c of this.childrenOf.get(stack.pop()!) ?? []) {
        out.add(c.id);
        stack.push(c.id);
      }
    }
    return out;
  };

  ignoredFolders = $derived.by(() => {
    const out = new Set<number>();
    for (const f of this.folders) if (f.role === "ignore") for (const id of this.subtree(f.id)) out.add(id);
    return out;
  });

  parentOf = $derived(new Map(this.folders.map((f) => [f.id, f.parent_id])));

  /** shots per folder subtree (each shot counted once per subtree), respecting the kind filter */
  folderCounts = $derived.by(() => {
    const total = new Map<number, number>();
    const seen = new Set<number>();
    for (const s of this.shots) {
      if (!this.kindOk(s)) continue;
      seen.clear();
      for (const f of s.folders) {
        let cur: number | null | undefined = f;
        while (cur != null && !seen.has(cur)) {
          seen.add(cur);
          cur = this.parentOf.get(cur);
        }
      }
      for (const id of seen) total.set(id, (total.get(id) ?? 0) + 1);
    }
    return total;
  });

  kindCount = $derived(this.shots.reduce((n, s) => n + (this.kindOk(s) ? 1 : 0), 0));

  personById = $derived(new Map(this.people.map((p) => [p.id, p])));
  eventById = $derived(new Map(this.events.map((e) => [e.id, e])));
  shotById = $derived(new Map(this.shots.map((s) => [s.id, s])));
  folderById = $derived(new Map(this.folders.map((f) => [f.id, f])));
  rootById = $derived(new Map((this.catalog?.roots ?? []).map((r) => [r.id, r])));
  inSel = $derived(new Set(this.activeSel?.items.map((i) => i.shot_id) ?? []));
  lockedSel = $derived(new Set(this.activeSel?.items.filter((i) => i.locked).map((i) => i.shot_id) ?? []));
  /** selected photo id -> its better-frame suggestion */
  upgradeById = $derived(new Map<number, Upgrade>((this.activeSel?.upgrades ?? []).map((u) => [u.shot_id, u])));

  analyzedCount = $derived(this.shots.reduce((n, s) => n + s.an, 0));

  /** open auto-cull suggestions (not kept, not already picked or rejected) */
  cullOpen = $derived(this.shots.reduce((n, s) => n + (s.cv > 0 && !s.ck && s.flag === 0 ? 1 : 0), 0));

  private sharpRank = $derived.by(() => {
    const v = this.shots.filter((s) => s.sharp != null).map((s) => s.sharp as number).sort((a, b) => a - b);
    return (x: number | null) => {
      if (x == null || !v.length) return 0.5;
      let lo = 0, hi = v.length;
      while (lo < hi) {
        const mid = (lo + hi) >> 1;
        if (v[mid] < x) lo = mid + 1;
        else hi = mid;
      }
      return lo / v.length;
    };
  });

  /** keeper score: the server's (face focus, eyes, expression, exposure) once auto-cull ran, else a simple one */
  quality(s: Shot): number {
    if (s.q != null) return s.q;
    return this.sharpRank(s.sharp) + 0.25 * s.smile - (s.closed ? 0.6 : 0) + (s.flag === 1 ? 0.2 : 0) + s.rating * 0.05;
  }

  /** "softer than a similar frame (Priya), eyes closed" for tooltips and review labels */
  issueSummary(s: Shot): string {
    const by = new Map<string, string[]>();
    for (const [code, pid] of s.ci) {
      const who = pid != null ? this.personById.get(pid)?.name : undefined;
      const list = by.get(code) ?? [];
      if (who && !list.includes(who)) list.push(who);
      by.set(code, list);
    }
    // the strongest wording wins: "every face out of focus" covers "face out of focus", which covers "softer"
    if (by.has("allsoft") || by.has("blurry")) by.delete("soft");
    if (by.has("soft") || by.has("allsoft") || by.has("blurry")) by.delete("softer");
    return [...by].map(([c, who]) => issueLabel(c, who.join(", ") || undefined)).join(", ");
  }

  /** wide grin at the user's cutoff */
  isWide(s: Shot): boolean {
    return s.ex >= 2 && s.gr >= this.grinCut;
  }

  private kindOk(s: Shot): boolean {
    return this.kindFilter === "all" || s.kind === this.kindFilter;
  }

  view = $derived.by(() => {
    const inFolder = this.folderId == null ? null : this.subtree(this.folderId);
    const ignored = this.ignoredFolders;
    const out: Shot[] = [];
    if (this.nameHits) {
      for (const s of this.shots) if (this.nameHits.ids.has(s.id)) out.push(s);
      return out;
    }
    for (const s of this.shots) {
      if (!this.kindOk(s)) continue;
      if (inFolder) {
        if (!s.folders.some((f) => inFolder.has(f))) continue;
      } else if (ignored.size && s.folders.length && s.folders.every((f) => ignored.has(f))) continue;
      if (this.cullReview) {
        if (!(s.cv > 0 && !s.ck && s.flag === 0)) continue;
      } else switch (this.flagFilter) {
        case "notrejected": if (s.flag === -1) continue; break;
        case "picks": if (s.flag !== 1) continue; break;
        case "unflagged": if (s.flag !== 0) continue; break;
        case "rejects": if (s.flag !== -1) continue; break;
      }
      if (s.rating < this.minRating) continue;
      if (this.pairFilter === "pair" && !(s.raw && s.jpeg)) continue;
      if (this.pairFilter === "jpeg" && !(s.jpeg && !s.raw)) continue;
      if (this.pairFilter === "raw" && !(s.raw && !s.jpeg)) continue;
      if (this.dupOnly && !s.dup) continue;
      if (this.hideClosed && s.closed) continue;
      if (this.hideCulled && !this.cullReview && s.cv > 0 && !s.ck) continue;
      if (this.smileFilter !== "any") {
        const wide = this.isWide(s);
        if (this.smileFilter === "none" && s.ex !== 1) continue;
        if (this.smileFilter === "smile" && !(s.ex >= 2 && !wide)) continue;
        if (this.smileFilter === "wide" && !wide) continue;
        if (this.smileFilter === "notwide" && (wide || s.ex === 0)) continue;
      }
      if (this.personFilter.length && !this.personFilter.every((p) => s.people.includes(p))) continue;
      if (this.similar && !this.similar.sims.has(s.id)) continue;
      if (this.eventFilter != null && s.ev !== this.eventFilter) continue;
      if (this.stackFilter != null) {
        if (s.st !== this.stackFilter) continue;
      } else if (this.collapseStacks && s.st != null && !s.sb) continue;
      if (this.search && !this.search.scores.has(s.id)) continue;
      if (this.reviewSel && !this.inSel.has(s.id)) continue;
      if (this.reviewSel && this.upgradesOnly && !this.upgradeById.has(s.id)) continue;
      out.push(s);
    }
    if (this.similar || this.search) {
      const sims = this.similar ? this.similar.sims : this.search!.scores;
      out.sort((a, b) => (sims.get(b.id) ?? 0) - (sims.get(a.id) ?? 0));
    } else if (this.sort === "time-desc") out.reverse();
    else if (this.sort === "quality") {
      const q = new Map(out.map((s) => [s.id, this.quality(s)]));
      out.sort((a, b) => (q.get(b.id) ?? 0) - (q.get(a.id) ?? 0));
    }
    return out;
  });

  /** the photo every key acts on: the one shown in the large view (which may be a "showing" photo) */
  current = $derived<Shot | undefined>(
    (this.showing ? this.shotById.get(this.showing.id) : undefined) ?? this.view[Math.min(this.cursor, this.view.length - 1)],
  );

  stats = $derived.by(() => {
    let picks = 0, rejects = 0;
    for (const s of this.shots) {
      if (s.flag === 1) picks++;
      else if (s.flag === -1) rejects++;
    }
    return { picks, rejects, total: this.shots.length };
  });

  // -- lifecycle -------------------------------------------------------------------------

  /** the home screen data; null when cullmate was started for one library ("cullmate serve") */
  home = $state<HomeInfo | null>(null);

  /** Show the open library, or the home screen when there is none. */
  async boot(): Promise<void> {
    this.home = await api.home().catch(() => null);
    if (this.home && !this.home.open) this.loading = false;
    else await this.load();
  }

  async load(): Promise<void> {
    this.loading = true;
    try {
      const t0 = performance.now();
      const [catalog, folders, shots, people, events, cameras, selections, cull, edits] = await Promise.all([
        api.catalog(), api.folders(), api.shots(), api.people(), api.events(), api.cameras(), api.selections(),
        api.cull().catch(() => null), api.edits().catch(() => []),
      ]);
      setLibrary(catalog.key);
      this.edits = new Map(edits.map((e) => [e.shot_id, e.at]));
      this.cullSummary = cull;
      this.catalog = catalog;
      this.folders = folders;
      this.shots = shots;
      this.people = people;
      this.events = events;
      this.cameras = cameras;
      this.selections = selections;
      const last = loadPref<number | null>(`activeSel.${catalog.key}`, null);
      if (last != null && selections.some((x) => x.id === last)) this.openSelection(last);
      console.info(`[cullmate] loaded ${shots.length} shots, ${folders.length} folders in ${Math.round(performance.now() - t0)}ms`);
    } catch (e) {
      this.error = `Could not load catalog: ${(e as Error).message}`;
    } finally {
      this.loading = false;
    }
  }

  /** refresh after people edits: per-shot people lists and person counts change */
  async reloadPeople(): Promise<void> {
    try {
      const [shots, people] = await Promise.all([api.shots(), api.people()]);
      const marks = new Map(this.shots.map((s) => [s.id, s]));
      // Keep any optimistic rating/flag edits already applied locally.
      this.shots = shots.map((s) => {
        const m = marks.get(s.id);
        return m ? { ...s, rating: m.rating, flag: m.flag } : s;
      });
      this.people = people;
      this.personFilter = this.personFilter.filter((id) => this.personById.has(id));
    } catch (e) {
      this.error = `Reload failed: ${(e as Error).message}`;
    }
  }

  /** Name (or rename) a person everywhere. Typing a name that another person already has offers a merge. */
  async namePerson(pid: number, raw: string): Promise<boolean> {
    const name = raw.trim();
    const p = this.personById.get(pid);
    if (!p || (p.name ?? "") === name) return false;
    const other = name
      ? this.people.find((x) => x.id !== pid && (x.name ?? "").toLowerCase() === name.toLowerCase())
      : undefined;
    if (other) {
      if (!confirm(`"${other.name}" already exists. Are they the same person? OK merges them into one.`)) return false;
      const ok = await this.runBusy("Merge", () => api.merge([pid, other.id], other.id));
      if (ok === undefined) return false;
      this.personFilter = this.personFilter.map((id) => (id === pid ? other.id : id));
      this.flash(`Merged into ${other.name}`);
    } else {
      const ok = await this.runBusy("Name person", () => api.patchPerson(pid, { name }));
      if (ok === undefined) return false;
      this.flash(name ? `Named "${name}" in all ${p.shots} photos` : "Name cleared");
    }
    await this.reloadPeople();
    return true;
  }

  /** Name a face that belongs to nobody yet: joins an existing person with that name, or starts a new one. */
  async nameFace(faceId: number, raw: string): Promise<boolean> {
    const name = raw.trim();
    if (!name) return false;
    const other = this.people.find((x) => (x.name ?? "").toLowerCase() === name.toLowerCase());
    const res = await this.runBusy("Name face", () =>
      other ? api.assign([faceId], { person_id: other.id }) : api.assign([faceId], { new_person: true, name }));
    if (res === undefined) return false;
    this.flash(other ? `Added to ${other.name}` : `New person "${name}"`);
    await this.reloadPeople();
    return true;
  }

  togglePerson(id: number, additive: boolean): void {
    const has = this.personFilter.includes(id);
    if (additive) this.personFilter = has ? this.personFilter.filter((p) => p !== id) : [...this.personFilter, id];
    else this.personFilter = has && this.personFilter.length === 1 ? [] : [id];
    this.similar = null;
    this.mode = "grid";
    this.setCursor(0);
  }

  async findSimilar(faceId: number): Promise<void> {
    try {
      const res = await api.similar(faceId);
      this.similar = { faceId, sims: new Map(res.map((r) => [r.shot_id, r.sim])) };
      this.personFilter = [];
      this.loupe = false;
      this.mode = "grid";
      this.setCursor(0);
      this.flash(`${res.length} photos with a similar face`);
    } catch (e) {
      this.error = `Search failed: ${(e as Error).message}`;
    }
  }

  /** after a retouch was saved or its copy removed */
  async refreshEdits(): Promise<void> {
    try {
      const e = await api.edits();
      this.edits = new Map(e.map((x) => [x.shot_id, x.at]));
      console.info(`[cullmate] ${e.length} retouched copies`);
    } catch (e) {
      this.error = `Could not list retouched copies: ${(e as Error).message}`;
    }
  }

  /** the version to show: the retouched copy when there is one and the user wants edited versions */
  showsEdit(s: Shot): boolean {
    return this.showEdited && this.edits.has(s.id);
  }

  thumbOf(s: Shot): string {
    return this.showsEdit(s) ? editedUrl(s.id, this.edits.get(s.id)!, 480) : thumbUrl(s);
  }

  previewOf(s: Shot): string {
    return this.showsEdit(s) ? editedUrl(s.id, this.edits.get(s.id)!, 2048) : previewUrl(s);
  }

  fullOf(s: Shot): string {
    return this.showsEdit(s) ? editedUrl(s.id, this.edits.get(s.id)!, 0) : originalUrl(s);
  }

  toggleEdited(): void {
    this.showEdited = !this.showEdited;
    savePref("showEdited", this.showEdited);
    this.flash(this.showEdited ? "Showing retouched versions where there is one" : "Showing originals");
  }

  /** after organize-type changes: events, stacks and effective times move */
  async reloadOrganize(): Promise<void> {
    const [events, cameras] = await Promise.all([api.events(), api.cameras()]);
    this.events = events;
    this.cameras = cameras;
    if (this.eventFilter != null && !this.eventById.has(this.eventFilter)) this.eventFilter = null;
    await this.reloadPeople();
  }

  async runBusy<T>(label: string, fn: () => Promise<T>): Promise<T | undefined> {
    this.busy = label;
    try {
      return await fn();
    } catch (e) {
      this.error = `${label} failed: ${(e as Error).message}`;
      return undefined;
    } finally {
      this.busy = null;
    }
  }

  async runSearch(q: string): Promise<void> {
    q = q.trim();
    if (!q) {
      this.search = null;
      this.nameHits = null;
      return;
    }
    // File names first: "DSC01234", "_DSC0009.ARW", "IMG_1234". Scene words rarely carry digits or extensions.
    if (/\d{2,}/.test(q) || /\.[a-z0-9]{2,4}$/i.test(q)) {
      const needle = q.toLowerCase();
      const hits = this.shots.filter((s) => s.name.toLowerCase().includes(needle));
      if (hits.length) {
        this.nameHits = { q, ids: new Set(hits.map((s) => s.id)) };
        this.search = null;
        this.similar = null;
        this.mode = "grid";
        this.setCursor(0);
        if (hits.length === 1) {
          this.loupe = true;
          this.flash(`Opened ${hits[0].name}`);
        } else this.flash(`${hits.length} files named like "${q}"`);
        console.info(`[cullmate] name search: ${hits.length} hits`);
        return;
      }
    }
    this.nameHits = null;
    const res = await this.runBusy("Search", () => api.search(q));
    if (!res) return;
    this.search = { q, scores: new Map(res.map((r) => [r.shot_id, r.score])) };
    this.similar = null;
    this.mode = "grid";
    this.setCursor(0);
    this.flash(`${res.length} photos match "${q}"`);
  }

  /** last photo the cursor was on (kept up to date by App), so a filter change can stay on it */
  anchorId: number | null = null;

  /** after a filter or sort change: stay on the same photo if it is still shown, else go to the top */
  followAnchor(): void {
    const i = this.anchorId != null ? this.view.findIndex((s) => s.id === this.anchorId) : -1;
    this.setCursor(i >= 0 ? i : 0);
  }

  /** leave a file-name search but stay on the photo you found, now among all photos */
  leaveNameHits(): void {
    const id = this.current?.id;
    this.nameHits = null;
    const i = id != null ? this.view.findIndex((s) => s.id === id) : -1;
    this.setCursor(i >= 0 ? i : 0);
    if (i < 0 && id != null) this.flash("That photo is hidden by the current filters");
  }

  // -- auto-cull ------------------------------------------------------------------------

  async runCull(): Promise<void> {
    const res = await this.runBusy("Checking photo quality", () => api.cullRun());
    if (!res) return;
    this.cullSummary = res.summary;
    await this.reloadPeople();
    this.flash(`${res.summary.open} suggested rejects to review`);
  }

  /** K: keep the targeted photos (dismiss their suggestion); pressing again on kept photos undoes it */
  async keepCull(): Promise<void> {
    const ids = this.targets().filter((id) => {
      const s = this.shotById.get(id);
      return s && (s.cv > 0 || s.ck);
    });
    if (!ids.length) return this.flash("K keeps photos that auto-cull suggested rejecting");
    const on = !ids.every((id) => this.shotById.get(id)?.ck);
    const curId = this.current?.id;
    const set = new Set(ids);
    this.pushUndo({ kind: "keep", ids, on });
    this.shots = this.shots.map((s) => (set.has(s.id) ? { ...s, ck: on ? 1 : 0 } : s));
    if (!this.showing) {
      const still = this.view.findIndex((s) => s.id === curId);
      this.setCursor(still >= 0 ? still : this.cursor);
    }
    const res = await this.runBusy("Keep", () => api.cullKeep(ids, on));
    if (res) {
      this.cullSummary = res.summary;
      this.flash(on ? `Kept ${ids.length}: no longer suggested (Ctrl+Z undoes)` : `Suggestion back on ${ids.length}`);
    }
  }

  /** B: show the better frame of a weak photo in the large view (B again or Esc goes back). On a photo of the
   * open selection it opens "Choose the frame" instead: yours on the left, every other frame on the right. */
  toggleBetter(): void {
    if (this.showing) {
      this.showing = null;
      return;
    }
    const cur = this.current;
    if (!cur) return;
    if (this.activeSel && this.inSel.has(cur.id) && !this.cullReview) return this.chooseFor(cur.id);
    if (cur.cb == null || !this.shotById.has(cur.cb)) return this.flash("No better frame of this moment");
    this.showing = { id: cur.cb, from: cur.id, kind: "better" };
    this.loupe = true;
  }

  /** C: "Choose the frame" for a selected photo, stepping through the selected photos as they are shown */
  chooseFor(id: number): void {
    if (!this.activeSel) return this.flash("Open or create a selection first (Selections tab)");
    if (!this.inSel.has(id)) return this.flash(`Not in "${this.activeSel.name}": S adds it`);
    const ids = this.view.filter((s) => this.inSel.has(s.id)).map((s) => s.id);
    this.openChooser(ids.length ? ids : [id], id, this.reviewSel && this.upgradesOnly ? "upgrades" : "list");
  }

  openChooser(ids: number[], startId: number, queue: Chooser["queue"]): void {
    if (!this.activeSel || !ids.length) return;
    this.showing = null;
    this.choose = { ids: [...ids], i: Math.max(0, ids.indexOf(startId)), queue, was: {} };
    console.info(`[cullmate] choose: ${ids.length} photos (${queue})`);
  }

  /** leave the chooser, landing on the photo it was showing when that photo is in the grid */
  closeChooser(): void {
    const ch = this.choose;
    this.choose = null;
    if (!ch) return;
    const id = ch.ids[ch.i];
    const idx = this.view.findIndex((s) => s.id === id);
    if (idx >= 0) this.setCursor(idx);
  }

  /** a swap changes which photo the chooser shows at position i; an undo passes the earlier `was` back */
  replaceChooseId(i: number, from: number, to: number, restore?: Record<number, number>): void {
    const ch = this.choose;
    if (!ch || ch.ids[i] !== from) return;
    let was = restore;
    if (!was) {
      was = { ...ch.was };
      const orig = was[from] ?? from;
      delete was[from];
      if (orig !== to) was[to] = orig;
    }
    this.choose = { ...ch, ids: ch.ids.map((x, k) => (k === i ? to : x)), was };
  }

  backFromShowing(): void {
    this.showing = null;
  }

  /** from the better frame: reject the weaker one it was opened from, then continue reviewing */
  async rejectWeaker(): Promise<void> {
    const sh = this.showing;
    if (!sh) return;
    this.showing = null;
    await this.markIds([sh.from], { flag: -1 });
    this.flash("Rejected the weaker frame");
  }

  /** after a swap or "keep mine": leave the better-frames-only view once nothing is left in it */
  private afterUpgradeChange(msg: string, undo = false): void {
    if (this.upgradesOnly && this.activeSel && !this.activeSel.upgrades.length) {
      this.upgradesOnly = false;
      this.flash(`${msg} · all better frames reviewed`, undo);
    } else this.flash(msg, undo);
  }

  /** "keep mine": stop suggesting other frames for a selected photo (on=false brings the suggestions back) */
  async keepMine(id?: number, on = true, after?: () => void): Promise<void> {
    const sel = this.activeSel;
    const sid = id ?? this.current?.id;
    if (!sel || sid == null) return;
    const d = await this.runBusy("Keep mine", () => api.skipUpgrades(sel.id, [sid], on));
    this.setSelection(d);
    if (!d) return;
    this.pushUndo({ kind: "skip", sel: sel.id, ids: [sid], on, after });
    if (!this.choose) {
      const idx = this.view.findIndex((s) => s.id === sid);
      this.setCursor(idx >= 0 ? idx : this.cursor);
    }
    this.afterUpgradeChange(on ? "Kept yours: no more suggestions for this photo" : "Suggestions back on", true);
  }

  /** bring back every better-frame suggestion turned down in the open selection */
  async restoreSkipped(): Promise<void> {
    const sel = this.activeSel;
    if (!sel || !sel.upgrade_skipped.length) return;
    const ids = [...sel.upgrade_skipped];
    const d = await this.runBusy("Restore", () => api.skipUpgrades(sel.id, ids, false));
    this.setSelection(d);
    if (d) {
      this.pushUndo({ kind: "skip", sel: sel.id, ids, on: false });
      this.flash(`Suggestions back on for ${ids.length} photo${ids.length === 1 ? "" : "s"}`, true);
    }
  }

  /** reject every photo currently shown (review mode): a normal reject, undoable with Z, files untouched */
  async rejectShown(): Promise<void> {
    const ids = this.view.map((s) => s.id);
    if (!ids.length) return;
    if (!confirm(`Mark ${ids.length} photos as rejected in cullmate? Files on disk are never touched, and Z undoes it.`)) return;
    await this.markIds(ids, { flag: -1 });
    this.flash(`Rejected ${ids.length}`);
  }

  // -- file locations -------------------------------------------------------------------

  /** Where a photo lives: "Wedding/Card1/DCIM" (library folder name + path inside it), or the
   * full folder path with `full`. Pairs split across folders show the folder of the main file. */
  location(s: Shot, full = false): string {
    const f = s.folder != null ? this.folderById.get(s.folder) : undefined;
    if (!f) return "";
    const root = this.rootById.get(f.root_id);
    const rel = f.relpath === "." ? "" : f.relpath;
    if (!root) return rel;
    if (full) {
      const sep = root.path.includes("\\") && !root.path.includes("/") ? "\\" : "/";
      return rel ? `${root.path.replace(/[\\/]+$/, "")}${sep}${rel}` : root.path;
    }
    const rootName = root.path.replace(/[\\/]+$/, "").split(/[\\/]/).pop() ?? "";
    return [rootName, rel].filter(Boolean).join("/");
  }

  /** Copy the full path(s) of every file of this photo (JPEG and RAW, plus duplicate copies). */
  async copyPath(s: Shot): Promise<void> {
    const d = await this.runBusy("Find files", () => api.shot(s.id));
    if (!d) return;
    const paths = [...new Set(d.assets.flatMap((a) => a.files.filter((f) => !f.missing).map((f) => f.path)))];
    if (!paths.length) return this.flash("No file on disk right now (is the drive connected?)");
    const text = paths.join("\n");
    try {
      await navigator.clipboard.writeText(text);
      this.flash(paths.length > 1 ? `Copied ${paths.length} paths` : "Copied path");
    } catch {
      window.prompt("Copy the path:", paths.join("  "));
    }
  }

  /** Open the photo's folder in the system file manager. */
  async reveal(s: Shot): Promise<void> {
    const ok = await this.runBusy("Open folder", () => api.reveal(s.id));
    if (ok) this.flash("Opened the folder in your file manager");
  }

  // -- selections ----------------------------------------------------------------------

  async openSelection(id: number | null): Promise<void> {
    if (this.choose && this.activeSel?.id !== id) this.choose = null;
    if (id == null) {
      this.activeSel = null;
      this.reviewSel = false;
      savePref(`activeSel.${this.catalog?.key}`, null);
      return;
    }
    const d = await this.runBusy("Open selection", () => api.getSelection(id));
    if (d) {
      this.activeSel = d;
      savePref(`activeSel.${this.catalog?.key}`, id);
    }
  }

  setSelection(d: SelectionDetail | undefined): void {
    if (!d) return;
    this.activeSel = d;
    this.selections = this.selections.map((x) => (x.id === d.id ? { ...x, n: d.items.length, name: d.name, target: d.target } : x));
  }

  async refreshSelections(): Promise<void> {
    this.selections = await api.selections();
  }

  /** S key: add the targeted photos to the active selection, or remove them if all are already in */
  async toggleInSelection(): Promise<void> {
    if (!this.activeSel) return this.flash("Open or create a selection first (Selections tab)");
    const ids = this.targets();
    if (!ids.length) return;
    if (ids.every((id) => this.inSel.has(id))) await this.removeFromSel(ids);
    else await this.addToSel(ids);
  }

  /** add photos to the open selection (undoable); photos already in are left alone */
  async addToSel(ids: number[], after?: () => void): Promise<boolean> {
    const sel = this.activeSel;
    if (!sel) {
      this.flash("Open or create a selection first (Selections tab)");
      return false;
    }
    const fresh = ids.filter((id) => !this.inSel.has(id));
    if (!fresh.length) return true;
    const removedBefore = new Set(sel.excluded);
    const d = await this.runBusy("Add to selection", () => api.selectionItems(sel.id, { add: fresh }));
    if (!d) return false;
    this.setSelection(d);
    // undo takes them out again, and forgets the removal unless they had been removed before
    this.pushUndo({ kind: "sel", sel: sel.id, body: { remove: fresh, unexclude: fresh.filter((id) => !removedBefore.has(id)) }, msg: `Took ${fresh.length} out again`, after });
    this.flash(`Added ${fresh.length} · ${d.items.length} in "${d.name}"`, true);
    return true;
  }

  /** take photos out of the open selection (undoable; a re-draft will not bring them back) */
  async removeFromSel(ids: number[], after?: () => void): Promise<boolean> {
    const sel = this.activeSel;
    if (!sel) return false;
    const inside = ids.filter((id) => this.inSel.has(id));
    if (!inside.length) return true;
    const locked = inside.filter((id) => this.lockedSel.has(id));
    const d = await this.runBusy("Remove from selection", () => api.selectionItems(sel.id, { remove: inside }));
    if (!d) return false;
    this.setSelection(d);
    this.pushUndo({ kind: "sel", sel: sel.id, body: { add: inside, lock: locked }, msg: `Put ${inside.length} back`, after });
    this.flash(`Removed ${inside.length} · ${d.items.length} in "${d.name}"`, true);
    return true;
  }

  async toggleLock(): Promise<void> {
    if (!this.activeSel) return;
    const ids = this.targets().filter((id) => this.inSel.has(id));
    if (!ids.length) return this.flash("Lock works on photos that are in the selection");
    await this.setLock(ids, !ids.every((id) => this.lockedSel.has(id)));
  }

  async setLock(ids: number[], on: boolean): Promise<void> {
    const sel = this.activeSel;
    if (!sel) return;
    const d = await this.runBusy("Lock", () => api.selectionItems(sel.id, on ? { lock: ids } : { unlock: ids }));
    this.setSelection(d);
    if (d) this.flash(on ? "Locked: kept on every re-draft" : "Unlocked: a re-draft may replace these");
  }

  /** put inId into the selection in place of outId (undoable; a lock moves with it) */
  async swap(outId: number, inId: number, msg = "Swapped", after?: () => void): Promise<boolean> {
    const sel = this.activeSel;
    if (!sel) return false;
    this.showing = null;
    const removedBefore = sel.excluded.includes(inId);
    const d = await this.runBusy("Swap", () => api.selectionItems(sel.id, { swap_out: outId, swap_in: inId }));
    if (!d) return false;
    this.setSelection(d);
    this.pushUndo({ kind: "sel", sel: sel.id, body: { swap_out: inId, swap_in: outId, unexclude: removedBefore ? [] : [inId] }, msg: "Swap undone", after });
    if (!this.choose) {
      const idx = this.view.findIndex((s) => s.id === inId);
      if (idx >= 0) this.cursor = idx;
      else this.setCursor(this.cursor);
    }
    this.afterUpgradeChange(msg, true);
    return true;
  }

  persist(): void {
    savePref("collapseStacks", this.collapseStacks);
    savePref("showFaces", this.showFaces);
    savePref("cellSize", this.cellSize);
    savePref("info", this.info);
    savePref("autoAdvance", this.autoAdvance);
    savePref("grinCut", this.grinCut);
  }

  /** open the opt-in retouch editor on one photo (camera JPEG, or the RAW of a RAW-only photo) */
  openRetouch(s: Shot): void {
    if (s.kind !== "photo") return;
    if (!s.jpeg && !s.raw) {
      this.flash("Only JPEG and RAW photos can be retouched");
      return;
    }
    this.retouchId = s.id;
  }

  flash(msg: string, undo = false): void {
    this.toast = msg;
    this.toastUndo = undo;
    setTimeout(() => {
      if (this.toast === msg) {
        this.toast = null;
        this.toastUndo = false;
      }
    }, undo ? 5000 : 1600);
  }

  // -- cursor and selection --------------------------------------------------------------

  setCursor(i: number): void {
    this.showing = null;
    const n = this.view.length;
    this.cursor = n ? Math.max(0, Math.min(n - 1, i)) : 0;
  }

  move(delta: number, extend = false): void {
    if (this.showing) {
      // arrows leave the side view and continue from the photo it was opened from
      this.showing = null;
      if (!extend) return this.setCursor(this.cursor + delta);
    }
    const from = this.cursor;
    this.setCursor(from + delta);
    if (extend) {
      const [a, b] = [Math.min(this.anchor, this.cursor), Math.max(this.anchor, this.cursor)];
      const sel = new Set<number>();
      for (let i = a; i <= b; i++) sel.add(this.view[i].id);
      this.selection = sel;
    } else {
      this.anchor = this.cursor;
    }
  }

  clickCell(i: number, e: MouseEvent): void {
    this.showing = null;
    const id = this.view[i]?.id;
    if (id == null) return;
    if (e.shiftKey) {
      const [a, b] = [Math.min(this.anchor, i), Math.max(this.anchor, i)];
      const sel = new Set(this.selection);
      for (let k = a; k <= b; k++) sel.add(this.view[k].id);
      this.selection = sel;
    } else if (e.ctrlKey || e.metaKey) {
      const sel = new Set(this.selection);
      if (sel.has(id)) sel.delete(id);
      else sel.add(id);
      this.selection = sel;
      this.anchor = i;
    } else {
      if (this.selection.size) this.selection = new Set();
      this.anchor = i;
    }
    this.cursor = i;
  }

  selectAll(): void {
    this.selection = new Set(this.view.map((s) => s.id));
  }

  clearSelection(): void {
    if (this.selection.size) this.selection = new Set();
  }

  // -- marking ---------------------------------------------------------------------------

  targets(): number[] {
    const cur = this.current;
    if (!cur) return [];
    if (this.showing) return [cur.id];
    if (this.selection.size && this.selection.has(cur.id)) return [...this.selection];
    return [cur.id];
  }

  private apply(changes: Map<number, { rating?: number; flag?: number }>): void {
    this.shots = this.shots.map((s) => {
      const c = changes.get(s.id);
      return c ? { ...s, ...c } : s;
    });
  }

  async mark(patch: { rating?: number; flag?: number }): Promise<void> {
    return this.markIds(this.targets(), patch);
  }

  async markIds(ids: number[], patch: { rating?: number; flag?: number }): Promise<void> {
    if (!ids.length) return;
    const curId = this.current?.id;
    const idset = new Set(ids);
    const before: Change[] = this.shots.filter((s) => idset.has(s.id)).map((s) => ({ id: s.id, rating: s.rating, flag: s.flag }));
    this.pushUndo({ kind: "mark", before });
    const viaSide = this.showing;
    this.apply(new Map(ids.map((id) => [id, patch])));
    if (viaSide) {
      // acting on the side photo (or on the photo it came from) never moves the cursor
      void api.mark(ids, patch).catch((e) => (this.error = `Save failed: ${(e as Error).message}`));
      return;
    }

    // Keep the cursor sensible: if the item left the view (e.g. filter = unflagged), the same index is
    // already the next photo. Otherwise optionally advance in the loupe.
    const stillIdx = this.view.findIndex((s) => s.id === curId);
    if (stillIdx >= 0) {
      this.cursor = stillIdx;
      if (this.loupe && this.autoAdvance && ids.length === 1) this.setCursor(stillIdx + 1);
    } else {
      this.setCursor(this.cursor);
    }
    try {
      await api.mark(ids, patch);
    } catch (e) {
      this.error = `Save failed: ${(e as Error).message}`;
    }
  }

  private pushUndo(e: UndoEntry): void {
    this.undoStack.push(e);
    if (this.undoStack.length > 200) this.undoStack.shift();
  }

  async undo(): Promise<void> {
    const entry = this.undoStack.pop();
    this.toast = null;
    this.toastUndo = false;
    if (!entry) return this.flash("Nothing to undo");
    if (entry.kind === "sel" || entry.kind === "skip") {
      const d = await this.runBusy("Undo", () =>
        entry.kind === "sel" ? api.selectionItems(entry.sel, entry.body) : api.skipUpgrades(entry.sel, entry.ids, !entry.on));
      if (!d) return;
      if (this.activeSel?.id === entry.sel) this.setSelection(d);
      entry.after?.();
      this.flash(entry.kind === "sel" ? entry.msg : entry.on ? "Suggestions back on" : "Kept as yours again");
      console.info(`[cullmate] undo ${entry.kind} on selection ${entry.sel}`);
      return;
    }
    if (entry.kind === "keep") {
      const set = new Set(entry.ids);
      this.shots = this.shots.map((s) => (set.has(s.id) ? { ...s, ck: entry.on ? 0 : 1 } : s));
      const res = await this.runBusy("Undo", () => api.cullKeep(entry.ids, !entry.on));
      if (res) {
        this.cullSummary = res.summary;
        this.flash(entry.on ? `Suggestion back on ${entry.ids.length}` : `Kept ${entry.ids.length} again`);
      }
      return;
    }
    const before = entry.before;
    this.apply(new Map(before.map((c) => [c.id, { rating: c.rating, flag: c.flag }])));
    const groups = new Map<string, number[]>();
    for (const c of before) {
      const k = `${c.rating}|${c.flag}`;
      groups.set(k, [...(groups.get(k) ?? []), c.id]);
    }
    try {
      for (const [k, ids] of groups) {
        const [rating, flag] = k.split("|").map(Number);
        await api.mark(ids, { rating, flag });
      }
      this.flash(`Undid change on ${before.length} photo${before.length > 1 ? "s" : ""}`);
    } catch (e) {
      this.error = `Undo failed: ${(e as Error).message}`;
    }
  }

  async setFolderRole(id: number, role: string): Promise<void> {
    this.folders = this.folders.map((f) => (f.id === id ? { ...f, role } : f));
    try {
      await api.updateFolder(id, { role });
    } catch (e) {
      this.error = `Folder update failed: ${(e as Error).message}`;
    }
  }
}

export const app = new AppState();
