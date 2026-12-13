export interface Shot {
  id: number;
  kind: "photo" | "video";
  folder: number | null;
  /** every folder holding at least one of this shot's files (duplicates, split RAW/JPG dirs) */
  folders: number[];
  t: number | null;
  rating: number;
  flag: number;
  raw: number;
  jpeg: number;
  dup: number;
  p: number;
  thumb: number;
  w: number | null;
  h: number | null;
  /** 1 once local analysis ran for this shot */
  an: number;
  /** log10 global sharpness (higher = sharper), null if not analyzed */
  sharp: number | null;
  /** number of detected faces */
  nf: number;
  /** visible person ids in this shot */
  people: number[];
  /** faces with eyes closed (large faces only) */
  closed: number;
  /** strongest smile 0..1 */
  smile: number;
  /** capture time corrected by camera clock offset */
  te: number | null;
  /** event id */
  ev: number | null;
  /** burst / near-duplicate stack id (null when alone) */
  st: number | null;
  /** stack size */
  sn: number;
  /** 1 if best of its stack (or alone) */
  sb: number;
  /** file name, e.g. "DSC01234.JPG + ARW" for a RAW+JPEG pair */
  name: string;
  /** main-face expression: 0 unknown, 1 no smile, 2 smile, 3 wide grin (at the default cutoff) */
  ex: number;
  /** widest grin among main faces 0..1 (for the adjustable "wide grin" cutoff) */
  gr: number;
  /** auto-cull suggestion: 0 none, 1 weaker than a frame of the same moment, 2 unusable */
  cv: number;
  /** quality issues [code, person id | null] */
  ci: [string, number | null][];
  /** for cv=1: the better frame */
  cb: number | null;
  /** 1 if the user kept it (suggestion dismissed) */
  ck: number;
  /** keeper score (higher is better), null before auto-cull ran */
  q: number | null;
}

export interface EventInfo {
  id: number;
  name: string | null;
  auto_name: string | null;
  label_guess: string | null;
  start: number;
  end: number;
  n: number;
  folder_id: number | null;
}

export interface Camera {
  key: string;
  label: string | null;
  shots: number;
  offset_auto: number;
  offset_user: number | null;
  confidence: number | null;
  pairs: number | null;
}

export interface SelectionRules {
  pool: { exclude_rejects: boolean; picks_only: boolean; min_rating: number; eyes_open: boolean; skip_blurry: boolean; skip_culled?: boolean; events: number[] };
  people: { id: number; min: number }[];
  together: { ids: number[]; min: number }[];
  event_balance: "balanced" | "proportional" | "equal" | "ignore";
  one_per_stack: boolean;
  diversity: number;
}

export interface SelectionSummary {
  id: number;
  name: string;
  target: number;
  n: number;
  updated_at: number;
}

export interface Upgrade {
  shot_id: number;
  better: number;
  /** keeper-score lead of the better frame */
  gain: number;
  why: string[];
  /** it fixes a defect of the selected photo (eyes closed, soft, ...) */
  fix: boolean;
  /** how many frames are clearly better */
  options: number;
  /** frames to choose from: the better ones first (better=true), then clean ones about as good */
  choices: { shot_id: number; gain: number; why: string[]; better: boolean }[];
  /** other frames of the same moment, all kinds */
  frames: number;
}

/** an issue or a reason not to suggest a frame: [code, person id | null] */
export type Code = [string, number | null];

export interface FrameFace {
  face_id: number;
  person_id: number | null;
  issues: string[];
}

/** another frame of a selected photo's moment, judged as its replacement */
export interface Frame {
  shot_id: number;
  /** better: clearly better; close: about as good; insel: also in the selection; other: not suggested (see cons) */
  group: "better" | "close" | "insel" | "other";
  gain: number;
  /** what it does better than the selected photo */
  why: string[];
  /** what holds it back */
  cons: Code[];
  in_sel: boolean;
  fix: boolean;
  faces: FrameFace[];
}

export interface Frames {
  shot_id: number;
  in_sel: boolean;
  /** the user chose "keep mine" for this photo */
  skipped: boolean;
  issues: Code[];
  faces: FrameFace[];
  frames: Frame[];
  /** other photos of the same event with the same people or scene */
  more: { shot_id: number; score: number; same_stack: boolean }[];
}

export interface ItemsBody {
  add?: number[];
  remove?: number[];
  lock?: number[];
  unlock?: number[];
  swap_out?: number;
  swap_in?: number;
  unexclude?: number[];
}

export interface ImportReport {
  selection: number;
  names: number;
  matched: number;
  photos: number;
  same_photo: number;
  not_found: string[];
  several: number;
  guessed: { name: string; shot_id: number; as: string | null; how: string; options: number }[];
  secs: number;
}

export interface SelectionDetail {
  id: number;
  name: string;
  target: number;
  rules: SelectionRules;
  items: { shot_id: number; source: string; locked: number; reason: string | null }[];
  excluded: number[];
  default_dest: string;
  coverage: {
    count: number;
    people: { id: number; min: number; have: number }[];
    together: { ids: number[]; min: number; have: number }[];
    events: { id: number; have: number; quota: number }[];
    top_people: [number, number][];
  };
  draft_stats?: Record<string, unknown>;
  /** selected photos with a clearly better frame of the same moment */
  upgrades: Upgrade[];
  /** selected photos whose suggestion the user turned down ("keep mine") */
  upgrade_skipped: number[];
}

export interface Person {
  id: number;
  name: string | null;
  key: number;
  hidden: number;
  cover_face_id: number | null;
  faces: number;
  shots: number;
}

export interface ShotFace {
  id: number;
  x: number;
  y: number;
  w: number;
  h: number;
  score: number;
  size_px: number;
  blink_l: number | null;
  blink_r: number | null;
  smile: number | null;
  person_id: number | null;
  assign: string;
  sim: number | null;
  name: string | null;
  hidden: number | null;
  closed: boolean;
}

export interface BestFace {
  id: number;
  shot_id: number;
  x: number;
  y: number;
  w: number;
  h: number;
  size_px: number;
  score: number;
}

export interface PersonFace {
  id: number;
  shot_id: number;
  sim: number | null;
  assign: string;
  size_px: number;
}

type Columns = { [K in keyof Shot]: Shot[K][] };

export interface Folder {
  id: number;
  root_id: number;
  relpath: string;
  parent_id: number | null;
  name: string;
  role: string;
  label: string | null;
  shots: number;
}

export interface CullSummary {
  open: number;
  reject: number;
  weak: number;
  kept: number;
  reasons: Record<string, number>;
  computed: boolean;
}

const ISSUE_TEXT: Record<string, string> = {
  closed: "eyes closed",
  soft: "face out of focus",
  softer: "softer than a similar frame",
  away: "looking away",
  mouth: "caught mid-word",
  blown: "face blown out",
  dark: "face too dark",
  cut: "face cut off by the edge",
  blurry: "blurry",
  allsoft: "every face out of focus",
  accidental: "accidental frame",
  removed: "removed by you",
  rejected: "rejected",
  suggested: "auto-cull suggests rejecting it",
  missing: "someone from your photo is missing",
  extra: "has a person your photo does not",
  weaker: "weaker overall",
};

const FACE_TAG: Record<string, string> = {
  closed: "eyes closed",
  soft: "soft",
  away: "looking away",
  mouth: "mid-word",
  blown: "too bright",
  dark: "too dark",
  cut: "cut off",
};

/** short tag under a face close-up */
export function faceTag(code: string): string {
  return FACE_TAG[code] ?? code;
}

/** "eyes closed (Priya)" style label for an issue code */
export function issueLabel(code: string, who?: string): string {
  const t = ISSUE_TEXT[code] ?? code;
  return who ? `${t} (${who})` : t;
}

export function issueText(code: string): string {
  return ISSUE_TEXT[code] ?? code;
}

/** the job of the home screen: reading, downloading models, analyzing (one at a time) */
export interface Job {
  running: boolean;
  library?: string;
  stages?: string[];
  stage?: string;
  step?: string;
  done?: number;
  total?: number;
  photos?: number;
  offline?: number;
  finished?: number;
  error?: string | null;
}

export interface HomeInfo {
  version: string;
  open: string | null;
  libraries: { name: string; roots: { path: string; online: boolean }[]; photos: number; analyzed: number; used_at: number }[];
  models_ready: boolean;
  models_mb: number;
  job: Job;
}

export interface CatalogInfo {
  name: string;
  /** identifies this very library, see setLibrary */
  key: string;
  /** false where this account may not create symlinks (Windows without Developer Mode) */
  links: boolean;
  roots: { id: number; path: string; online: boolean }[];
  counts: Record<string, number>;
}

export interface ShotDetail {
  shot: Record<string, unknown>;
  assets: {
    role: string;
    asset: Record<string, string | number | null>;
    files: { id: number; path: string; size: number; missing: boolean }[];
  }[];
}

export type RetouchLook = "light" | "natural" | "strong";

export interface RetouchMark {
  x: number;
  y: number;
  r: number;
}

export interface RetouchSpec {
  marks: RetouchMark[];
  /** face filter strength 0..1 (0 = off) */
  filter: number;
  look: RetouchLook;
}

export interface RetouchShot {
  shot_id: number;
  /** the file the retouch works on: the camera JPEG, or the RAW of a RAW-only photo */
  asset_id: number;
  /** jpeg: the camera JPEG. embedded: the camera's full-size JPEG stored inside the RAW.
   *  developed: the RAW developed and matched to the camera's look (the RAW only holds a small preview) */
  source: "jpeg" | "embedded" | "developed";
  /** URL of the full-size "before" picture */
  base: string;
  w: number;
  h: number;
  faces: { face_id: number; person_id: number | null; box: [number, number, number, number] }[];
  edit: RetouchSpec | null;
  saved_at: number | null;
  output: { path: string; at: number } | null;
  /** spots fixed before on the people in this photo */
  remembered: number;
  model_ready: boolean;
  dest: string;
}

export interface RetouchPreview {
  box: [number, number, number, number] | null;
  key?: string;
  applied: (RetouchMark & { face_id: number; contrast: number })[];
  skipped: number;
}

export interface RetouchSuggestion extends RetouchMark {
  k: number;
  target_id: number;
  target_ids: number[];
  person_id: number;
  contrast: number;
  /** learned chance you keep it (from what you kept on earlier saves) */
  p: number;
  shown: boolean;
  /** why it is hidden: "skipped" (you usually skip it) or "faint" (below the learned contrast bar) */
  why: string;
}

export interface RetouchSuggestions {
  suggestions: RetouchSuggestion[];
  hidden: RetouchSuggestion[];
  learned: { photos: number; answers: number; bar: number; quiet: number };
}

/** The library this tab shows. Photo ids start at 1 in every library, so each request and image URL names it:
 * the server refuses a tab that shows another library, and cached images of two libraries never mix. */
let library = "";
export const setLibrary = (key: string) => void (library = key);
const img = (url: string) => (library ? `${url}${url.includes("?") ? "&" : "?"}lib=${library}` : url);

async function j<T>(url: string, init?: RequestInit): Promise<T> {
  const res = await fetch(url, {
    ...init,
    headers: {
      "content-type": "application/json", "x-cullmate": "1",
      ...(library ? { "x-cullmate-library": library } : {}), ...(init?.headers ?? {}),
    },
  });
  if (!res.ok) {
    let msg = `${res.status} ${res.statusText}`;
    try {
      const body = await res.json();
      if (body?.detail) msg = typeof body.detail === "string" ? body.detail : JSON.stringify(body.detail);
    } catch {
      /* non-JSON error body */
    }
    throw new Error(msg);
  }
  return res.json() as Promise<T>;
}

function toRows(c: Columns): Shot[] {
  const n = c.id.length;
  const out: Shot[] = new Array(n);
  for (let i = 0; i < n; i++) {
    out[i] = {
      id: c.id[i], kind: c.kind[i], folder: c.folder[i], folders: c.folders[i], t: c.t[i], rating: c.rating[i], flag: c.flag[i],
      raw: c.raw[i], jpeg: c.jpeg[i], dup: c.dup[i], p: c.p[i], thumb: c.thumb[i], w: c.w[i], h: c.h[i],
      an: c.an[i], sharp: c.sharp[i], nf: c.nf[i], people: c.people[i], closed: c.closed[i], smile: c.smile[i],
      te: c.te[i], ev: c.ev[i], st: c.st[i], sn: c.sn[i], sb: c.sb[i], name: c.name?.[i] ?? "",
      ex: c.ex?.[i] ?? 0, gr: c.gr?.[i] ?? 0, cv: c.cv?.[i] ?? 0, ci: c.ci?.[i] ?? [], cb: c.cb?.[i] ?? null,
      ck: c.ck?.[i] ?? 0, q: c.q?.[i] ?? null,
    };
  }
  return out;
}

/** What a print / share export produced (mode "print"). */
export interface PrintReport {
  zip: string | null;
  zip_bytes: number;
  bytes: number;
  versions: Record<string, number>;
  raw_rendered: number;
  ok: number;
  small: number;
  low: number;
  failed: number;
  colour: number;
  not_jpeg: number;
  videos_skipped: number;
  flagged: { seq: number; file: string; issues: string[] }[];
  flagged_total: number;
  secs: number;
}

export interface ExportResult {
  dest: string;
  created: number;
  missing: number;
  mode: string;
  edited?: number;
  print?: PrintReport;
}

const post = (body?: unknown): RequestInit => ({ method: "POST", ...(body === undefined ? {} : { body: JSON.stringify(body) }) });
const lib = (name: string) => `/api/home/libraries/${encodeURIComponent(name)}`;

export const api = {
  /** only there when cullmate was started with its home screen (not with "cullmate serve") */
  home: () => j<HomeInfo>("/api/home"),
  job: () => j<Job>("/api/home/job"),
  pickFolder: () => j<{ path: string | null; supported: boolean }>("/api/home/pick-folder", post()),
  createLibrary: (name: string, roots: string[]) => j<{ name: string }>("/api/home/libraries", post({ name, roots })),
  addRoot: (name: string, path: string) => j<{ ok: boolean }>(`${lib(name)}/roots`, post({ path })),
  runLibrary: (name: string, analyze: boolean) => j<Job>(`${lib(name)}/run`, post({ analyze })),
  openLibrary: (name: string) => j<{ ok: boolean }>(`${lib(name)}/open`, post()),
  closeLibrary: () => j<{ ok: boolean }>("/api/home/close", post()),
  quit: () => j<{ ok: boolean }>("/api/home/quit", post()),
  catalog: () => j<CatalogInfo>("/api/catalog"),
  folders: () => j<Folder[]>("/api/folders"),
  shots: async () => toRows(await j<Columns>("/api/shots")),
  shot: (id: number) => j<ShotDetail>(`/api/shots/${id}`),
  cull: () => j<CullSummary>("/api/cull"),
  cullRun: () => j<{ summary: CullSummary; secs: number }>("/api/cull/run", { method: "POST" }),
  cullKeep: (ids: number[], keep = true) =>
    j<{ updated: number; summary: CullSummary }>("/api/cull/keep", { method: "POST", body: JSON.stringify({ ids, keep }) }),
  reveal: (id: number) => j<{ ok: boolean }>(`/api/shots/${id}/reveal`, { method: "POST" }),
  mark: (ids: number[], patch: { rating?: number; flag?: number }) =>
    j<{ updated: number }>("/api/shots/mark", { method: "POST", body: JSON.stringify({ ids, ...patch }) }),
  updateFolder: (id: number, patch: { role?: string; label?: string }) =>
    j<{ ok: boolean }>(`/api/folders/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  people: () => j<Person[]>("/api/people"),
  patchPerson: (id: number, patch: { name?: string; key?: boolean; hidden?: boolean }) =>
    j<{ ok: boolean }>(`/api/people/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  merge: (ids: number[], into: number) =>
    j<{ merged: number }>("/api/people/merge", { method: "POST", body: JSON.stringify({ ids, into }) }),
  suggestions: () => j<{ a: number; b: number; sim: number }[]>("/api/people/suggestions"),
  recluster: () => j<Record<string, unknown>>("/api/people/recluster", { method: "POST" }),
  notSame: (a: number, b: number) => j<{ ok: boolean }>("/api/people/not-same", { method: "POST", body: JSON.stringify({ a, b }) }),
  bestFaces: (id: number, n = 9) => j<BestFace[]>(`/api/people/${id}/best-faces?n=${n}`),
  personFaces: (id: number) => j<PersonFace[]>(`/api/people/${id}/faces`),
  assign: (face_ids: number[], opts: { person_id?: number | null; new_person?: boolean; name?: string }) =>
    j<{ updated: number; person_id: number | null }>("/api/faces/assign", {
      method: "POST",
      body: JSON.stringify({ face_ids, person_id: opts.person_id ?? null, new_person: !!opts.new_person, name: opts.name }),
    }),
  shotFaces: (id: number) => j<ShotFace[]>(`/api/shots/${id}/faces`),
  similar: (faceId: number) => j<{ shot_id: number; face_id: number; sim: number }[]>(`/api/faces/${faceId}/similar`),
  events: () => j<EventInfo[]>("/api/events"),
  patchEvent: (id: number, name: string) => j<{ ok: boolean }>(`/api/events/${id}`, { method: "PATCH", body: JSON.stringify({ name }) }),
  splitEvent: (shot_id: number) => j<Record<string, unknown>>("/api/events/split", { method: "POST", body: JSON.stringify({ shot_id }) }),
  joinNext: (id: number) => j<Record<string, unknown>>(`/api/events/${id}/join-next`, { method: "POST" }),
  resetEventEdits: () => j<Record<string, unknown>>("/api/events/reset-edits", { method: "POST" }),
  cameras: () => j<Camera[]>("/api/cameras"),
  patchCamera: (body: { key: string; offset_user?: number; clear_offset?: boolean; label?: string }) =>
    j<Record<string, unknown>>("/api/cameras", { method: "PATCH", body: JSON.stringify(body) }),
  organize: () => j<Record<string, unknown>>("/api/organize", { method: "POST" }),
  search: (q: string) => j<{ shot_id: number; score: number }[]>(`/api/search?q=${encodeURIComponent(q)}`),
  selections: () => j<SelectionSummary[]>("/api/selections"),
  createSelection: (name: string, target: number) =>
    j<SelectionDetail>("/api/selections", { method: "POST", body: JSON.stringify({ name, target }) }),
  getSelection: (id: number) => j<SelectionDetail>(`/api/selections/${id}`),
  patchSelection: (id: number, patch: { name?: string; target?: number; rules?: SelectionRules }) =>
    j<SelectionDetail>(`/api/selections/${id}`, { method: "PATCH", body: JSON.stringify(patch) }),
  draft: (id: number) => j<SelectionDetail>(`/api/selections/${id}/draft`, { method: "POST" }),
  frames: (id: number, shot: number) => j<Frames>(`/api/selections/${id}/frames/${shot}`),
  selectionItems: (id: number, body: ItemsBody) =>
    j<SelectionDetail>(`/api/selections/${id}/items`, { method: "POST", body: JSON.stringify(body) }),
  alternatives: (id: number, shot: number) => j<{ shot_id: number; score: number; same_stack: boolean }[]>(`/api/selections/${id}/alternatives/${shot}`),
  exportSelection: (id: number, body: { dest?: string; files: string; layout: string; mode: string; edited?: boolean; zip?: boolean }) =>
    j<ExportResult>(`/api/selections/${id}/export`, { method: "POST", body: JSON.stringify(body) }),
  exportProgress: (id: number) => j<{ done: number; total: number; idle?: boolean }>(`/api/selections/${id}/export/progress`),
  importSelection: (text: string, name?: string, selection_id?: number) =>
    j<{ selection: SelectionDetail; report: ImportReport }>("/api/selections/import", {
      method: "POST",
      body: JSON.stringify({ text, name, selection_id }),
    }),
  skipUpgrades: (id: number, ids: number[], on: boolean) =>
    j<SelectionDetail>(`/api/selections/${id}/upgrades/skip`, { method: "POST", body: JSON.stringify({ ids, on }) }),
  deleteSelection: (id: number) => j<{ ok: boolean }>(`/api/selections/${id}`, { method: "DELETE" }),
  retouchStatus: () => j<{ model_ready: boolean; model_mb: number; gpu: boolean; download: { running?: boolean; done?: boolean; error?: string }; dest: string }>("/api/retouch/status"),
  retouchModel: () => j<{ ready: boolean }>("/api/retouch/model", { method: "POST" }),
  retouchShot: async (sid: number) => {
    const r = await j<RetouchShot>(`/api/retouch/shots/${sid}`);
    return { ...r, base: r.base ? img(r.base) : r.base };
  },
  retouchSuggest: (sid: number) => j<RetouchSuggestions>(`/api/retouch/shots/${sid}/suggest`),
  retouchDismiss: (sid: number) => j<{ skipped: number }>(`/api/retouch/shots/${sid}/dismiss`, { method: "POST" }),
  retouchPreview: (sid: number, spec: RetouchSpec) =>
    j<RetouchPreview>(`/api/retouch/shots/${sid}/preview`, { method: "POST", body: JSON.stringify(spec) }),
  retouchSave: (sid: number, spec: RetouchSpec) =>
    j<{ path: string; dest: string; mode: string; spots: number; remembered: number }>(`/api/retouch/shots/${sid}/save`, { method: "POST", body: JSON.stringify({ spec }) }),
  retouchRemoveCopy: (sid: number) => j<{ removed: boolean }>(`/api/retouch/shots/${sid}/remove-copy`, { method: "POST" }),
  retouchForget: (tid: number) => j<{ ok: boolean }>(`/api/retouch/targets/${tid}/forget`, { method: "POST" }),
  retouchReveal: (sid?: number) => j<{ ok: boolean }>(`/api/retouch/reveal${sid != null ? `?sid=${sid}` : ""}`, { method: "POST" }),
  /** cullmate's retouched copies on disk: shot id and when it was saved */
  edits: () => j<{ shot_id: number; at: number }[]>("/api/edits"),
};

export const eventLabel = (e: EventInfo | undefined | null) => (e ? e.name || e.auto_name || `Event ${e.id}` : "No event");

/** "Canon" + "Canon EOS R6" -> "Canon EOS R6", "NIKON CORPORATION" + "NIKON Z 6" -> "NIKON Z 6", "SONY" + "ILCE-7M4" -> "SONY ILCE-7M4" */
export function cameraName(make: string | number | null | undefined, model: string | number | null | undefined): string {
  const mk = String(make ?? "").trim();
  const md = String(model ?? "").trim();
  const brand = mk.split(/\s+/)[0]?.toLowerCase() ?? "";
  if (!md) return mk;
  if (!mk || md.toLowerCase().startsWith(brand)) return md;
  return `${mk} ${md}`;
}

export function fmtOffset(sec: number | null | undefined): string {
  const v = Math.round(sec ?? 0);
  const sign = v < 0 ? "-" : "+";
  const a = Math.abs(v);
  const h = Math.floor(a / 3600), m = Math.floor((a % 3600) / 60), s = a % 60;
  return `${sign}${String(h).padStart(2, "0")}:${String(m).padStart(2, "0")}:${String(s).padStart(2, "0")}`;
}

export function parseOffset(txt: string): number | null {
  const m = txt.trim().match(/^([+-])?\s*(\d+):(\d{1,2})(?::(\d{1,2}))?$/);
  if (!m) return null;
  const v = Number(m[2]) * 3600 + Number(m[3]) * 60 + Number(m[4] ?? 0);
  return m[1] === "-" ? -v : v;
}

export const retouchImg = (key: string) => img(`/img/retouch/${key}.jpg`);
export const assetOriginal = (assetId: number) => img(`/img/original/${assetId}`);
export const faceUrl = (faceId: number, large = false) => img(`/img/face/${faceId}${large ? "?s=384" : ""}`);
export const personLabel = (p: Person | undefined | null) => (p ? p.name || `Person ${p.id}` : "Unknown");

export const thumbUrl = (s: Shot) => img(`/img/thumb/${s.p}`);
/** the retouched copy of a shot, downscaled (size 0: full size); `at` busts the cache after a new save */
export const editedUrl = (id: number, at: number, size: number) => img(`/img/edited/${id}?s=${size}&v=${Math.round(at)}`);
export const previewUrl = (s: Shot) => img(`/img/preview/${s.p}`);
export const originalUrl = (s: Shot) => img(s.jpeg ? `/img/original/${s.p}` : `/img/preview/${s.p}`);

export function fmtTime(t: number | null): string {
  if (t == null) return "no date";
  // Capture times are camera wall-clock stored as if UTC; display them unshifted.
  const d = new Date(t * 1000);
  return d.toISOString().replace("T", " ").slice(0, 19);
}
