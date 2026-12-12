# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Bounded, private access to the native project-memory file."""

import json
import os

import requests


class NativeMemoryError(Exception):
    """A safe error code; never include remote response bodies or credentials."""


def _settings(project_id, action, **values):
    url = os.environ.get("PLANE_HERMES_URL", "")
    token = os.environ.get("PLANE_HERMES_TOKEN", "")
    if not url or not token:
        raise NativeMemoryError("hermes_not_configured")
    try:
        with requests.post(
            url.rstrip("/") + "/settings",
            headers={"Authorization": "Bearer " + token},
            json={"project_id": str(project_id), "action": action, "kind": "memory", **values},
            timeout=(5, 15),
            allow_redirects=False,
            stream=True,
        ) as response:
            raw = response.raw.read(500_001, decode_content=True)
            if len(raw) > 500_000:
                raise NativeMemoryError("native_settings_failed")
            data = json.loads(raw)
            if response.status_code != 200:
                safe = {
                    "project_busy",
                    "native_file_changed",
                    "native_history_conflict",
                    "native_history_invalid",
                    "native_history_full",
                    "invalid_native_file",
                    "invalid_native_content",
                    "native_file_too_large",
                }
                code = data.get("error") if isinstance(data, dict) else None
                raise NativeMemoryError(code if code in safe else "native_settings_failed")
            if not isinstance(data, dict):
                raise NativeMemoryError("native_settings_failed")
            return data
    except (requests.RequestException, ValueError, TypeError):
        raise NativeMemoryError("hermes_unavailable") from None


def read_native_memory(project_id):
    return _settings(project_id, "read_file")


def native_memory_enabled(project_id):
    result = _settings(project_id, "memory_status")
    if type(result.get("enabled")) is not bool:
        raise NativeMemoryError("native_settings_failed")
    return result["enabled"]


def write_native_memory(project_id, content, base_revision, actor_id):
    return _settings(project_id, "write_file", content=content, revision=base_revision, actor_id=actor_id)
