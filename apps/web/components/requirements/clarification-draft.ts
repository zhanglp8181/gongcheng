/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export type ClarificationDraftFields = {
  assignee: string;
  participants: string[];
  allFeatures: boolean;
  featureIds: string[];
  dueAt: string;
  owner: string;
  deadline: string;
};

export type ClarificationDraft = ClarificationDraftFields & {
  reply: string;
  decision: string;
  noChangeReason: string;
  needsChanges: boolean;
  reason: string;
};

const sameIds = (left: string[], right: string[]) =>
  left.length === right.length && left.every((value) => right.includes(value));

export function clarificationDraftStatus(initial: ClarificationDraftFields, draft: ClarificationDraft) {
  const reply = Boolean(draft.reply);
  const assignment =
    draft.assignee !== initial.assignee ||
    !sameIds(draft.participants, initial.participants) ||
    draft.allFeatures !== initial.allFeatures ||
    draft.dueAt !== initial.dueAt;
  const features = !sameIds(draft.featureIds, initial.featureIds);
  const decision = Boolean(draft.decision || draft.noChangeReason || draft.needsChanges);
  const status = Boolean(draft.reason) || draft.owner !== initial.owner || draft.deadline !== initial.deadline;
  return { reply, assignment, features, decision, status, any: reply || assignment || features || decision || status };
}

export function wouldDiscardOtherClarificationDrafts(
  action: string,
  draft: ReturnType<typeof clarificationDraftStatus>
) {
  if (action === "reply") return draft.assignment || draft.features || draft.decision || draft.status;
  if (action === "assign") return draft.reply || draft.decision || draft.status;
  if (action === "confirm") return draft.reply || draft.assignment || draft.status;
  if (action === "apply") return draft.any;
  return draft.reply || draft.assignment || draft.features || draft.decision;
}
