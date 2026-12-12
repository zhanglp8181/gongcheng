# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Private Hermes service. The application, never the browser, holds its bearer token."""

import fcntl
import hashlib
import hmac
import json
import os
import re
import signal
import stat
import subprocess
import sys
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import hermes_yaml
from native_history import NativeFileHistory, sync_directory
from source_catalog import SourceCatalog
from staged_memory import cleanup_orphaned_stages


ROOT = Path(os.environ.get("PLANE_HERMES_DATA", "/data"))
SOURCE = Path("/opt/hermes-source")
SITE = "/opt/hermes-site"
TOKEN = os.environ.get("PLANE_HERMES_TOKEN", "")
MAX_BODY = 2_000_000
MAX_NATIVE_FILE = 100_000
PROJECT_SKILL = "project-requirement-analysis"
TOOL_CATALOG = {
    "skills": {
        "files": (
            "tools/skills_tool.py",
            "tools/skills_tool_plugin.py",
            "tools/path_security.py",
        ),
        "description": "Native skills list, instructions and references",
    },
    "project_source_read": {
        "files": ("agent_worker.py",),
        "description": "Read authorized project source snapshots",
    },
    "memory": {
        "files": ("tools/memory_tool.py", "tools/memory_tool_store.py"),
        "description": "Project memory",
    },
}
DEFAULT_PROJECT_SKILL = """---
name: project-requirement-analysis
description: 记录本项目的模块边界，辅助拆分需求。
---

# 本项目需求拆分

请项目维护人补充各模块的详细职责、应用边界和经过核实的代码线索。
拆分时同时读取项目当前模块配置；信息不足或出现冲突时提出待澄清问题。
必要时只通过 project_source_read 读取管理员提供的受控源码快照，并核对来源、版本和摘要。
快照不等于实时线上代码；未实际读取的内容不得声称已经读取。
不要将未核实的功能当成已经实现，也不要编造需求原文。
"""
AUDITED = {
    "run_agent.py": "633c968343fe4c54f8f81a07a67bbc753deb0e3cc64ef87c1aa49d053a76ebc9",
    "model_tools.py": "d1da6f6d7346ca7c9a4eb67337056492bdc219dc55fb1df7cb1f49cd189a94aa",
    "tools/registry.py": "f73137030e95b47b92702f935d95f2cd01740b61161d7d940d6c83f02401294d",
    "tools/memory_tool.py": "00c86420cb4d824dbfe2806b1f748a1fc182b8c11ea2f902e8b77d3d035624dd",
    "tools/memory_tool_store.py": "0f665c95fcf44e3115c7a625622885e20254418b414a92a1f8570d1300e9fc31",
    "tools/skills_tool.py": "0b6fbd304a6fff74c3e1afee3e959985b2205dc1926c7474ca5cc7a8bd8ea107",
    "tools/skills_tool_plugin.py": "b536d0798530f27997b7a33879f9d907993c3f15048781155037b8d6d49f6196",
    "tools/path_security.py": "13439f63f555e7f441e1d8b7e1091906ac67f125fd97cdd227c5ff0c5e4a7de1",
    "agent/stream_delivery.py": "acdc41c213db188a8452cd7866f12bf8880096e02b0c71612598fcf9b9d3b8b8",
    "agent/inline_tool_executors.py": "b6ffcad0008c9152e2c8af75eaeaf94c94cc6582231832600ab6f92ccdee1c9b",
    "agent/agent_init.py": "bd7adefd16bc728934e54b89d1d72ae04063b3e23650c39651ff664e9b56794f",
    "agent/system_prompt.py": "8476330bb0f30b05f135f3174da7ff967f07247eb5103e5a837a0d42d585b9b8",
    "agent/tool_executor.py": "201ef6dafb7ea1a78080aa55eb8e101d4f6713430716222d9901acf4ca1f26b7",
    "hermes_cli/plugins.py": "fae87bc56c6ca7470e838577272353d0e4d5a6876f6c7f0bc9bdae3f48af7afe",
    "agent/shell_hooks.py": "cfd37b43a5c0265042c87bb005869023193290bb59b390867c896e3869d6a269",
    "tools/mcp_tool_config.py": "02d05318c60b5f203610185e9ca152ec15276420d3d11060cbbef206cd651797",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def write_atomic(path, data):
    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    fd, temporary = tempfile.mkstemp(prefix=".plane-", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as target:
            target.write(data)
            target.flush()
            os.fsync(target.fileno())
        os.chmod(temporary, 0o600)
        os.replace(temporary, path)
        sync_directory(path.parent)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


@contextmanager
def project_home(raw_id, *, wait=True):
    project_id = str(uuid.UUID(raw_id))
    projects = ROOT / "projects"
    home = projects / project_id
    if ROOT.is_symlink() or projects.is_symlink() or home.is_symlink():
        raise ValueError("invalid_native_file")
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(home, 0o700)
    try:
        descriptor = os.open(home / ".lock", os.O_CREAT | os.O_RDWR | os.O_NOFOLLOW, 0o600)
    except OSError as error:
        raise ValueError("invalid_native_file") from error
    with os.fdopen(descriptor, "a+b") as lock:
        if not stat.S_ISREG(os.fstat(lock.fileno()).st_mode):
            raise ValueError("invalid_native_file")
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | (0 if wait else fcntl.LOCK_NB))
        except BlockingIOError:
            raise ValueError("project_busy") from None
        try:
            cleanup_orphaned_stages(home)
            for relative in ("memories", "skills"):
                directory = home / relative
                if directory.is_symlink():
                    raise ValueError("invalid_native_file")
                directory.mkdir(exist_ok=True, mode=0o700)
            skill_directory = home / "skills" / PROJECT_SKILL
            if skill_directory.is_symlink():
                raise ValueError("invalid_native_file")
            skill_directory.mkdir(exist_ok=True, mode=0o700)
            for name, initial in (
                (
                    "SOUL.md",
                    "你是项目需求分析助手。忠于需求，保留原文依据，对不确定事项提出问题。\n",
                ),
                ("memories/MEMORY.md", ""),
                (f"skills/{PROJECT_SKILL}/SKILL.md", DEFAULT_PROJECT_SKILL),
            ):
                path = home / name
                if path.is_symlink():
                    raise ValueError("invalid_native_file")
                if not path.exists():
                    write_atomic(path, initial.encode())
            for name in ("config.yaml", ".env"):
                template = ROOT / "template" / name
                if not (home / name).exists() and template.is_file():
                    write_atomic(home / name, template.read_bytes())
            yield home
        finally:
            fcntl.flock(lock, fcntl.LOCK_UN)


def file_value(path):
    data = path.read_bytes() if path.is_file() else b""
    if len(data) > MAX_NATIVE_FILE:
        raise ValueError("native_file_too_large")
    return {"content": data.decode("utf-8"), "revision": digest(data)}


def model_revision(config, env):
    return hmac.new(TOKEN.encode(), b"plane-model\0" + config + b"\0" + env, hashlib.sha256).hexdigest()


def runtime_limits(config, overrides=None):
    if not isinstance(config, dict):
        raise ValueError("invalid_model_configuration")
    current = config.get("plane_runtime", {})
    if not isinstance(current, dict):
        raise ValueError("invalid_model_configuration")
    overrides = overrides or {}
    bounds = {
        "max_iterations": (20, 1, 40),
        "max_tool_calls": (32, 1, 100),
        "timeout_seconds": (300, 10, 300),
    }
    result = {}
    for key, (default, minimum, maximum) in bounds.items():
        value = overrides.get(key, current.get(key, default))
        if isinstance(value, str) and re.fullmatch(r"[0-9]{1,3}", value):
            value = int(value)
        if type(value) is not int or not minimum <= value <= maximum:
            raise ValueError("invalid_model_configuration")
        result[key] = value
    return result


def native_file(home, kind, name, reference=""):
    if reference and kind != "skill":
        raise ValueError("invalid_native_file")
    if kind == "soul":
        path = home / "SOUL.md"
    elif kind == "memory":
        if (home / "memories").is_symlink():
            raise ValueError("invalid_native_file")
        path = home / "memories/MEMORY.md"
    elif kind == "skill" and isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
        if (home / "skills").is_symlink() or (home / "skills" / name).is_symlink():
            raise ValueError("invalid_native_file")
        root = home / "skills" / name
        if reference:
            if not isinstance(reference, str) or len(reference) > 200 or "\\" in reference:
                raise ValueError("invalid_native_file")
            parts = PurePosixPath(reference).parts
            if (
                len(parts) < 2
                or len(parts) > 8
                or parts[0] != "references"
                or any(not re.fullmatch(r"[A-Za-z0-9_.-]+", part) or part in {".", ".."} for part in parts)
                or PurePosixPath(reference).suffix.lower() not in {".md", ".txt", ".json", ".yaml", ".yml"}
            ):
                raise ValueError("invalid_native_file")
            path = root.joinpath(*parts)
            current = root
            for part in parts:
                current = current / part
                if current.is_symlink():
                    raise ValueError("invalid_native_file")
            if not path.resolve().is_relative_to(root.resolve()):
                raise ValueError("invalid_native_file")
        else:
            path = root / "SKILL.md"
    else:
        raise ValueError("invalid_native_file")
    if path.is_symlink() or not path.resolve().is_relative_to(home.resolve()):
        raise ValueError("invalid_native_file")
    return path


def _env_has_value(data, name):
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", name):
        return False
    match = re.search(
        r"(?m)^[ \t]*(?:export[ \t]+)?" + re.escape(name) + r"[ \t]*=[ \t]*(.*)$",
        data.decode(),
    )
    return bool(match and match.group(1).strip() not in {"", "''", '""'})


def tool_policy(home):
    path = home / "plane-tool-policy.json"
    if not path.exists():
        return {
            "version": 1,
            "tools": {name: True for name in TOOL_CATALOG},
            "disabled_skills": [],
            "history": [],
        }
    raw = path.read_bytes()
    if len(raw) > MAX_NATIVE_FILE:
        raise ValueError("invalid_tool_policy")
    value = json.loads(raw)
    if (
        not isinstance(value, dict)
        or value.get("version") != 1
        or not isinstance(value.get("tools"), dict)
        or set(value["tools"]) != set(TOOL_CATALOG)
        or any(not isinstance(enabled, bool) for enabled in value["tools"].values())
        or not isinstance(value.get("disabled_skills"), list)
        or any(
            not isinstance(name, str) or not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name)
            for name in value["disabled_skills"]
        )
        or not isinstance(value.get("history"), list)
        or len(value["history"]) > 500
    ):
        raise ValueError("invalid_tool_policy")
    return value


def policy_revision(policy):
    return digest(json.dumps(policy, sort_keys=True, ensure_ascii=False, separators=(",", ":")).encode())


def tool_source(name):
    if name not in TOOL_CATALOG:
        raise ValueError("invalid_tool")
    pieces = []
    for relative in TOOL_CATALOG[name]["files"]:
        path = Path(__file__).with_name(relative) if relative == "agent_worker.py" else SOURCE / relative
        if not path.is_file() or (relative in AUDITED and digest(path.read_bytes()) != AUDITED[relative]):
            raise ValueError("hermes_runtime_invalid")
        raw = path.read_bytes()
        if len(raw) > 300_000:
            raise ValueError("native_file_too_large")
        pieces.append(f"# {relative}\n" + raw.decode("utf-8"))
    content = "\n\n".join(pieces)
    return {"content": content, "revision": digest(content.encode())}


def handle_settings(home, payload):
    action = payload.get("action")
    if action == "read_tool":
        return tool_source(payload.get("name"))
    if action == "skill_files":
        skill = native_file(home, "skill", payload.get("name"))
        if not skill.is_file():
            raise ValueError("invalid_native_file")
        root = skill.parent
        directory = root / "references"
        if directory.is_symlink():
            raise ValueError("invalid_native_file")
        files = []
        if directory.is_dir():
            for candidate in directory.rglob("*"):
                if not candidate.is_file():
                    continue
                relative = candidate.relative_to(root).as_posix()
                try:
                    if native_file(home, "skill", payload.get("name"), relative) == candidate:
                        files.append(relative)
                except ValueError:
                    continue
                if len(files) > 200:
                    raise ValueError("native_file_too_large")
        return {"files": sorted(files)}
    if action == "write_policy":
        policy = tool_policy(home)
        if payload.get("revision") != policy_revision(policy):
            raise ValueError("native_file_changed")
        actor = str(uuid.UUID(str(payload.get("actor_id"))))
        name, enabled, kind = (
            payload.get("name"),
            payload.get("enabled"),
            payload.get("kind"),
        )
        if not isinstance(enabled, bool):
            raise ValueError("invalid_tool_policy")
        if kind == "tool" and name in TOOL_CATALOG:
            policy["tools"][name] = enabled
        elif kind == "skill" and isinstance(name, str) and re.fullmatch(r"[a-z0-9][a-z0-9-]{0,63}", name):
            if not native_file(home, "skill", name).is_file():
                raise ValueError("invalid_native_file")
            disabled = set(policy["disabled_skills"])
            disabled.discard(name) if enabled else disabled.add(name)
            policy["disabled_skills"] = sorted(disabled)
        else:
            raise ValueError("invalid_tool_policy")
        policy["history"] = [
            *policy["history"],
            {
                "actor_id": actor,
                "at": datetime.now(timezone.utc).isoformat(),
                "kind": kind,
                "name": name,
                "enabled": enabled,
            },
        ][-500:]
        write_atomic(
            home / "plane-tool-policy.json",
            json.dumps(policy, ensure_ascii=False, indent=2).encode(),
        )
        return {"policy": policy, "policy_revision": policy_revision(policy)}
    if action == "source_list":
        return SourceCatalog(home).list()
    if action == "source_put":
        return SourceCatalog(home).put(
            payload.get("module_id"),
            payload.get("path"),
            payload.get("origin"),
            payload.get("version"),
            payload.get("content"),
            payload.get("revision"),
        )
    if action == "source_remove":
        return SourceCatalog(home).remove(payload.get("source_id"), payload.get("revision"))
    if action == "memory_status":
        return {"enabled": tool_policy(home)["tools"]["memory"]}
    if action == "read":
        config_bytes = (home / "config.yaml").read_bytes() if (home / "config.yaml").exists() else b""
        env_bytes = (home / ".env").read_bytes() if (home / ".env").exists() else b""
        config = hermes_yaml.safe_load(config_bytes.decode()) if config_bytes else {}
        limits = runtime_limits(config)
        model = config.get("model", {}) if isinstance(config, dict) else {}
        key_env = model.get("key_env", "") if isinstance(model, dict) else ""
        has_key = _env_has_value(env_bytes, key_env)
        model_url = model.get("base_url", "") if isinstance(model, dict) else ""
        if not isinstance(model_url, str) or urlsplit(model_url).query or urlsplit(model_url).fragment:
            model_url = ""
        skills = [path.parent.name for path in (home / "skills").glob("*/SKILL.md") if path.is_file()]
        policy = tool_policy(home)
        for kind in ("soul", "memory"):
            NativeFileHistory(home, native_file(home, kind, None), write_atomic).list()
        return {
            "soul": file_value(native_file(home, "soul", None)),
            "memory": file_value(native_file(home, "memory", None)),
            "skills": sorted(skills),
            "model": model.get("default", "") if isinstance(model, dict) else "",
            "model_base_url": model_url,
            "model_configured": has_key,
            "model_revision": model_revision(config_bytes, env_bytes),
            "runtime_limits": limits,
            "native_file_max_bytes": MAX_NATIVE_FILE,
            "policy": policy,
            "policy_revision": policy_revision(policy),
            "tools": [
                {
                    "name": name,
                    "description": item["description"],
                    "enabled": policy["tools"][name],
                }
                for name, item in TOOL_CATALOG.items()
            ],
        }
    if action == "read_file":
        path = native_file(home, payload.get("kind"), payload.get("name"), payload.get("path") or "")
        NativeFileHistory(home, path, write_atomic).list()
        return file_value(path)
    if action in {"file_history", "read_file_history"}:
        path = native_file(home, payload.get("kind"), payload.get("name"), payload.get("path") or "")
        history = NativeFileHistory(home, path, write_atomic)
        return history.list() if action == "file_history" else history.read(payload.get("history_revision"))
    if action == "write_file":
        path = native_file(home, payload.get("kind"), payload.get("name"), payload.get("path") or "")
        return NativeFileHistory(home, path, write_atomic).write(
            payload.get("content"), payload.get("revision"), payload.get("actor_id")
        )
    if action == "write_model":
        model, url, key = (
            payload.get("model"),
            payload.get("base_url"),
            payload.get("api_key", ""),
        )
        if (
            not all(isinstance(value, str) for value in (model, url, key))
            or not model.strip()
            or len(model) > 200
            or len(url) > 2000
            or len(key) > 4000
        ):
            raise ValueError("invalid_model_configuration")
        parsed = urlsplit(url)
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username
            or parsed.password
            or parsed.fragment
            or parsed.query
            or any(ord(c) < 32 for c in model + url + key)
        ):
            raise ValueError("invalid_model_configuration")
        config_path, env_path = home / "config.yaml", home / ".env"
        previous_config = config_path.read_bytes() if config_path.exists() else None
        previous_env = env_path.read_bytes() if env_path.exists() else None
        if payload.get("revision") != model_revision(previous_config or b"", previous_env or b""):
            raise ValueError("native_file_changed")
        if len(previous_config or b"") > MAX_NATIVE_FILE or len(previous_env or b"") > MAX_NATIVE_FILE:
            raise ValueError("native_file_too_large")
        config = hermes_yaml.safe_load(previous_config.decode()) if previous_config else {}
        if not isinstance(config, dict):
            raise ValueError("invalid_model_configuration")
        limits = runtime_limits(
            config,
            {key: payload[key] for key in ("max_iterations", "max_tool_calls", "timeout_seconds") if key in payload},
        )
        model_config = config.get("model", {})
        if not isinstance(model_config, dict):
            raise ValueError("invalid_model_configuration")
        previous_key_name = model_config.get("key_env", "")
        if not key and not _env_has_value(previous_env or b"", previous_key_name):
            raise ValueError("invalid_model_configuration")
        model_config.pop("api_key", None)
        model_config.update(
            default=model.strip(),
            provider="custom",
            base_url=url.strip(),
            key_env="PLANE_HERMES_API_KEY" if key else previous_key_name,
        )
        config["model"] = model_config
        config["plane_runtime"] = limits
        config.setdefault("memory", {"memory_enabled": True, "user_profile_enabled": False})
        new_env = previous_env or b""
        if key:
            lines = new_env.decode().splitlines()
            lines = [line for line in lines if not re.match(r"^\s*(?:export\s+)?PLANE_HERMES_API_KEY\s*=", line)]
            lines.append("PLANE_HERMES_API_KEY=" + json.dumps(key, ensure_ascii=False))
            new_env = ("\n".join(lines) + "\n").encode()
        new_config = hermes_yaml.safe_dump(config, sort_keys=False).encode()
        try:
            write_atomic(env_path, new_env)
            write_atomic(config_path, new_config)
        except Exception:
            for path, old in ((config_path, previous_config), (env_path, previous_env)):
                if old is None:
                    path.unlink(missing_ok=True)
                else:
                    write_atomic(path, old)
            raise
        return {
            "model": model.strip(),
            "model_base_url": url.strip(),
            "model_configured": True,
            "model_revision": model_revision(new_config, new_env),
            "runtime_limits": limits,
        }
    if action == "test_model":
        config_path, env_path = home / "config.yaml", home / ".env"
        config = config_path.read_bytes() if config_path.exists() else b""
        env = env_path.read_bytes() if env_path.exists() else b""
        if payload.get("revision") != model_revision(config, env):
            raise ValueError("native_file_changed")
        if len(config) > MAX_NATIVE_FILE or len(env) > MAX_NATIVE_FILE:
            raise ValueError("invalid_model_configuration")
        return probe_saved_model(home, payload["revision"])
    raise ValueError("invalid_settings_action")


def probe_saved_model(home, revision):
    if not all(
        (SOURCE / name).is_file() and digest((SOURCE / name).read_bytes()) == expected
        for name, expected in AUDITED.items()
    ):
        raise ValueError("hermes_runtime_invalid")
    environment = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "HERMES_SAFE_MODE": "1",
        "PYTHONPATH": f"{SOURCE}:{SITE}",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
    }
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("model_probe.py"))],
        cwd=SOURCE,
        env=environment,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        stdout, _ = process.communicate(timeout=25)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.communicate()
        raise ValueError("model_probe_timeout") from None
    if process.returncode != 0 or len(stdout) > 1024:
        raise ValueError("model_probe_failed")
    try:
        result = json.loads(stdout)
    except (UnicodeError, ValueError):
        raise ValueError("model_probe_failed") from None
    if not isinstance(result, dict) or set(result) != {"connected"} or result["connected"] is not True:
        raise ValueError("model_probe_failed")
    return {"connected": True, "model_revision": revision}


def verify_memory_snapshot(before, after, observed):
    expected = before["memory"]
    if expected is None:
        if observed is not None or after["memory"] is not None:
            raise ValueError("native_file_changed")
    elif (
        not isinstance(observed, dict)
        or observed.get("sha256") != expected
        or after["memory"] != expected
        or type(observed.get("size")) is not int
        or not 0 <= observed["size"] <= MAX_NATIVE_FILE
    ):
        raise ValueError("native_file_changed")


def run_agent(home, payload):
    if not all(
        (SOURCE / name).is_file() and digest((SOURCE / name).read_bytes()) == expected
        for name, expected in AUDITED.items()
    ):
        raise ValueError("hermes_runtime_invalid")

    policy = tool_policy(home)
    expected_memory_enabled = payload.get("expected_memory_enabled")
    if expected_memory_enabled is not None and expected_memory_enabled is not policy["tools"]["memory"]:
        raise ValueError("native_file_changed")
    config = hermes_yaml.safe_load((home / "config.yaml").read_text()) if (home / "config.yaml").exists() else {}
    limits = runtime_limits(config)

    def native_hashes():
        for kind in ("soul", "memory") if policy["tools"]["memory"] else ("soul",):
            NativeFileHistory(home, native_file(home, kind, None), write_atomic).list()
        files = {
            "soul": digest((home / "SOUL.md").read_bytes()),
            "memory": digest((home / "memories/MEMORY.md").read_bytes()) if policy["tools"]["memory"] else None,
        }
        skills = {}
        references = {}
        for path in sorted((home / "skills").glob("*/SKILL.md")):
            name = path.parent.name
            if not policy["tools"]["skills"] or name in policy["disabled_skills"]:
                continue
            if path.is_file() and native_file(home, "skill", name) == path:
                NativeFileHistory(home, path, write_atomic).list()
                skills[name] = file_value(path)["revision"]
                listed = handle_settings(home, {"action": "skill_files", "name": name})["files"]
                references[name] = {}
                for relative in listed:
                    reference_path = native_file(home, "skill", name, relative)
                    NativeFileHistory(home, reference_path, write_atomic).list()
                    references[name][relative] = file_value(reference_path)["revision"]
        files["skills"] = skills
        files["skill_references"] = references
        return files

    before = native_hashes()
    expected_memory = payload.get("expected_memory_sha256")
    if policy["tools"]["memory"] and expected_memory is not None and before["memory"] != expected_memory:
        raise ValueError("native_file_changed")
    payload = {
        **payload,
        "tool_policy": {
            "tools": policy["tools"],
            "disabled_skills": policy["disabled_skills"],
        },
        "runtime_limits": limits,
    }
    environment = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "LANG": "C.UTF-8",
        "HOME": str(home),
        "HERMES_HOME": str(home),
        "HERMES_SAFE_MODE": "1",
        "PYTHONPATH": f"{SOURCE}:{SITE}",
        "PYTHONUNBUFFERED": "1",
        "PYTHONDONTWRITEBYTECODE": "1",
        "PLANE_SOURCE_AUTH_TOKEN": TOKEN,
    }
    process = subprocess.Popen(
        [sys.executable, str(Path(__file__).with_name("agent_worker.py"))],
        cwd=SOURCE,
        env=environment,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        stdout, _ = process.communicate(
            json.dumps(payload, ensure_ascii=False).encode(),
            timeout=limits["timeout_seconds"],
        )
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
        raise ValueError("hermes_timeout") from None
    if process.returncode != 0 or len(stdout) > 1_000_000:
        raise ValueError("hermes_native_failed")
    value = json.loads(stdout)
    if not isinstance(value, dict) or not isinstance(value.get("runtime"), dict):
        raise ValueError("hermes_output_invalid")
    after = native_hashes()
    verify_memory_snapshot(before, after, value["runtime"].get("project_memory"))
    value["runtime"]["native_files"] = {"before": before, "after": after}
    value["runtime"]["limits"] = limits
    value["runtime"]["tool_policy"] = {
        "revision": policy_revision(policy),
        "tools": policy["tools"],
        "disabled_skills": policy["disabled_skills"],
    }
    return value


class Handler(BaseHTTPRequestHandler):
    def log_message(self, *_args):
        pass

    def do_POST(self):
        if not TOKEN or not hmac.compare_digest(self.headers.get("Authorization", ""), "Bearer " + TOKEN):
            return self.reply(403, {"error": "forbidden"})
        try:
            size = int(self.headers.get("Content-Length", "0"))
            if size <= 0 or size > MAX_BODY:
                raise ValueError("invalid_request_size")
            payload = json.loads(self.rfile.read(size))
            if not isinstance(payload, dict):
                raise ValueError("invalid_request")
            with project_home(payload.get("project_id"), wait=self.path != "/settings") as home:
                if self.path == "/analyze":
                    response = run_agent(home, payload)
                elif self.path == "/settings":
                    response = handle_settings(home, payload)
                else:
                    return self.reply(404, {"error": "not_found"})
            self.reply(200, response)
        except (ValueError, TypeError, KeyError, OSError, json.JSONDecodeError) as exc:
            safe_errors = {
                "native_file_changed",
                "invalid_native_file",
                "invalid_native_content",
                "native_history_invalid",
                "native_history_not_found",
                "native_history_full",
                "native_history_conflict",
                "invalid_model_configuration",
                "model_probe_failed",
                "model_probe_timeout",
                "native_file_too_large",
                "hermes_timeout",
                "hermes_native_failed",
                "hermes_runtime_invalid",
                "source_catalog_changed",
                "source_catalog_invalid",
                "source_catalog_full",
                "source_archive_full",
                "source_storage_invalid",
                "source_blob_changed",
                "source_not_found",
                "invalid_source_path",
                "invalid_source_metadata",
                "invalid_source_module",
                "invalid_source_content",
                "project_busy",
                "invalid_tool_policy",
                "invalid_tool",
            }
            code = str(exc) if str(exc) in safe_errors else "native_request_failed"
            self.reply(
                409
                if code
                in {
                    "native_file_changed",
                    "native_history_conflict",
                    "source_catalog_changed",
                    "project_busy",
                }
                else 400,
                {"error": code},
            )
        except Exception:
            self.reply(500, {"error": "native_service_failed"})

    def reply(self, status, value):
        body = json.dumps(value, ensure_ascii=False).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)


if __name__ == "__main__":
    os.umask(0o077)
    if len(TOKEN) < 32:
        raise SystemExit("A private service token is required")
    ThreadingHTTPServer(("0.0.0.0", 8080), Handler).serve_forever()
