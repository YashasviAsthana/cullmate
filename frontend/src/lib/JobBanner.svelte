<script lang="ts">
  import { api, type Job } from "./api";
  import Icon from "./Icon.svelte";
  import { Eta, jobText } from "./job";
  import { app } from "./state.svelte";

  /** Progress of an analysis that runs while its library is open. */
  let job = $state<Job | null>(app.home?.job.running ? app.home.job : null);
  let eta = $state("");
  const est = new Eta();
  const mine = $derived(job && job.library === app.catalog?.name);

  $effect(() => {
    if (!job?.running) return;
    const t = setInterval(async () => {
      const s = await api.job().catch(() => null);
      if (!s) return;
      eta = est.text(s);
      job = s;
    }, 2000);
    return () => clearInterval(t);
  });
</script>

{#if job && mine}
  <div class="jobbar" role="status">
    {#if job.running}
      <span class="spinner"></span>
      <span><b>{jobText(job)}</b>{eta ? `, ${eta}` : ""}. You can browse and rate meanwhile; people, events and suggestions appear when it is done.</span>
    {:else if job.error}
      <Icon name="alert" size={15} />
      <span><b>The analysis stopped.</b> {job.error} Finished photos are saved: go back to your libraries and choose Update to continue.</span>
    {:else}
      <Icon name="check" size={15} stroke={2.4} />
      <span><b>The analysis is done.</b> Reload to see people, events and suggestions.</span>
    {/if}
    <span class="grow"></span>
    {#if !job.running && !job.error}<button class="primary sm" onclick={() => location.reload()}>Reload</button>{/if}
    {#if !job.running}<button class="quiet sm" onclick={() => (job = null)} aria-label="Dismiss"><Icon name="x" size={13} /></button>{/if}
  </div>
{/if}

<style>
  .jobbar {
    display: flex;
    align-items: center;
    gap: 10px;
    padding: 6px 8px 6px 14px;
    background: var(--accent-bg);
    border-bottom: 1px solid var(--line);
    color: var(--fg-2);
    font-size: 12.5px;
  }
  .jobbar :global(.icon),
  .spinner {
    color: var(--accent);
  }
  .jobbar .primary {
    color: var(--on-accent);
  }
  b {
    color: var(--fg);
    font-weight: 600;
  }
  .grow {
    flex: 1;
  }
</style>
