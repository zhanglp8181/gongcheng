/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useTranslation } from "@plane/i18n";
// local imports
import { coreSidebarMenuLinks } from "./core";
import type { TSidebarMenuItem } from "./types";

export function useSidebarMenu(): TSidebarMenuItem[] {
  const { t } = useTranslation();
  return [
    { ...coreSidebarMenuLinks.general, name: t("common.general") },
    { ...coreSidebarMenuLinks.email, name: t("email") },
    { ...coreSidebarMenuLinks.authentication, name: t("workspace_settings.settings.members.details.authentication") },
    { ...coreSidebarMenuLinks.workspace, name: t("common.workspaces") },
    { ...coreSidebarMenuLinks.ai, name: t("enterprise_admin.menu_ai") },
    { ...coreSidebarMenuLinks.image, name: t("enterprise_admin.menu_images") },
  ];
}
