"""contributor-welcome.yml stays on the same action versions as the rest of CI.

Every run of this pull_request_target workflow ended in `startup_failure` with
zero jobs (fork and upstream alike, since 2026-12-04). GitHub's API exposes no
reason, and the workflow was the only one on `actions/checkout@v7` while every
other workflow uses `@v6`. These tests keep it aligned with the repo's proven
checkout major and node24 opt-in, so it cannot drift onto a lone version again.
"""

import re
from collections import Counter
from pathlib import Path

WORKFLOWS = Path(__file__).resolve().parents[3] / ".github" / "workflows"
WELCOME = WORKFLOWS / "contributor-welcome.yml"
CHECKOUT = re.compile(r"uses:\s*actions/checkout@(v\d+)\b")


def test_welcome_uses_the_repo_wide_checkout_major():
    others = Counter()
    for wf in WORKFLOWS.glob("*.yml"):
        if wf != WELCOME:
            others.update(CHECKOUT.findall(wf.read_text(encoding="utf-8")))
    assert others, "no other workflow uses actions/checkout"
    repo_major = others.most_common(1)[0][0]

    welcome = CHECKOUT.findall(WELCOME.read_text(encoding="utf-8"))
    assert welcome, "contributor-welcome.yml no longer checks out the base branch"
    assert set(welcome) == {repo_major}


def test_welcome_opts_into_node24():
    text = WELCOME.read_text(encoding="utf-8")
    assert re.search(r'^\s*FORCE_JAVASCRIPT_ACTIONS_TO_NODE24:\s*"true"', text, re.M)


def test_welcome_still_greets_via_the_shared_script():
    text = WELCOME.read_text(encoding="utf-8")
    assert "pull_request_target" in text
    assert ".github/scripts/contributor-greeting.cjs" in text
    assert (WORKFLOWS.parent / "scripts" / "contributor-greeting.cjs").is_file()
