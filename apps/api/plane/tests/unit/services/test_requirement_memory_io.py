# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from unittest import mock

import pytest
import requests

from plane.app.services.requirements.agent_memory_io import (
    NativeMemoryError,
    native_memory_enabled,
    read_native_memory,
    write_native_memory,
)


@pytest.mark.unit
def test_native_memory_requests_are_bounded_and_never_return_remote_secrets(monkeypatch):
    monkeypatch.setenv("PLANE_HERMES_URL", "http://hermes")
    monkeypatch.setenv("PLANE_HERMES_TOKEN", "private-test-token")
    with mock.patch("plane.app.services.requirements.agent_memory_io.requests.post") as post:
        response = post.return_value.__enter__.return_value
        response.status_code = 200
        response.raw.read.return_value = b'{"enabled": false}'
        assert native_memory_enabled("project") is False
        assert post.call_args.kwargs["timeout"] == (5, 15)
        assert post.call_args.kwargs["allow_redirects"] is False
        response.status_code = 400
        response.raw.read.return_value = b'{"error": "private-test-secret"}'
        with pytest.raises(NativeMemoryError, match="^native_settings_failed$"):
            read_native_memory("project")
        response.raw.read.return_value = b'{"error": "project_busy"}'
        with pytest.raises(NativeMemoryError, match="^project_busy$"):
            read_native_memory("project")
        response.status_code = 200
        response.raw.read.return_value = b"x" * 500_001
        with pytest.raises(NativeMemoryError, match="^native_settings_failed$"):
            read_native_memory("project")
        post.side_effect = requests.Timeout("private-test-secret")
        with pytest.raises(NativeMemoryError, match="^hermes_unavailable$"):
            write_native_memory("project", "content", "revision", "actor")
