/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

export const CLARIFICATIONS_PER_PAGE = 5;

export function paginateClarifications<T>(items: readonly T[], requestedPage: number) {
  const pageCount = Math.max(1, Math.ceil(items.length / CLARIFICATIONS_PER_PAGE));
  const page = Number.isFinite(requestedPage) ? Math.floor(requestedPage) : 1;
  const currentPage = Math.max(1, Math.min(page, pageCount));
  const start = (currentPage - 1) * CLARIFICATIONS_PER_PAGE;
  return { pageCount, currentPage, items: items.slice(start, start + CLARIFICATIONS_PER_PAGE) };
}
