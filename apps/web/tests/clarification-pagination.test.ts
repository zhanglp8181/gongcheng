/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import { paginateClarifications } from "../components/requirements/clarification-pagination";

test("every clarification remains reachable across pages", () => {
  const items = Array.from({ length: 12 }, (_, index) => ({ id: index }));
  const pages = [1, 2, 3].map((page) => paginateClarifications(items, page));
  assert.deepEqual(
    pages.map((page) => page.items.length),
    [5, 5, 2]
  );
  assert.deepEqual(
    pages.flatMap((page) => page.items),
    items
  );
  assert.equal(pages[2].pageCount, 3);
});

test("a filtered or empty list clamps the requested page", () => {
  assert.deepEqual(paginateClarifications(["a", "b"], 3), {
    currentPage: 1,
    pageCount: 1,
    items: ["a", "b"],
  });
  assert.deepEqual(paginateClarifications([], 0), { currentPage: 1, pageCount: 1, items: [] });
});
