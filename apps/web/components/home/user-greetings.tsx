/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// plane types
import { useTranslation } from "@plane/i18n";
import type { IUser } from "@plane/types";
// plane ui
// hooks
import { useCurrentTime } from "@/hooks/use-current-time";
import { formatHomeClock, formatHomeGreeting } from "./time-format";

export interface IUserGreetingsView {
  user: IUser;
}

export function UserGreetingsView(props: IUserGreetingsView) {
  const { user } = props;
  // current time hook
  const { currentTime } = useCurrentTime();
  // store hooks
  const { t, currentLocale } = useTranslation();
  const { period: greeting, text: dateTime } = formatHomeClock(currentTime, currentLocale, user?.user_timezone);
  const isChinese = currentLocale === "zh-CN" || currentLocale === "zh-TW";
  const greetingText = formatHomeGreeting(greeting, currentLocale, t);

  return (
    <div className="my-6 flex flex-col items-center">
      <h2 className="text-center text-h4-semibold">
        {greetingText}
        {isChinese ? "，" : ", "}
        {user?.first_name} {user?.last_name}
      </h2>
      <h5 className="flex items-center gap-2 font-medium text-placeholder">
        <div>{greeting === "morning" ? "🌤️" : greeting === "afternoon" ? "🌥️" : "🌙️"}</div>
        <div>{dateTime}</div>
      </h5>
    </div>
  );
}
