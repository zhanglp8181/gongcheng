# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Per-project native-file history, used while the project-home lock is held."""

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone


MAX_ENTRIES = 500
MAX_FILE_BYTES = 100_000


def sha256(value):
    return hashlib.sha256(value).hexdigest()


def sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


class NativeFileHistory:
    def __init__(self, home, path, write_atomic):
        self.home = home
        self.path = path
        self.write_atomic = write_atomic
        relative = path.relative_to(home).as_posix()
        self.root = home / ".plane-file-history"
        self.bucket = self.root / sha256(relative.encode())
        self.journal = self.bucket / "journal.json"

    def _check_paths(self):
        if self.root.is_symlink() or self.bucket.is_symlink() or self.journal.is_symlink():
            raise ValueError("native_history_invalid")

    def _read_file(self):
        data = self.path.read_bytes() if self.path.is_file() else b""
        if len(data) > MAX_FILE_BYTES:
            raise ValueError("native_file_too_large")
        return data

    def _blob(self, revision):
        if not isinstance(revision, str) or not re.fullmatch(r"[0-9a-f]{64}", revision):
            raise ValueError("native_history_invalid")
        blob = self.bucket / (revision + ".blob")
        if blob.is_symlink():
            raise ValueError("native_history_invalid")
        return blob

    def _save_journal(self, journal):
        self.write_atomic(self.journal, json.dumps(journal, ensure_ascii=False, separators=(",", ":")).encode())

    def _stored_blob(self, revision):
        blob = self._blob(revision)
        if not blob.is_file():
            raise ValueError("native_history_invalid")
        data = blob.read_bytes()
        if len(data) > MAX_FILE_BYTES or sha256(data) != revision:
            raise ValueError("native_history_invalid")
        return data

    def _archive(self, revision, data):
        blob = self._blob(revision)
        if blob.exists():
            self._stored_blob(revision)
        else:
            self.write_atomic(blob, data)

    def _load(self):
        self._check_paths()
        if not self.journal.exists():
            return {"version": 1, "entries": [], "pending": None}
        raw = self.journal.read_bytes()
        if len(raw) > 200_000:
            raise ValueError("native_history_invalid")
        journal = json.loads(raw)
        if (
            not isinstance(journal, dict)
            or journal.get("version") != 1
            or not isinstance(journal.get("entries"), list)
            or len(journal["entries"]) > MAX_ENTRIES
        ):
            raise ValueError("native_history_invalid")
        for entry in journal["entries"]:
            if not isinstance(entry, dict):
                raise ValueError("native_history_invalid")
            self._blob(entry.get("revision"))
        pending = journal.get("pending")
        if pending is not None:
            if not isinstance(pending, dict) or not isinstance(pending.get("entry"), dict):
                raise ValueError("native_history_invalid")
            self._stored_blob(pending.get("before"))
            self._stored_blob(pending["entry"].get("revision"))
            current = sha256(self._read_file())
            if current == pending["entry"]["revision"]:
                journal["entries"].append(pending["entry"])
            elif current != pending["before"]:
                raise ValueError("native_history_conflict")
            journal["pending"] = None
            self._save_journal(journal)
        return journal

    def list(self):
        journal = self._load()
        return {"entries": list(reversed(journal["entries"])), "current_revision": sha256(self._read_file())}

    def read(self, revision):
        journal = self._load()
        if not any(entry.get("revision") == revision for entry in journal["entries"]):
            raise ValueError("native_history_not_found")
        data = self._stored_blob(revision)
        return {"revision": revision, "content": data.decode("utf-8")}

    def write(self, content, revision, actor_id):
        self._check_paths()
        actor = str(uuid.UUID(str(actor_id)))
        if not isinstance(content, str) or len(content.encode()) > MAX_FILE_BYTES:
            raise ValueError("invalid_native_content")
        journal = self._load()
        before = self._read_file()
        before_revision = sha256(before)
        if revision != before_revision:
            raise ValueError("native_file_changed")
        after = content.encode()
        after_revision = sha256(after)
        if before_revision == after_revision:
            return {"revision": before_revision, "content": content}
        extra = 1 if not journal["entries"] or journal["entries"][-1]["revision"] != before_revision else 0
        if len(journal["entries"]) + extra + 1 > MAX_ENTRIES:
            raise ValueError("native_history_full")
        root_exists = self.root.exists()
        self.root.mkdir(mode=0o700, exist_ok=True)
        if not root_exists:
            sync_directory(self.home)
        bucket_exists = self.bucket.exists()
        self.bucket.mkdir(mode=0o700, exist_ok=True)
        if not bucket_exists:
            sync_directory(self.root)
        self._check_paths()
        now = datetime.now(timezone.utc).isoformat()
        if extra:
            self._archive(before_revision, before)
            journal["entries"].append(
                {
                    "id": str(uuid.uuid4()),
                    "revision": before_revision,
                    "actor_id": None,
                    "at": now,
                    "action": "initial" if len(journal["entries"]) == 0 else "external",
                }
            )
        else:
            self._stored_blob(before_revision)
        self._archive(after_revision, after)
        entry = {"id": str(uuid.uuid4()), "revision": after_revision, "actor_id": actor, "at": now, "action": "edit"}
        journal["pending"] = {"before": before_revision, "entry": entry}
        self._save_journal(journal)
        self.write_atomic(self.path, after)
        journal["entries"].append(entry)
        journal["pending"] = None
        self._save_journal(journal)
        return {"revision": after_revision, "content": content}
