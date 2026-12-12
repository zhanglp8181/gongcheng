/*
 * Copyright (c) 2023-present Plane Software, Inc. and contributors
 * SPDX-License-Identifier: AGPL-3.0-only
 * See the LICENSE file for details.
 */

// Run without network access in the existing image before reusing its dependencies.
const fs = require("node:fs");
const path = require("node:path");
const crypto = require("node:crypto");

function manifests(root) {
  const files = ["package.json", "pnpm-lock.yaml", "pnpm-workspace.yaml"];
  for (const top of ["apps", "packages"]) {
    for (const entry of fs.readdirSync(path.join(root, top), { withFileTypes: true })) {
      if (!entry.isDirectory()) continue;
      const name = path.join(top, entry.name, "package.json");
      if (fs.existsSync(path.join(root, name))) files.push(name);
    }
  }
  return files.sort();
}
const files = manifests("/source");
if (JSON.stringify(files) !== JSON.stringify(manifests("/app"))) process.exit(1);
const hash = (name) => crypto.createHash("sha256").update(fs.readFileSync(name)).digest("hex");
const matches = files.every((name) => {
  const installed = path.join("/app", name);
  return fs.existsSync(installed) && hash(installed) === hash(path.join("/source", name));
});
if (!matches) process.exit(1);
console.log(`Reusing frontend dependencies: ${files.length} manifests match.`);
