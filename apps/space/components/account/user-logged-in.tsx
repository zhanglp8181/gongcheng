/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import { InstituteLogo } from "@plane/blocks/icons";
import { useTranslation } from "@plane/i18n";
// assets
import UserLoggedInImage from "@/app/assets/user-logged-in.svg?url";
// components
import { UserAvatar } from "@/components/issues/navbar/user-avatar";
// hooks
import { useUser } from "@/hooks/store/use-user";

export const UserLoggedIn = observer(function UserLoggedIn() {
  // store hooks
  const { data: user } = useUser();
  const { t } = useTranslation();

  if (!user) return null;

  return (
    <div className="flex h-screen w-screen flex-col">
      <div className="relative flex w-full items-center justify-between gap-4 border-b border-subtle px-6 py-5">
        <InstituteLogo />
        <UserAvatar />
      </div>

      <div className="grid size-full place-items-center p-6">
        <div className="text-center">
          <div className="mx-auto grid size-32 place-items-center rounded-full bg-layer-1 md:size-52">
            <div className="grid size-16 place-items-center md:size-32">
              <img src={UserLoggedInImage} alt="User already logged in" className="h-full w-full object-cover" />
            </div>
          </div>
          <h1 className="mt-8 text-h5-semibold md:mt-12 md:text-h3-semibold">{t("enterprise_ui.logged_in_title")}</h1>
          <p className="mt-2 text-body-xs-regular md:mt-4 md:text-body-sm-regular">
            {t("enterprise_ui.logged_in_hint")}
          </p>
        </div>
      </div>
    </div>
  );
});
