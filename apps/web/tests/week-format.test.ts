/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import { SUPPORTED_LANGUAGES } from "@plane/i18n";
import { formatWeekday } from "../components/profile/week-format";

test("weekday labels match the selected language and Sunday-first values", () => {
  assert.equal(formatWeekday(0, "zh-CN"), "星期日");
  assert.equal(formatWeekday(1, "zh-CN"), "星期一");
  assert.equal(formatWeekday(0, "en"), "Sunday");
  assert.equal(formatWeekday(1, "en"), "Monday");
});

test("all supported languages display seven distinct weekday labels", () => {
  for (const { value } of SUPPORTED_LANGUAGES) {
    const labels = Array.from({ length: 7 }, (_, day) => formatWeekday(day, value));
    assert.equal(new Set(labels).size, 7, value);
    assert.ok(labels.every(Boolean), value);
  }
});
