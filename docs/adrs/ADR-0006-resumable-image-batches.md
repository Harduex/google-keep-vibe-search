# ADR-0006 — Resumable CLIP image batches

**Date:** 2026-11-29 (as-built: 2026-11-29)

**Status:** Accepted.

**Scope:** Image embedding inference and cache publication in ImageProcessor; extends ADR-0005 tracing.

## Summary

CLIP processes up to 32 preprocessed images per inference call. Each completed batch is committed through the existing SQLiteVectorStore.upsert surface after checking the corpus generation inside the writer transaction. Restart reuses profile-scoped, digest-keyed vectors already saved. Imported documents, attachments, and text vectors are preserved.

Image index references and readiness are published only after the full pass and another generation check. Unreadable images are skipped individually. Inference and storage failures mark the build failed, preserve earlier committed batches, and stop the pass. A stale worker cannot publish a ready index.

Terminal progress reports current, total, reused, saved, and skipped counts. No filenames, image bytes, note text, or private error messages are printed. Single-image upload search reuses the same normalization helper.

## Verification

37 affected image, derived-state, search-wiring and redaction tests pass. Regression cases cover batch boundaries, per-image failures, deduplication, a failed later batch followed by reopening SQLite and resuming, and corpus changes during inference. The real production encoder processed generated tensors on the RTX 3060: 64 images took 0.300 seconds at batch size 1 and 0.054 seconds at batch size 32 (5.58x); minimum cosine similarity between outputs was 1.000000. These inference-only measurements exclude SQLite reads and CPU image decoding. No real notes or images were processed during verification.

## Plan to as-built

The implementation reuses existing profiles, vector writes, and final publication without schema changes. CPU preprocessing remains sequential; decoding and SQLite throughput remain profiling follow-ups if they limit end-to-end performance. Completed planning artifacts remain in Git history.
