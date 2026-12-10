"""Pre-rip trash detection (SPEC-056): copyright loops and catalogue trailers."""

import pytest

from app.core.trash_classifier import (
    COPYRIGHT_LOOP,
    TRAILER,
    TRASH_CLASSES,
    TrashEvidence,
    classify_trash,
)


def _ev(index, seconds, audio=2, discdb_type="", name=""):
    return TrashEvidence(
        index=index,
        duration_seconds=seconds,
        audio_stream_count=audio,
        discdb_type=discdb_type,
        catalogue_name=name,
    )


def test_trash_classes_are_the_allowlist():
    assert TRASH_CLASSES == frozenset({"copyright_loop", "trailer"})


def test_silent_short_title_beside_a_feature_is_a_copyright_loop():
    # Job 41/42 (2001: A Space Odyssey): title 1, 330 s, no audio.
    verdicts = classify_trash([_ev(0, 8_940), _ev(1, 330, audio=0)])
    assert set(verdicts) == {1}
    assert verdicts[1].kind == COPYRIGHT_LOOP


@pytest.mark.parametrize(
    "titles",
    [
        [_ev(0, 8_940, audio=0), _ev(1, 330, audio=0)],  # no title has audio: scan is blind
        [_ev(0, 8_940), _ev(1, 20 * 60, audio=0)],  # too long to be a loop
        [_ev(0, 330, audio=0)],  # a lone title is never trash
        [_ev(0, 8_940), _ev(1, 330, audio=0, discdb_type="Episode")],  # catalogue says keep
        [_ev(0, 8_940), _ev(1, 330, audio=0, discdb_type="MainMovie")],
    ],
)
def test_disagreeing_or_missing_signals_never_discard(titles):
    assert classify_trash(titles) == {}


def test_longest_title_is_never_trash_even_when_silent():
    titles = [_ev(0, 600, audio=0), _ev(1, 120), _ev(2, 100)]
    assert 0 not in classify_trash(titles)


def test_catalogue_trailer_type_is_a_trailer():
    verdicts = classify_trash([_ev(0, 7_200), _ev(1, 150, discdb_type="Trailer")])
    assert verdicts[1].kind == TRAILER


def test_catalogue_extra_named_trailer_is_a_trailer():
    verdicts = classify_trash(
        [_ev(0, 7_200), _ev(1, 140, discdb_type="Extra", name="Theatrical Trailer")]
    )
    assert verdicts[1].kind == TRAILER


@pytest.mark.parametrize(
    "title",
    [
        _ev(1, 140, discdb_type="Extra", name="Making Of"),  # an extra, not a trailer
        _ev(1, 140, name="Theatrical Trailer"),  # name alone (no catalogue type) is too weak
        _ev(1, 600, discdb_type="Trailer"),  # 10 min is not a trailer
        _ev(1, 140),  # nothing says trailer
    ],
)
def test_trailer_needs_two_agreeing_signals(title):
    assert classify_trash([_ev(0, 7_200), title]) == {}
