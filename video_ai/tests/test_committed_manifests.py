"""Every committed manifest validates against its team.json (no video files needed).

This is the check ``python -m video_ai validate-manifest <file> --no-video-check`` runs: WARNs
are allowed, ERRORs are not.
"""

import pytest

from video_ai.common import ERROR, MANIFESTS_DIR, format_issues
from video_ai.manifest import load_manifest

MANIFESTS = sorted(MANIFESTS_DIR.rglob('*.json'))


def test_committed_manifests_exist():
    assert MANIFESTS, f'no manifests found under {MANIFESTS_DIR}'


@pytest.mark.parametrize(
    'path', MANIFESTS, ids=[p.relative_to(MANIFESTS_DIR).as_posix() for p in MANIFESTS]
)
def test_committed_manifest_has_no_errors(path):
    data, issues = load_manifest(path, check_video=False)
    assert data is not None, format_issues(path, issues)
    errors = [issue for issue in issues if issue[0] == ERROR]
    assert not errors, '\n'.join(format_issues(path, errors))
