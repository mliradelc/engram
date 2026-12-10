# SPEC-055 — Engram auto-curates and publishes (boundary law reversed)

> Implemented across the `SPEC-056` commit series on `feat/review-copyright-loop-discard`
> (`a6493f2` … `70dea20`); this document keeps the plan's `SPEC-055` label. Where this doc and
> the code comments disagree, the code is authoritative and the comment is a typo.

## Problem

The Engram → CT104 curator handoff has failed repeatedly and each failure is a full stop:

- The flat NAS encode directory (`ENGRAM_ENCODE_PUBLISH_DIR`) is keyed by basename, so extras
  from different discs collide and overwrite one another.
- Passthrough `.engram-av1.json` markers make the curator's `validate-plan` fail with a
  "file coverage mismatch".
- Movie jobs never called the encode hook, so every movie sat at `awaiting_encode`.
- A TV disc misclassified as `content_type: movie` opened no review gate and locked out every
  corrective endpoint.
- Collecting an encode was still a manual, per-file plan even when the handoff worked.

Patching the handoff piecemeal keeps the failure surface. This spec removes it for the
identified/curated path: Engram identifies, selects the feature and extras, drops trash, and
publishes finished encodes to Jellyfin itself.

## Decision — the boundary law is reversed

Old law (both `engram-ripper-ops` §1 and `disc-library-curator` §1), verbatim:

> "Anyways of who say what, only the encoded videos that where curated and identified can go to
> the jellyfin library. Engram only can rip, encode and left the media ready for the curator
> skill."

New law:

> "Engram curates and identifies; only files with an encode record are published, never
> overwriting."

The curator is **legacy / rollback only** until cutover is proven on two real discs. It must not
re-file files that already exist under the Jellyfin root. The staging handoff folders stay (audit
ledger rule R-3); nothing is deleted by this change.

## Switches

| Switch | Default | Meaning |
|--------|---------|---------|
| `auto_curate` (AppConfig / API) | `False` | Master opt-in for automatic feature/extras/trash decisions. Off = today's review-first behaviour. |
| `ENGRAM_LIBRARY_PUBLISH_MOVIES` | unset | Jellyfin movies root (e.g. `/media/movies`). Unset = publishing disabled. |
| `ENGRAM_LIBRARY_PUBLISH_TV` | unset | Jellyfin TV root (e.g. `/media/tv`). Unset = publishing disabled. |

`auto_curate` gates *decisions*; the two env vars gate *publishing*. Both must be set for a file to
reach the library automatically. Publishing a file with no encode marker is impossible by
construction (`library_publisher` reads the marker first).

## Trash rules (`backend/app/core/trash_classifier.py`)

A title is trash only when every available signal agrees; otherwise it follows the normal
feature/extras path, where review still catches it. Catalogue text is DATA — matched against a
fixed pattern, never interpreted. The longest title on a disc is never trash.

- **Copyright loop** — 0 audio streams while a sibling title has audio, and `0 < duration ≤ 15 min`
  (`COPYRIGHT_LOOP_MAX_SECONDS = 15 * 60`). An anti-piracy warning loop.
- **Trailer** — `0 < duration ≤ 4 min` (`TRAILER_MAX_SECONDS = 4 * 60`) AND either TheDiscDB tags
  the title `Trailer`, or TheDiscDB tags it `Extra` *and* its catalogue name matches
  `\b(trailers?|teasers?|tv spots?|previews?|sneak peeks?)\b` (case-insensitive). A trailer needs
  two agreeing signals (duration + catalogue); a name alone is too weak.
- **Never trash**: the longest title; anything TheDiscDB types `MainMovie` or `Episode`; a lone
  title on a disc; a disc with no audio anywhere (that scan is blind, not a disc of silent loops).
- **Sink**: pre-rip loops and catalogue trailers are `SKIP`ped before the rip. Post-rip trailers
  (LLM verdict over the Whisper transcript) move to `<rip>/_discarded/`. Nothing is deleted. A
  discarded title is recorded under `discard_reason` (`copyright_loop` | `trailer`) and is never
  filed — not even as an extra. The allowlist is `trash_classifier.TRASH_CLASSES`, mirrored by
  `routes.DiscardReason` and pinned by `tests/unit/test_discard_reason_allowlist.py`.

## Out of scope (explicit, not silently dropped)

- The Spanish subtitle pass (on-disc use, else translation) stays with the curator for now. When
  publishing is enabled, a file without an accepted Spanish track is published and flagged in the
  ledger, not blocked.
- Supersede / upgrade decisions (replacing a legacy rip) stay with the curator.
- TV `featurettes/` naming (`<series>/featurettes/<Title>.mkv`, S00 only for a catalogued
  season-0 special) is not yet automated on the publish path.

## Rollback

Unset `ENGRAM_LIBRARY_PUBLISH_MOVIES` and `ENGRAM_LIBRARY_PUBLISH_TV`, and set `auto_curate=false`.
Engram reverts to organizing into its staging roots and the curator runs unchanged. The staging
copies are never deleted by publishing, so a rollback loses nothing.
