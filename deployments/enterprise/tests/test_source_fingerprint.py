# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""The installed-image shortcut must stop applying when build inputs change."""

import os
import subprocess
from pathlib import Path

import pytest


SCRIPT = Path(__file__).resolve().parents[1] / "source-fingerprint.sh"


@pytest.fixture
def project(tmp_path):
    (tmp_path / "apps").mkdir()
    (tmp_path / "apps" / "source.txt").write_text("original")
    (tmp_path / "app.sh").write_text("script")
    (tmp_path / ".env.enterprise").write_text("private setting")
    (tmp_path / "bin").mkdir()
    docker = tmp_path / "bin" / "docker"
    docker.write_text('#!/bin/sh\nprintf "sha256:%s\\n" "${5##*:}"\n')
    docker.chmod(0o755)
    return tmp_path


def bash(project, command):
    env = {**os.environ, "PATH": f"{project / 'bin'}:{os.environ['PATH']}"}
    return subprocess.run(
        ["bash", "-c", 'source "$1"; shift; ' + command, "bash", str(SCRIPT), str(project)],
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def fingerprint(project, host="example.test"):
    result = bash(project, f'plane_source_fingerprint "$1" "{host}"')
    assert result.returncode == 0, result.stderr
    return result.stdout.strip()


def test_source_root_config_and_symlink_change_fingerprint(project):
    original = fingerprint(project)
    (project / "apps" / "source.txt").write_text("updated")
    assert fingerprint(project) != original
    original = fingerprint(project)
    (project / "new-root-config.json").write_text("{}")
    assert fingerprint(project) != original
    original = fingerprint(project)
    (project / "apps" / "alias").symlink_to("source.txt")
    assert fingerprint(project) != original


def test_local_settings_and_build_outputs_do_not_change_fingerprint(project):
    original = fingerprint(project)
    (project / ".env.enterprise").write_text("changed private setting")
    (project / "apps" / "build").mkdir()
    (project / "apps" / "build" / "asset.js").write_text("output")
    (project / ".plane-prebuilt-images").write_text("marker")
    assert fingerprint(project) == original


def test_reuse_requires_same_host_source_and_image_ids(project):
    marker = project / ".plane-prebuilt-images"
    marker.write_text(f"v1\n{fingerprint(project)}\nsha256:local\nsha256:local\nsha256:nginx-1.30.8\n")
    check = 'plane_prebuilt_images_current "$1" example.test'
    assert bash(project, check).returncode == 0
    assert bash(project, 'plane_prebuilt_images_current "$1" other.test').returncode != 0
    marker.write_text(marker.read_text().replace("sha256:nginx-1.30.8", "sha256:other"))
    assert bash(project, check).returncode != 0
    marker.write_text("invalid\n")
    assert bash(project, check).returncode != 0
