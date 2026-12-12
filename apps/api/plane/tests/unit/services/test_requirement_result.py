# Copyright (c) 2023-present Plane Software, Inc. and contributors
# SPDX-License-Identifier: AGPL-3.0-only
# See the LICENSE file for details.

from copy import deepcopy

import pytest

from plane.app.services.requirements.result import InvalidProposal, decode_result, validate_result


pytestmark = pytest.mark.unit


def valid_result():
    return {
        "items": [
            {
                "draft_key": "F1",
                "title": "查询来源",
                "description": "展示数据来源",
                "module_id": "m1",
                "source_refs": [{"locator": "paragraph:2", "text": "显示数据来源"}],
                "acceptance_criteria": ["可见来源"],
                "dependency_keys": [],
                "open_questions": [],
            }
        ],
        "open_questions": [],
    }


def test_result_keeps_checked_source_and_module():
    items, questions = validate_result(
        valid_result(), [{"locator": "paragraph:2", "text": "查询时显示数据来源。"}], ["m1"]
    )
    assert items[0]["module_id"] == "m1"
    assert items[0]["source_refs"] == [{"locator": "paragraph:2", "text": "显示数据来源"}]
    assert questions == []


@pytest.mark.parametrize(
    "change, error",
    [("source", "source_ref_not_found"), ("module", "unknown_module"), ("dependency", "unknown_dependency")],
)
def test_result_cannot_invent_evidence_module_or_dependency(change, error):
    result = valid_result()
    if change == "source":
        result["items"][0]["source_refs"][0]["text"] = "编造的内容"
    elif change == "module":
        result["items"][0]["module_id"] = "another-project"
    else:
        result["items"][0]["dependency_keys"] = ["missing"]
    with pytest.raises(InvalidProposal, match=error):
        validate_result(result, [{"locator": "paragraph:2", "text": "查询时显示数据来源。"}], ["m1"])


def test_missing_module_remains_unassigned_for_review():
    result = valid_result()
    result["items"][0]["module_id"] = None
    items, _ = validate_result(result, [{"locator": "paragraph:2", "text": "查询时显示数据来源。"}], ["m1"])
    assert items[0]["module_id"] is None


@pytest.mark.parametrize("dependencies", [["F1"], ["F2"]])
def test_self_or_circular_dependencies_are_rejected(dependencies):
    result = valid_result()
    second = deepcopy(result["items"][0])
    second["draft_key"] = "F2"
    result["items"][0]["dependency_keys"] = dependencies
    second["dependency_keys"] = ["F1"]
    result["items"].append(second)
    with pytest.raises(InvalidProposal, match="cyclic_dependency"):
        validate_result(result, [{"locator": "paragraph:2", "text": "查询时显示数据来源。"}], ["m1"])


def test_duplicate_dependency_is_rejected():
    result = valid_result()
    second = deepcopy(result["items"][0])
    second["draft_key"] = "F2"
    second["dependency_keys"] = ["F1", "F1"]
    result["items"].append(second)
    with pytest.raises(InvalidProposal, match="duplicate_dependency"):
        validate_result(result, [{"locator": "paragraph:2", "text": "查询时显示数据来源。"}], ["m1"])


def test_fenced_json_is_supported_but_invalid_json_is_not():
    assert decode_result('```json\n{"items": []}\n```') == {"items": []}
    with pytest.raises(InvalidProposal, match="invalid_json"):
        decode_result("not json")
