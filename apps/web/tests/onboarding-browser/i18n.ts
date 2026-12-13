/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import common from "../../../../packages/i18n/src/locales/zh-CN/common.json";
import settings from "../../../../packages/i18n/src/locales/zh-CN/settings.json";
import workspace from "../../../../packages/i18n/src/locales/zh-CN/workspace.json";

const messages: Record<string, unknown> = { ...common, ...settings, ...workspace };

export function useTranslation() {
  return {
    currentLocale: "zh-CN",
    t: (key: string, params: Record<string, unknown> = {}) => {
      let value: unknown = messages;
      for (const part of key.split(".")) {
        value = value && typeof value === "object" ? (value as Record<string, unknown>)[part] : undefined;
      }
      return typeof value === "string"
        ? value.replace(/\{([^{}]+)\}/g, (match, name: string) => String(params[name] ?? match))
        : key;
    },
  };
}
