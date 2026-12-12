# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

import importlib.util
import json
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest


@pytest.mark.unit
def test_model_probe_uses_fixed_small_prompt_and_never_returns_secrets(monkeypatch, tmp_path):
    calls = {}
    fake_key = "test-key-never-return"
    model = "test-model"
    config = {"model": {"default": model, "provider": "custom", "key_env": "MODEL_KEY"}}
    monkeypatch.setitem(sys.modules, "agent", SimpleNamespace(__path__=[]))
    monkeypatch.setitem(
        sys.modules,
        "agent.secret_scope",
        SimpleNamespace(
            build_profile_secret_scope=lambda _home: {"MODEL_KEY": fake_key}, set_secret_scope=lambda *_a, **_k: None
        ),
    )
    monkeypatch.setitem(sys.modules, "hermes_cli", SimpleNamespace(__path__=[]))
    monkeypatch.setitem(sys.modules, "hermes_cli.config", SimpleNamespace(load_config_readonly=lambda: config))
    monkeypatch.setitem(
        sys.modules,
        "hermes_cli.runtime_provider",
        SimpleNamespace(
            resolve_runtime_provider=lambda **_kwargs: {
                "api_key": fake_key,
                "base_url": "https://example.test/v1",
                "api_mode": "chat_completions",
            }
        ),
    )
    monkeypatch.setitem(sys.modules, "hermes_constants", SimpleNamespace(get_hermes_home=lambda: tmp_path))

    def create(**kwargs):
        calls["request"] = kwargs
        return SimpleNamespace(choices=[object()])

    def client(**kwargs):
        calls["client"] = kwargs
        return SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=client))
    root = next(parent for parent in Path(__file__).resolve().parents if (parent / "deployments/enterprise").is_dir())
    spec = importlib.util.spec_from_file_location(
        "plane_model_probe_test", root / "deployments/enterprise/hermes/model_probe.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    result = module.probe()
    assert result == {"connected": True} and fake_key not in json.dumps(result)
    assert calls["client"]["timeout"] == 18 and calls["client"]["max_retries"] == 0
    assert calls["request"] == {
        "model": model,
        "messages": [{"role": "user", "content": "Reply OK."}],
        "max_tokens": 16,
        "stream": False,
    }
