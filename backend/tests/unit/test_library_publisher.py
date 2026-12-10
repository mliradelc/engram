"""Publish a finished encode into the Jellyfin library (SPEC-055)."""

from app.services import encode_hook
from app.services import library_publisher as lp


def _setup(tmp_path, monkeypatch):
    staging_lib = tmp_path / "engram_ripped"
    jelly = tmp_path / "movies"
    src = staging_lib / "Film (2010)" / "Film (2010).mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"raw" * 100)
    monkeypatch.setenv(lp.ENV_MOVIES, str(jelly))
    monkeypatch.delenv(lp.ENV_TV, raising=False)
    return staging_lib, jelly, src


def test_disabled_without_env(monkeypatch):
    monkeypatch.delenv(lp.ENV_MOVIES, raising=False)
    monkeypatch.delenv(lp.ENV_TV, raising=False)
    assert lp.is_enabled() is False


def test_unencoded_file_is_never_published(tmp_path, monkeypatch):
    staging_lib, jelly, src = _setup(tmp_path, monkeypatch)
    assert lp.publish_after_encode(str(src), str(staging_lib), None) is None
    assert not jelly.exists()


def test_encode_is_published_at_the_same_relative_path(tmp_path, monkeypatch):
    staging_lib, jelly, src = _setup(tmp_path, monkeypatch)
    enc = tmp_path / "encode-out" / "film-abc" / "Film (2010).mkv"
    enc.parent.mkdir(parents=True)
    enc.write_bytes(b"av1" * 10)
    encode_hook._write_marker(src, enc, "av1")
    dest = lp.publish_after_encode(str(src), str(staging_lib), None)
    assert dest == jelly / "Film (2010)" / "Film (2010).mkv"
    assert dest.read_bytes() == enc.read_bytes()
    assert src.exists()  # staging copy kept for audit/rollback


def test_passthrough_publishes_the_source(tmp_path, monkeypatch):
    staging_lib, jelly, src = _setup(tmp_path, monkeypatch)
    encode_hook._write_marker(src, None, "passthrough")
    dest = lp.publish_after_encode(str(src), str(staging_lib), None)
    assert dest.read_bytes() == src.read_bytes()


def test_never_overwrites(tmp_path, monkeypatch):
    staging_lib, jelly, src = _setup(tmp_path, monkeypatch)
    encode_hook._write_marker(src, None, "passthrough")
    existing = jelly / "Film (2010)" / "Film (2010).mkv"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"old")
    assert lp.publish_after_encode(str(src), str(staging_lib), None) is None
    assert existing.read_bytes() == b"old"


def test_file_outside_the_staging_library_is_ignored(tmp_path, monkeypatch):
    staging_lib, jelly, _ = _setup(tmp_path, monkeypatch)
    stray = tmp_path / "elsewhere.mkv"
    stray.write_bytes(b"x")
    encode_hook._write_marker(stray, None, "passthrough")
    assert lp.publish_after_encode(str(stray), str(staging_lib), None) is None
