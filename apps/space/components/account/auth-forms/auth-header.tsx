/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useTranslation } from "@plane/i18n";
// helpers
import { EAuthModes } from "@/types/auth";

type TAuthHeader = {
  authMode: EAuthModes;
};

export function AuthHeader(_props: TAuthHeader) {
  const { t } = useTranslation();

  return (
    <>
      <div className="flex flex-col gap-1">
        <span className="text-h4-semibold text-primary">{t("enterprise_ui.share_title")}</span>
        <span className="text-h4-semibold text-placeholder">{t("enterprise_ui.share_description")}</span>
      </div>
    </>
  );
}
