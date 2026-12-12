/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import test from "node:test";

test("a new session starts in Simplified Chinese and can switch language", async () => {
  const { i18nInstance, initPromise } = await import("../src/core/instance");
  await initPromise;
  assert.equal(i18nInstance.language, "zh-CN");
  assert.equal(i18nInstance.t("email"), "邮箱");

  await i18nInstance.changeLanguage("en");
  assert.equal(i18nInstance.t("email"), "Email");
});
