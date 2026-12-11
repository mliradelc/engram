"""Reading a Blu-ray's own playlist structure (SPEC-058, phase 1).

The MPLS bytes are built here to the BDMV layout (libbluray ``mpls_parse.c``),
not to the parser's expectations: a ``PlayItem`` body is clip stem (5),
codec id (4), reserved (1), multi-angle/connection (1), ``ref_to_STC_id`` (1),
``IN_time`` (4), ``OUT_time`` (4), ``UO_mask_table`` (8), then whatever the
declared length still covers.
"""

import struct
from pathlib import Path

from app.core.disc_structure import (
    TICKS_PER_SECOND,
    PlaylistInfo,
    parse_mpls_bytes,
    read_bdmv,
)

# --- synthetic MPLS builders ------------------------------------------------


def _playitem(
    clip: str,
    in_ticks: int,
    out_ticks: int,
    *,
    codec: bytes = b"M2TS",
    tail: bytes = b"\x00" * 4,
) -> bytes:
    """One ``PlayItem``: ``u16 length`` then a body laid out per BDMV."""
    body = (
        clip.encode("ascii")  # 0-4   clip stem
        + codec  # 5-8   codec identifier
        + b"\x00"  # 9     reserved
        + b"\x01"  # 10    is_multi_angle (bit 4) = 0, connection_condition = 1
        + b"\x00"  # 11    ref_to_STC_id
        + struct.pack(">I", in_ticks)  # 12-15 IN_time
        + struct.pack(">I", out_ticks)  # 16-19 OUT_time
        + b"\xff" * 8  # 20-27 UO_mask_table
        + tail  # rest, skipped by the declared length
    )
    return struct.pack(">H", len(body)) + body


def _seconds(clip: str, start: float, seconds: float, **kw) -> bytes:
    """A PlayItem playing ``seconds`` of ``clip`` from ``start`` seconds."""
    in_t = int(start * TICKS_PER_SECOND)
    return _playitem(clip, in_t, in_t + int(seconds * TICKS_PER_SECOND), **kw)


def _mpls(items: list[bytes], *, version: bytes = b"0200", pad: int = 7) -> bytes:
    """Header (40 bytes) + ``pad`` filler bytes + ``PlayList()``.

    The filler moves ``PlayList()`` away from offset 40 so the reader has to
    honour the header's start address instead of assuming it.
    """
    playlist_body = (
        b"\x00\x00"  # reserved
        + struct.pack(">H", len(items))  # number_of_PlayItems
        + struct.pack(">H", 0)  # number_of_SubPaths
        + b"".join(items)
    )
    playlist = struct.pack(">I", len(playlist_body)) + playlist_body
    playlist_start = 40 + pad
    mark_start = playlist_start + len(playlist)
    header = (
        b"MPLS"
        + version
        + struct.pack(">I", playlist_start)
        + struct.pack(">I", mark_start)
        + struct.pack(">I", 0)  # extension_start
        + b"\x00" * 20  # reserved
    )
    assert len(header) == 40
    # Empty PlayListMark() so mark_start points at something real.
    marks = struct.pack(">I", 2) + struct.pack(">H", 0)
    return header + b"\x00" * pad + playlist + marks


def _write_playlist(root: Path, playlist_id: str, data: bytes) -> None:
    playlist_dir = root / "BDMV" / "PLAYLIST"
    playlist_dir.mkdir(parents=True, exist_ok=True)
    (playlist_dir / f"{playlist_id}.mpls").write_bytes(data)


# --- the fixture itself ----------------------------------------------------


def test_fixture_puts_in_and_out_time_at_bytes_12_and_16():
    """Guard the builder: a fixture that mirrors a wrong parser proves nothing."""
    item = _playitem("00029", 0x01020304, 0x0A0B0C0D)
    length = struct.unpack(">H", item[:2])[0]
    body = item[2:]
    assert length == len(body)
    assert body[0:5] == b"00029"
    assert body[5:9] == b"M2TS"
    assert struct.unpack(">I", body[12:16])[0] == 0x01020304
    assert struct.unpack(">I", body[16:20])[0] == 0x0A0B0C0D


# --- parse_mpls_bytes ------------------------------------------------------


def test_two_clips_give_ordered_clip_ids_and_summed_duration():
    data = _mpls([_seconds("00001", 0, 600), _seconds("00002", 12.5, 300)])

    assert parse_mpls_bytes(data, "00029") == PlaylistInfo(
        playlist_id="00029", clip_ids=("00001", "00002"), duration_seconds=900
    )


def test_clip_order_is_playback_order_not_sorted():
    data = _mpls([_seconds("00007", 0, 60), _seconds("00003", 0, 60)])

    info = parse_mpls_bytes(data, "00100")

    assert info is not None
    assert info.clip_ids == ("00007", "00003")


def test_fractional_duration_floors_rather_than_rounds():
    # 599.9 s + 0.9 s = 600.8 s: rounding would give 601.
    items = [
        _playitem("00001", 0, int(599.9 * TICKS_PER_SECOND)),
        _playitem("00002", 90_000, 90_000 + int(0.9 * TICKS_PER_SECOND)),
    ]
    info = parse_mpls_bytes(_mpls(items), "00001")

    assert info is not None
    assert info.duration_seconds == 600


def test_declared_length_is_honoured_past_the_known_fields():
    """A longer PlayItem (angles, STN table) must not shift the next item."""
    items = [
        _seconds("00001", 0, 100, tail=b"\xab" * 37),
        _seconds("00002", 0, 50),
    ]
    info = parse_mpls_bytes(_mpls(items), "00010")

    assert info is not None
    assert info.clip_ids == ("00001", "00002")
    assert info.duration_seconds == 150


def test_fmts_codec_and_version_0300_are_accepted():
    data = _mpls([_seconds("00004", 0, 120, codec=b"FMTS")], version=b"0300")

    info = parse_mpls_bytes(data, "00004")

    assert info is not None
    assert info.clip_ids == ("00004",)
    assert info.duration_seconds == 120


def test_not_an_mpls_file_is_none():
    assert parse_mpls_bytes(b"NOTMPLS" + b"\x00" * 64, "00001") is None


def test_header_shorter_than_40_bytes_is_none():
    assert parse_mpls_bytes(b"MPLS0200" + b"\x00" * 20, "00001") is None


def test_playlist_start_outside_the_buffer_is_none():
    data = bytearray(_mpls([_seconds("00001", 0, 60)]))
    data[8:12] = struct.pack(">I", len(data) + 100)

    assert parse_mpls_bytes(bytes(data), "00001") is None


def test_truncated_body_is_none_not_an_exception():
    data = _mpls([_seconds("00001", 0, 600), _seconds("00002", 0, 300)])

    for cut in (45, 52, 60, len(data) - 30):
        assert parse_mpls_bytes(data[:cut], "00001") is None, cut


def test_garbage_after_a_valid_header_is_none():
    header = _mpls([])[:40]
    for garbage in (b"\xff" * 64, b"\x00\x00\x00\x08" + b"\xff" * 60):
        assert parse_mpls_bytes(header + garbage, "00001") is None


def test_playitem_body_shorter_than_20_bytes_is_none():
    short = b"00001M2TS\x00\x01\x00" + b"\x00" * 4  # 16 bytes, OUT_time missing
    item = struct.pack(">H", len(short)) + short

    assert parse_mpls_bytes(_mpls([item]), "00001") is None


def test_wrong_codec_identifier_is_none():
    data = _mpls([_seconds("00001", 0, 600, codec=b"XXXX")])

    assert parse_mpls_bytes(data, "00001") is None


def test_out_before_in_is_none():
    data = _mpls([_playitem("00001", 90_000, 45_000)])

    assert parse_mpls_bytes(data, "00001") is None


# --- read_bdmv -------------------------------------------------------------


def test_read_bdmv_finds_playlists_and_skips_the_first_play_stub(tmp_path):
    _write_playlist(tmp_path, "00000", _mpls([_seconds("00099", 0, 2)]))
    _write_playlist(tmp_path, "00200", _mpls([_seconds("00001", 0, 2580)]))

    structure = read_bdmv(tmp_path)

    assert structure is not None
    assert structure.source == "bdmv"
    assert [p.playlist_id for p in structure.playlists] == ["00200"]
    assert structure.playlists[0].duration_seconds == 2580
    assert structure.playlists[0].clip_ids == ("00001",)


def test_read_bdmv_ignores_unreadable_playlists(tmp_path):
    _write_playlist(tmp_path, "00001", b"garbage")
    _write_playlist(tmp_path, "00002", _mpls([_seconds("00002", 0, 1200)]))

    structure = read_bdmv(tmp_path)

    assert structure is not None
    assert [p.playlist_id for p in structure.playlists] == ["00002"]


def test_read_bdmv_without_a_playlist_dir_is_none(tmp_path):
    (tmp_path / "BDMV").mkdir()

    assert read_bdmv(tmp_path) is None


def test_read_bdmv_with_only_unreadable_playlists_is_none(tmp_path):
    _write_playlist(tmp_path, "00001", b"MPLS")
    _write_playlist(tmp_path, "00000", _mpls([_seconds("00001", 0, 5)]))

    assert read_bdmv(tmp_path) is None


def test_read_bdmv_on_a_missing_root_is_none(tmp_path):
    assert read_bdmv(tmp_path / "nowhere") is None
