# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Per-project, content-addressed snapshots explicitly approved by an administrator.

Callers serialize catalog writes and agent runs with the project's existing lock.
Nothing in this module opens a path supplied by the model or executes source code.
"""

import hashlib
import json
import os
import re
import tempfile
import uuid
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit


MAX_SOURCE_BYTES = 64_000
MAX_ARCHIVE_BYTES = 8_000_000
MAX_SOURCES = 50
MAX_SLICE_LINES = 120
MAX_SLICE_BYTES = 12_000
ALLOWED_EXTENSIONS = {".py", ".ts", ".tsx", ".js", ".jsx", ".java", ".go", ".rs", ".md", ".sql", ".proto"}
DENIED_PARTS = {".git", ".env", "secrets", "credentials", "node_modules", "__pycache__", "venv", ".venv"}
SECRET_LITERAL = re.compile(
    r"(?im)^\s*(?:export\s+)?[\w-]*(?:password|api[_-]?key|secret|access[_-]?token|private[_-]?key)"
    r"[\w-]*\s*[:=]\s*['\"][^'\"\r\n]{8,}['\"]"
)
PRIVATE_KEY = re.compile(r"-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----")
EMPTY_MANIFEST = b'{"entries":[]}'


def _sha(data):
    return hashlib.sha256(data).hexdigest()


def _path(value):
    if not isinstance(value, str) or not value or len(value) > 300 or "\\" in value:
        raise ValueError("invalid_source_path")
    parsed = PurePosixPath(value)
    if (
        parsed.is_absolute()
        or str(parsed) != value
        or any(part in {".", ".."} or part.startswith(".") or part.lower() in DENIED_PARTS for part in parsed.parts)
        or any(ord(char) < 32 for char in value)
        or parsed.suffix.lower() not in ALLOWED_EXTENSIONS
    ):
        raise ValueError("invalid_source_path")
    return value


def _label(value):
    if not isinstance(value, str) or not value.strip() or len(value) > 200 or any(ord(c) < 32 for c in value):
        raise ValueError("invalid_source_metadata")
    if "://" in value:
        parsed = urlsplit(value)
        if parsed.username or parsed.password or parsed.query or parsed.fragment:
            raise ValueError("invalid_source_metadata")
    return value.strip()


def _module(value):
    try:
        return str(uuid.UUID(str(value)))
    except (TypeError, ValueError, AttributeError):
        raise ValueError("invalid_source_module") from None


def _atomic_write(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    if path.is_symlink() or path.parent.is_symlink():
        raise ValueError("source_storage_invalid")
    fd, temporary = tempfile.mkstemp(prefix=".source-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


class SourceCatalog:
    def __init__(self, home):
        self.home = Path(home)
        self.root = self.home / "source-snapshots"
        self.manifest = self.root / "manifest.json"
        self.blobs = self.root / "blobs"

    def _check_root(self):
        if self.root.is_symlink() or self.manifest.is_symlink() or self.blobs.is_symlink():
            raise ValueError("source_storage_invalid")
        if not self.root.resolve().is_relative_to(self.home.resolve()):
            raise ValueError("source_storage_invalid")

    def _manifest(self):
        self._check_root()
        raw = self.manifest.read_bytes() if self.manifest.is_file() else EMPTY_MANIFEST
        if len(raw) > 100_000:
            raise ValueError("source_catalog_invalid")
        try:
            data = json.loads(raw)
            entries = data["entries"]
            if not isinstance(entries, list) or len(entries) > MAX_SOURCES:
                raise ValueError
            seen = set()
            for item in entries:
                if not isinstance(item, dict):
                    raise ValueError
                ident, digest = item["id"], item["sha256"]
                module = _module(item["module_id"])
                path = _path(item["path"])
                if (
                    not isinstance(ident, str)
                    or not re.fullmatch(r"[0-9a-f]{32}", ident)
                    or ident != _sha((module + "\0" + path).encode())[:32]
                    or ident in seen
                    or not isinstance(digest, str)
                    or not re.fullmatch(r"[0-9a-f]{64}", digest)
                    or not isinstance(item["size"], int)
                    or not 0 < item["size"] <= MAX_SOURCE_BYTES
                ):
                    raise ValueError
                _label(item["origin"])
                _label(item["version"])
                seen.add(ident)
        except (ValueError, TypeError, KeyError, json.JSONDecodeError):
            raise ValueError("source_catalog_invalid") from None
        return raw, entries

    def list(self, module_ids=None):
        raw, entries = self._manifest()
        if module_ids is not None:
            allowed = {_module(value) for value in module_ids}
            entries = [entry for entry in entries if entry["module_id"] in allowed]
        return {"revision": _sha(raw), "entries": entries}

    def put(self, module_id, path, origin, version, content, revision):
        module, path, origin, version = _module(module_id), _path(path), _label(origin), _label(version)
        if not isinstance(content, str) or "\0" in content:
            raise ValueError("invalid_source_content")
        data = content.encode("utf-8")
        if not data or len(data) > MAX_SOURCE_BYTES or SECRET_LITERAL.search(content) or PRIVATE_KEY.search(content):
            raise ValueError("invalid_source_content")
        raw, entries = self._manifest()
        if revision != _sha(raw):
            raise ValueError("source_catalog_changed")
        ident = _sha((module + "\0" + path).encode())[:32]
        retained = [entry for entry in entries if entry["id"] != ident]
        if len(retained) >= MAX_SOURCES:
            raise ValueError("source_catalog_full")
        digest = _sha(data)
        self._check_root()
        if self.blobs.exists():
            existing = list(self.blobs.iterdir())
            if any(not entry.is_file() or entry.is_symlink() for entry in existing):
                raise ValueError("source_storage_invalid")
            total = sum(entry.stat().st_size for entry in existing)
        else:
            total = 0
        blob = self.blobs / digest
        if blob.exists():
            if blob.is_symlink() or _sha(blob.read_bytes()) != digest:
                raise ValueError("source_blob_changed")
        else:
            if total + len(data) > MAX_ARCHIVE_BYTES:
                raise ValueError("source_archive_full")
            _atomic_write(blob, data)
        retained.append(
            {
                "id": ident,
                "module_id": module,
                "path": path,
                "origin": origin,
                "version": version,
                "sha256": digest,
                "size": len(data),
            }
        )
        retained.sort(key=lambda entry: (entry["module_id"], entry["path"]))
        updated = json.dumps({"entries": retained}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        _atomic_write(self.manifest, updated)
        return self.list()

    def remove(self, source_id, revision):
        raw, entries = self._manifest()
        if revision != _sha(raw):
            raise ValueError("source_catalog_changed")
        retained = [entry for entry in entries if entry["id"] != source_id]
        if len(retained) == len(entries):
            raise ValueError("source_not_found")
        updated = json.dumps({"entries": retained}, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()
        _atomic_write(self.manifest, updated)
        return self.list()

    def read(self, source_id, module_ids, start_line, end_line):
        if not isinstance(source_id, str) or not re.fullmatch(r"[0-9a-f]{32}", source_id):
            raise ValueError("source_not_found")
        if (
            isinstance(start_line, bool)
            or isinstance(end_line, bool)
            or not isinstance(start_line, int)
            or not isinstance(end_line, int)
            or start_line < 1
            or end_line < start_line
            or end_line - start_line + 1 > MAX_SLICE_LINES
        ):
            raise ValueError("invalid_source_range")
        entry = next((item for item in self.list(module_ids)["entries"] if item["id"] == source_id), None)
        if not entry:
            raise ValueError("source_not_found")
        blob = self.blobs / entry["sha256"]
        self._check_root()
        if blob.is_symlink() or not blob.is_file() or not blob.resolve().is_relative_to(self.blobs.resolve()):
            raise ValueError("source_blob_changed")
        data = blob.read_bytes()
        if len(data) != entry["size"] or _sha(data) != entry["sha256"]:
            raise ValueError("source_blob_changed")
        try:
            lines = data.decode("utf-8").splitlines(keepends=True)
        except UnicodeDecodeError:
            raise ValueError("source_blob_changed") from None
        if start_line > len(lines):
            raise ValueError("invalid_source_range")
        last = min(end_line, len(lines))
        content = "".join(lines[start_line - 1 : last])
        if len(content.encode("utf-8")) > MAX_SLICE_BYTES:
            raise ValueError("source_slice_too_large")
        return {**entry, "start_line": start_line, "end_line": last, "total_lines": len(lines), "content": content}
