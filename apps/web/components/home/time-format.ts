/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

type GreetingPeriod = "morning" | "afternoon" | "evening";

export function formatHomeGreeting(period: GreetingPeriod, locale: string, translate: (key: string) => string) {
  return locale === "zh-CN" || locale === "zh-TW"
    ? `${translate(period)}好`
    : `${translate("good")} ${translate(period)}`;
}

function intlLocale(locale: string): string {
  // The application historically uses "ua" for Ukrainian; Intl uses "uk".
  return locale === "ua" ? "uk" : locale;
}

function validTimeZone(timeZone?: string | null): string | undefined {
  if (!timeZone) return undefined;
  try {
    return new Intl.DateTimeFormat("en", { timeZone }).resolvedOptions().timeZone;
  } catch {
    return undefined;
  }
}

export function formatHomeClock(date: Date | number, locale: string, timeZone?: string | null) {
  const zone = validTimeZone(timeZone);
  const hourParts = new Intl.DateTimeFormat("en-US", {
    timeZone: zone,
    hour: "numeric",
    hourCycle: "h23",
  }).formatToParts(date);
  const hour = Number(hourParts.find((part) => part.type === "hour")?.value);
  const period: GreetingPeriod = hour < 12 ? "morning" : hour < 18 ? "afternoon" : "evening";
  const text = new Intl.DateTimeFormat(intlLocale(locale), {
    timeZone: zone,
    weekday: "long",
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    hourCycle: "h23",
  }).format(date);
  return { period, text };
}

export function formatHomeRelativeTime(
  time: string | number | Date | null | undefined,
  locale: string,
  now = Date.now()
): string {
  if (time === null || time === undefined || time === "") return "";
  const timestamp = time instanceof Date ? time.getTime() : new Date(time).getTime();
  if (!Number.isFinite(timestamp)) return "";

  const seconds = (timestamp - now) / 1000;
  const magnitude = Math.abs(seconds);
  const [divisor, unit]: [number, Intl.RelativeTimeFormatUnit] =
    magnitude < 60
      ? [1, "second"]
      : magnitude < 3600
        ? [60, "minute"]
        : magnitude < 86400
          ? [3600, "hour"]
          : magnitude < 2592000
            ? [86400, "day"]
            : magnitude < 31536000
              ? [2592000, "month"]
              : [31536000, "year"];
  return new Intl.RelativeTimeFormat(intlLocale(locale), { numeric: "auto" }).format(
    Math.round(seconds / divisor),
    unit
  );
}
