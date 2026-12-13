/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { observer } from "mobx-react";
import Link from "next/link";
// ui
import { Button } from "@makeplane/propel/components/button";
import { useTranslation } from "@plane/i18n";
import { InstituteLogo } from "@plane/blocks/icons";
// hooks
import { useTheme } from "@/hooks/store";
// icons

export const NewUserPopup = observer(function NewUserPopup() {
  // hooks
  const { isNewUserPopup, toggleNewUserPopup } = useTheme();
  const { t } = useTranslation();

  if (!isNewUserPopup) return <></>;
  return (
    <div className="shadow-md absolute right-4 bottom-4 w-96 max-w-[calc(100vw-2rem)] rounded-lg border border-subtle bg-surface-1 p-6 sm:right-8 sm:bottom-8">
      <div className="flex flex-col-reverse gap-4 sm:flex-row">
        <div className="grow">
          <div className="text-body-sm-semibold">{t("create_workspace")}</div>
          <div className="py-2 text-body-xs-medium text-tertiary">{t("workspace_creation.subheading")}</div>
          <div className="flex items-center gap-4 pt-2">
            <Button
              variant="primary"
              size="md"
              stretch="auto"
              nativeButton={false}
              render={<Link href="/workspace/create" />}
              label={t("create_workspace")}
            />
            <Button variant="secondary" size="md" stretch="auto" onClick={toggleNewUserPopup} label={t("close")} />
          </div>
        </div>
        <div className="flex shrink-0 items-center justify-center">
          <InstituteLogo />
        </div>
      </div>
    </div>
  );
});
