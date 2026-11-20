# Security policy

## Supported versions

Only the latest 0.x release receives fixes.

## Reporting a vulnerability

Please report privately through GitHub: open the repository's **Security** tab and choose
**Report a vulnerability**. Do not open a public issue for security problems, and do not include
private photos, file names or paths in the report.

You should get a first reply within a week. Once a fix is released, the report will be credited unless
you prefer otherwise.

## In scope

cullmate's privacy promises are its security boundary. Examples of what counts:

- Any way to make the cullmate process contact a non-loopback host, other than the checksum-pinned model
  download.
- Any write, rename or delete inside a library folder, other than a retouched copy in a `retouched/`
  folder that cullmate created.
- Exposing the UI or API beyond `127.0.0.1`: Host header checks, DNS rebinding, cross-site requests
  that change state.
- Path traversal or arbitrary file reads through the API.
- Library paths, file names or EXIF data leaking into logs.
- Bypassing a model checksum.

## Out of scope

- Attacks that need local access as the same user who runs cullmate (that user can read the photos
  anyway).
- The licence terms or behaviour of the third-party models themselves.
