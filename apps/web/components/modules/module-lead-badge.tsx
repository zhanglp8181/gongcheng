/**
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

import { getFileURL } from "@plane/utils";
import type { IModule } from "@plane/types";
import { getModuleColor } from "./module-colors";

type Props = {
  module: IModule;
  modules: IModule[];
  name: string;
  avatarUrl?: string | null;
};

export function ModuleLeadBadge({ module, modules, name, avatarUrl }: Props) {
  const tone = getModuleColor(module.id, modules);
  const initial = Array.from(name.trim())[0]?.toLocaleUpperCase() || "?";
  return (
    <span
      role="img"
      aria-label={name}
      title={name}
      className="text-xs relative grid size-6 shrink-0 place-items-center overflow-hidden rounded-full border font-semibold"
      style={{ backgroundColor: tone?.badge, borderColor: tone?.border, color: tone?.text }}
    >
      <span aria-hidden="true">{initial}</span>
      {avatarUrl && (
        <img
          alt=""
          src={getFileURL(avatarUrl)}
          className="absolute inset-0 size-full object-cover"
          onError={(event) => {
            event.currentTarget.style.display = "none";
          }}
        />
      )}
    </span>
  );
}
