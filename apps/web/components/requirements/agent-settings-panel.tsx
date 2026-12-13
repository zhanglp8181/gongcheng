/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useRef, useState } from "react";
import { useTranslation } from "@plane/i18n";
import type { IModule } from "@plane/types";
import { errorLabel, requestErrorCode } from "@/components/requirements/error-label";
import { useMember } from "@/hooks/store/use-member";
import {
  requirementService,
  type TAgentSettings,
  type TMemoryConflict,
  type TNativeFile,
  type TNativeFileHistory,
  type TSourceCatalog,
} from "@/services/requirement.service";

const inputClass =
  "w-full rounded border border-subtle bg-layer-1 px-3 py-2 text-sm outline-none focus:border-accent-strong";
const buttonClass =
  "rounded border border-subtle px-3 py-2 text-sm font-medium hover:bg-layer-2 disabled:cursor-not-allowed disabled:opacity-50";
const primaryClass =
  "rounded bg-accent-primary px-3 py-2 text-sm font-medium text-on-color hover:opacity-90 disabled:cursor-not-allowed disabled:opacity-50";
const panelClass = "rounded-xl border border-subtle bg-layer-1 p-4 shadow-sm sm:p-5";
type Translate = ReturnType<typeof useTranslation>["t"];
type Action = (operation: () => Promise<void>, options?: { readOnly?: boolean }) => Promise<void>;

export function AgentPanel({
  workspaceSlug,
  projectId,
  busy,
  act,
  t,
  error,
  onDirty,
}: {
  workspaceSlug: string;
  projectId: string;
  busy: boolean;
  act: Action;
  t: Translate;
  error: string;
  onDirty: (dirty: boolean) => void;
}) {
  const [settings, setSettings] = useState<TAgentSettings>();
  const [kind, setKind] = useState("soul");
  const [skill, setSkill] = useState("");
  const [newSkill, setNewSkill] = useState("");
  const [nativePath, setNativePath] = useState("");
  const [newReference, setNewReference] = useState("");
  const [references, setReferences] = useState<string[]>([]);
  const [file, setFile] = useState<TNativeFile>();
  const [savedContent, setSavedContent] = useState("");
  const [fileHistory, setFileHistory] = useState<TNativeFileHistory>();
  const [historyFile, setHistoryFile] = useState<TNativeFile>();
  const [model, setModel] = useState("");
  const [baseUrl, setBaseUrl] = useState("");
  const [apiKey, setApiKey] = useState("");
  const [testedModelRevision, setTestedModelRevision] = useState("");
  const [maxIterations, setMaxIterations] = useState("20");
  const [maxToolCalls, setMaxToolCalls] = useState("32");
  const [timeoutSeconds, setTimeoutSeconds] = useState("300");
  const [toolSearch, setToolSearch] = useState("");
  const [toolSource, setToolSource] = useState<TNativeFile & { name: string }>();
  const [memoryConflict, setMemoryConflict] = useState<TMemoryConflict>();
  const requestedSettings = useRef(false);
  const { getUserDetails } = useMember();
  useEffect(() => {
    const fileDirty = Boolean(file && file.content !== savedContent);
    const modelDirty = Boolean(
      settings &&
      (model !== settings.model ||
        baseUrl !== settings.model_base_url ||
        apiKey ||
        maxIterations !== String(settings.runtime_limits?.max_iterations ?? 20) ||
        maxToolCalls !== String(settings.runtime_limits?.max_tool_calls ?? 32) ||
        timeoutSeconds !== String(settings.runtime_limits?.timeout_seconds ?? 300))
    );
    onDirty(fileDirty || modelDirty);
  }, [file, savedContent, settings, model, baseUrl, apiKey, maxIterations, maxToolCalls, timeoutSeconds, onDirty]);
  useEffect(() => () => onDirty(false), [onDirty]);
  const load = useCallback(async () => {
    const value = await requirementService.agent(workspaceSlug, projectId, { action: "read" });
    if ("soul" in value) {
      setSettings(value);
      setFile(value.soul);
      setSavedContent(value.soul.content);
      setModel(value.model);
      setBaseUrl(value.model_base_url);
      setMaxIterations(String(value.runtime_limits?.max_iterations ?? 20));
      setMaxToolCalls(String(value.runtime_limits?.max_tool_calls ?? 32));
      setTimeoutSeconds(String(value.runtime_limits?.timeout_seconds ?? 300));
    }
  }, [workspaceSlug, projectId]);
  useEffect(() => {
    if (requestedSettings.current) return;
    requestedSettings.current = true;
    void act(load, { readOnly: true });
  }, [act, load]);
  const validLimits = [
    [maxIterations, 1, 40],
    [maxToolCalls, 1, 100],
    [timeoutSeconds, 10, 300],
  ].every(([value, minimum, maximum]) => {
    const number = Number(value);
    return /^\d{1,3}$/.test(String(value)) && number >= Number(minimum) && number <= Number(maximum);
  });
  const togglePolicy = (targetKind: "tool" | "skill", name: string, enabled: boolean) =>
    act(async () => {
      if (!settings) return;
      const updated = await requirementService.agent(workspaceSlug, projectId, {
        action: "write_policy",
        kind: targetKind,
        name,
        enabled,
        revision: settings.policy_revision,
      });
      if ("policy" in updated) {
        setSettings({
          ...settings,
          policy: updated.policy,
          policy_revision: updated.policy_revision,
          tools: settings.tools.map((tool) => ({ ...tool, enabled: updated.policy.tools[tool.name] ?? false })),
        });
      }
    });
  const toolLabel = (name: string) => {
    if (name === "skills") return t("requirements.clarifications.tool_skills");
    if (name === "project_source_read") return t("requirements.clarifications.tool_source");
    if (name === "memory") return t("requirements.clarifications.tool_memory");
    return name;
  };
  const toolDescription = (name: string) => {
    if (name === "skills") return t("requirements.clarifications.tool_skills_description");
    if (name === "project_source_read") return t("requirements.clarifications.tool_source_description");
    if (name === "memory") return t("requirements.clarifications.tool_memory_description");
    return "";
  };
  const changeFile = async (nextKind: string, nextSkill: string, nextPath = "") => {
    if (file && file.content !== savedContent && !window.confirm(t("requirements.clarifications.unsaved_warning")))
      return;
    const value = await requirementService.agent(workspaceSlug, projectId, {
      action: "read_file",
      kind: nextKind,
      name: nextSkill,
      path: nextPath,
    });
    if ("content" in value) {
      setKind(nextKind);
      setSkill(nextSkill);
      setNativePath(nextPath);
      setFile(value);
      setSavedContent(value.content);
      setFileHistory(undefined);
      setHistoryFile(undefined);
    }
    if (nextKind === "skill" && settings?.skills.includes(nextSkill)) {
      const result = await requirementService.agent(workspaceSlug, projectId, {
        action: "skill_files",
        name: nextSkill,
      });
      if ("files" in result) setReferences(result.files);
    } else {
      setReferences([]);
    }
  };
  const loadHistory = async () => {
    const value = await requirementService.agent(workspaceSlug, projectId, {
      action: "file_history",
      kind,
      name: skill,
      path: nativePath,
    });
    if ("current_revision" in value) setFileHistory(value);
  };
  const nativeFileBytes = file ? new TextEncoder().encode(file.content).byteLength : 0;
  const nativeFileMaxBytes = settings?.native_file_max_bytes ?? 100_000;
  return (
    <section className={panelClass} aria-label={t("requirements.agent")}>
      {!settings && !error && <p className="text-sm text-tertiary">{t("common.loading")}</p>}
      {!settings && error && error !== "memory_projection_conflict" && (
        <div className="text-sm mt-4 flex flex-wrap items-center gap-3" role="alert">
          <span>{errorLabel(error, t)}</span>
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() => void act(load, { readOnly: true })}
          >
            {t("common.retry")}
          </button>
        </div>
      )}
      {(error === "memory_projection_conflict" || memoryConflict) && (
        <section className="mt-4 space-y-3 rounded-lg border border-subtle p-3">
          <p className="text-sm">{t("requirements.clarifications.memory_projection_conflict")}</p>
          <button
            type="button"
            className={buttonClass}
            disabled={busy}
            onClick={() =>
              void act(
                async () => {
                  const value = await requirementService.agent(workspaceSlug, projectId, {
                    action: "inspect_memory_conflict",
                  });
                  if ("saved" in value && "native" in value) setMemoryConflict(value);
                },
                { readOnly: true }
              )
            }
          >
            {t("requirements.clarifications.memory_conflict_view")}
          </button>
          {memoryConflict && (
            <div className="grid gap-3 lg:grid-cols-2">
              {(["saved", "native"] as const).map((choice) => (
                <div className="space-y-2" key={choice}>
                  <h4 className="text-sm font-semibold">
                    {t(`requirements.clarifications.memory_conflict_${choice}`)}
                  </h4>
                  <p className="text-xs break-all text-tertiary">SHA-256 {memoryConflict[choice].revision}</p>
                  <textarea className={inputClass} rows={8} readOnly value={memoryConflict[choice].content} />
                  <button
                    type="button"
                    className={buttonClass}
                    disabled={busy}
                    onClick={() => {
                      if (!window.confirm(t("requirements.clarifications.memory_conflict_confirm"))) return;
                      void act(async () => {
                        try {
                          await requirementService.agent(workspaceSlug, projectId, {
                            action: "resolve_memory_conflict",
                            choice,
                            revision: memoryConflict.saved.revision,
                            native_revision: memoryConflict.native.revision,
                          });
                        } catch (failure) {
                          if (requestErrorCode(failure, true) === "memory_saved_pending") setMemoryConflict(undefined);
                          throw failure;
                        }
                        setMemoryConflict(undefined);
                        try {
                          await load();
                        } catch {
                          throw { error: "refresh_failed_after_save" };
                        }
                      });
                    }}
                  >
                    {t("requirements.clarifications.memory_conflict_choose")}
                  </button>
                </div>
              ))}
            </div>
          )}
        </section>
      )}
      {settings && (
        <div className="mt-4 space-y-4">
          <section className="space-y-3 rounded-lg border border-subtle p-3">
            <h3 className="text-sm font-semibold">
              {t("requirements.model")} · {t("settings")}
            </h3>
            <div className="grid gap-3 sm:grid-cols-3">
              <label className="text-sm">
                {t("requirements.model")}
                <input
                  className={`${inputClass} mt-1`}
                  value={model}
                  onChange={(event) => setModel(event.target.value)}
                />
              </label>
              <label className="text-sm">
                URL
                <input
                  className={`${inputClass} mt-1`}
                  type="url"
                  value={baseUrl}
                  onChange={(event) => setBaseUrl(event.target.value)}
                />
              </label>
              <label className="text-sm">
                API · {t("workspace_settings.settings.webhooks.secret_key.title")}
                <input
                  className={`${inputClass} mt-1`}
                  type="password"
                  value={apiKey}
                  onChange={(event) => setApiKey(event.target.value)}
                />
              </label>
            </div>
            <p className="text-xs text-secondary">{t("requirements.clarifications.agent_key_hint")}</p>
            <div className="grid gap-3 sm:grid-cols-3">
              <label className="text-sm">
                {t("requirements.clarifications.agent_iterations")} (1–40)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={1}
                  max={40}
                  value={maxIterations}
                  onChange={(event) => setMaxIterations(event.target.value)}
                />
              </label>
              <label className="text-sm">
                {t("requirements.clarifications.agent_tool_calls")} (1–100)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={1}
                  max={100}
                  value={maxToolCalls}
                  onChange={(event) => setMaxToolCalls(event.target.value)}
                />
              </label>
              <label className="text-sm">
                {t("requirements.clarifications.agent_timeout")} (10–300)
                <input
                  className={`${inputClass} mt-1`}
                  type="number"
                  min={10}
                  max={300}
                  value={timeoutSeconds}
                  onChange={(event) => setTimeoutSeconds(event.target.value)}
                />
              </label>
            </div>
            <p className="text-xs text-secondary">{t("requirements.clarifications.agent_limits_hint")}</p>
            <button
              type="button"
              className={buttonClass}
              disabled={busy || !model || !baseUrl || !validLimits || (!apiKey && !settings.model_configured)}
              onClick={() =>
                act(async () => {
                  const updated = await requirementService.agent(workspaceSlug, projectId, {
                    action: "write_model",
                    model,
                    base_url: baseUrl,
                    api_key: apiKey,
                    max_iterations: maxIterations,
                    max_tool_calls: maxToolCalls,
                    timeout_seconds: timeoutSeconds,
                    revision: settings.model_revision,
                  });
                  if ("model_revision" in updated) setSettings({ ...settings, ...updated });
                  setApiKey("");
                })
              }
            >
              {t("save_changes")} · {t("requirements.model")}
            </button>
            <div className="space-y-2">
              <p className="text-xs text-secondary">{t("requirements.clarifications.model_test_hint")}</p>
              <button
                type="button"
                className={buttonClass}
                disabled={
                  busy ||
                  !settings.model_configured ||
                  model !== settings.model ||
                  baseUrl !== settings.model_base_url ||
                  !!apiKey
                }
                onClick={() => {
                  setTestedModelRevision("");
                  void act(
                    async () => {
                      const result = await requirementService.agent(workspaceSlug, projectId, {
                        action: "test_model",
                        revision: settings.model_revision,
                      });
                      if (
                        !("connected" in result) ||
                        result.connected !== true ||
                        result.model_revision !== settings.model_revision
                      )
                        throw { error: "model_probe_failed" };
                      setTestedModelRevision(result.model_revision);
                    },
                    { readOnly: true }
                  );
                }}
              >
                {t("requirements.clarifications.model_test")}
              </button>
              {testedModelRevision === settings.model_revision &&
                model === settings.model &&
                baseUrl === settings.model_base_url &&
                !apiKey && (
                  <p className="text-xs text-success-primary" role="status">
                    {t("requirements.clarifications.model_test_success")}
                  </p>
                )}
            </div>
          </section>
          <section className="space-y-2 rounded-lg border border-subtle p-3">
            <h3 className="text-sm font-semibold">{t("requirements.clarifications.agent_tools")}</h3>
            <p className="text-xs text-secondary">{t("requirements.clarifications.memory_read_only")}</p>
            <input
              className={inputClass}
              aria-label={t("common.search.label")}
              placeholder={t("common.search.placeholder")}
              value={toolSearch}
              onChange={(event) => setToolSearch(event.target.value)}
            />
            {settings.tools
              .filter((tool) =>
                `${tool.name} ${toolLabel(tool.name)}`.toLowerCase().includes(toolSearch.trim().toLowerCase())
              )
              .map((tool) => (
                <div
                  key={tool.name}
                  className="text-sm flex flex-wrap items-center justify-between gap-2 border-t border-subtle py-2"
                >
                  <div>
                    <strong>{toolLabel(tool.name)}</strong>
                    <span className="text-xs ml-2 text-tertiary">
                      {tool.enabled ? t("common.enabled") : t("common.disabled")}
                    </span>
                    <p className="text-xs mt-1 text-secondary">{toolDescription(tool.name)}</p>
                    {tool.name === "skills" && (
                      <p className="text-xs mt-1 break-all text-tertiary">
                        skills_list(category) · skill_view(name, file_path)
                      </p>
                    )}
                    {tool.name === "project_source_read" && (
                      <p className="text-xs mt-1 break-all text-tertiary">
                        project_source_read(source_id, start_line, end_line)
                      </p>
                    )}
                  </div>
                  <div className="flex gap-2">
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() =>
                        void act(
                          async () => {
                            const source = await requirementService.agent(workspaceSlug, projectId, {
                              action: "read_tool",
                              name: tool.name,
                            });
                            if ("content" in source) setToolSource({ ...source, name: tool.name });
                          },
                          { readOnly: true }
                        )
                      }
                    >
                      {t("requirements.clarifications.view_source")}
                    </button>
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() => void togglePolicy("tool", tool.name, !tool.enabled)}
                    >
                      {tool.enabled ? t("common.actions.disable") : t("common.actions.enable")}
                    </button>
                  </div>
                </div>
              ))}
            {toolSource && (
              <details open className="rounded-md bg-surface-1 p-3">
                <summary className="break-all">
                  {toolLabel(toolSource.name)} · SHA-256 {toolSource.revision}
                </summary>
                <pre className="text-xs mt-2 max-h-96 overflow-auto break-words whitespace-pre-wrap">
                  {toolSource.content}
                </pre>
              </details>
            )}
          </section>
          {settings.skills.length > 0 && (
            <section className="space-y-2 rounded-lg border border-subtle p-3">
              <h3 className="text-sm font-semibold">{t("requirements.skill")}</h3>
              {settings.skills.map((name) => {
                const enabled = !settings.policy.disabled_skills.includes(name);
                const effective = enabled && settings.policy.tools.skills;
                return (
                  <div
                    key={name}
                    className="text-sm flex flex-wrap items-center justify-between gap-2 border-t border-subtle py-2"
                  >
                    <span>
                      {name} ·{" "}
                      <span className="text-xs text-tertiary">
                        {effective ? t("common.enabled") : t("common.disabled")}
                      </span>
                    </span>
                    <button
                      type="button"
                      className={buttonClass}
                      disabled={busy}
                      onClick={() => void togglePolicy("skill", name, !enabled)}
                    >
                      {enabled ? t("common.actions.disable") : t("common.actions.enable")}
                    </button>
                  </div>
                );
              })}
            </section>
          )}
          <div className="flex flex-wrap items-center gap-2">
            <button
              type="button"
              className={buttonClass}
              onClick={() => void act(() => changeFile("soul", ""), { readOnly: true })}
            >
              SOUL.md
            </button>
            <button
              type="button"
              className={buttonClass}
              onClick={() => void act(() => changeFile("memory", ""), { readOnly: true })}
            >
              Memory
            </button>
            <select
              className={`${inputClass} max-w-48`}
              value={kind === "skill" ? skill : ""}
              onChange={(event) => {
                if (event.target.value) void act(() => changeFile("skill", event.target.value), { readOnly: true });
              }}
            >
              <option value="">{t("requirements.skill")}</option>
              {settings.skills.map((name) => (
                <option key={name} value={name}>
                  {name}
                </option>
              ))}
            </select>
            <input
              className={`${inputClass} max-w-48`}
              placeholder={t("requirements.skill")}
              value={newSkill}
              onChange={(event) => setNewSkill(event.target.value)}
            />
            <button
              type="button"
              className={buttonClass}
              disabled={!newSkill}
              onClick={() => void act(() => changeFile("skill", newSkill), { readOnly: true })}
            >
              {t("add")}
            </button>
          </div>
          {kind === "skill" && settings.skills.includes(skill) && (
            <div className="flex flex-wrap items-center gap-2">
              <select
                className={`${inputClass} max-w-64`}
                aria-label={t("requirements.clarifications.tool_skills")}
                value={nativePath}
                onChange={(event) => void act(() => changeFile("skill", skill, event.target.value), { readOnly: true })}
              >
                <option value="">SKILL.md</option>
                {nativePath && !references.includes(nativePath) && <option value={nativePath}>{nativePath}</option>}
                {references.map((path) => (
                  <option key={path} value={path}>
                    {path}
                  </option>
                ))}
              </select>
              <input
                className={`${inputClass} max-w-64`}
                placeholder="references/example.md"
                aria-label={t("requirements.clarifications.tool_skills")}
                value={newReference}
                onChange={(event) => setNewReference(event.target.value)}
              />
              <button
                type="button"
                className={buttonClass}
                disabled={!newReference.trim()}
                onClick={() => void act(() => changeFile("skill", skill, newReference.trim()), { readOnly: true })}
              >
                {t("add")}
              </button>
            </div>
          )}
          {file && (
            <>
              <p className="text-xs break-all text-tertiary">
                {t("version")} · SHA-256 {file.revision}
              </p>
              <p className="text-xs text-secondary" role="status">
                {nativeFileBytes.toLocaleString()} / {nativeFileMaxBytes.toLocaleString()} B
              </p>
              <textarea
                className={inputClass}
                rows={10}
                aria-label={kind === "skill" ? skill : kind === "memory" ? "MEMORY.md" : "SOUL.md"}
                value={file.content}
                onChange={(event) => setFile({ ...file, content: event.target.value })}
              />
              {file.content !== savedContent && (
                <p className="text-xs text-secondary">{t("requirements.clarifications.history_unsaved")}</p>
              )}
              <button
                type="button"
                className={primaryClass}
                disabled={busy || nativeFileBytes > nativeFileMaxBytes}
                onClick={() =>
                  act(async () => {
                    const value = await requirementService.agent(workspaceSlug, projectId, {
                      action: "write_file",
                      kind,
                      name: skill,
                      path: nativePath,
                      content: file.content,
                      revision: file.revision,
                    });
                    if ("content" in value) {
                      setFile(value);
                      setSavedContent(value.content);
                    }
                    try {
                      const fresh = await requirementService.agent(workspaceSlug, projectId, { action: "read" });
                      if ("soul" in fresh) setSettings(fresh);
                      if (kind === "skill") {
                        const result = await requirementService.agent(workspaceSlug, projectId, {
                          action: "skill_files",
                          name: skill,
                        });
                        if ("files" in result) setReferences(result.files);
                      }
                      if (fileHistory) await loadHistory();
                    } catch {
                      throw { error: "refresh_failed_after_save" };
                    }
                  })
                }
              >
                {t("save_changes")} · {kind === "skill" ? skill : kind === "memory" ? "MEMORY.md" : "SOUL.md"}
              </button>
              <details
                key={`${kind}:${skill}:${nativePath}`}
                className="rounded-lg border border-subtle p-3"
                onToggle={(event) => {
                  if (event.currentTarget.open) void act(loadHistory, { readOnly: true });
                }}
              >
                <summary className="text-sm cursor-pointer font-medium">{t("history")}</summary>
                {fileHistory && (
                  <div className="mt-3 space-y-2">
                    {fileHistory.entries.length === 0 && (
                      <p className="text-sm text-tertiary">{t("common.no_data_available")}</p>
                    )}
                    {fileHistory.entries.map((entry) => {
                      const actor = entry.actor_id ? getUserDetails(entry.actor_id) : null;
                      return (
                        <button
                          key={entry.id}
                          type="button"
                          className={`${buttonClass} w-full text-left`}
                          onClick={() =>
                            void act(
                              async () => {
                                const value = await requirementService.agent(workspaceSlug, projectId, {
                                  action: "read_file_history",
                                  kind,
                                  name: skill,
                                  path: nativePath,
                                  history_revision: entry.revision,
                                });
                                if ("content" in value) setHistoryFile(value);
                              },
                              { readOnly: true }
                            )
                          }
                        >
                          {new Date(entry.at).toLocaleString()} ·{" "}
                          {actor?.display_name || actor?.email || entry.actor_id || "—"} · {entry.revision.slice(0, 12)}
                        </button>
                      );
                    })}
                    {historyFile && (
                      <div className="space-y-2">
                        <p className="text-xs break-all text-secondary">
                          {t("history")} · SHA-256 {historyFile.revision}
                        </p>
                        <textarea
                          className={inputClass}
                          rows={10}
                          readOnly
                          aria-label={t("history")}
                          value={historyFile.content}
                        />
                        <button
                          type="button"
                          className={buttonClass}
                          onClick={() => {
                            if (
                              file.content !== savedContent &&
                              !window.confirm(t("requirements.clarifications.unsaved_warning"))
                            )
                              return;
                            setFile({ ...file, content: historyFile.content });
                          }}
                        >
                          {t("requirements.clarifications.history_load_restore")}
                        </button>
                      </div>
                    )}
                  </div>
                )}
              </details>
            </>
          )}
        </div>
      )}
    </section>
  );
}

export function SourceSnapshots({
  workspaceSlug,
  projectId,
  modules,
  busy,
  act,
  t,
  onDirty,
}: {
  workspaceSlug: string;
  projectId: string;
  modules: IModule[];
  busy: boolean;
  act: Action;
  t: Translate;
  onDirty: (dirty: boolean) => void;
}) {
  const [catalog, setCatalog] = useState<TSourceCatalog>();
  const [moduleId, setModuleId] = useState("");
  const [path, setPath] = useState("");
  const [origin, setOrigin] = useState("");
  const [version, setVersion] = useState("");
  const [file, setFile] = useState<File>();
  const fileInput = useRef<HTMLInputElement>(null);
  useEffect(() => {
    onDirty(Boolean(file || path.trim()));
  }, [file, path, onDirty]);
  useEffect(() => () => onDirty(false), [onDirty]);
  const load = async () => {
    const result = await requirementService.agent(workspaceSlug, projectId, { action: "source_list" });
    if ("entries" in result && "revision" in result) setCatalog(result);
  };
  return (
    <details
      className={panelClass}
      onToggle={(event) => {
        if (event.currentTarget.open) void act(load, { readOnly: true });
      }}
    >
      <summary className="cursor-pointer font-semibold">Git · {t("attachments")}</summary>
      {catalog && (
        <div className="mt-4 space-y-3">
          <p className="text-xs text-tertiary">
            Git · {t("attachments")} → {t("requirements.agent")} → {t("requirements.model")}
          </p>
          <div className="grid gap-2 sm:grid-cols-2">
            <select
              aria-label={t("modules")}
              className={inputClass}
              value={moduleId}
              onChange={(event) => setModuleId(event.target.value)}
            >
              <option value="">{t("requirements.no_module")}</option>
              {modules.map((module) => (
                <option key={module.id} value={module.id}>
                  {module.name}
                </option>
              ))}
            </select>
            <input
              aria-label="Git path"
              className={inputClass}
              placeholder="Git path"
              value={path}
              onChange={(event) => setPath(event.target.value)}
            />
            <input
              aria-label={t("description")}
              className={inputClass}
              placeholder={t("description")}
              value={origin}
              onChange={(event) => setOrigin(event.target.value)}
            />
            <input
              aria-label={t("version")}
              className={inputClass}
              placeholder={t("version")}
              value={version}
              onChange={(event) => setVersion(event.target.value)}
            />
          </div>
          <label className="text-sm block">
            {t("file_upload.upload_text")} · 64 KB
            <input
              aria-label={t("file_upload.upload_text")}
              ref={fileInput}
              className={`${inputClass} mt-1`}
              type="file"
              accept=".py,.ts,.tsx,.js,.jsx,.java,.go,.rs,.md,.sql,.proto"
              onChange={(event) => {
                const selected = event.target.files?.[0];
                setFile(selected);
                if (selected && !path) setPath(selected.name);
              }}
            />
          </label>
          <button
            type="button"
            className={buttonClass}
            disabled={
              busy || !file || file.size > 64000 || !moduleId || !path.trim() || !origin.trim() || !version.trim()
            }
            onClick={() =>
              void act(async () => {
                if (!file) return;
                const result = await requirementService.agent(workspaceSlug, projectId, {
                  action: "source_put",
                  module_id: moduleId,
                  path,
                  origin,
                  version,
                  content: new TextDecoder("utf-8", { fatal: true, ignoreBOM: true }).decode(await file.arrayBuffer()),
                  revision: catalog.revision,
                });
                if ("entries" in result && "revision" in result) {
                  setCatalog(result);
                  setFile(undefined);
                  setPath("");
                  if (fileInput.current) fileInput.current.value = "";
                }
              })
            }
          >
            {t("add")}
          </button>
          <div className="space-y-2">
            {catalog.entries.map((entry) => (
              <div key={entry.id} className="text-xs border-t border-subtle pt-2">
                <p className="break-all">
                  {modules.find((module) => module.id === entry.module_id)?.name ?? entry.module_id} · {entry.path}
                </p>
                <p className="break-all">
                  {entry.origin} · {entry.version} · SHA-256: {entry.sha256}
                </p>
                <button
                  type="button"
                  className={`${buttonClass} mt-1`}
                  disabled={busy}
                  onClick={() =>
                    void act(async () => {
                      const result = await requirementService.agent(workspaceSlug, projectId, {
                        action: "source_remove",
                        source_id: entry.id,
                        revision: catalog.revision,
                      });
                      if ("entries" in result && "revision" in result) setCatalog(result);
                    })
                  }
                >
                  {t("archive")}
                </button>
              </div>
            ))}
          </div>
        </div>
      )}
    </details>
  );
}
