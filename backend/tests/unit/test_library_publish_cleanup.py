"""Local encode cleanup after a verified library publish (SPEC-055)."""

from app.services import encode_hook


def _setup(tmp_path, monkeypatch):
    monkeypatch.setenv("ENGRAM_ENCODE_STAGING", str(tmp_path / "encode-out"))
    monkeypatch.setattr(encode_hook, "_config_paths", lambda: (None, []))
    src = tmp_path / "engram_ripped" / "Show (2010)" / "Season 01" / "Show - S01E01.mkv"
    src.parent.mkdir(parents=True)
    src.write_bytes(b"raw" * 100)
    local = tmp_path / "encode-out" / "slug" / "Show - S01E01.mkv"
    local.parent.mkdir(parents=True)
    local.write_bytes(b"av1" * 10)
    encode_hook._write_marker(src, local, "live_action_clean")
    dest = tmp_path / "jellyfin" / "Show (2010)" / "Season 01" / "Show - S01E01.mkv"
    dest.parent.mkdir(parents=True)
    return src, local, dest


def test_verified_library_copy_deletes_local_encode_and_repoints_marker(tmp_path, monkeypatch):
    src, local, dest = _setup(tmp_path, monkeypatch)
    dest.write_bytes(local.read_bytes())
    assert encode_hook.delete_local_after_library_publish(src, dest) is True
    assert not local.exists()
    assert not local.parent.exists()
    marker = encode_hook._read_marker(src)
    assert marker["av1"] == str(dest)
    assert marker["published"]["path"] == str(dest)
    assert marker["published"]["size"] == dest.stat().st_size
    assert encode_hook.published_copy_verifies(marker)


def test_mismatched_library_copy_keeps_local_encode(tmp_path, monkeypatch):
    src, local, dest = _setup(tmp_path, monkeypatch)
    dest.write_bytes(b"other" + local.read_bytes()[5:])
    assert encode_hook.delete_local_after_library_publish(src, dest) is False
    assert local.exists()
    assert encode_hook._read_marker(src)["av1"] == str(local)


def test_missing_library_copy_keeps_local_encode(tmp_path, monkeypatch):
    src, local, dest = _setup(tmp_path, monkeypatch)
    assert encode_hook.delete_local_after_library_publish(src, dest) is False
    assert local.exists()


def test_passthrough_marker_deletes_nothing(tmp_path, monkeypatch):
    src, _, dest = _setup(tmp_path, monkeypatch)
    encode_hook._write_marker(src, None, "passthrough")
    dest.write_bytes(src.read_bytes())
    assert encode_hook.delete_local_after_library_publish(src, dest) is False
    assert src.exists()


def test_encode_outside_encode_staging_is_not_deleted(tmp_path, monkeypatch):
    src, local, dest = _setup(tmp_path, monkeypatch)
    elsewhere = tmp_path / "elsewhere" / "Show - S01E01.mkv"
    elsewhere.parent.mkdir(parents=True)
    elsewhere.write_bytes(local.read_bytes())
    encode_hook._write_marker(src, elsewhere, "live_action_clean")
    dest.write_bytes(elsewhere.read_bytes())
    assert encode_hook.delete_local_after_library_publish(src, dest) is False
    assert elsewhere.exists()
