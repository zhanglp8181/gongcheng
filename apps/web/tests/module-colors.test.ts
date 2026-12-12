/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import assert from "node:assert/strict";
import { test } from "node:test";
import { getModuleColor } from "../components/modules/module-colors";

const modules = ["module-a", "module-b", "module-c", "module-d", "module-e"].map((id, index) => ({
  id,
  created_at: `2026-01-0${index + 1}T00:00:00Z`,
  archived_at: null,
}));

test("module colors agree regardless of display order and are distinct for five modules", () => {
  const tones = modules.map((module) => getModuleColor(module.id, modules));
  assert.equal(new Set(tones.map((tone) => tone?.badge)).size, 5);
  assert.deepEqual(
    modules.map((module) => getModuleColor(module.id, [...modules].reverse())),
    tones
  );
  const later = [...modules, { id: "new-module", created_at: "2026-02-01T00:00:00Z", archived_at: null }];
  assert.deepEqual(
    modules.map((module) => getModuleColor(module.id, later)),
    tones
  );
});

test("unassigned and archived modules do not receive an active color", () => {
  assert.equal(getModuleColor(null, modules), undefined);
  assert.equal(getModuleColor("missing", modules), undefined);
  const archived = [...modules, { id: "archived", created_at: "2025-01-01", archived_at: "2026-02-01" }];
  assert.equal(getModuleColor("archived", archived), undefined);
  assert.deepEqual(getModuleColor(modules[0].id, archived), getModuleColor(modules[0].id, modules));
});

test("larger projects continue the light palette instead of repeating the first eight colors", () => {
  const many = Array.from({ length: 20 }, (_, index) => ({
    id: `module-${index}`,
    created_at: String(index).padStart(3, "0"),
    archived_at: null,
  }));
  const badges = many.map((module) => getModuleColor(module.id, many)?.badge);
  assert.equal(new Set(badges).size, many.length);
});

function luminance(hex: string) {
  const channels = hex.match(/[0-9a-f]{2}/gi)?.map((value) => parseInt(value, 16) / 255) ?? [];
  const linear = channels.map((value) => (value <= 0.04045 ? value / 12.92 : ((value + 0.055) / 1.055) ** 2.4));
  return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2];
}

test("the module badges retain readable text contrast", () => {
  const more = [
    ...modules,
    ...[5, 6, 7].map((index) => ({
      id: `more-${index}`,
      created_at: `2026-01-0${index + 1}T00:00:00Z`,
      archived_at: null,
    })),
  ];
  for (const module of more) {
    const tone = getModuleColor(module.id, more);
    assert.ok(tone);
    assert.ok((luminance(tone.badge) + 0.05) / (luminance(tone.text) + 0.05) >= 4.5);
  }
});
