/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

/** Light, legible module accents shared by the requirement and module pages. */
const MODULE_COLORS = [
  { surface: "#f8f5ff", border: "#ded2f5", badge: "#ebe2fa", text: "#503a7b" },
  { surface: "#f1faf4", border: "#cdebd7", badge: "#dcf1e3", text: "#275c3d" },
  { surface: "#f0f7ff", border: "#cfe3f8", badge: "#dcecfb", text: "#2c577d" },
  { surface: "#fff7ef", border: "#f4dcc6", badge: "#fae9d8", text: "#7c4a24" },
  { surface: "#fff3f7", border: "#f1d3df", badge: "#f9e1eb", text: "#7b3653" },
  { surface: "#effaf9", border: "#cbe9e6", badge: "#d9f1ee", text: "#285e59" },
  { surface: "#fffaeb", border: "#efdfae", badge: "#f8eecb", text: "#6b541a" },
  { surface: "#f4f6fc", border: "#d7deed", badge: "#e4e9f5", text: "#3d506f" },
] as const;

type ModuleIdentity = { id: string; created_at: string; archived_at: string | null };

export function getModuleColor(moduleId: string | null | undefined, modules: readonly ModuleIdentity[]) {
  if (!moduleId) return undefined;
  const ids = modules
    .filter((module) => !module.archived_at)
    .slice()
    .sort((left, right) => left.created_at.localeCompare(right.created_at) || left.id.localeCompare(right.id))
    .map((module) => module.id);
  const index = ids.indexOf(moduleId);
  if (index < 0) return undefined;
  if (index < MODULE_COLORS.length) return MODULE_COLORS[index];
  // Continue the palette for larger projects without reusing the first colors.
  const hue = ((index - MODULE_COLORS.length) * 137.508 + 20).toFixed(3);
  return {
    surface: `hsl(${hue} 65% 97%)`,
    border: `hsl(${hue} 45% 84%)`,
    badge: `hsl(${hue} 50% 89%)`,
    text: `hsl(${hue} 45% 24%)`,
  };
}
