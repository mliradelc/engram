"""SPEC-058 variant policy: a language variant holds the disc only when it matters.

With no household preference every variant group among feature candidates goes
to review, as before the preference existed. With one, a group holds the disc
only when it is mixed with respect to it: some member carries ALL the preferred
languages and some member does not. ``language_variant_of`` is annotated either
way; only the review hold is gated.

Fixtures are the real discs' shapes as recorded in SPEC-058 (audio languages as
the scan stores them, normalized to ISO 639-1), so no disc is needed.
"""

from dataclasses import asdict
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.core.analyst import (
    TitleInfo,
    mark_language_variants,
    select_movie_main_feature,
    variant_affects_preference,
)
from app.core.disc_structure import DiscStructure, PlaylistInfo, find_language_variants
from app.core.languages import parse_language_list
from tests.unit.conftest import _unit_session_factory
from tests.unit.test_analyst_language_variants import (
    LOST_NOTE,
    MULTI_REASON,
    VARIANT_REASON,
    _seed_movie_job,
)

BITRATE = 4_000_000  # bytes/s, equal everywhere so the bitrate filter keeps all

# --- BARRY LYNDON (job 47): the film twice, international and English-only ---

BARRY_RUNTIME_MIN = 185
BARRY_INTERNATIONAL = ["en", "en", "fr", "de", "it", "es", "es", "pt"]
BARRY_ENGLISH_ONLY = ["en", "en"]
BARRY_VARIANT_REASON = (
    "This disc carries the same content in more than one language "
    "(en, fr, de, it, es, pt). Pick the copy to keep; nothing is discarded automatically."
)


def _title(index, seconds, playlist, clips, languages):
    return TitleInfo(
        index=index,
        duration_seconds=seconds,
        size_bytes=seconds * BITRATE,
        chapter_count=20,
        source_filename=f"{playlist}.mpls",
        segment_map=clips,
        audio_languages=list(languages),
    )


def _barry_lyndon():
    """t00/t01 play the same single clip; t02 has no audio tags; t03 is all English."""
    return [
        _title(0, 11103, "00100", "1", BARRY_INTERNATIONAL),
        _title(1, 11103, "00101", "1", BARRY_ENGLISH_ONLY),
        _title(2, 340, "00055", "55", []),
        _title(3, 129, "00201", "201", ["en"] * 7),
    ]


def _barry_structure():
    return DiscStructure(
        source="bdmv",
        playlists=[
            PlaylistInfo("00100", 11103, ("00001",)),
            PlaylistInfo("00101", 11103, ("00001",)),
            PlaylistInfo("00055", 340, ("00055",)),
            PlaylistInfo("00201", 129, ("00201",)),
        ],
    )


def _decide(titles, preferred, *, structure=None, prefer_runtime_cut=False):
    return select_movie_main_feature(
        titles,
        BARRY_RUNTIME_MIN,
        prefer_runtime_cut=prefer_runtime_cut,
        structure=_barry_structure() if structure is None else structure,
        preferred_audio_languages=parse_language_list(preferred),
    )


@pytest.mark.parametrize("prefer_runtime_cut", [False, True])
def test_empty_preference_fires_as_before(prefer_runtime_cut):
    """Today's behaviour is the default: any variant group holds the disc."""
    titles = _barry_lyndon()

    decision = _decide(titles, "", prefer_runtime_cut=prefer_runtime_cut)
    default = select_movie_main_feature(
        titles,
        BARRY_RUNTIME_MIN,
        prefer_runtime_cut=prefer_runtime_cut,
        structure=_barry_structure(),
    )

    assert decision.needs_review is True
    assert decision.feature_index is None
    assert decision.candidate_indices == [0, 1]
    assert decision.extra_indices == [2, 3]
    assert decision.review_reason == BARRY_VARIANT_REASON
    assert asdict(decision) == asdict(default)


@pytest.mark.parametrize("prefer_runtime_cut", [False, True])
@pytest.mark.parametrize("preferred", ["deu", "de", " DEU ,", "ger", "deu,eng"])
def test_mixed_group_fires_and_names_the_preference(preferred, prefer_runtime_cut):
    """BARRY LYNDON for a German household: only the international copy has German.

    The household's codes are written as 639-2 (either form) or 639-1, and the
    disc's streams are stored as 639-1; both sides compare normalized.
    """
    codes = ", ".join(parse_language_list(preferred))

    decision = _decide(_barry_lyndon(), preferred, prefer_runtime_cut=prefer_runtime_cut)

    assert decision.needs_review is True
    assert decision.feature_index is None
    assert decision.candidate_indices == [0, 1]
    assert decision.extra_indices == [2, 3]
    assert decision.review_reason == (
        f"{BARRY_VARIANT_REASON} Asked because only some copies carry your preferred "
        f"audio language(s) ({codes})."
    )


@pytest.mark.parametrize("prefer_runtime_cut", [False, True])
@pytest.mark.parametrize("preferred", ["eng", "en,eng"])
def test_every_member_has_it_does_not_fire(preferred, prefer_runtime_cut):
    """An English household loses nothing whichever copy it keeps.

    Not firing means deciding exactly as if the copies were not language
    variants at all. Two copies of one content share a runtime, which the
    selector treats as playlist obfuscation, so that decision is still the
    generic multi-candidate review (auto_curate included), never a silent pick.
    """
    titles = _barry_lyndon()

    decision = _decide(titles, preferred, prefer_runtime_cut=prefer_runtime_cut)
    without_map = select_movie_main_feature(
        titles, BARRY_RUNTIME_MIN, prefer_runtime_cut=prefer_runtime_cut
    )

    assert decision.review_reason == MULTI_REASON
    assert decision.candidate_indices == [0, 1]
    assert asdict(decision) == asdict(without_map)


@pytest.mark.parametrize("preferred", ["jpn", "deu,jpn"])
def test_no_member_has_all_of_it_does_not_fire(preferred):
    """Neither copy offers every household language: the choice is not about them."""
    titles = _barry_lyndon()

    decision = _decide(titles, preferred)

    assert decision.review_reason == MULTI_REASON
    assert asdict(decision) == asdict(select_movie_main_feature(titles, BARRY_RUNTIME_MIN))


def test_a_suppressed_variant_keeps_the_lost_playlist_note():
    """Gating the variant hold leaves the structure's other evidence in place."""
    structure = _barry_structure()
    structure.playlists.append(PlaylistInfo("00200", 2580, ("00300",)))

    decision = _decide(_barry_lyndon(), "eng", structure=structure)

    assert decision.review_reason == f"{MULTI_REASON} {LOST_NOTE}"


def test_only_affected_groups_are_named_in_the_reason():
    """Two variant groups among candidates; the preference is at stake in one."""
    titles = [
        _title(0, 7200, "00010", "1,2", ["en", "de"]),
        _title(1, 7200, "00011", "1,2", ["en"]),
        _title(2, 8400, "00012", "1,3,2", ["ja", "de"]),
        _title(3, 8400, "00013", "1,3,2", ["ko", "de"]),
    ]
    structure = DiscStructure(
        source="bdmv",
        playlists=[
            PlaylistInfo("00010", 7200, ("00001", "00002")),
            PlaylistInfo("00011", 7200, ("00001", "00002")),
            PlaylistInfo("00012", 8400, ("00001", "00003", "00002")),
            PlaylistInfo("00013", 8400, ("00001", "00003", "00002")),
        ],
    )

    decision = select_movie_main_feature(
        titles, 120, structure=structure, preferred_audio_languages=("deu",)
    )

    # Every candidate stays a candidate; only the (en,de)/(en) group is described.
    assert decision.candidate_indices == [0, 1, 2, 3]
    assert decision.review_reason.startswith(
        "This disc carries the same content in more than one language (en, de)."
    )


def test_barry_lyndon_annotation_is_independent_of_the_preference():
    titles = _barry_lyndon()

    variants = mark_language_variants(titles)

    assert [v.title_indices for v in variants] == [(0, 1)]
    assert [t.language_variant_of for t in titles] == [None, 0, None, None]
    assert variant_affects_preference(variants[0], ()) is True
    assert variant_affects_preference(variants[0], ("deu",)) is True
    assert variant_affects_preference(variants[0], ("eng",)) is False
    assert variant_affects_preference(variants[0], ("deu", "jpn")) is False


# --- THE ANIMATRIX (job 45): every short twice, English in both, no German ---

# The spec records the editions' track counts (ten and six), not each language;
# what these lists must pin is that both editions have English and neither German.
ANIMATRIX_INTERNATIONAL = ["en", "en", "fr", "it", "es", "ja", "pt", "pl", "cs", "hu"]
ANIMATRIX_SIX_TRACK = ["en", "en", "fr", "es", "ja", "th"]
ANIMATRIX_PAIRS = [(1, 12), (13, 22), (14, 23), (15, 24), (16, 25)]
ANIMATRIX_PAIRS += [(17, 26), (18, 27), (19, 28), (20, 29), (21, 30)]


def _animatrix():
    titles = []
    for n, (first, second) in enumerate(ANIMATRIX_PAIRS):
        seconds = 540 + 37 * n  # each short its own length, ~9 to ~15 min
        clip = str(400 + n)
        titles.append(_title(first, seconds, f"{first:05d}", clip, ANIMATRIX_INTERNATIONAL))
        titles.append(_title(second, seconds, f"{second:05d}", clip, ANIMATRIX_SIX_TRACK))
    return sorted(titles, key=lambda t: t.index)


def test_animatrix_none_of_the_members_has_it_does_not_fire_but_is_annotated():
    titles = _animatrix()

    variants = mark_language_variants(titles)

    # The rule's measurement: ten groups, every one a "decision" with no preference.
    assert [v.title_indices for v in variants] == ANIMATRIX_PAIRS
    assert all(variant_affects_preference(v, ()) for v in variants)
    # A German household is asked about none of them: neither copy has German.
    assert not any(variant_affects_preference(v, ("deu",)) for v in variants)
    # Annotation is evidence, not a decision: every copy still points at its twin.
    of = {t.index: t.language_variant_of for t in titles}
    assert all(of[second] == first and of[first] is None for first, second in ANIMATRIX_PAIRS)


def test_animatrix_feature_length_pair_with_a_german_household_is_not_held():
    """The same audio shape on feature-length copies goes through the selector."""
    titles = [
        _title(0, 7200, "00010", "1,2", ANIMATRIX_INTERNATIONAL),
        _title(1, 7200, "00011", "1,2", ANIMATRIX_SIX_TRACK),
    ]
    structure = DiscStructure(
        source="bdmv",
        playlists=[
            PlaylistInfo("00010", 7200, ("00001", "00002")),
            PlaylistInfo("00011", 7200, ("00001", "00002")),
        ],
    )

    no_pref = select_movie_main_feature(titles, 120, structure=structure)
    german = select_movie_main_feature(
        titles, 120, structure=structure, preferred_audio_languages=("deu",)
    )

    assert no_pref.review_reason.startswith("This disc carries the same content")
    assert german.review_reason == MULTI_REASON
    mark_language_variants(titles)
    assert [t.language_variant_of for t in titles] == [None, 0]


# --- discs without variant groups --------------------------------------------


@pytest.mark.parametrize("preferred", ["", "deu"])
def test_disc_without_variant_groups_is_unchanged(preferred):
    """EYES_WIDE_SHUT / THE MATRIX RESURRECTIONS shape: no group, nothing changes."""
    titles = [
        _title(0, 9540, "00800", "1", ["en", "de", "fr"]),
        _title(1, 900, "00050", "50", ["en"]),
    ]
    structure = DiscStructure(
        source="bdmv",
        playlists=[
            PlaylistInfo("00800", 9540, ("00001",)),
            PlaylistInfo("00050", 900, ("00050",)),
        ],
    )

    assert find_language_variants(titles) == []
    decision = select_movie_main_feature(
        titles, 159, structure=structure, preferred_audio_languages=parse_language_list(preferred)
    )
    assert asdict(decision) == asdict(select_movie_main_feature(titles, 159))
    assert decision.feature_index == 0


# --- JobManager wiring -------------------------------------------------------


async def _resolve_with(monkeypatch, job, titles, **config_fields):
    from app.services.job_manager import JobManager

    config = SimpleNamespace(
        auto_curate=True, tmdb_api_key=None, analyst_movie_min_duration=80 * 60, **config_fields
    )
    monkeypatch.setattr("app.services.config_service.get_config", AsyncMock(return_value=config))
    async with _unit_session_factory() as session:
        return await JobManager._resolve_movie_feature(None, job, titles, session)


@pytest.mark.parametrize(
    ("fields", "reason"),
    [
        ({}, f"{VARIANT_REASON} {LOST_NOTE}"),
        ({"preferred_audio_languages": ""}, f"{VARIANT_REASON} {LOST_NOTE}"),
        (
            {"preferred_audio_languages": "deu"},
            f"{VARIANT_REASON} Asked because only some copies carry your preferred "
            f"audio language(s) (deu). {LOST_NOTE}",
        ),
        ({"preferred_audio_languages": "fra"}, f"{MULTI_REASON} {LOST_NOTE}"),
        ({"preferred_audio_languages": object()}, f"{VARIANT_REASON} {LOST_NOTE}"),
    ],
)
async def test_resolver_reads_the_household_preference(monkeypatch, fields, reason):
    """The stored setting reaches the selector; a non-string value means no preference."""
    job, titles = await _seed_movie_job(with_rows=True)

    decision = await _resolve_with(monkeypatch, job, titles, **fields)

    assert decision.review_reason == reason
    assert decision.candidate_indices == [0, 1]
