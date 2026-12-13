/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export function formatWeekday(day: number, locale: string): string {
  // 2023-01-01 was a Sunday; use UTC so every browser sees the same weekday.
  const date = new Date(Date.UTC(2023, 0, 1 + day));
  return new Intl.DateTimeFormat(locale === "ua" ? "uk" : locale, { weekday: "long", timeZone: "UTC" }).format(date);
}
