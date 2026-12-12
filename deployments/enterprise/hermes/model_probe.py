# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Probe the saved native model configuration using a fixed, minimal request."""

import json
import sys


def probe():
    from agent.secret_scope import build_profile_secret_scope, set_secret_scope
    from hermes_cli.config import load_config_readonly
    from hermes_cli.runtime_provider import resolve_runtime_provider
    from hermes_constants import get_hermes_home
    from openai import OpenAI

    config = load_config_readonly()
    model_config = config.get("model", {}) if isinstance(config, dict) else {}
    model = model_config.get("default") if isinstance(model_config, dict) else None
    if not isinstance(model, str) or not model.strip():
        raise ValueError("model_not_configured")
    home = get_hermes_home()
    secrets = build_profile_secret_scope(home)
    key_name = model_config.get("key_env")
    if key_name and not secrets.get(key_name):
        raise ValueError("model_credential_missing")
    set_secret_scope(secrets, profile_home=str(home))
    runtime = resolve_runtime_provider(requested=model_config.get("provider"), target_model=model)
    if (
        runtime.get("api_mode", "chat_completions") != "chat_completions"
        or not isinstance(runtime.get("api_key"), str)
        or not runtime.get("base_url")
    ):
        raise ValueError("model_not_configured")
    client = OpenAI(base_url=runtime["base_url"], api_key=runtime["api_key"], timeout=18, max_retries=0)
    response = client.chat.completions.create(
        model=model, messages=[{"role": "user", "content": "Reply OK."}], max_tokens=16, stream=False
    )
    if not response.choices:
        raise ValueError("model_probe_failed")
    return {"connected": True}


if __name__ == "__main__":
    output = sys.stdout
    sys.stdout = sys.stderr
    try:
        print(json.dumps(probe()), file=output)
    except Exception:
        # Provider errors can contain credentials or URLs; do not return or log them.
        sys.exit(1)
