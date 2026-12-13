/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import { SUPPORTED_LANGUAGES } from "../../../packages/i18n/src/constants/language";
import { formatHomeClock, formatHomeGreeting, formatHomeRelativeTime } from "../components/home/time-format";

test("Chinese greetings do not repeat the time of day", () => {
  const chinese: Record<string, string> = { good: "早上", morning: "早上", afternoon: "下午" };
  const english: Record<string, string> = { good: "Good", morning: "morning" };
  assert.equal(
    formatHomeGreeting("morning", "zh-CN", (key) => chinese[key] ?? key),
    "早上好"
  );
  assert.equal(
    formatHomeGreeting("afternoon", "zh-CN", (key) => chinese[key] ?? key),
    "下午好"
  );
  assert.equal(
    formatHomeGreeting("morning", "en", (key) => english[key] ?? key),
    "Good morning"
  );
});

test("the greeting and displayed clock use the same user time zone", () => {
  const instant = new Date("2026-12-13T01:14:00Z");
  const china = formatHomeClock(instant, "zh-CN", "Asia/Shanghai");
  const california = formatHomeClock(instant, "en", "America/Los_Angeles");
  assert.equal(china.period, "morning");
  assert.match(china.text, /09:14/);
  assert.equal(california.period, "afternoon");
  assert.match(california.text, /17:14/);
});

test("relative time follows the selected language and handles invalid input", () => {
  const now = Date.parse("2026-12-13T01:14:00Z");
  const threeMinutesAgo = now - 3 * 60 * 1000;
  assert.equal(formatHomeRelativeTime(threeMinutesAgo, "zh-CN", now), "3分钟前");
  assert.equal(formatHomeRelativeTime(threeMinutesAgo, "en", now), "3 minutes ago");
  assert.equal(formatHomeRelativeTime("not-a-date", "zh-CN", now), "");
});

test("every supported language and an invalid saved time zone can render", () => {
  const now = Date.parse("2026-12-13T01:14:00Z");
  for (const { value } of SUPPORTED_LANGUAGES) {
    assert.ok(formatHomeClock(now, value, "not/a-time-zone").text, value);
    assert.ok(formatHomeRelativeTime(now - 60_000, value, now), value);
  }
});
