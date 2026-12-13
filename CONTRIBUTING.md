# Contributing to cullmate

Thanks for helping. Bug reports, camera support reports and pull requests are all welcome. Help is
especially wanted with RAW formats beyond Sony ARW, reports from Windows PCs, and the CPU-only path.

## Never share private photos

cullmate exists to handle private family photos. Please never attach your own photos, thumbnails, file
names, folder paths or EXIF data to an issue or pull request. cullmate's logs are redacted (opaque IDs,
no paths or file names), so log excerpts and `cullmate stats <catalog>` output are safe to paste. If a
bug needs a sample file, use a public one, for example from [raw.pixls.us](https://raw.pixls.us/).

## Development setup

You need [uv](https://docs.astral.sh/uv/) and Node.js 20+.

```bash
uv sync                                       # Python deps, including dev tools
(cd frontend && npm ci && npm run build)      # builds the UI into src/cullmate/web
uv run pytest -q                              # backend tests (no GPU or models needed)
(cd frontend && npm run check)                # svelte-check / TypeScript
uv run cullmate --help
```

While working on the UI, `npm run dev` in `frontend/` serves it with hot reload; start the backend with
`uv run cullmate serve <catalog>` alongside it.

Keep your test catalogs away from your real data dir with `CULLMATE_HOME=/some/test/dir`.

## The Windows app

CI builds, installs and drives the app on Windows for every pull request
([`windows.yml`](.github/workflows/windows.yml)) and keeps the installer as a build artifact. On a Windows PC:

```powershell
cd frontend; npm ci; npm run build; cd ..
uv sync --group exe
uv run pyinstaller --noconfirm packaging/windows/cullmate.spec      # dist\cullmate\cullmate.exe
iscc /DVersion=0.2.0 packaging\windows\cullmate.iss                # dist\cullmate-setup.exe (Inno Setup)
uv run python packaging/windows/smoke.py -- dist\cullmate\cullmate.exe
```

## Hard rules for changes

These are the project's promises to its users. A pull request that breaks one will not be merged.

1. **Originals are read-only.** Never delete, move, rename, edit or re-save an original, and never write
   sidecar files into a library. Every write goes through `safety.check_write()` in
   [`src/cullmate/safety.py`](src/cullmate/safety.py); the only library write is a retouched copy via
   `safety.check_retouch_write()`.
2. **No network.** The process installs an audit hook ([`src/cullmate/netguard.py`](src/cullmate/netguard.py))
   that blocks DNS and non-loopback connections. Do not add any network use. Model downloads go through
   `models.py` with a pinned SHA-256 checksum.
3. **Logs never contain private data.** Refer to files by opaque IDs. No paths, file names, EXIF values
   or pixels in log lines. Add `log.info` for key state transitions and `log.debug` for detailed tracing.
4. **No external assets in the UI.** No CDNs, web fonts or remote scripts; the CSP blocks them anyway.
5. **Suggestions, never actions.** Anything automatic (culls, better frames, retouch spots) is a
   suggestion the user confirms, and it should learn from what the user keeps.

## Pull requests

- Keep each pull request focused on one change, with tests for new behaviour where practical.
- Make sure `uv run pytest -q`, `npm run check` and `npm run build` pass.
- Screenshots in a pull request must use public or freely licensed images only.
- Update [CHANGELOG.md](CHANGELOG.md) under "Unreleased" for user-visible changes.

## Reporting security issues

See [SECURITY.md](SECURITY.md). Please report privately rather than in a public issue.
