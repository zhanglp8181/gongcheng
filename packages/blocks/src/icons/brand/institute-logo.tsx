/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { InstituteMark } from "./institute-mark";

type InstituteLogoProps = {
  className?: string;
};

/** Shared product and institute identity for the web, admin, and sharing apps. */
export function InstituteLogo({ className = "" }: InstituteLogoProps) {
  return (
    <span
      className={`inline-flex shrink-0 items-center gap-2 px-1 py-1 text-primary ${className}`}
      role="img"
      aria-label="共程 · 项目与数字员工协作平台，中国联通软件研究院"
    >
      <InstituteMark />
      <span aria-hidden="true" className="flex flex-col leading-tight whitespace-nowrap">
        <span className="text-[17px] font-bold tracking-wide">共程</span>
        <span className="text-[10px] text-secondary">中国联通软件研究院</span>
      </span>
      <span
        aria-hidden="true"
        className="hidden border-l border-subtle pl-2 text-[11px] font-medium whitespace-nowrap text-secondary 2xl:inline"
      >
        项目与数字员工协作平台
      </span>
    </span>
  );
}
