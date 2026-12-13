/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import {
  clarificationDraftStatus,
  wouldDiscardOtherClarificationDrafts,
  type ClarificationDraft,
  type ClarificationDraftFields,
} from "../components/requirements/clarification-draft";

const initial: ClarificationDraftFields = {
  assignee: "person-a",
  participants: ["person-a", "person-b"],
  allFeatures: false,
  featureIds: ["feature-a", "feature-b"],
  dueAt: "2026-12-15T10:00",
  owner: "person-a",
  deadline: "release",
};
const clean: ClarificationDraft = {
  ...initial,
  reply: "",
  decision: "",
  noChangeReason: "",
  needsChanges: false,
  reason: "",
};

test("each clarification form is marked dirty and returning to the original clears it", () => {
  assert.equal(clarificationDraftStatus(initial, clean).any, false);
  for (const change of [
    { reply: "回复" },
    { assignee: "person-b" },
    { participants: ["person-a"] },
    { allFeatures: true },
    { dueAt: "" },
    { featureIds: ["feature-b"] },
    { decision: "结论" },
    { needsChanges: true },
    { noChangeReason: "已覆盖" },
    { reason: "原因" },
    { owner: "person-b" },
    { deadline: "test" },
  ]) {
    assert.equal(clarificationDraftStatus(initial, { ...clean, ...change }).any, true);
  }
  assert.equal(
    clarificationDraftStatus(initial, {
      ...clean,
      participants: ["person-b", "person-a"],
      featureIds: ["feature-b", "feature-a"],
    }).any,
    false
  );
});

test("submitting one form warns only when it would discard a different draft", () => {
  const replyOnly = clarificationDraftStatus(initial, { ...clean, reply: "回复" });
  assert.equal(wouldDiscardOtherClarificationDrafts("reply", replyOnly), false);
  assert.equal(wouldDiscardOtherClarificationDrafts("assign", replyOnly), true);
  const mixed = clarificationDraftStatus(initial, { ...clean, reply: "回复", reason: "原因" });
  assert.equal(wouldDiscardOtherClarificationDrafts("reply", mixed), true);
  assert.equal(wouldDiscardOtherClarificationDrafts("exception", mixed), true);
  const statusOnly = clarificationDraftStatus(initial, { ...clean, reason: "原因" });
  assert.equal(wouldDiscardOtherClarificationDrafts("exception", statusOnly), false);
  assert.equal(wouldDiscardOtherClarificationDrafts("apply", statusOnly), true);
});
