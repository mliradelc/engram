"""The subtitle-cache smoke workflow must validate the release the app downloads.

The app fetches `subtitle-cache-latest` from `settings.precomputed_cache_base_url`
(a GitHub `releases/download` URL). The smoke workflow downloads the same release
with `gh release download --repo <owner/name>`. If the two repos drift (e.g. the
workflow uses `${{ github.repository }}` on a fork that hosts no cache release),
the smoke job checks an artifact no user ever reads, and fails with
"release not found". This test pins the two together.
"""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[3]
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "subtitle-cache-smoke.yml"
CONFIG = REPO_ROOT / "backend" / "app" / "config.py"


def _config_release_repo() -> str:
    text = CONFIG.read_text(encoding="utf-8")
    m = re.search(r'precomputed_cache_base_url:\s*str\s*=\s*"([^"]+)"', text)
    assert m, "precomputed_cache_base_url default not found in config.py"
    url = m.group(1)
    um = re.fullmatch(r"https://github\.com/([^/]+/[^/]+)/releases/download/?", url)
    assert um, f"precomputed_cache_base_url is not a GitHub releases URL: {url}"
    return um.group(1)


def _workflow_download_repos() -> list[str]:
    text = WORKFLOW.read_text(encoding="utf-8")
    # Join shell line continuations so the multi-line gh call is one command.
    joined = re.sub(r"\\\s*\n\s*", " ", text)
    commands = [line for line in joined.splitlines() if "gh release download" in line]
    assert commands, "no `gh release download` call found in subtitle-cache-smoke.yml"
    repos = []
    for cmd in commands:
        m = re.search(r'--repo[ =](?:"([^"]+)"|(\S+))', cmd)
        assert m, f"`gh release download` without an explicit --repo: {cmd.strip()}"
        repos.append(m.group(1) or m.group(2))
    return repos


def test_smoke_downloads_from_the_repo_the_app_reads():
    expected = _config_release_repo()
    for repo in _workflow_download_repos():
        assert "${{" not in repo, (
            f"--repo {repo} is resolved per-repository; it must name the repo in "
            f"precomputed_cache_base_url ({expected})"
        )
        # GitHub owner/repo names are case-insensitive.
        assert repo.lower() == expected.lower()
