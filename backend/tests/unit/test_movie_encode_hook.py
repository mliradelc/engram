"""SPEC-049: the movie tail must reach the post-organize encode hook.

``encode_hook.after_organize`` was only ever called from the two TV organize
sweeps in ``finalization_coordinator``. ``_finalize_ripped_movie`` filed the
movie and completed the job without it, so every movie stayed an un-encoded
MakeMKV master. These pin the movie call: once per file written, only on a
real success, after the title state is durable, fail-open, and guarded
against a concurrent save that finished the job during the encode await.
"""

import asyncio
import importlib

import pytest

from app.api.websocket import manager as ws_manager
from app.models import DiscJob, JobState
from app.models.disc_job import ContentType, DiscTitle, TitleState
from app.services import encode_hook
from app.services.job_manager import job_manager
from tests.unit.conftest import _unit_session_factory

jm_mod = importlib.import_module("app.services.job_manager")

MOVIE = "The Matrix"


@pytest.fixture(autouse=True)
def _quiet(monkeypatch):
    async def _noop(*a, **k):
        return None

    monkeypatch.setattr(ws_manager, "broadcast_title_update", _noop)
    monkeypatch.setattr(ws_manager, "broadcast_job_update", _noop)
    monkeypatch.setattr(jm_mod.state_machine, "_on_terminal_callbacks", [])
    monkeypatch.setattr(job_manager, "_send_discord_notification_for_state", _noop)


@pytest.fixture
def hook_calls(monkeypatch):
    calls: list[tuple[str, dict]] = []

    def _hook(final_path, *, context=None, loop=None, forced_class=None):
        calls.append((final_path, {"context": context, "loop": loop}))

    monkeypatch.setattr(encode_hook, "after_organize", _hook)
    return calls


def _organize_returning(monkeypatch, result: dict) -> None:
    monkeypatch.setattr(jm_mod.movie_organizer, "organize", lambda *a, **k: result)


async def _seed(tmp_path) -> tuple[int, int]:
    staged = tmp_path / "title_t00.mkv"
    staged.write_bytes(b"x")
    async with _unit_session_factory() as session:
        job = DiscJob(
            drive_id="/dev/sr0",
            volume_label="THE_MATRIX",
            content_type=ContentType.MOVIE,
            state=JobState.RIPPING,
            detected_title=MOVIE,
            tmdb_name=MOVIE,
            tmdb_id="603",
            tmdb_year=1999,
            staging_path=str(tmp_path),
        )
        session.add(job)
        await session.commit()
        await session.refresh(job)
        title = DiscTitle(
            job_id=job.id,
            title_index=0,
            duration_seconds=8160,
            is_selected=True,
            output_filename=str(staged),
            state=TitleState.MATCHED,
            video_resolution="1080p",
        )
        session.add(title)
        await session.commit()
        await session.refresh(title)
        return job.id, title.id


async def _finalize(job_id, tmp_path):
    await job_manager._finalize_ripped_movie(job_id, tmp_path, "THE_MATRIX", MOVIE)
    async with _unit_session_factory() as session:
        return await session.get(DiscJob, job_id)


def _success(final: str, extras: dict | None = None) -> dict:
    return {
        "success": True,
        "main_file": final,
        "extras": list((extras or {}).values()),
        "extras_mapping": extras or {},
        "error": None,
    }


@pytest.mark.unit
class TestMovieEncodeHook:
    async def test_success_calls_hook_once_with_final_path(self, tmp_path, monkeypatch, hook_calls):
        job_id, _ = await _seed(tmp_path)
        final = str(tmp_path / "lib" / "The Matrix (1999)" / "The Matrix (1999).mkv")
        _organize_returning(monkeypatch, _success(final))

        job = await _finalize(job_id, tmp_path)

        assert [c[0] for c in hook_calls] == [final]
        ctx = hook_calls[0][1]["context"]
        assert ctx["content_type"] == "movie"
        assert ctx["detected_title"] == MOVIE
        assert str(ctx["tmdb_id"]) == "603"
        assert ctx["tmdb_year"] == 1999
        assert hook_calls[0][1]["loop"] is not None
        assert job.state == JobState.COMPLETED

    async def test_extras_are_encoded_too_like_the_tv_path(self, tmp_path, monkeypatch, hook_calls):
        job_id, _ = await _seed(tmp_path)
        final = str(tmp_path / "lib" / "M (1999)" / "M (1999).mkv")
        extra = str(tmp_path / "lib" / "M (1999)" / "Extras" / "M (1999) - Extra 1.mkv")
        _organize_returning(monkeypatch, _success(final, {"title_t05.mkv": extra}))

        await _finalize(job_id, tmp_path)

        assert [c[0] for c in hook_calls] == [final, extra]

    async def test_skip_branch_does_not_call_hook(self, tmp_path, monkeypatch, hook_calls):
        job_id, _ = await _seed(tmp_path)
        _organize_returning(
            monkeypatch,
            {"success": True, "skipped": True, "main_file": None, "extras_mapping": {}},
        )

        job = await _finalize(job_id, tmp_path)

        assert hook_calls == []
        assert job.state == JobState.COMPLETED

    async def test_file_exists_branch_does_not_call_hook(self, tmp_path, monkeypatch, hook_calls):
        job_id, _ = await _seed(tmp_path)
        _organize_returning(
            monkeypatch,
            {
                "success": False,
                "error": "File already exists: /lib/The Matrix (1999).mkv",
                "error_code": "FILE_EXISTS",
                "main_file": None,
                "extras_mapping": {},
            },
        )

        job = await _finalize(job_id, tmp_path)

        assert hook_calls == []
        assert job.state == JobState.REVIEW_NEEDED

    async def test_failure_branch_does_not_call_hook(self, tmp_path, monkeypatch, hook_calls):
        job_id, _ = await _seed(tmp_path)
        _organize_returning(
            monkeypatch,
            {"success": False, "error": "disk full", "main_file": None, "extras_mapping": {}},
        )

        job = await _finalize(job_id, tmp_path)

        assert hook_calls == []
        assert job.state == JobState.FAILED

    async def test_hook_raising_does_not_fail_the_job(self, tmp_path, monkeypatch):
        job_id, title_id = await _seed(tmp_path)
        final = tmp_path / "lib" / "The Matrix (1999).mkv"
        final.parent.mkdir(parents=True)
        final.write_bytes(b"feature")
        _organize_returning(monkeypatch, _success(str(final)))

        def _boom(*a, **k):
            raise RuntimeError("encoder exploded")

        monkeypatch.setattr(encode_hook, "after_organize", _boom)

        job = await _finalize(job_id, tmp_path)

        assert job.state == JobState.COMPLETED
        assert job.final_path == str(final)
        assert final.read_bytes() == b"feature"
        async with _unit_session_factory() as session:
            assert (await session.get(DiscTitle, title_id)).state == TitleState.COMPLETED

    async def test_hook_runs_after_title_completed_is_committed(self, tmp_path, monkeypatch):
        """Read the DB from inside the hook: the title must already be durable."""
        job_id, title_id = await _seed(tmp_path)
        final = str(tmp_path / "lib" / "The Matrix (1999).mkv")
        _organize_returning(monkeypatch, _success(final))
        seen: list[tuple] = []

        async def _read():
            async with _unit_session_factory() as session:
                t = await session.get(DiscTitle, title_id)
                j = await session.get(DiscJob, job_id)
                return t.state, t.organized_to, j.state

        def _hook(final_path, *, context=None, loop=None, forced_class=None):
            seen.append(asyncio.run_coroutine_threadsafe(_read(), loop).result(timeout=10))

        monkeypatch.setattr(encode_hook, "after_organize", _hook)

        job = await _finalize(job_id, tmp_path)

        # Title committed COMPLETED before the encode; the job completes only after it.
        assert seen == [(TitleState.COMPLETED, final, JobState.ORGANIZING)]
        assert job.state == JobState.COMPLETED

    async def test_concurrent_completion_during_encode_is_not_overwritten(
        self, tmp_path, monkeypatch
    ):
        """SPEC-047 guard: a save that finished the job mid-encode owns its state."""
        job_id, _ = await _seed(tmp_path)
        _organize_returning(monkeypatch, _success(str(tmp_path / "lib" / "M.mkv")))

        async def _concurrent_save():
            async with _unit_session_factory() as session:
                j = await session.get(DiscJob, job_id)
                j.state = JobState.REVIEW_NEEDED
                j.review_reason = "set by a concurrent save"
                await session.commit()

        def _hook(final_path, *, context=None, loop=None, forced_class=None):
            asyncio.run_coroutine_threadsafe(_concurrent_save(), loop).result(timeout=10)

        monkeypatch.setattr(encode_hook, "after_organize", _hook)

        job = await _finalize(job_id, tmp_path)

        assert job.state == JobState.REVIEW_NEEDED
        assert job.review_reason == "set by a concurrent save"
