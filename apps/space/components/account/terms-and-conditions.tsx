/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { useTranslation } from "@plane/i18n";

type Props = {
  isSignUp?: boolean;
};

export function TermsAndConditions(_props: Props) {
  const { t } = useTranslation();
  return (
    <span className="flex items-center justify-center py-6">
      <p className="text-center text-body-xs-regular whitespace-pre-line text-secondary">
        {t("enterprise_ui.legal_notice")}
        {"\n"}
        <a href="https://plane.so/legals/terms-and-conditions" target="_blank" rel="noopener noreferrer">
          <span className="text-body-xs-medium underline hover:cursor-pointer">{t("enterprise_ui.terms")}</span>
        </a>
        {" · "}
        <a href="https://plane.so/legals/privacy-policy" target="_blank" rel="noopener noreferrer">
          <span className="text-body-xs-medium underline hover:cursor-pointer">{t("enterprise_ui.privacy")}</span>
        </a>
      </p>
    </span>
  );
}
