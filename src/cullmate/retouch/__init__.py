"""Skin retouch: natural, local-only removal of temporary blemishes (pimples, red marks) on one person's
faces, written as NEW JPEGs outside the library. See docs/RETOUCH_RESEARCH.md (sections 4, 6, 7).

Modules: facemap (canonical face map), detect (spots), aggregate (same spot across photos), correct
(natural colour evening + small fills), engine (per photo), service (catalog workflow), jpeg_splice.
The vendored data/canonical_face_model.obj is from MediaPipe (Apache-2.0)."""
