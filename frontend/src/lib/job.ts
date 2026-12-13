import type { Job } from "./api";

export const STAGE: Record<string, string> = {
  scan: "Read the photos",
  models: "Download the AI models (only the first time)",
  analyze: "Look at faces, eyes and sharpness",
  group: "Group people, scenes and moments",
};

const STEP: Record<string, string> = {
  files: "Finding files",
  fingerprint: "Finding duplicates",
  metadata: "Reading capture times",
  thumbnails: "Making thumbnails",
  download: "Downloading",
  analyze: "Analyzing",
  people: "Grouping people",
  scenes: "Comparing scenes",
  cull: "Looking for weak frames",
};

const n = (v: number) => v.toLocaleString("en-US");

/** "Making thumbnails 1,204 of 5,473" */
export function jobText(job: Job): string {
  const what = STEP[job.step ?? ""] ?? "Working";
  if (!job.total) return what;
  if (job.step === "download") return `${what} ${n(Math.round((job.done ?? 0) / 1e6))} of ${n(Math.round(job.total / 1e6))} MB`;
  return `${what} ${n(job.done ?? 0)} of ${n(job.total)}`;
}

export function jobFraction(job: Job): number | null {
  return job.total ? Math.min(1, (job.done ?? 0) / job.total) : null;
}

/** Time left in the current step, from its own speed so far. */
export class Eta {
  private step = "";
  private t0 = 0;
  private d0 = 0;

  text(job: Job): string {
    const key = `${job.stage}/${job.step}/${job.total}`;
    const now = Date.now() / 1000;
    const done = job.done ?? 0;
    if (key !== this.step) {
      this.step = key;
      this.t0 = now;
      this.d0 = done;
      return "";
    }
    const dt = now - this.t0, dd = done - this.d0;
    if (!job.total || dt < 8 || dd <= 0) return "";
    const left = ((job.total - done) * dt) / dd;
    if (left < 60) return "less than a minute left";
    if (left < 5400) return `about ${Math.round(left / 60)} min left`;
    return `about ${(left / 3600).toFixed(1)} hours left`;
  }
}
