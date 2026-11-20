## What and why

<!-- One or two sentences. Link the issue if there is one. -->

## Checklist

- [ ] `uv run pytest -q` passes, and `npm run check` and `npm run build` pass for UI changes
- [ ] No new network access from the cullmate process
- [ ] No writes inside library folders (all writes go through `safety.py`)
- [ ] Logs stay redacted: opaque IDs only, no paths, file names or EXIF
- [ ] Screenshots, if any, use public or freely licensed images only
- [ ] CHANGELOG.md updated under "Unreleased" for user-visible changes
