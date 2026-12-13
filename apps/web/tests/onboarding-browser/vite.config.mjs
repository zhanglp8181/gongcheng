import { fileURLToPath } from "node:url";
import { resolve } from "node:path";
import { defineConfig } from "vite";

const root = fileURLToPath(new URL(".", import.meta.url));
const webRoot = resolve(root, "../..");
const mock = resolve(root, "mocks.tsx");

export default defineConfig({
  root,
  define: { "process.env": {} },
  resolve: {
    alias: [
      { find: "@plane/i18n", replacement: resolve(root, "i18n.ts") },
      { find: "@/hooks/store/user", replacement: mock },
      { find: "@/hooks/store/use-instance", replacement: mock },
      { find: "@/hooks/store", replacement: mock },
      { find: "@/services/auth.service", replacement: mock },
      { find: "@/components/core/modals/user-image-upload-modal", replacement: mock },
      { find: "@plane/blocks/toast", replacement: mock },
      { find: "next/link", replacement: mock },
      { find: "@", replacement: webRoot },
    ],
  },
  server: { fs: { allow: [resolve(webRoot, "../..")] } },
  esbuild: { jsx: "automatic" },
});
