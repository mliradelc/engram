"""The scan-time disc structure hook (SPEC-058 T7).

Capture runs in ``identify_disc`` right after the scan, in a worker thread with
its own synchronous session, gated on ``structure_capture_enabled``. It is
evidence only: whatever happens inside it, the scan carries on unchanged.
"""

import asyncio
from types import SimpleNamespace

import pytest
from sqlalchemy.pool import StaticPool
from sqlmodel import Session, SQLModel, create_engine, select

import app.services.config_service as config_service
import app.services.disc_structure_service as service
from app.core.analyst import TitleInfo
from app.models import DiscJob, DiscPlaylist, JobState
from app.models.disc_job import ContentType
from tests.unit.test_disc_structure import _mpls, _seconds, _write_playlist
from tests.unit.test_identify_rip_first_gates import (
    _bare_coord,
    _make_analysis,
    _reload_job,
    _seed_identifying_job,
    gate_env,  # noqa: F401 (pytest fixture)
)

# EYES_WIDE_SHUT's shape in miniature: a feature ripped from playlist 00000 and
# a bare clip that also plays inside a play-all.
_TITLES = [
    TitleInfo(0, 9541, 0, 38, source_filename="00000.mpls", segment_map="1"),
    TitleInfo(4, 839, 0, 0, source_filename="00051.m2ts", segment_map="51"),
]


def _bdmv(root):
    _write_playlist(root, "00000", _mpls([_seconds("00001", 0, 9541)]))
    _write_playlist(root, "00034", _mpls([_seconds("00051", 0, 839)]))
    _write_playlist(
        root,
        "00039",
        _mpls([_seconds("00051", 0, 839), _seconds("00052", 0, 900), _seconds("00053", 0, 849)]),
    )
    return root


@pytest.fixture
def sync_engine(monkeypatch):
    engine = create_engine(
        "sqlite://", connect_args={"check_same_thread": False}, poolclass=StaticPool
    )
    SQLModel.metadata.create_all(engine)
    monkeypatch.setattr(config_service, "_get_sync_engine", lambda: engine)
    yield engine
    engine.dispose()


def _seed(engine, **fields) -> int:
    with Session(engine) as session:
        job = DiscJob(drive_id="/dev/sr0", volume_label="EYES_WIDE_SHUT", **fields)
        session.add(job)
        session.commit()
        session.refresh(job)
        return job.id


def _rows(engine, job_id) -> dict[str, int | None]:
    with Session(engine) as session:
        rows = session.exec(select(DiscPlaylist).where(DiscPlaylist.job_id == job_id)).all()
        return {r.playlist_id: r.mapped_title_index for r in rows}


# --- capture_for_job: the thread body ---------------------------------------


@pytest.mark.unit
class TestCaptureForJob:
    def test_reads_the_completed_backup_with_its_own_session(self, sync_engine, tmp_path):
        root = _bdmv(tmp_path / "backup")
        job_id = _seed(sync_engine, backup_status="completed", backup_path=str(root))

        written = service.capture_for_job(job_id, _TITLES)

        assert written == 3
        # stem join for the feature, exact-clip-set join for the bare clip; the
        # play-all that also plays clip 00051 is not that title
        assert _rows(sync_engine, job_id) == {"00000": 0, "00034": 4, "00039": None}

    def test_no_tree_writes_nothing(self, sync_engine):
        job_id = _seed(sync_engine)

        assert service.capture_for_job(job_id, _TITLES) == 0
        assert _rows(sync_engine, job_id) == {}

    def test_unknown_job_is_zero(self, sync_engine):
        assert service.capture_for_job(999, _TITLES) == 0

    def test_engine_failure_is_zero_not_an_exception(self, monkeypatch):
        def broken():
            raise RuntimeError("no database")

        monkeypatch.setattr(config_service, "_get_sync_engine", broken)

        assert service.capture_for_job(1, _TITLES) == 0


# --- the gate ---------------------------------------------------------------


def _flag(monkeypatch, **fields):
    monkeypatch.setattr(config_service, "get_config_sync", lambda: SimpleNamespace(**fields))


@pytest.mark.unit
class TestGate:
    @pytest.mark.parametrize("fields", [{"structure_capture_enabled": False}, {}])
    def test_flag_off_or_absent_reads_nothing(self, sync_engine, tmp_path, monkeypatch, fields):
        root = _bdmv(tmp_path / "backup")
        job_id = _seed(sync_engine, backup_status="completed", backup_path=str(root))
        _flag(monkeypatch, **fields)

        def must_not_run(*a, **k):
            raise AssertionError("structure read with the flag off")

        monkeypatch.setattr(service, "read_bdmv", must_not_run)

        assert service.capture_for_job(job_id, _TITLES) == 0
        assert _rows(sync_engine, job_id) == {}

    def test_config_failure_is_zero_not_an_exception(self, monkeypatch):
        def broken():
            raise OSError("db")

        monkeypatch.setattr(config_service, "get_config_sync", broken)

        assert service.capture_for_job(1, _TITLES) == 0


def _coord():
    from app.services.identification_coordinator import IdentificationCoordinator

    return IdentificationCoordinator.__new__(IdentificationCoordinator)


@pytest.mark.unit
class TestCoordinatorHook:
    async def test_hands_the_job_and_titles_to_a_worker_thread(self, monkeypatch):
        seen = []

        def fake_capture(job_id, titles):
            seen.append((job_id, titles))
            return 3

        monkeypatch.setattr(service, "capture_for_job", fake_capture)
        calls = []
        real_to_thread = asyncio.to_thread

        async def spy_to_thread(fn, *args, **kwargs):
            calls.append(fn)
            return await real_to_thread(fn, *args, **kwargs)

        monkeypatch.setattr(asyncio, "to_thread", spy_to_thread)

        await _coord()._capture_disc_structure(7, _TITLES)

        assert calls == [fake_capture]
        assert seen == [(7, _TITLES)]

    async def test_capture_exception_is_swallowed(self, monkeypatch):
        def boom(*a, **k):
            raise RuntimeError("mount exploded")

        monkeypatch.setattr(service, "capture_for_job", boom)

        await _coord()._capture_disc_structure(7, _TITLES)  # no raise


# --- identify_disc ----------------------------------------------------------


@pytest.fixture
def capture_env(gate_env, monkeypatch):  # noqa: F811
    """identify_disc's environment with the flag on (the real default)."""
    _flag(monkeypatch, structure_capture_enabled=True)
    return gate_env


@pytest.mark.unit
class TestIdentifyDiscHook:
    async def test_captures_after_the_scan_and_before_classification(
        self, capture_env, monkeypatch
    ):
        job_id = await _seed_identifying_job("MINISERIES_D2")
        analysis = _make_analysis(ContentType.TV, "Miniseries", season=None, tmdb_id=777)
        coord = _bare_coord(analysis, _TITLES, "MINISERIES_D2", seasons=[1])
        order: list[str] = []

        def fake_capture(jid, titles):
            order.append("capture")
            assert (jid, titles) == (job_id, _TITLES)
            return 0

        async def classify(*a, **k):
            order.append("classify")
            return analysis

        monkeypatch.setattr(service, "capture_for_job", fake_capture)
        coord._run_classification = classify

        await coord.identify_disc(job_id)

        assert order == ["capture", "classify"]
        assert (await _reload_job(job_id)).state == JobState.RIPPING

    async def test_a_failing_capture_does_not_change_the_outcome(self, capture_env, monkeypatch):
        job_id = await _seed_identifying_job("MINISERIES_D2")
        analysis = _make_analysis(ContentType.TV, "Miniseries", season=None, tmdb_id=777)
        coord = _bare_coord(analysis, _TITLES, "MINISERIES_D2", seasons=[1])

        def boom(*a, **k):
            raise RuntimeError("structure read failed")

        monkeypatch.setattr(service, "capture_for_job", boom)

        await coord.identify_disc(job_id)

        job = await _reload_job(job_id)
        assert job.state == JobState.RIPPING
        assert job.error_message is None
        coord._run_ripping.assert_awaited_once_with(job_id)

    async def test_no_titles_fails_the_scan_without_capturing(self, capture_env, monkeypatch):
        job_id = await _seed_identifying_job("EMPTY")
        coord = _bare_coord(_make_analysis(ContentType.TV, "X"), [], "EMPTY")

        def must_not_run(*a, **k):
            raise AssertionError("captured an empty scan")

        monkeypatch.setattr(service, "capture_for_job", must_not_run)

        await coord.identify_disc(job_id)

        assert (await _reload_job(job_id)).state == JobState.FAILED
