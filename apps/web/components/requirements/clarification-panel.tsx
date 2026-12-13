/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useEffect, useRef, useState } from "react";
import { v4 as uuid } from "uuid";
import { useTranslation } from "@plane/i18n";
import type { TProjectMembership } from "@plane/types";
import { useMember } from "@/hooks/store/use-member";
import { useUser } from "@/hooks/store/user";
import { CLARIFICATIONS_PER_PAGE, paginateClarifications } from "@/components/requirements/clarification-pagination";
import {
  clarificationDraftStatus,
  wouldDiscardOtherClarificationDrafts,
} from "@/components/requirements/clarification-draft";
import { errorLabel, requestErrorCode } from "@/components/requirements/error-label";
import {
  requirementService,
  type TClarification,
  type TClarificationList,
  type TRequirement,
} from "@/services/requirement.service";

const field =
  "w-full rounded-md border border-subtle bg-surface-1 px-3 py-2 text-sm focus:outline-2 focus:outline-accent-strong";
const button = "rounded-md border border-subtle px-3 py-2 text-sm font-medium hover:bg-layer-2 disabled:opacity-50";
const primary =
  "rounded-md bg-accent-primary px-3 py-2 text-sm font-medium text-on-color hover:opacity-90 disabled:opacity-50";
const closed = new Set(["resolved", "not_applicable"]);

type Props = {
  workspaceSlug: string;
  projectId: string;
  requirement: TRequirement;
  members: TProjectMembership[];
  clarifications: TClarificationList;
  refresh: () => Promise<unknown>;
  onDirty: (id: string, dirty: boolean) => void;
  dirtyIds: ReadonlySet<string>;
  hasOtherDrafts: boolean;
};

export function ClarificationPanel(props: Props) {
  const { t } = useTranslation();
  const { data: currentUser } = useUser();
  const { getUserDetails } = useMember();
  const [question, setQuestion] = useState("");
  const [filter, setFilter] = useState("all");
  const [assigneeFilter, setAssigneeFilter] = useState("");
  const [featureFilter, setFeatureFilter] = useState("");
  const [page, setPage] = useState(1);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const requestIds = useRef(new Map<string, string>());
  const { onDirty } = props;
  useEffect(() => {
    onDirty("new-question", Boolean(question));
    return () => onDirty("new-question", false);
  }, [onDirty, question]);
  const memberName = (id: string | null) => {
    if (!id) return "—";
    const user = getUserDetails(id);
    return user?.display_name || user?.email || id;
  };
  const performAction = async (
    key: string,
    operation: (requestId: string) => Promise<void>,
    currentDraft: string,
    otherDraftsInQuestion = false
  ) => {
    if (
      (props.hasOtherDrafts || otherDraftsInQuestion || Array.from(props.dirtyIds).some((id) => id !== currentDraft)) &&
      !window.confirm(t("requirements.clarifications.unsaved_action_warning"))
    )
      return false;
    setBusy(true);
    setError("");
    const requestId = requestIds.current.get(key) || uuid();
    requestIds.current.set(key, requestId);
    try {
      await operation(requestId);
    } catch (value) {
      setError(requestErrorCode(value, true));
      setBusy(false);
      return false;
    }
    try {
      await props.refresh();
      requestIds.current.delete(key);
    } catch {
      setError("refresh_failed");
    } finally {
      setBusy(false);
    }
    return true;
  };
  const action = (
    item: TClarification,
    name: string,
    values: Record<string, unknown>,
    otherDraftsInQuestion: boolean
  ) =>
    performAction(
      JSON.stringify([item.id, item.revision, name, values]),
      (requestId) =>
        requirementService.clarificationAction(
          props.workspaceSlug,
          props.projectId,
          props.requirement.id,
          item,
          name,
          requestId,
          values
        ),
      item.id,
      otherDraftsInQuestion
    );
  const visible = props.clarifications.items.filter((item) => {
    if (assigneeFilter && item.assignee_id !== assigneeFilter && item.exception_owner_id !== assigneeFilter)
      return false;
    if (featureFilter && !item.applies_to_all && !item.impacts.some((impact) => impact.proposal_id === featureFilter))
      return false;
    if (filter === "open") return !closed.has(item.status);
    if (filter === "mine")
      return (
        item.status === "assigned" &&
        (item.assignee_id === currentUser?.id || item.participant_ids.includes(currentUser?.id || ""))
      );
    if (filter === "review")
      return props.clarifications.can_review && ["answered", "pending_application"].includes(item.status);
    if (filter === "closed") return closed.has(item.status);
    if (filter === "exception") return Boolean(item.exception_until) && !closed.has(item.status);
    if (filter === "overdue")
      return Boolean(item.due_at && new Date(item.due_at).getTime() < Date.now() && !closed.has(item.status));
    return true;
  });
  const openCount = props.clarifications.items.filter((item) => !closed.has(item.status)).length;
  const { currentPage, pageCount, items: pageItems } = paginateClarifications(visible, page);
  const pageIds = new Set(pageItems.map((item) => item.id));

  return (
    <section
      className="shadow-sm rounded-xl border border-subtle bg-layer-1 p-4 sm:p-5"
      aria-labelledby="clarifications-title"
    >
      <div className="space-y-4">
        <div>
          <div className="flex items-center gap-2">
            <h3 id="clarifications-title" className="text-base font-semibold">
              {t("requirements.questions")}
            </h3>
            <span className="text-xs rounded-full bg-layer-2 px-2 py-0.5 font-medium text-secondary">{openCount}</span>
          </div>
          <p className="text-sm mt-1 text-secondary">{t("requirements.clarifications.blocked_notice")}</p>
          {props.dirtyIds.size > 0 && (
            <p className="text-sm mt-2 text-secondary" role="status">
              {t("requirements.clarifications.history_unsaved")}
            </p>
          )}
        </div>
        <div className="grid gap-2 sm:grid-cols-3">
          <select
            className={field}
            aria-label={t("common.status")}
            value={filter}
            onChange={(event) => {
              setFilter(event.target.value);
              setPage(1);
            }}
          >
            <option value="all">{t("common.all")}</option>
            <option value="open">{t("requirements.states.queued")}</option>
            <option value="mine">{t("requirements.clarifications.awaiting_my_reply")}</option>
            {props.clarifications.can_review && (
              <option value="review">{t("requirements.clarifications.awaiting_my_review")}</option>
            )}
            <option value="exception">{t("requirements.clarifications.exception")}</option>
            <option value="overdue">{t("requirements.clarifications.overdue")}</option>
            <option value="closed">{t("common.resolved")}</option>
          </select>
          <select
            className={field}
            aria-label={t("assignee")}
            value={assigneeFilter}
            onChange={(event) => {
              setAssigneeFilter(event.target.value);
              setPage(1);
            }}
          >
            <option value="">
              {t("assignee")} · {t("common.all")}
            </option>
            {props.members
              .filter((member) => Number(member.role) >= 15)
              .map((member) => (
                <option key={member.member} value={member.member}>
                  {memberName(member.member)}
                </option>
              ))}
          </select>
          <select
            className={field}
            aria-label={t("requirements.clarifications.feature_scope")}
            value={featureFilter}
            onChange={(event) => {
              setFeatureFilter(event.target.value);
              setPage(1);
            }}
          >
            <option value="">
              {t("requirements.clarifications.feature_scope")} · {t("common.all")}
            </option>
            {props.requirement.runs
              .flatMap((run) => run.proposals)
              .map((proposal) => (
                <option key={proposal.id} value={proposal.id}>
                  {proposal.draft_key} · {proposal.title}
                </option>
              ))}
          </select>
        </div>
      </div>
      {props.requirement.runs.some((item) => item.confirmed_at && item.open_questions.length) && (
        <p className="text-sm mt-3 rounded-md bg-layer-2 p-3 text-secondary">
          {t("requirements.clarifications.historical")}
        </p>
      )}
      {error && (
        <div role="alert" className="border-red-300 bg-red-50 text-sm text-red-800 mt-3 rounded-md border p-3">
          {errorLabel(error === "refresh_failed" ? "refresh_failed_after_save" : error, t)}
        </div>
      )}
      <form
        className="mt-4 flex flex-col gap-2 sm:flex-row"
        onSubmit={(event) => {
          event.preventDefault();
          const text = question.trim();
          if (!text) return;
          void performAction(
            JSON.stringify(["create", text]),
            (requestId) =>
              requirementService.createClarification(
                props.workspaceSlug,
                props.projectId,
                props.requirement.id,
                text,
                requestId
              ),
            "new-question"
          ).then((ok) => {
            if (ok) setQuestion("");
            return ok;
          });
        }}
      >
        <input
          className={`${field} min-w-0 flex-1`}
          aria-label={t("requirements.clarifications.create_question")}
          placeholder={t("requirements.clarifications.create_question")}
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
        />
        <button className={`${primary} shrink-0 whitespace-nowrap sm:min-w-20`} disabled={busy || !question.trim()}>
          {t("add")}
        </button>
      </form>
      <div className="mt-4 space-y-3">
        {props.clarifications.items.map((item) => (
          <div key={`${item.id}:${item.revision}`} hidden={!pageIds.has(item.id)}>
            <QuestionCard
              item={item}
              {...props}
              busy={busy}
              memberName={memberName}
              userId={currentUser?.id}
              action={action}
            />
          </div>
        ))}
        {!visible.length && (
          <p className="text-sm rounded-md bg-layer-2 px-4 py-6 text-center text-tertiary">
            {t("common.no_data_available")}
          </p>
        )}
      </div>
      {visible.length > CLARIFICATIONS_PER_PAGE && (
        <div className="text-sm mt-4 flex items-center justify-end gap-3 text-secondary">
          <button type="button" className={button} disabled={currentPage <= 1} onClick={() => setPage(currentPage - 1)}>
            {t("common.back")}
          </button>
          <span aria-live="polite">
            {currentPage} / {pageCount}
          </span>
          <button
            type="button"
            className={button}
            disabled={currentPage >= pageCount}
            onClick={() => setPage(currentPage + 1)}
          >
            {t("common.next")}
          </button>
        </div>
      )}
    </section>
  );
}

function QuestionCard({
  item,
  requirement,
  workspaceSlug,
  projectId,
  members,
  clarifications,
  busy,
  memberName,
  userId,
  action,
  onDirty,
}: Props & {
  item: TClarification;
  busy: boolean;
  memberName: (id: string | null) => string;
  userId?: string;
  action: (
    item: TClarification,
    name: string,
    values: Record<string, unknown>,
    otherDraftsInQuestion: boolean
  ) => Promise<boolean>;
}) {
  const { t } = useTranslation();
  const [reply, setReply] = useState("");
  const [assignee, setAssignee] = useState(item.assignee_id || "");
  const [participants, setParticipants] = useState(item.participant_ids);
  const [allFeatures, setAllFeatures] = useState(item.applies_to_all);
  const [featureIds, setFeatureIds] = useState(
    item.impacts.flatMap((impact) => (impact.proposal_id ? [impact.proposal_id] : []))
  );
  const [dueAt, setDueAt] = useState(() => {
    if (!item.due_at) return "";
    const date = new Date(item.due_at);
    date.setMinutes(date.getMinutes() - date.getTimezoneOffset());
    return date.toISOString().slice(0, 16);
  });
  const [decision, setDecision] = useState("");
  const [needsChanges, setNeedsChanges] = useState(false);
  const [noChangeReason, setNoChangeReason] = useState("");
  const [reason, setReason] = useState("");
  const [owner, setOwner] = useState(item.exception_owner_id || item.assignee_id || "");
  const [deadline, setDeadline] = useState(item.exception_until || "test");
  const initial = useRef({
    assignee,
    participants: [...participants],
    allFeatures,
    featureIds: [...featureIds],
    dueAt,
    owner,
    deadline,
  });
  const draft = clarificationDraftStatus(initial.current, {
    assignee,
    participants,
    allFeatures,
    featureIds,
    dueAt,
    owner,
    deadline,
    reply,
    decision,
    noChangeReason,
    needsChanges,
    reason,
  });
  useEffect(() => {
    onDirty(item.id, draft.any);
    return () => onDirty(item.id, false);
  }, [draft.any, item.id, onDirty]);
  const submit = (name: string, values: Record<string, unknown>) =>
    action(item, name, values, wouldDiscardOtherClarificationDrafts(name, draft));
  const proposals = requirement.runs.flatMap((run) => run.proposals);
  const done = closed.has(item.status);
  const canReply =
    !done && (clarifications.can_review || item.assignee_id === userId || item.participant_ids.includes(userId || ""));
  const status =
    item.status === "pending_application"
      ? t("requirements.clarifications.application_pending")
      : item.status === "resolved"
        ? t("common.resolved")
        : item.status === "not_applicable"
          ? t("requirements.clarifications.not_applicable")
          : item.status === "answered"
            ? `${t("confirm")} · ${t("requirements.states.queued")}`
            : item.status === "assigned"
              ? `${t("common.actions.reply")} · ${t("requirements.states.queued")}`
              : t("requirements.states.queued");
  const memberOptions = members
    .filter((member) => Number(member.role) >= 15)
    .map((member) => (
      <option key={member.member} value={member.member}>
        {memberName(member.member)}
      </option>
    ));
  const selectFeatures = (values: string[]) => setFeatureIds(values);

  return (
    <article className="rounded-lg border border-subtle bg-surface-1 p-4">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h4 className="text-sm min-w-0 flex-1 font-semibold break-words whitespace-pre-wrap">{item.question}</h4>
        <span className="text-xs rounded-full bg-layer-2 px-2 py-1 text-secondary">{status}</span>
      </div>
      <div className="text-xs mt-2 flex flex-wrap gap-x-4 gap-y-1 text-tertiary">
        <span>
          {t("assignee")}：{memberName(item.assignee_id)}
        </span>
        {item.due_at && (
          <span>
            {t("due_date")}：{new Date(item.due_at).toLocaleString()}
            {!done && new Date(item.due_at).getTime() < Date.now() && ` · ${t("requirements.clarifications.overdue")}`}
          </span>
        )}
        <span>
          {t("requirements.clarifications.feature_scope")}：
          {item.applies_to_all
            ? t("requirements.clarifications.all_features")
            : item.impacts.map((impact) => impact.proposal_key).join("、")}
        </span>
        {item.issue_id && (
          <a
            className="text-accent-primary underline"
            href={`/${workspaceSlug}/projects/${projectId}/issues/${item.issue_id}`}
          >
            {t("requirements.task")}
          </a>
        )}
      </div>
      {item.exception_until && !done && (
        <p className="border-amber-300 bg-amber-50 text-sm text-amber-900 mt-3 rounded-md border p-3">
          {t("requirements.clarifications.exception_notice")} {t("assignee")}：{memberName(item.exception_owner_id)} ·{" "}
          {t(`requirements.clarifications.before_${item.exception_until}`)} · {item.exception_reason}
        </p>
      )}
      {item.decision && (
        <p className="text-sm mt-3 rounded-md bg-layer-2 p-3">
          <strong>{t("requirements.clarifications.decision")}</strong>：{item.decision}{" "}
          <span className="text-xs text-tertiary">
            · {memberName(item.decision_by)} · {item.decision_at ? new Date(item.decision_at).toLocaleString() : ""}
          </span>
        </p>
      )}
      <details className="text-sm mt-3">
        <summary className="cursor-pointer font-medium text-secondary">
          {t("common.change_history")} · {item.events.length}
        </summary>
        <ol className="mt-2 space-y-2 border-l border-subtle pl-3">
          {item.events.map((event) => (
            <li key={event.id} className="text-xs break-words text-secondary">
              <span>
                {memberName(event.actor_id)} · {new Date(event.created_at).toLocaleString()} ·{" "}
                {t(`requirements.clarifications.event_${event.kind}`)}
              </span>
              {typeof event.details.content === "string" && (
                <p className="text-sm mt-1 whitespace-pre-wrap text-primary">{event.details.content}</p>
              )}
              {typeof event.details.reason === "string" && (
                <p className="mt-1 whitespace-pre-wrap">{event.details.reason}</p>
              )}
            </li>
          ))}
        </ol>
      </details>
      {canReply && (
        <form
          className="mt-3 flex flex-col gap-2 sm:flex-row"
          onSubmit={(event) => {
            event.preventDefault();
            if (reply.trim()) void submit("reply", { content: reply.trim() });
          }}
        >
          <input
            className={`${field} min-w-0 flex-1`}
            aria-label={t("requirements.clarifications.reply_placeholder")}
            placeholder={t("requirements.clarifications.reply_placeholder")}
            value={reply}
            onChange={(event) => setReply(event.target.value)}
          />
          <button className={`${button} shrink-0 whitespace-nowrap sm:min-w-20`} disabled={busy || !reply.trim()}>
            {t("common.actions.reply")}
          </button>
        </form>
      )}
      {clarifications.can_review && !done && (
        <details className="text-sm mt-3 rounded-md border border-subtle p-3">
          <summary className="cursor-pointer font-medium">
            {t("assignee")} · {t("requirements.clarifications.feature_scope")}
          </summary>
          <div className="mt-3 grid gap-3 md:grid-cols-2">
            <label>
              {t("assignee")}
              <select
                className={`${field} mt-1`}
                value={assignee}
                onChange={(event) => setAssignee(event.target.value)}
              >
                <option value="">{t("common.select")}</option>
                {memberOptions}
              </select>
            </label>
            <label>
              {t("common.members")}
              <select
                multiple
                className={`${field} mt-1`}
                value={participants}
                onChange={(event) =>
                  setParticipants(Array.from(event.target.selectedOptions, (option) => option.value))
                }
              >
                {memberOptions}
              </select>
            </label>
            <label>
              {t("due_date")}
              <input
                type="datetime-local"
                className={`${field} mt-1`}
                value={dueAt}
                onChange={(event) => setDueAt(event.target.value)}
              />
            </label>
            <label className="flex items-center gap-2">
              <input type="checkbox" checked={allFeatures} onChange={(event) => setAllFeatures(event.target.checked)} />
              {t("requirements.clarifications.all_features")}
            </label>
            {!allFeatures && (
              <label className="md:col-span-2">
                {t("requirements.clarifications.feature_scope")}
                <select
                  multiple
                  className={`${field} mt-1`}
                  value={featureIds}
                  onChange={(event) =>
                    selectFeatures(Array.from(event.target.selectedOptions, (option) => option.value))
                  }
                >
                  {proposals.map((proposal) => (
                    <option key={proposal.id} value={proposal.id}>
                      {proposal.draft_key} · {proposal.title}
                    </option>
                  ))}
                </select>
              </label>
            )}
          </div>
          <button
            type="button"
            className={`${button} mt-3`}
            disabled={busy || !assignee || (!allFeatures && !featureIds.length)}
            onClick={() =>
              void submit("assign", {
                assignee_id: assignee,
                participant_ids: participants,
                applies_to_all: allFeatures,
                proposal_ids: featureIds,
                due_at: dueAt ? new Date(dueAt).toISOString() : null,
              })
            }
          >
            {t("save_changes")}
          </button>
        </details>
      )}
      {clarifications.can_review && item.status === "answered" && (
        <div className="text-sm mt-3 rounded-md border border-subtle p-3">
          <label>
            {t("requirements.clarifications.decision")}
            <textarea
              className={`${field} mt-1`}
              rows={3}
              value={decision}
              onChange={(event) => setDecision(event.target.value)}
            />
          </label>
          <label className="mt-2 flex items-center gap-2">
            <input type="checkbox" checked={needsChanges} onChange={(event) => setNeedsChanges(event.target.checked)} />
            {t("requirements.clarifications.needs_changes")}
          </label>
          {needsChanges ? (
            <label className="mt-2 block">
              {t("requirements.clarifications.feature_scope")}
              <select
                multiple
                className={`${field} mt-1`}
                value={featureIds}
                onChange={(event) => selectFeatures(Array.from(event.target.selectedOptions, (option) => option.value))}
              >
                {proposals.map((proposal) => (
                  <option key={proposal.id} value={proposal.id}>
                    {proposal.draft_key} · {proposal.title}
                  </option>
                ))}
              </select>
            </label>
          ) : (
            <label className="mt-2 block">
              {t("requirements.clarifications.no_change_reason")}
              <input
                className={`${field} mt-1`}
                value={noChangeReason}
                onChange={(event) => setNoChangeReason(event.target.value)}
              />
            </label>
          )}
          <button
            type="button"
            className={`${primary} mt-3`}
            disabled={busy || !decision.trim() || (needsChanges ? !featureIds.length : !noChangeReason.trim())}
            onClick={() =>
              void submit("confirm", {
                decision: decision.trim(),
                needs_changes: needsChanges,
                proposal_ids: featureIds,
                no_change_reason: noChangeReason.trim(),
              })
            }
          >
            {t("confirm")}
          </button>
        </div>
      )}
      {clarifications.can_review && item.status === "pending_application" && (
        <button
          type="button"
          className={`${button} mt-3`}
          disabled={busy || !item.impacts.length}
          onClick={() =>
            void submit("apply", {
              expected_revisions: Object.fromEntries(
                proposals
                  .filter((proposal) => item.impacts.some((impact) => impact.proposal_id === proposal.id))
                  .map((proposal) => [proposal.id, proposal.revision])
              ),
            })
          }
        >
          {t("common.apply")}
        </button>
      )}
      {clarifications.can_review && (
        <details className="text-sm mt-3">
          <summary className="cursor-pointer font-medium text-secondary">
            {t("common.actions.edit")} · {t("common.status")}
          </summary>
          <div className="mt-2 space-y-2">
            <textarea
              className={field}
              aria-label={t("description")}
              placeholder={t("description")}
              rows={2}
              value={reason}
              onChange={(event) => setReason(event.target.value)}
            />
            {!done && (
              <div className="grid gap-2 sm:grid-cols-2">
                <label>
                  {t("assignee")}
                  <select className={`${field} mt-1`} value={owner} onChange={(event) => setOwner(event.target.value)}>
                    <option value="">{t("common.select")}</option>
                    {memberOptions}
                  </select>
                </label>
                <label>
                  {t("requirements.clarifications.deadline")}
                  <select
                    className={`${field} mt-1`}
                    value={deadline}
                    onChange={(event) => setDeadline(event.target.value)}
                  >
                    <option value="test">{t("requirements.clarifications.before_test")}</option>
                    <option value="release">{t("requirements.clarifications.before_release")}</option>
                    <option value="acceptance">{t("requirements.clarifications.before_acceptance")}</option>
                  </select>
                </label>
              </div>
            )}
            <div className="flex flex-wrap gap-2">
              {!done && (
                <>
                  <button
                    type="button"
                    className={button}
                    disabled={busy || !reason.trim() || !owner}
                    onClick={() =>
                      void submit("exception", { reason: reason.trim(), owner_id: owner, until: deadline })
                    }
                  >
                    {t("requirements.clarifications.exception")}
                  </button>
                  <button
                    type="button"
                    className={button}
                    disabled={busy || !reason.trim()}
                    onClick={() => void submit("not_applicable", { reason: reason.trim() })}
                  >
                    {t("requirements.clarifications.not_applicable")}
                  </button>
                  {["answered", "pending_application"].includes(item.status) && (
                    <button
                      type="button"
                      className={button}
                      disabled={busy || !reason.trim()}
                      onClick={() => void submit("return", { reason: reason.trim() })}
                    >
                      {t("requirements.clarifications.return")}
                    </button>
                  )}
                </>
              )}
              {done && (
                <button
                  type="button"
                  className={button}
                  disabled={busy || !reason.trim()}
                  onClick={() => void submit("reopen", { reason: reason.trim() })}
                >
                  {t("requirements.clarifications.reopen")}
                </button>
              )}
            </div>
          </div>
        </details>
      )}
    </article>
  );
}
