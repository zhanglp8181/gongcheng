/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useCallback, useEffect, useState } from "react";
import { observer } from "mobx-react";
import { useBlocker, useParams, type BlockerFunction } from "react-router";
import useSWR from "swr";
import { EUserPermissions, EUserPermissionsLevel } from "@plane/constants";
import { useTranslation } from "@plane/i18n";
import { AgentPanel, SourceSnapshots } from "@/components/requirements/agent-settings-panel";
import { NotAuthorizedView } from "@/components/auth-screens/not-authorized-view";
import { PageHead } from "@/components/core/page-title";
import { errorLabel, requestErrorCode } from "@/components/requirements/error-label";
import { useUserPermissions } from "@/hooks/store/user";
import { ModuleService } from "@/services/module.service";

const moduleService = new ModuleService();

function ProjectAgentSettingsPage() {
  const { workspaceSlug = "", projectId = "" } = useParams();
  const { t } = useTranslation();
  const { allowPermissions, workspaceUserInfo } = useUserPermissions();
  const isAdmin = allowPermissions([EUserPermissions.ADMIN], EUserPermissionsLevel.PROJECT, workspaceSlug, projectId);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [agentDirty, setAgentDirty] = useState(false);
  const [sourcesDirty, setSourcesDirty] = useState(false);
  const dirty = agentDirty || sourcesDirty;
  const blocker = useBlocker(
    useCallback<BlockerFunction>(
      ({ currentLocation, nextLocation }) =>
        dirty && (currentLocation.pathname !== nextLocation.pathname || currentLocation.search !== nextLocation.search),
      [dirty]
    )
  );
  useEffect(() => {
    if (blocker.state !== "blocked") return;
    if (window.confirm(t("requirements.clarifications.unsaved_warning"))) blocker.proceed();
    else blocker.reset();
  }, [blocker, t]);
  useEffect(() => {
    if (!dirty) return;
    const warn = (event: BeforeUnloadEvent) => {
      event.preventDefault();
      event.returnValue = "";
    };
    window.addEventListener("beforeunload", warn);
    return () => window.removeEventListener("beforeunload", warn);
  }, [dirty]);
  const { data: modules = [] } = useSWR(
    isAdmin && workspaceSlug && projectId ? ["requirement-modules", workspaceSlug, projectId] : null,
    () => moduleService.getModules(workspaceSlug, projectId)
  );
  const act = useCallback(async (operation: () => Promise<void>, options?: { readOnly?: boolean }) => {
    setBusy(true);
    setError("");
    try {
      await operation();
    } catch (failure) {
      setError(requestErrorCode(failure, !options?.readOnly));
    } finally {
      setBusy(false);
    }
  }, []);

  if (workspaceUserInfo && !isAdmin) return <NotAuthorizedView section="settings" isProjectView className="h-auto" />;
  if (!isAdmin) return null;

  return (
    <main className="h-full min-w-0 flex-1 overflow-y-auto p-4 md:p-8">
      <PageHead title={t("requirements.agent")} />
      <div className="mx-auto max-w-5xl space-y-4">
        <h1 className="text-xl font-semibold">{t("requirements.agent")}</h1>
        <p className="text-sm text-secondary">{t("requirements.module_help")}</p>
        {error && (
          <div role="alert" className="border-red-300 bg-red-50 text-sm text-red-800 rounded border p-3">
            {errorLabel(error, t)}
          </div>
        )}
        <AgentPanel
          key={`agent:${workspaceSlug}:${projectId}`}
          workspaceSlug={workspaceSlug}
          projectId={projectId}
          busy={busy}
          act={act}
          t={t}
          error={error}
          onDirty={setAgentDirty}
        />
        <SourceSnapshots
          key={`sources:${workspaceSlug}:${projectId}`}
          workspaceSlug={workspaceSlug}
          projectId={projectId}
          modules={modules}
          busy={busy}
          act={act}
          t={t}
          onDirty={setSourcesDirty}
        />
      </div>
    </main>
  );
}

export default observer(ProjectAgentSettingsPage);
