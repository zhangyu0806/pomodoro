import { createHash } from "node:crypto";
import { readFileSync } from "node:fs";
import type { Plugin } from "vite";

/** Emit a worker tied to this exact build, including any locally supplied fonts. */
export function offline(fonts: string[]): Plugin {
  return {
    name: "pomodoro-offline",
    apply: "build",
    enforce: "post",
    generateBundle(_, bundle) {
      const worker = readFileSync(new URL("./offline-worker.js", import.meta.url), "utf8");
      const shell = Object.keys(bundle).filter((file) => file === "index.html" || /\.(js|css)$/.test(file));
      if (!shell.includes("index.html")) this.error("Missing offline entry page");

      // HTTP 200 can still contain a host's fallback page or a different release.
      const integrity: Record<string, string> = {};
      for (const file of shell) {
        const item = bundle[file];
        const content = item.type === "chunk" ? item.code : item.source;
        integrity[file] = "sha256-" + createHash("sha256").update(content).digest("base64");
      }
      for (const file of fonts) {
        const content = readFileSync(new URL(`../public/${file}`, import.meta.url));
        integrity[file] = "sha256-" + createHash("sha256").update(content).digest("base64");
      }
      const version = createHash("sha256").update(worker).update(JSON.stringify(integrity)).digest("hex");
      const manifest = { version, shell, fonts, integrity };
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: `const build = ${JSON.stringify(manifest)};\n${worker}`,
      });
    },
  };
}
