# SPEC-055 — Engram auto-curates and publishes (boundary law reversed)

> Implemented across the `SPEC-056` commit series on `feat/review-copyright-loop-discard`
> (`a6493f2` … `70dea20`); this document keeps the plan's `SPEC-055` label. Where this doc and
> the code comments disagree, the code is authoritative and the comment is a typo.
>
> **Status 2026-12-11.** Publishing is implemented behind switches, `auto_curate` defaults off, and
> the two-module split still runs: Engram rips/encodes into staging, CT104 curates and files. The
> principal's ruling is that **Engram becomes the sole entity for the whole pipeline** — rip,
> identify, curate, encode, publish — and the curator is retired, not merely kept as a fallback.
> The cutover plan, the work that transfer still needs and the acceptance gates are below; none of
> it is done yet.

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

## What the curator still owns — the transfer list

These three were "out of scope" while publishing was an experiment. Under the sole-entity ruling
they are **required work before CT104 can be decommissioned**, each with an exit criterion:

| Capability | Today | Exit criterion for Engram ownership |
|---|---|---|
| Spanish subtitle pass (use an on-disc `es` track, else translate) | curator | An accepted Spanish track on every published title, or a `no_spanish` ledger row with the reason; verified on one disc with an es track and one without |
| Supersede / upgrade of a legacy rip | curator | A re-rip of a title already in the library either replaces it under a recorded rule (resolution / codec / source) or is refused with the rule's name; verified on a deliberately inferior re-rip |
| TV `featurettes/` naming (`<series>/featurettes/<Title>.mkv`, S00 only for a catalogued season-0 special) | curator | Featurettes from a TV disc land under `featurettes/` (or the decided S00 form) with no manual move |

Until all three are green *and* the phases below pass, the curator keeps writing and Engram's
publish switches stay off.

## Rollback

Unset `ENGRAM_LIBRARY_PUBLISH_MOVIES` and `ENGRAM_LIBRARY_PUBLISH_TV`, and set `auto_curate=false`.
Engram reverts to organizing into its staging roots and the curator runs unchanged. The staging
copies are never deleted by publishing, so a rollback loses nothing. This is exactly the phase-0
state, so it stays available for the whole cutover: the safest rollback is the configuration that
is already proven.

## Cutover plan

Phases are gated: a phase starts only when the previous one's acceptance criteria hold on the real
library, not in tests. Staging roots and the R-3 audit folders stay for every phase; publishing
never deletes anything.

**Phase 0 — shadow (no writes).** Publish switches unset, curator writes as today. For two discs
(one movie, one TV), diff Engram's computed plan against what the curator actually filed: same
feature choice, same folder names, same extras policy. A difference is a bug in Engram, and this is
where it gets found — not in the library.

*Gate:* zero unexplained plan/file differences on both disc types.

**Phase 1 — first real publish.** `auto_curate=true`, both publish roots set, curator switched to
read-only (it must not file while Engram does). One movie disc and one TV disc, each with a title
already in the library, so the no-resubmission rule is exercised.

*Gate:* exactly one new title per disc; no existing file touched (`mtime` unchanged); marker
present on every published file; no `_discarded/` file filed; ledger rows complete.

**Phase 2 — steady state.** Ten discs, mixed, unattended.

*Gate:* zero manual interventions, zero duplicate titles (TMDB id and title+year), zero overwrites,
every published file traceable to a marker and a ledger row.

**Phase 3 — absorb the transfer list.** Spanish pass, supersede and featurettes naming, one PR
each, tests plus one real disc each. These are the items that currently force two modules to exist.

**Phase 4 — decommission.** The curator's writer role comes out of its configuration; CT104 keeps a
read-only audit role for 30 days (nothing but Engram writes into the library), then is retired.
Both operational skills and the recorded boundary law are updated in the same step, because a stale
"the curator is the only writer" note is how a second writer reappears.

## Acceptance criteria (the whole cutover)

- Every published file has an `.engram-av1.json` marker; publishing without a marker stays
  impossible (`library_publisher` reads the marker first).
- No overwrite, ever: destination exists → refused and logged. `.partial` + size check + atomic
  `os.replace` is already the mechanism; the test that counts is a real collision, not a unit test.
- No re-submission: a title already in the library (TMDB id or normalised title+year) is refused
  with no bypass.
- Nothing is deleted: `_discarded/` titles and staging copies survive publishing.
- One writer: during phases 1-3 the curator's filing is provably off (its logs show no write).
- Ledger row per published file: source staging path, marker, destination, bytes, timestamp.

## Risks and open questions

- **Two writers during the overlap** is the failure mode that duplicates a whole library. The
  curator going read-only is a precondition of phase 1, not cleanup afterwards.
- **NAS permissions**: Engram runs as uid 1000 inside CT111 and must create the destination tree
  under the movie and TV roots; probe with a write before phase 1.
- **Partial publish** on a crash: `.partial` + size check + `os.replace` means a half file never
  appears under the final name — verify it with a deliberately interrupted copy.
- **Open (principal):** is a missing Spanish track publish-blocking or publish-and-flag (today:
  flag in the ledger)? What replaces a legacy rip — resolution, codec, source quality, or a manual
  decision? Is CT104 retired entirely, or does it keep a translation/audit role? Publish
  notifications per file or per disc?

## Work breakdown

| Item | Scope | Verification |
|---|---|---|
| W1 | publish hardening: collision proof, interrupted-copy proof, permission probe | real disc + injected collision |
| W2 | ledger: one row per published file, written by Engram | ledger vs library diff |
| W3 | Spanish subtitle pass | disc with es track, disc without |
| W4 | supersede / upgrade rule | deliberately inferior re-rip |
| W5 | TV `featurettes/` naming | TV disc with extras |
| W6 | curator read-only switch + decommission runbook | phase 2 audit, then phase 4 |

Each item is its own PR with tests, stacked on this branch until it merges to `main`.
