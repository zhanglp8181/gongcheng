# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Native-memory staging; no staged content is committed by this module."""

import fcntl
import hashlib
import os
import re
import shutil
import stat
import tempfile
import uuid
from pathlib import Path


MAX_BYTES = 100_000
LEASE_MAGIC = b"gongcheng-staged-memory-v1\n"


def _sync_directory(path):
    descriptor = os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def cleanup_orphaned_stages(home):
    """Remove only recognizable stages whose process no longer holds a lease."""
    home = Path(home)
    root = home / ".plane-memory-staging"
    counts = {"removed": 0, "active": 0, "unknown": 0}
    if not root.exists() and not root.is_symlink():
        return counts
    if home.is_symlink() or root.is_symlink() or not root.is_dir():
        raise ValueError("invalid_staged_memory")
    for directory in root.iterdir():
        if (
            directory.is_symlink()
            or not directory.is_dir()
            or not re.fullmatch(r"[0-9a-f-]{36}-[a-z0-9_]{8}", directory.name)
        ):
            counts["unknown"] += 1
            continue
        try:
            uuid.UUID(directory.name[:36])
            descriptor = os.open(directory / ".lease", os.O_RDWR | os.O_NOFOLLOW | os.O_NONBLOCK)
        except (OSError, ValueError):
            counts["unknown"] += 1
            continue
        try:
            if (
                not stat.S_ISREG(os.fstat(descriptor).st_mode)
                or os.read(descriptor, len(LEASE_MAGIC) + 1) != LEASE_MAGIC
            ):
                counts["unknown"] += 1
                continue
            try:
                fcntl.flock(descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                counts["active"] += 1
                continue
            try:
                lease = directory / ".lease"
                if directory.is_symlink() or lease.is_symlink() or os.stat(lease).st_ino != os.fstat(descriptor).st_ino:
                    counts["unknown"] += 1
                    continue
                shutil.rmtree(directory)
                _sync_directory(root)
                counts["removed"] += 1
            finally:
                fcntl.flock(descriptor, fcntl.LOCK_UN)
        except FileNotFoundError:
            # A normal context exit may remove the directory concurrently.
            continue
        finally:
            os.close(descriptor)
    return counts


class StagedMemory:
    """Give one native store its own project-scoped, temporary memory files.

    The caller must separately authorize and transactionally commit any candidate.
    This component is deliberately not wired into live analysis until that
    commit and recovery protocol exists.
    """

    def __init__(self, home, run_id, content, store_factory, character_limit=100_000):
        self.home = Path(home)
        self.run_id = str(uuid.UUID(str(run_id)))
        if not isinstance(content, str) or type(character_limit) is not int or not 1 <= character_limit <= MAX_BYTES:
            raise ValueError("invalid_staged_memory")
        try:
            self.initial = content.encode("utf-8")
        except UnicodeError as error:
            raise ValueError("invalid_staged_memory") from error
        if len(self.initial) > MAX_BYTES:
            raise ValueError("invalid_staged_memory")
        self.store_factory = store_factory
        self.character_limit = character_limit
        self.temporary = None
        self.directory = None
        self.store = None
        self.lease = None

    def __enter__(self):
        root = self.home / ".plane-memory-staging"
        if self.home.is_symlink() or root.is_symlink() or not self.home.is_dir():
            raise ValueError("invalid_staged_memory")
        existed = root.exists()
        root.mkdir(mode=0o700, exist_ok=True)
        if not root.is_dir():
            raise ValueError("invalid_staged_memory")
        if not existed:
            _sync_directory(self.home)
        os.chmod(root, 0o700)
        self.temporary = tempfile.TemporaryDirectory(prefix=f"{self.run_id}-", dir=root)
        self.directory = Path(self.temporary.name)
        path = self.directory / "MEMORY.md"
        try:
            descriptor = os.open(self.directory / ".lease", os.O_CREAT | os.O_EXCL | os.O_RDWR | os.O_NOFOLLOW, 0o600)
            self.lease = os.fdopen(descriptor, "w+b")
            fcntl.flock(self.lease.fileno(), fcntl.LOCK_EX)
            self.lease.write(LEASE_MAGIC)
            self.lease.flush()
            os.fsync(self.lease.fileno())
            _sync_directory(self.directory)
            _sync_directory(root)
            descriptor = os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY | os.O_NOFOLLOW, 0o600)
            with os.fdopen(descriptor, "wb") as target:
                target.write(self.initial)
            self.store = self.store_factory(
                memory_char_limit=self.character_limit,
                user_char_limit=0,
                memory_enabled=True,
                user_profile_enabled=False,
            )
            self.store._path_for = self._path_for
            self.store.load_from_disk()
            return self
        except Exception:
            try:
                self.temporary.cleanup()
            finally:
                if self.lease:
                    self.lease.close()
                self.lease = None
            self.temporary = None
            self.directory = None
            self.store = None
            raise

    def _path_for(self, target):
        if not self.directory or target not in {"memory", "user"}:
            raise ValueError("invalid_staged_memory")
        return self.directory / ("MEMORY.md" if target == "memory" else "USER.md")

    def candidate(self):
        if not self.directory:
            raise ValueError("invalid_staged_memory")
        path = self._path_for("memory")
        try:
            descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
            with os.fdopen(descriptor, "rb") as source:
                if not stat.S_ISREG(os.fstat(source.fileno()).st_mode):
                    raise ValueError("invalid_staged_memory")
                data = source.read(MAX_BYTES + 1)
        except OSError as error:
            raise ValueError("invalid_staged_memory") from error
        if len(data) > MAX_BYTES:
            raise ValueError("invalid_staged_memory")
        try:
            content = data.decode("utf-8")
        except UnicodeError as error:
            raise ValueError("invalid_staged_memory") from error
        return {
            "content": content,
            "base_sha256": hashlib.sha256(self.initial).hexdigest(),
            "sha256": hashlib.sha256(data).hexdigest(),
            "changed": data != self.initial,
        }

    def __exit__(self, *_args):
        try:
            if self.temporary:
                self.temporary.cleanup()
        finally:
            if self.lease:
                self.lease.close()
            self.lease = None
            self.temporary = None
            self.directory = None
            self.store = None
