# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

"""Validate model proposals against the exact document and project modules."""

import json


class InvalidProposal(ValueError):
    pass


def _string(value, limit, *, required=False):
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise InvalidProposal("invalid_text")
    return value.strip()


def _strings(value, *, max_items=40, limit=4000):
    if not isinstance(value, list) or len(value) > max_items:
        raise InvalidProposal("invalid_list")
    return [_string(item, limit, required=True) for item in value]


def validate_result(value, fragments, module_ids):
    if not isinstance(value, dict):
        raise InvalidProposal("invalid_result")
    entries = value.get("items")
    if not isinstance(entries, list) or not entries or len(entries) > 100:
        raise InvalidProposal("invalid_items")
    source = {part["locator"]: part["text"] for part in fragments}
    modules = {str(item) for item in module_ids}
    proposals = []
    keys = set()
    for entry in entries:
        if not isinstance(entry, dict):
            raise InvalidProposal("invalid_item")
        key = _string(entry.get("draft_key"), 100, required=True)
        if key in keys:
            raise InvalidProposal("duplicate_draft_key")
        keys.add(key)
        module_id = entry.get("module_id")
        if module_id is not None and (not isinstance(module_id, str) or module_id not in modules):
            raise InvalidProposal("unknown_module")
        refs = entry.get("source_refs")
        if not isinstance(refs, list) or not refs or len(refs) > 30:
            raise InvalidProposal("invalid_source_refs")
        checked_refs = []
        for ref in refs:
            if not isinstance(ref, dict):
                raise InvalidProposal("invalid_source_ref")
            locator = _string(ref.get("locator"), 80, required=True)
            quote = _string(ref.get("text"), 4000, required=True)
            if locator not in source or quote not in source[locator]:
                raise InvalidProposal("source_ref_not_found")
            checked_refs.append({"locator": locator, "text": quote})
        proposals.append(
            {
                "draft_key": key,
                "title": _string(entry.get("title"), 255, required=True),
                "description": _string(entry.get("description", ""), 30000),
                "module_id": module_id,
                "source_refs": checked_refs,
                "acceptance_criteria": _strings(entry.get("acceptance_criteria", [])),
                "dependency_keys": _strings(entry.get("dependency_keys", []), limit=100),
                "open_questions": _strings(entry.get("open_questions", [])),
            }
        )
    if any(dependency not in keys for item in proposals for dependency in item["dependency_keys"]):
        raise InvalidProposal("unknown_dependency")
    graph = {item["draft_key"]: item["dependency_keys"] for item in proposals}
    if any(len(set(dependencies)) != len(dependencies) for dependencies in graph.values()):
        raise InvalidProposal("duplicate_dependency")
    visiting, visited = set(), set()

    def visit(key):
        if key in visiting:
            raise InvalidProposal("cyclic_dependency")
        if key in visited:
            return
        visiting.add(key)
        for dependency in graph[key]:
            visit(dependency)
        visiting.remove(key)
        visited.add(key)

    for key in graph:
        visit(key)
    return proposals, _strings(value.get("open_questions", []))


def decode_result(text):
    if not isinstance(text, str) or len(text) > 1_000_000:
        raise InvalidProposal("invalid_output")
    text = text.strip()
    if text.startswith("```json\n") and text.endswith("```"):
        text = text[8:-3].strip()
    try:
        return json.loads(text)
    except (ValueError, RecursionError) as exc:
        raise InvalidProposal("invalid_json") from exc
