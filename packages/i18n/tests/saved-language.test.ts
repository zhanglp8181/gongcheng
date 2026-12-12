/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import test from "node:test";

test("a saved language takes precedence over the default", async () => {
  Object.defineProperty(globalThis, "window", { value: {}, configurable: true });
  Object.defineProperty(globalThis, "localStorage", {
    value: { getItem: () => "en" },
    configurable: true,
  });
  const { i18nInstance, initPromise } = await import("../src/core/instance");
  await initPromise;
  assert.equal(i18nInstance.language, "en");
  assert.equal(i18nInstance.t("email"), "Email");
});
