# SPEC-058 — Read the disc's own structure (Phase 1 of the disc-menu mapping)

**Status:** implement Phase 1 only. Phases 2 (menu labels / OCR) and 3 (DVD) are **out of scope**.
§8a records **P2-0**, the Phase-2 prerequisite (capture the disc's navigation and menu assets), as a
design record — it is not part of Phase 1 and is not implemented by it.
**Source plan:** `/home/hermes/.hermes/plans/2026-12-11_132017-engram-disc-menu-mapping.md` (written by a
previous session against tree `a11bb1225`; its line numbers and two of its code sites do **not** match
this tree — see §4).
**Branch:** `feat/disc-structure-map`, cut from the tree the service currently runs (`enc-01d`).

---

## 1. Goal

Engram infers what a disc's titles are from duration, size and bitrate. It cannot answer:

* which title corresponds to which playlist on the disc,
* which titles are the *same content* carrying a different audio language (a language variant, not a duplicate),
* which playlists carry real content and never became a ripped title (a lost title).

Phase 1 gives it the first two answers plus the loss alarm, by reading the disc's own
`BDMV/PLAYLIST/*.mpls`. It is **evidence capture**: it may add a review reason and annotate a title, and
it must never select, discard, rename, delete or file anything. Every parser fails soft (`None` / `[]`),
so a disc that cannot be read behaves exactly as today.

Non-goals: menu labels, OCR, libbluray/mpv/tesseract, DVD `VIDEO_TS`, publisher naming.

---

## 2. Where to work, and how to run things

Work **only** in this clone: `/home/hermes/.hermes/engram-live` (git repo, branch
`feat/disc-structure-map`).

**Never edit `/opt/engram/src` on CT111** — that tree is bind-mounted into the running service
(`/opt/engram/src/backend → /app`). Deployment is the orchestrator's job, not this task's.

The runtime image ships no `pytest`/`uv`/`ruff`. Tests and lint run in a purpose-built overlay image
(`engram:test`, same base as the service) against a synced copy of this clone:

```bash
# whole unit suite (default), or any pytest arguments:
/home/hermes/.hermes/engram-ci/run-tests.sh                       # tests/unit -q
/home/hermes/.hermes/engram-ci/run-tests.sh tests/unit/test_disc_structure.py -q

# lint gate — BOTH commands are required gates (ruff check is not ruff format):
/home/hermes/.hermes/engram-ci/lint.sh
```

`run-tests.sh` streams this clone to CT111 (`/opt/engram/ci`) and runs pytest on Python 3.11 in the
image. It takes ~5 s for a small shard, a few minutes for the full unit suite. If a run needs longer
than the shell call allows, write the output to a file and poll it — do not report a partial count.

Alembic: verify against a **temporary database file**, never `/config/engram.db`:

```bash
cd /home/hermes/.hermes/engram-live/backend
/opt/venv-ish  # not available here — use the container:
ssh root@192.168.2.25 "docker run --rm -v /opt/engram/ci:/src -w /src/backend \
  -e ENGRAM_DB=/tmp/alembic-check.db engram:test -c 'alembic upgrade head && alembic downgrade -1 && alembic upgrade head'"
```

---

## 3. Verified facts in this tree (do not re-derive; re-check only if a line refuses to match)

| Fact | Anchor |
|---|---|
| Scan is MakeMKV; `Extractor.scan_disc(source, log_dir=None, *, job_id=0)` returns `(list[TitleInfo], disc_name)` | `backend/app/core/extractor.py` → `async def scan_disc`, `_scan_disc_unlocked` |
| `Extractor` holds **no** DB session and **no** `DiscJob`; it gets a `job_id` int only | same |
| `scan_disc` has two production callers: `backend/app/services/job_manager.py` and `backend/app/services/identification_coordinator.py` | `grep -n 'scan_disc(' backend/app --include=*.py` |
| `TitleInfo` (analyst dataclass) carries `index, duration_seconds, size_bytes, chapter_count, name, video_resolution, source_filename, segment_count, segment_map, disc_title, audio_languages, subtitle_languages` | `backend/app/core/analyst.py` → `class TitleInfo` |
| `DiscTitle` (SQLModel) is the persisted per-title row: `title_index`, `duration_seconds`, `file_size_bytes`, `match_details`, `state`, … | `backend/app/models/disc_job.py` → `class DiscTitle` |
| `DiscJob` has `backup_status`, `backup_path`, `source_spec` | same file, `class DiscJob` |
| `DiscSource` has `kind`, `value`, `_scheme`, `_drive_id` — **no** `mount_root` | `backend/app/core/disc_source.py` → `class DiscSource` |
| `analyst._content_key()` already exists and keys Blu-ray titles on `segment_map` clips; it dedupes parts in `_detect_play_all_by_sum` | `backend/app/core/analyst.py` → `_content_key`, `_detect_play_all_by_sum` |
| `select_movie_main_feature(titles, runtime_minutes, *, min_feature_duration=…, prefer_runtime_cut=False)` has the SPEC-056 `auto_curate` path | same file |
| `find_movie_extras_before_rip(titles: list[tuple[int,int]], *, min_feature_duration=…, main_movie_indices=None) -> dict[int, str]` returns *skip reasons*; it has no `TitleInfo`, no `review_reason`, no structure | same file |
| `AppConfig` fields use `Field(default=…, sa_column_kwargs={"server_default": text("…")})` | `backend/app/models/app_config.py` |
| Migrations live in `backend/migrations/versions/`; `down_revision` is annotated `str \| Sequence[str] \| None`; there are 36 revisions — run `alembic heads` for the true head | `ls backend/migrations/versions` |
| API: `TitleResponse` in `backend/app/api/routes.py`; titles endpoint `GET /jobs/{job_id}/titles` | `grep -n 'class TitleResponse\|def job_titles' backend/app/api/routes.py` |
| Unit tests: `backend/tests/unit/`, `pytest.ini` sets `addopts = -m "not real_data"` | `backend/pytest.ini` |
| Fork CI requires a README bullet for fork-only paths/env vars (`Fork README Check`); root `SPEC-*.md`, `docs/`, `scripts/`, `.github/`, tests are exempt | `backend/scripts/check_fork_readme.py`, `CLAUDE.md` → *Fork divergence documentation* |

---

## 4. Corrections to the source plan — these override it

**C1 — the MPLS `PlayItem` byte offsets in the source plan are wrong by one byte.**
The plan puts `IN_time` at body offset 11 and `OUT_time` at 15. The actual layout (libbluray
`mpls_parse.c` `_parse_playitem`, and the BDMV structure reference) is:

| Offset (within the PlayItem body, after its `u16 length`) | Field |
|---|---|
| 0–4 | clip stem, 5 ASCII digits (`00029`) |
| 5–8 | codec identifier (`M2TS`, or `FMTS`) |
| 9 | reserved |
| 10 | bit 4 `is_multi_angle`, low nibble `connection_condition` |
| 11 | `ref_to_STC_id` (1 byte) |
| 12–15 | `IN_time`, `u32` big-endian, 45 kHz ticks |
| 16–19 | `OUT_time`, `u32` big-endian, 45 kHz ticks |
| 20–27 | `UO_mask_table` |
| … | rest — skip to `2 + length` |

So: read `IN` from body`[12:16]` and `OUT` from body`[16:20]`; treat a body shorter than 20 bytes as
malformed (`None`), and always advance by the declared length. **The synthetic fixture must build
bytes to this layout**, including the reserved and `ref_to_STC_id` bytes — a fixture that mirrors a
wrong parser proves nothing. Also validate the codec identifier (`M2TS` / `FMTS`) and reject anything
else, and reject a header shorter than 40 bytes or a `PlayList()` start address outside the buffer.

PlayList() itself: `u32 length` at the address the header gives, then 2 reserved bytes, then
`u16 number_of_PlayItems`, `u16 number_of_SubPaths`, then the items. Header: `MPLS`, 4-byte version
(`0200`/`0300`), `u32 playlist_start`, `u32 mark_start`, `u32 extension_start`, 20 reserved bytes.

**C2 — `P1-5` (the real-disc join-key gate) cannot be run in this session: the drive has no medium.**
Do not fake it, do not write a test that claims it. Implement everything else, keep the map inert
(mapping is by clip id only and nothing consumes it for decisions), and leave `P1-5` as an open gate
the orchestrator runs when a disc is inserted.

**C3 — `P1-8`'s hook cannot live in `Extractor`.** `scan_disc` has no session and no `DiscJob`.
The capture call must go where a DB session and the job exist — the caller that scans and persists
titles (`job_manager.py` and/or `identification_coordinator.py`; find the exact site and report it).
The persisted `DiscTitle` rows carry `source_filename` (equivalently the title's clip stem); if only
`TitleInfo` objects are in hand at the hook point, build the rows from those. State in your report
which call site you used and why the other one was unsuitable.

**C4 — `DiscSource` has no `mount_root`.** Do not invent one. `structure_root` resolution order:
completed backup (`job.backup_status == "completed"` and `job.backup_path`) → the mounted disc
(`mount_disc_readonly()`, Stage 3) → nothing (log at INFO, return 0, never raise).

**C5 — `find_movie_extras_before_rip` cannot carry the coverage-gap warning** (it returns skip
reasons and never sees `TitleInfo` or a review reason). Put the "playlist with no ripped title"
warning where a movie's `DiscAnalysisResult.review_reason` is actually composed — locate it in
`analyst.py` and report the symbol you used. It must **append** to an existing reason, never replace
it, and only when structure rows exist for the job.

**C6 — `analyst._content_key()` already exists.** Do not rename or modify it. Your language-variant
grouping is a separate function in `disc_structure.py`. Guard against changing existing behaviour:
same content **and** the same audio-language set must behave exactly as today (no new review), and
`prefer_runtime_cut=True` (auto-curate) must still resolve what it resolves today for discs without
language variants.

**C7 — `TitleResponse` has no `menu_label` source in Phase 1.** `menu_label` lives on the new
`DiscPlaylist` rows, not on `DiscTitle`. Do not add columns to `disc_titles`. If you expose
`playlist_id` / `menu_label` / `language_variant_of` on `TitleResponse`, populate them in the titles
endpoint by joining the playlist rows (read-only). If that turns out invasive, expose them only on the
new `/structure` endpoint and say so in the report — do not invent a column.

**C8 — no new runtime dependency in Phase 1.** `disc_structure.py` uses only `struct`, `dataclasses`,
`pathlib`, `subprocess` (Stage 3 mount only) and `logging` via callers. No `libbluray`, no OCR.

**C9 — the join key is the playlist id, and `source_filename` is not always a clip** (verified after
Stage 1 against real scan fixtures, e.g. `tests/unit/test_discdb_classifier.py` → `BLUEY_SCAN`, which
carries `00002.mpls` for one title and `00002.m2ts` for another on the same disc). MakeMKV's TINFO 16
names either the playlist a Blu-ray title was ripped from (`NNNNN.mpls`) or a bare clip
(`NNNNN.m2ts`). So a title maps to a playlist by **its own source stem when that stem is a playlist
id**, and only falls back to clip matching (segment map / bare clip) when it is not. `coverage_gaps`
must treat a playlist as covered by any of: a title ripped from it, a title whose segment map names
one of its clips, a bare `.m2ts` title of one of its clips, or a clip of a playlist a title was ripped
from. Taking the source plan's wording literally ("the first clip id equals the `source_filename`
stem") would mark every ripped playlist as a lost title — do not.

**C10 — the migration check needs a schema, and the setting is `DATABASE_URL`.** There is no
`ENGRAM_DB` setting (`Settings.database_url` reads `DATABASE_URL`). `alembic upgrade head` on a
*empty* database fails at revision `bdedeca4d1be` (`NoSuchTableError: disc_titles`) because the
baseline revision is a no-op and the app's startup creates tables first. To verify a revision:
build the schema, `alembic stamp <parent>`, `upgrade head`, `downgrade -1`, `upgrade head` — on a
temp database file. Follow the existing revision style, including the `table_exists` /
`index_exists` guards from `app.migration_guards` (Stage 2's `de8604d8f3f7` is the model to copy).

**C11 — `backup_reconcile.py` is not a session template.** It is pure functions. Copy the synchronous
session pattern from `backend/app/services/config_service.py` instead.

**C12 — `capture()` takes a *synchronous* `sqlmodel.Session`,** because the call sites hold an
`AsyncSession` and an async session cannot be used from `asyncio.to_thread`. The hook must open
`Session(_get_sync_engine())` inside the thread; do not pass the caller's async session through.

**C13 — clip fallback joins only on an exact clip set.** A title that is not ripped from a playlist
maps onto a playlist only when that playlist plays *exactly* its clips (bare `.m2ts` stem plus segment
map). "First playlist that contains the clip" would label a play-all as one episode. A bare
`00002.m2ts` never joins playlist `00002`. Each playlist names at most one title, each title at most
one playlist, and a stem join takes precedence over a clip join.

**C14 — `reset-all-jobs` must clear the new rows too.** The debug route deletes jobs and titles but
not `DiscPlaylist`; foreign keys are not enforced and SQLite can reuse a job id, so a later job could
inherit stale rows. Add `DiscPlaylist` to that route's deletions in Stage 4.

**C15 — `00000` is not a stub (found on the real EYES_WIDE_SHUT disc).** The source plan (and Stage 1)
skip `.mpls` `00000` as "the first-play stub", but on this disc `00000` is the 9541-second feature with
38 chapters and MakeMKV reports `t00  src=00000.mpls`. **Remove the id-based skip entirely**: keep every
playlist that parses, and let the duration floor (`min_seconds`, 300 s) decide what counts as content at
the consumer. A genuine logo/warning stub parses as a few seconds and is filtered there; skipping by id
makes the film itself invisible and would make a disc whose only content is `00000` read as "no
structure". Update the Stage-1 test that asserts the skip.

**Real-disc gate evidence (P1-5, 2026-12-11, disc in drive, container stopped).** Read-only
`makemkvcon info` + the Stage-1 reader on the same disc:

```
t00 2:39:01 38ch 00000.mpls   -> playlist 00000  9541 s
t01 0:05:30 33ch 00031.mpls   -> playlist 00031   330 s
t02 0:43:08  3ch 00039.mpls   -> playlist 00039  2588 s (play-all, 3 clips)
t03 0:35:19  3ch 00040.mpls   -> playlist 00040  2119 s (play-all, 3 clips)
t04 0:13:59      00051.m2ts   -> playlist 00034   839 s (single clip 00051)
t05 0:13:24      00052.m2ts   -> playlist 00035   804 s
t06 0:15:44      00053.m2ts   -> playlist 00036   944 s
t07 0:20:19      00054.m2ts   -> playlist 00037  1219 s
t08 0:04:03      00055.m2ts   -> playlist 00038   243 s
t09 0:08:43      00056.m2ts   -> playlist 00041   523 s
t10 0:18:29      00057.m2ts   -> playlist 00042  1109 s
t11 0:08:07      00058.m2ts   -> playlist 00043   487 s
```

Every duration agrees to the second, the four `.mpls` titles join by stem, and the `.m2ts` titles join
only through their clip — `00051.m2ts` belongs to playlist `00034`, **not** to the 2588 s play-all that
also contains clip `00051`. That is why the clip fallback must require an exact clip set (C13). It also
confirms the C1 offsets: a one-byte error would have produced durations nowhere near these.

**If you find any other claim in this spec or in the source plan that the code contradicts, correct it,
say so explicitly in your report, and continue — do not silently work around it.**



---

## 5. Stage 1 — the pure module (no DB, no disc, no wiring)

Files: `backend/app/core/disc_structure.py` (new), `backend/tests/unit/test_disc_structure.py` (new).

### T1 — failing test first: the MPLS reader

Build synthetic MPLS bytes inside the test to the C1 layout (helper functions `_playitem()`,
`_mpls()`), and assert:

1. `parse_mpls_bytes(<two clips, 600 s + 300 s>, "00029")` →
   `PlaylistInfo(playlist_id="00029", clip_ids=("00001","00002"), duration_seconds=900)`.
2. a duration whose `OUT − IN` is not a whole number of seconds floors rather than rounds;
3. `parse_mpls_bytes(b"NOTMPLS" + b"\x00"*64, "00001") is None`;
4. a truncated/garbage body returns `None` (no exception);
5. a wrong codec identifier (`"XXXX"` instead of `M2TS`) returns `None`;
6. `read_bdmv(tmp_path)` with a synthetic `BDMV/PLAYLIST/00200.mpls` finds it, ignores `00000.mpls`,
   and returns `None` for a directory with no playlist dir.

Run it, see it fail for `ModuleNotFoundError`, commit:
`test(disc-structure): synthetic MPLS fixtures for the playlist reader`

### T2 — implement the reader

```python
TICKS_PER_SECOND = 45000

@dataclass(frozen=True)
class PlaylistInfo:
    playlist_id: str
    duration_seconds: int
    clip_ids: tuple[str, ...]
    redundant_of: str | None = None
    @property
    def is_redundant(self) -> bool: ...

@dataclass
class DiscStructure:
    source: str            # "bdmv" (later: "ifo")
    playlists: list[PlaylistInfo]
    def by_clip(self, clip_id: str) -> PlaylistInfo | None: ...

def parse_mpls_bytes(data: bytes, playlist_id: str) -> PlaylistInfo | None: ...
def mark_redundant(playlists: list[PlaylistInfo]) -> list[PlaylistInfo]: ...
def read_bdmv(root: Path) -> DiscStructure | None: ...
```

`mark_redundant` tags a playlist whose ordered clip run appears as a contiguous run inside a longer
one (menu loops, play-alls, segments of a documentary) with `redundant_of=<longer playlist id>`; the
longer one is never tagged. `read_bdmv` skips `00000` (first-play stub), ignores unreadable files, and
returns `None` when it finds no playlist at all.

Commands: `run-tests.sh tests/unit/test_disc_structure.py -q` → all pass; `lint.sh backend/app/core/disc_structure.py backend/tests/unit/test_disc_structure.py`.
Commit: `feat(disc-structure): read ordered clips and duration from BDMV playlists`

### T3 — failing tests: language variants and coverage gaps

* two titles, same `segment_map`, different `audio_languages` (`["eng"]` vs `["deu"]`) → one
  `LanguageVariant(title_indices=(0,1), languages=(("eng",),("deu",)))`;
* same content **and** same languages → no variant (C6);
* unrelated runtimes → no variant;
* `coverage_gaps(structure, titles, min_seconds=300)` returns a playlist that has real content and
  whose clips match no title's `source_filename` stem, and does **not** return a `redundant_of`
  playlist, a short playlist, or a playlist whose clip is a known title.

Commit: `test(disc-structure): fragment tagging, language variants and coverage gaps`

### T4 — implement them

```python
@dataclass(frozen=True)
class LanguageVariant:
    title_indices: tuple[int, ...]
    languages: tuple[tuple[str | None, ...], ...]

def find_language_variants(titles: Sequence[TitleInfo]) -> list[LanguageVariant]: ...
def coverage_gaps(structure: DiscStructure, titles: Sequence[TitleInfo],
                  min_seconds: int = 300) -> list[PlaylistInfo]: ...
```

Content key for variants: parsed `segment_map` when present (reuse the clip-set idea, not the
analyst's private function), else `round(duration_seconds / 2)`; group only when the non-empty audio
language sets differ. Import `TitleInfo` under `TYPE_CHECKING` to avoid a core→core runtime cycle.

Commit: `feat(disc-structure): language variants and playlist coverage gaps`

---

## 6. Stage 2 — persist the map

### T5 — model + migration + test

`backend/app/models/disc_job.py`, after `class DiscTitle`:

```python
class DiscPlaylist(SQLModel, table=True):
    __tablename__ = "disc_playlists"
    id: int | None = Field(default=None, primary_key=True)
    job_id: int = Field(foreign_key="disc_jobs.id", index=True)
    playlist_id: str
    source: str = "bdmv"
    duration_seconds: int = 0
    clip_ids: str = ""              # JSON list, ordered
    redundant_of: str | None = None
    menu_label: str | None = None   # Phase 2; None means "not read", never "no label"
    menu_label_source: str | None = None
    mapped_title_index: int | None = None
```

Migration: `alembic revision -m "add disc playlists"` from the **true head** (`alembic heads`), with
`upgrade()`/`downgrade()` complete and an index on `job_id`. Test asserts the table's column set.
Verify upgrade→downgrade→upgrade on a temp DB.

Commit: `feat(model): disc_playlists table and migration`

### T6 — capture service

`backend/app/services/disc_structure_service.py` (new). Use the session/commit pattern of an existing
service in that package (`backend/app/services/backup_reconcile.py` is a good model); do not invent a
session factory.

```python
def structure_to_rows(job_id: int, structure: DiscStructure, titles) -> list[DiscPlaylist]
def capture(session, job, titles, mount_root: Path | None = None) -> int   # rows written, 0 = unavailable
```

Mapping: title ⇄ playlist by clip id (`Path(t.source_filename).stem`); first matching playlist clip
wins; unmatched playlist → `mapped_title_index=None`. `capture` resolves the root per C4, reads with
`read_bdmv`, writes rows, commits, logs one INFO line, and returns 0 (never raises) when the tree is
unavailable.

Unit test: mapping by clip id, `redundant_of` preserved, unmatched → `None`, empty structure → 0 rows.

Commit: `feat(service): persist disc playlists per job`

---

## 7. Stage 3 — capture at scan time, never blocking the scan

### T7 — the hook

At the call site you established in C3, after the scan returns and the job's titles are available:

```python
try:
    await asyncio.to_thread(capture, session, job, titles, mount_root)
except Exception:  # structure is never worth failing a scan
    log.exception("disc structure capture failed for job %s", getattr(job, "id", "?"))
```

Gate it on a new `AppConfig` field, following the existing field style:

```python
# Read the disc's own playlist structure (BDMV/*.mpls) at scan time — evidence for the
# analyst and for title-loss detection. Capture only; never gates a rip.
structure_capture_enabled: bool = Field(default=True, sa_column_kwargs={"server_default": text("1")})
```

with its own migration (same temp-DB verification) and a test that the default is `True` on a fresh
row. The flag must be read the way other config fields are read in that code path.

Commit: `feat(scan): capture disc structure after a successful scan`

### T8 — read the mounted disc when no backup exists

In `disc_structure.py`:

```python
_MOUNT_POINT = Path("/mnt/engram-disc")
def mount_disc_readonly(device: str = "/dev/sr0") -> Path | None: ...
def unmount_disc() -> None: ...
```

Both swallow every `OSError`/`SubprocessError` and are a no-op/log on failure (no media, UDF trouble,
already mounted). Unit test with a monkeypatched `subprocess.run` raising `CalledProcessError` →
`None`. At the hook site: mount when the flag is on and no usable backup root exists, pass the mount
root to `capture`, and `unmount_disc()` in a `finally`.

Commits: `feat(scan): read structure from the mounted disc when no backup exists` (+ any test commit)

---

## 8. Stage 4 — analyst consult, API, docs

### T9 — analyst

* `TitleInfo` gains `playlist_id: str = ""` and `language_variant_of: int | None = None` (defaults keep
  every existing constructor valid).
* In `select_movie_main_feature`, **after** candidates are computed and **before** any feature is
  returned for a multi-candidate case: if `find_language_variants(candidates)` is non-empty, return a
  review decision with `feature_index=None`, `candidate_indices=[...]`, `needs_review=True`, and the
  reason `"This disc carries the same content in more than one language (eng, deu). Pick the copy to
  keep; nothing is discarded automatically."` Respect C6: one candidate, or same-language twins, must
  behave exactly as today — including when `prefer_runtime_cut=True`.
* Coverage-gap warning per C5: append
  `"The disc has playlist(s) 00200 (43 min) with no ripped track — check for a lost title before filing."`
  to an existing review reason, only when structure rows exist.
* New tests in `backend/tests/unit/test_analyst_language_variants.py`, plus the existing
  `test_analyst*.py` suites unchanged and green.

Commit: `feat(analyst): language-variant review and playlist-loss warning`

### T10 — API

`GET /api/jobs/{job_id}/structure` → list of
`{playlist_id, duration_seconds, clip_ids (list), redundant_of, menu_label, menu_label_source, mapped_title_index}`,
empty list when the job has no rows. `TitleResponse` additions only per C7. Test beside the existing
titles-endpoint tests (use the file's existing client fixture).

Commit: `feat(api): expose the disc playlist map per job`

### T11 — documentation

* `README.md` → `### Fork-only features`: one user-facing bullet — Engram reads each Blu-ray's own
  playlists at scan time, so titles are known by playlist, alternate-language copies are flagged for
  review instead of being treated as duplicates, and a playlist with no ripped track is reported as a
  possible lost title. Link `SPEC-058-disc-structure-map.md`. (Fork CI requires it: `disc_structure.py`
  is a fork-only path.)
* `CHANGELOG.md` → `[Unreleased]` → `### Added`: one entry.

Commit: `docs: fork README bullet and changelog for disc structure capture`

---

## 8a. Phase 2 prerequisite — P2-0: keep the disc's menu assets

**Why this exists.** Phase 2 renders the disc's menu pages, so it needs the menu's own bytes. There are
no backups anywhere, and a full-disc backup is the wrong trade on this host: the EYES_WIDE_SHUT disc is
34.9 GB, CT111 has 118 GB total with 59 GB already in `engram-staging` and ~35 GB free, and one backup
takes 30–60 minutes on that USB drive — it would block the next rip and barely fit.

**What is actually needed.** The navigation set is kilobytes to a few megabytes; the menu's media lives
in the short stream clips its playlists play, never in the feature clip.

At scan time, while the disc is already mounted read-only for the Stage-3 structure capture, copy:

| Path | Why |
|---|---|
| `BDMV/index.bdmv`, `BDMV/MovieObject.bdmv` | first-play and the navigation command tables |
| `BDMV/PLAYLIST/*.mpls` | the map itself; makes it re-readable without the disc |
| `BDMV/CLIPINF/*.clpi` | clip metadata the menu renderer pairs with each stream |
| `BDMV/JAR/**` | BD-J menus (all of their code) |
| `BDMV/AUXDATA/**`, `BDMV/META/**` | menu audio (`sound.bdmv`) and disc metadata |
| `STREAM/*.m2ts` for short playlists no ripped title claims | the menu loops, warnings and studio logos |

DVD (Phase 3) will add `VIDEO_TS/VTS_*_0.VOB` and the `.IFO` set; not in this task.

**Where it lands.** `/config/menus/<disc-hash>/`, not staging: it must survive `staging_cleanup` and be
shared by two jobs of the same disc. Alongside the files, a `manifest.json` records the disc hash, the
volume label, the job ids that produced it, every copied file with its size, the mpls map fingerprint,
and the outcome — `complete`, `truncated` (budget hit) or `skipped: <reason>`.

**Rules.**
- The disc is read, never written; nothing is copied from a rip output and nothing is written under
  `/media/**`. `/config/menus` is the only destination.
- Never blocks or fails a scan: every failure logs and records `skipped`, exactly like the structure
  capture.
- Idempotent: a second capture of the same disc hash into a directory holding a `complete` manifest does
  nothing.
- Budget before bytes: sum the selection first; if it exceeds `menu_capture_budget_mb`, copy the
  navigation set plus the selected clips in ascending size until the budget is reached and record
  `truncated`. Require `budget × 1.2` free on `/config` before the first byte, else `skipped:
  no space`.
- Config (same style as every other `AppConfig` field, with `server_default`, exposed through
  `/api/config` in the same commit): `menu_capture_enabled` (default `True`),
  `menu_capture_budget_mb` (default `2048`), `menu_clip_max_seconds` (default `600`).

**Design for testability.** Keep it pure where it can be:
`select_menu_files(root: Path, budget_bytes: int, max_seconds: int) -> MenuSelection` (the file list,
their total, and whether it was truncated), with the copy and the free-space gate in a thin service
function beside `disc_structure_service`.

**Gates.**
- unit: selection over a synthetic BDMV tree (navigation always kept, a 12-minute playlist's clips
  excluded, ascending-size truncation when the budget is tight), idempotency, free-space refusal
  (monkeypatched), and a scan-hook test proving a capture failure leaves the scan untouched;
- the whole unit suite at the Phase-1 bar (only the three pre-existing environmental failures);
- `ruff check` and `ruff format --check` on every touched file;
- **real-disc acceptance, when the disc is next in the drive:** capture EYES_WIDE_SHUT, then prove
  `read_bdmv(<copy>/BDMV)` returns all 26 playlists and that the copy's total size is under the budget.
  Record the measured per-directory sizes in this spec — the budget default is a guess until then.

**Out of scope:** OCR, libbluray, mpv, BD-J execution, and any decision about what a menu label means.

**Measured on real discs (2026-12-11, read from the drive with the container stopped).**
Two discs measured, and the first rule tried was wrong:

| Disc | Playlists | Fragments | Navigation set | Menu clips (naive ≤600 s) | Menu clips (unclaimed short) | Whole `STREAM/` |
|---|---|---|---|---|---|---|
| EYES_WIDE_SHUT (HDMV) | 26 | 8 | 259 KiB | 1,362 MiB (17 clips) | **193 MiB** (13 clips) | 35,730 MiB |
| THE MATRIX RESURRECTIONS (BD-J) | 65 | 26 | 7.4 MiB (JAR 3.3, AUXDATA 3.8) | 8,120 MiB (48 clips) | **269 MiB** (16 clips) | 43,920 MiB |
| BARRY LYNDON (HDMV) | 39 | 0 | 279 KiB (META 122) | 310 MiB (41 clips) | **112 MiB** (39 clips) | 36,620 MiB |
| THE ANIMATRIX (HDMV, anthology) | 93 | 52 | 377 KiB | 28,290 MiB (42 clips) | **60 MiB** (7 clips) | 36,600 MiB |

The naive "short playlist" rule swept in the bonus featurettes that are also short (a 402 MiB clip on
the first disc, 8.1 GiB — a fifth of the disc — on the second), for material the rip already has. The
rule must exclude any playlist with a `mapped_title_index` or a `redundant_of`; it then selects only
the menu loops, warnings and studio logos: **193 MiB and 269 MiB against 34.9 GiB and 42.9 GiB of
stream — 0.5–0.6 % of the disc.**

The BD-J disc also answers the question the HDMV disc could not: its `JAR/` is only **3.3 MiB** (8
files) and `AUXDATA/` 3.8 MiB, so the Java menus cost a few megabytes, not a second copy of the disc.
No `META/` on either beyond 39 KiB.

Consequence for the defaults: `menu_capture_budget_mb = 2048` is a ceiling that never binds
(193–276 MiB measured), so keep it; `menu_clip_max_seconds = 600` is fine, but the title/fragment
exclusion is what actually keeps the copy small.

**Mapping quality on the same two discs** — job 50: 12/12 titles mapped, every duration exact. Job 46:
30/31 mapped, 30 exact. The one gap is a 240 s title whose two candidate playlists both last 240 s; one
of them (`00140`) is the same clip played four times, i.e. a menu loop. The one-to-one rule left it
unmapped rather than guess, and the 300 s floor of `coverage_gaps` keeps a 240 s loop out of the lost-title
alarm — both correct, and both worth a regression test.

**The headline case found in the wild (BARRY LYNDON, job 47).** Four titles, 39 playlists, 0 fragments,
4/4 mapped. And the disc carries the film twice:

```
t00  11103 s  playlist 00100  audio en,en,fr,de,it,es,es,pt   variant_of=None
t01  11103 s  playlist 00101  audio en,en                     variant_of=0
t02    340 s  playlist 00055  audio []                        variant_of=None
t03    129 s  playlist 00201  audio en×7                      variant_of=None
variant groups: ((0, 1), ((en,en,fr,de,it,es,es,pt), (en,en)))
```

Both playlists play the same single clip at the same length: one international edition with six dub
tracks, one English-only. Phase 1 therefore holds this film for review with *"this disc carries the same
content in more than one language"* — the specific decision the plan deferred to the principal (keep both
copies, or keep the household language). It also shows the guard working: t02 has no audio languages and
t03's tracks are all English, so neither is dragged into a variant group. Verified through the deployed
join code (`title_infos` → `mark_language_variants`), not by inspection.

**And it is noisy on a multi-edition anthology (THE ANIMATRIX, job 45).** 57 titles, 93 playlists,
**52 fragments**, 57/57 mapped with exact durations — the fragment logic held at the top of its range. But the
disc ships each short twice (a ten-track international edition and a six-track one), so the variant rule
finds **ten** groups: (1,12) (13,22) (14,23) … (21,30), each a pair of the same short in different audio
sets. The rule is technically right and practically noisy: a review that lists ten "pick the copy to keep"
decisions on one anthology disc is not the experience intended. This is decision 1 of the plan, now with
measurements behind it — across four discs the rule fires 0, 0, 1 and 10 times. The options are to accept
the noise, to fire only when the household's languages are actually at stake, or to keep
`language_variant_of` as annotation without holding the disc for review. **Not decided; recorded here so
the choice is made on evidence.**

**Phase 3 measured early (DIE MAUS SPOTS NON-STOP, job 39 — a DVD).** Included because the fail-soft path
and the DVD budget were both unknown:

* `VIDEO_TS` holds 34 files / 7.37 GiB. The `.IFO` program-chain tables are **282 KiB** across 9 files,
  and there is exactly one menu VOB (`VTS_03_0.VOB`, **2.2 MiB**) — so a Phase-3 menu capture would copy
  **2.5 MiB of 7.37 GiB**, 0.03 % of the disc.
* On a DVD, MakeMKV reports **no source file name at all** (`source_filename` is empty for all 12 titles);
  the only structure it gives is `segment_map` as DVD *cell* ranges (`1-16,17-32,…`). The Phase-3 join
  therefore has to come from the IFO program-chain table, not from a filename, which confirms the plan's
  premise rather than assuming it.
* Fail-soft proven end-to-end through the deployed code: `capture_for_job(39, [])` mounted the disc, found
  no `BDMV`, logged `Disc structure unavailable for job 39 (tried: mounted disc at /mnt/engram-disc)`,
  returned **0 rows**, and left the job untouched.

---

## 8b. Phase-2 extraction — proven on both menu systems (2026-12-11)

The question that decided whether Phase 2 was feasible at all — *can a menu be turned into pixels on
this host?* — is answered yes, twice, with no player in the loop:

| Disc | Menu system | Route | Evidence |
|---|---|---|---|
| EYES_WIDE_SHUT | HDMV (28 HDMV titles, 0 BD-J) | `bd_register_overlay_proc` → IG RLE → PNG | `IG:INIT 1 / DRAW 16 / FLUSH 2`, tesseract read every label |
| THE MATRIX RESURRECTIONS | BD-J (0 HDMV, 3 BD-J) | `bd_register_argb_overlay_proc` → ARGB → PNG | `ARGB INIT/DRAW/FLUSH` ×53 at ~24 s and ~50 MB, labels read |

The renderer is ~450 lines of Python `ctypes` against the `libbluray.so.2` the image already carries.
`bd_menu_call(bd, pts)` always opens the Top Menu (the second argument is a resume position, not a
menu id) and must be called **after** first-play has started a playlist, or libbluray answers
`no valid title selected`.

Things that turned out **not** to be needed, each disproved by a run rather than by argument: an
application ARGB buffer (`NULL` is fine), an X server or window manager (identical frames with Xvfb
killed), and VLC/mpv/ffmpeg. The `BDRootWindow: sync(): not visible` line is a shutdown artefact and
must not be read as the failure — the real one is `BDFileSystem: Hooking FileSystem class failed:
NoSuchFieldException: fs`, which is **libbluray 1.3.4 against JDK 21**. With **Temurin 17** the hook
works and BD-J paints.

Dependency delta over the runtime image: the two libbluray BD-J jars (840 KB), a Temurin 17 JRE
(136 MB) and `libxtst6`. Decryption is MakeMKV's `libmmbd` symlinked as libaacs/libbdplus, plus one
`makemkvcon -r info` warm-up in the same container and `HOME` before libbluray opens the disc — without
it: `aacs_open() failed: -1`.

Still open for Phase 2, and not extraction: what a label *means* (which playlist a "Scene Selections"
entry plays), and whether a BD-J menu's labels are worth the 136 MB JRE for discs that also carry
HDMV-parseable structure.

---

## 9. Gates — what "done" means for each stage

| Gate | Command | Expected |
|---|---|---|
| New tests | `run-tests.sh tests/unit/test_disc_structure.py -q` | all pass |
| Whole unit suite | `run-tests.sh` | no failures; no new skips. Baseline at the branch point is being measured by the orchestrator — quote your own summary line and compare like-for-like, do not pad or delete tests to hit a number |
| Analyst behaviour unchanged | `run-tests.sh tests/unit/test_analyst.py tests/unit/test_analyst_ambiguity.py -q` | all pass |
| Lint + format | `lint.sh` | `RUFF_CHECK_OK` then `RUFF_FORMAT_OK` |
| Migrations | temp-DB upgrade → downgrade −1 → upgrade | no error |
| No new commit beyond the task's own | `git log --oneline <branch-point>..HEAD` | one commit per task above, in order |

Known pre-existing environmental caveat: `tests/unit/test_check_fork_readme.py` and
`tests/unit/test_download_stats.py` need the repo root layout — the harness syncs the whole repo, so
they collect; if either fails for a **missing git binary or script**, say so and treat it as
environmental, not as your regression.

---

## 10. Guardrails (hard)

* **Do not touch** `/opt/engram/src` (live service tree), the running `engram` container, `/dev/sr0`,
  `/config/engram.db`, `/media/**`, or any docker image other than `engram:test`.
* **No `git push`**, no branch rewrites, no `--force`, no tag. Commits only.
* **No commit trailers** (`Co-Authored-By`, `Generated with Claude Code`, …). Match the repo's existing
  subject style: `type(scope): imperative summary`.
* **Nothing in this work may change what is ripped, filed, renamed, published or deleted.** No new
  `rmtree`, no change to `always_review`, discard policy, extras policy, bitrate thresholds or the
  play-all detectors.
* Never set or read `ENGRAM_AV1_*` names; the live names are `ENGRAM_ENCODE_*`.
* A failing test is never fixed by weakening an assertion, deleting a test, or adding a skip marker.
* Do not leave the working tree dirty at the end of a stage; the last action of each stage is its
  commit(s) and `git status` clean apart from files you were told to leave alone.

---

## 11. Report back (per stage)

1. The commits you made (`git log --oneline <base>..HEAD`).
2. The exact gate outputs: pytest summary lines, `RUFF_CHECK_OK`/`RUFF_FORMAT_OK`, migration result.
3. Every deviation from this spec, with the code that proves it — especially C3 (which call site),
   C5 (which review-reason site) and C7 (whether you joined playlist rows into `TitleResponse`).
4. What you deliberately did **not** do, and why.
