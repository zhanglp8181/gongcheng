/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import { SUPPORTED_LANGUAGES } from "@plane/i18n";

function localeText(locale: string, file: string): Record<string, unknown> {
  const path = new URL(`../../../packages/i18n/src/locales/${locale}/${file}.json`, import.meta.url);
  return JSON.parse(readFileSync(path, "utf8")) as Record<string, unknown>;
}

function valueAt(data: Record<string, unknown>, path: string): string {
  let value: unknown = data;
  for (const part of path.split(".")) {
    assert.ok(value && typeof value === "object", path);
    value = (value as Record<string, unknown>)[part];
  }
  assert.equal(typeof value, "string", path);
  return value as string;
}

test("home and integration descriptions use the product name in every language", () => {
  const fields: Record<string, string[]> = {
    home: ["home.empty.create_project.description", "home.empty.personalize_account.title", "home.new_at_plane.title"],
    integration: [
      "github_integration.description",
      "github_integration.project_issue_sync_description",
      "slack_integration.description",
    ],
  };
  for (const { value: locale } of SUPPORTED_LANGUAGES) {
    for (const [file, paths] of Object.entries(fields)) {
      const data = localeText(locale, file);
      for (const path of paths) assert.ok(valueAt(data, path).includes("共程"), `${locale}: ${path}`);
    }
  }
});

test("profile onboarding has an explanation for every supported language", () => {
  for (const { value: locale } of SUPPORTED_LANGUAGES) {
    const text = valueAt(localeText(locale, "settings"), "account_settings.profile.onboarding_description");
    assert.ok(text.trim(), locale);
  }
});
