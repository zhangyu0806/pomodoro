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

      const hash = createHash("sha256").update(worker);
      for (const file of shell) {
        const item = bundle[file];
        hash.update(file).update(item.type === "chunk" ? item.code : item.source);
      }
      for (const file of fonts) {
        hash.update(file).update(readFileSync(new URL(`../public/${file}`, import.meta.url)));
      }
      const manifest = { version: hash.digest("hex"), shell, fonts };
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: `const build = ${JSON.stringify(manifest)};\n${worker}`,
      });
    },
  };
}
