<script lang="ts" module>
  /** Line icons on a 24px grid (stroke follows the text colour). One small set keeps the look consistent. */
  const PATHS = {
    check: "M4.5 12.5l5 5L19.5 6.5",
    x: "M6 6l12 12M18 6L6 18",
    plus: "M12 5v14M5 12h14",
    search: "M11 4a7 7 0 1 0 0 14 7 7 0 0 0 0-14zM20 20l-4-4",
    pencil: "M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4",
    lock: "M6 11h12v9H6zM8.5 11V8a3.5 3.5 0 0 1 7 0v3",
    folder: "M3 7a2 2 0 0 1 2-2h4l2 2.5h8a2 2 0 0 1 2 2V17a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V7z",
    copy: "M9 9h10v11H9zM5 15V4h10",
    info: "M12 3a9 9 0 1 0 0 18 9 9 0 0 0 0-18zM12 11v6M12 7.5v.5",
    wand: "M4 20L15 9M13 7l4 4M18 3v3M16.5 4.5h3M6 5v2M5 6h2M19 14v2M18 15h2",
    left: "M15 5l-7 7 7 7",
    right: "M9 5l7 7-7 7",
    back: "M19 12H5M11 6l-6 6 6 6",
    down: "M6 9l6 6 6-6",
    export: "M12 15V4M7.5 8.5L12 4l4.5 4.5M5 15v3a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2v-3",
    trash: "M4 7h16M9 7V4h6v3M6.5 7l1 13h9l1-13M10 11v5M14 11v5",
    image: "M4 5h16v14H4zM4 15l4.5-4.5 4 4 2.5-2.5 5 5M15.5 9.5v.01",
    users: "M9 11a3.5 3.5 0 1 0 0-7 3.5 3.5 0 0 0 0 7zM2.5 20c.6-3.4 3.2-5.5 6.5-5.5s5.900 2.100 6.500 5.500M16 4.300a3.500 3.500 0 0 1 0 6.400M18 14.800c1.900.700 3.200 2.500 3.500 5.200",
    stack: "M12 3l9 5-9 5-9-5 9-5zM3 12.500l9 5 9-5M3 17l9 5 9-5",
    keyboard: "M3 6h18v12H3zM7 10v.01M11 10v.01M15 10v.01M7 14h10",
    open: "M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5",
    play: "M7 4.500v15l12-7.500-12-7.500z",
    alert: "M12 4l9 16H3l9-16zM12 10v4.500M12 17.500v.01",
    sparkle: "M12 3l1.900 5.600L19.500 10.500l-5.600 1.900L12 18l-1.900-5.600L4.500 10.500l5.600-1.900L12 3z",
  } as const;
  export type IconName = keyof typeof PATHS | "star";
</script>

<script lang="ts">
  let { name, size = 14, stroke = 1.8, filled = false }: { name: IconName; size?: number; stroke?: number; filled?: boolean } = $props();
  const STAR = "M12 3.200l2.700 5.600 6.100.800-4.500 4.300 1.100 6.100L12 17l-5.400 3 1.100-6.100-4.500-4.300 6.100-.800L12 3.200z";
</script>

<svg class="icon" width={size} height={size} viewBox="0 0 24 24" fill={filled ? "currentColor" : "none"} stroke="currentColor"
  stroke-width={stroke} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
  <path d={name === "star" ? STAR : PATHS[name]} />
</svg>

<style>
  .icon {
    flex: none;
    display: block;
  }
</style>
