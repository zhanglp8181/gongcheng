/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import React from "react";
import Link from "next/link";
import { EAuthModes } from "@plane/constants";
import { useTranslation } from "@plane/i18n";

interface TermsAndConditionsProps {
  authType?: EAuthModes;
}

// Constants for better maintainability
const LEGAL_LINKS = {
  termsOfService: "https://plane.so/legals/terms-and-conditions",
  privacyPolicy: "https://plane.so/legals/privacy-policy",
} as const;

// Reusable link component to reduce duplication
function LegalLink({ href, children }: { href: string; children: React.ReactNode }) {
  return (
    <Link href={href} className="text-secondary" target="_blank" rel="noopener noreferrer">
      <span className="text-body-xs-medium underline hover:cursor-pointer">{children}</span>
    </Link>
  );
}

export function TermsAndConditions(_props: TermsAndConditionsProps) {
  const { t } = useTranslation();
  return (
    <div className="flex items-center justify-center">
      <p className="text-center text-body-xs-regular whitespace-pre-line text-tertiary">
        {t("enterprise_ui.legal_notice")}
        {"\n"}
        <LegalLink href={LEGAL_LINKS.termsOfService}>{t("enterprise_ui.terms")}</LegalLink>
        {" · "}
        <LegalLink href={LEGAL_LINKS.privacyPolicy}>{t("enterprise_ui.privacy")}</LegalLink>
      </p>
    </div>
  );
}
