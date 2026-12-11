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

## The pipeline — the principal's definition (2026-12-11)

This is the workflow Engram must own end to end, in his words and order. Anything that is not
Engram acting at one of these eight points is a temporary arrangement, not the design.

1. Disc is inserted.
2. Engram detects the disc.
3. Checks whether there is enough space for the rip.
   **a.** If yes, start ripping.
   **b.** If not, first try to remove completed jobs still on the ripping drive. If there is still
   not enough space, stop, flag it and send a Discord message.
4. Start ripping the titles. The new feature — disc menu analysis — decides which titles are worth
   saving: the main feature plus the extras.
5. After ripping, ask for review; with no action from the principal, start automatically and check the
   low-confidence titles with deep-ID.
6. Start encoding according to the classifier.
7. **Spanish rule.** A title without any Spanish subtitle first translates from another language,
   English first. If there is no subtitle at all, transcribe the audio (as has been done before).
8. The encoded, classified media is moved into the Jellyfin library.

### Where Engram stands against each step

| # | Step | Engram today (verified on `enc-01d`) | Gap |
|---|---|---|---|
| 1-2 | insert / detect | drive detection and job creation are upstream behaviour | none |
| 3a | capacity gate | `job_manager.rip_capacity_refusal`: refuses the rip unless the staging disk clears `ENGRAM_MIN_RIP_FREE_BYTES` plus the selected titles' sizes (SPEC-052) | none |
| 3b | reclaim, then refuse | reclaim exists only **after** a job finishes: `CleanupService.prune_verified_staging` prunes a job's staging once every file is verified on the NAS. Nothing reclaims at the refusal point | **W7** — on refusal, prune verified completed staging, re-measure and retry once; still short → stop + Discord with the numbers. The prune must stay behind the NAS-verification guard, or this deletes rips |
| 4 | title-worth analysis | heuristics + catalogue, not menu reading: `trash_classifier` (copyright loop ≤ 15 min with 0 audio; trailer ≤ 4 min and two agreeing signals), `auto_curate` feature pick (cut nearest TMDB runtime), LLM trailer verdict over the transcript, pre-rip SKIP of loops and catalogue trailers, extras that follow their feature on publish | **W9** — no disc menu/structure parser exists (BD-J/DVD navigation). Confirm whether "menu analysis" means reading the disc's menus or the current catalogue+transcript analysis is what he intends |
| 5 | review with timeout, deep-ID on low confidence | `auto_curate_review_timeout_minutes` (default 180) auto-resolves a held movie using the machine's already-selected feature | **W8** — deep-ID is not in Engram at all (`grep deep_id backend/app` is empty); it is a curator capability. Port it or retire it deliberately |
| 6 | encode per classifier | `codec_classifier` + post-organize encode hook, hardware AV1 on Intel | none |
| 7 | target-language rule (Spanish for this install) | **not in Engram.** ASR/Whisper exists for matching and trailer verdicts (`matcher/asr_*`, `transcription_prewarm`), and there is no subtitle generation or translation path. The curator owns it today (its skill §5.7: on-disc Spanish wins, else translate, `es-419` sidecar, ASR transcript when no subtitle exists) | **W3 (#18)** — the biggest transfer: on-disc target language → else translate (English first) → else transcribe the audio → sidecar, all inside Engram. **Configurable target language, not a Spanish branch in the code** |
| 8 | publish to the library | `library_publisher`: marker-gated, `.partial` + size check + atomic replace, no overwrite, no re-filing, nothing deleted, behind `auto_curate` + `ENGRAM_LIBRARY_PUBLISH_MOVIES`/`_TV` | mechanism is sound; the *destination and the follow-up* need Jellyfin configuration (**W10 / #25**): server URL, API key, and the movies/series library paths |

Read the table as the honest state: steps 1, 2, 3a, 6 and 8 work; step 4 is covered by analysis
rather than menu reading; step 5 is half there; step 3b and step 7 are not there at all.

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

| Item | Scope | Verification | Issue |
|---|---|---|---|
| W1 | publish hardening: collision proof, interrupted-copy proof, permission probe | real disc + injected collision | — |
| W2 | ledger: one row per published file, written by Engram | ledger vs library diff | #21 |
| W3 | target-language rule (configurable; `es-419` on this install): on-disc target → translate (English first) → transcribe the audio → sidecar | disc with the target track, disc with English only, disc with no usable subtitle, and the same build switched to another language | #18 |
| W4 | supersede / upgrade rule — needs the Jellyfin item, not just the file | deliberately inferior re-rip | #22 |
| W5 | TV `featurettes/` naming + targeted refresh | TV disc with extras | #23 |
| W6 | curator read-only switch + decommission runbook | phase 2 audit, then phase 4 | — |
| W7 | reclaim before refusing: prune verified completed staging, re-measure, retry once, then stop + Discord | a disc that only fits after the prune; a disc that fits after nothing | #19 |
| W8 | deep-ID on low-confidence titles — port the curator's capability into Engram or retire it deliberately | a deliberately mislabelled disc | #20 |
| W9 | title-worth analysis: confirm what "disc menu analysis" means (menu/structure reading vs the existing catalogue + transcript analysis) and close the difference | one movie disc and one TV disc with extras | in progress elsewhere |
| W10 | Jellyfin integration: server URL, API key, movies/series library paths, item lookup, targeted refresh, Overview write, delete-on-order | connect + lookup + refresh against the real server | #25 |

Each item is its own PR with tests, stacked on this branch until it merges to `main`. The items with
an issue number are filed on the fork repo as `enhancement` issues; they are converted into features
when picked up, so the issue is the intake and this table is the plan. W1 and W6 stay here as
verification and decommission work rather than feature requests, and W9 (pipeline step 4) is already
being built in a separate session.

## Configuration surface (nothing hardcoded, per principal 2026-12-11)

The pipeline must be portable to another installation, so every value that is specific to this
household is a setting:

| Setting | Used by | Default |
|---|---|---|
| `target_subtitle_language` | W3 | `es-419` here, empty disables the rule |
| `target_subtitle_variants` | W3 | `es`, `es-ES`, `es-419`, `spa` |
| `subtitle_translation_source_preference` | W3 | `en`, then any |
| `subtitle_style_guidance` | W3 | Latin-American Spanish style, as data |
| `jellyfin_url`, `jellyfin_api_key` | W10, W4, W5 | unset; key stored as a secret like `tmdb_api_key` |
| `jellyfin_movies_library_path`, `jellyfin_tv_library_path` | W10, W4, W5 | unset; supersede the `ENGRAM_LIBRARY_PUBLISH_*` env vars as the source of truth |
| `jellyfin_movies_library_id`, `jellyfin_tv_library_id` | W10 | blank; resolved from the path |
| `jellyfin_scan_after_publish` | W10 | `true` |
| `supersede_policy`, `supersede_require_explicit_order` | W4 | ordered rule, explicit order required |
| `featurettes_naming`, `write_featurette_overviews` | W5 | `featurettes/` form, Overviews off |

The test for "configurable" is not that the field exists: it is that changing it changes behaviour on
the same build. W3 carries that as an acceptance criterion (same build, different language), and W4/W5
carry it for the library paths and the API credentials.
