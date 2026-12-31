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
      const entry = bundle["index.html"];
      if (entry?.type !== "asset" || typeof entry.source !== "string") this.error("Missing offline entry page");

      // HTTP 200 can still contain a host's fallback page or a different release.
      const digest = (content: string | Uint8Array) => "sha256-" + createHash("sha256").update(content).digest("base64");
      const integrity: Record<string, string> = {};
      for (const file of shell) {
        if (file === "index.html") continue;
        const item = bundle[file];
        integrity[file] = digest(item.type === "chunk" ? item.code : item.source);
      }
      // Before the worker is installed, even an empty JS response can appear
      // to load successfully. Let the browser trigger the page's retry UI.
      const modules: string[] = [];
      entry.source = entry.source.replace(/\s*(<script\b[^>]*\bsrc="\.\/([^"]+)"[^>]*><\/script>)/g, (_, tag, path) => {
        if (!integrity[path]) this.error(`Missing entry script: ${path}`);
        modules.push(tag.replace("<script ", `<script integrity="${integrity[path]}" `));
        return "";
      });
      // Vite hoists the module into the head. Keep the retry control and
      // startup handlers available even if the server stops before the module.
      if (!modules.length) this.error("Missing timer module");
      entry.source = entry.source.replace("</body>", `  ${modules.join("\n  ")}\n</body>`);
      // A stalled stylesheet must not block the module or the retry link.
      // The entry script applies the stylesheet as soon as it loads.
      entry.source = entry.source
        .replace("<html ", "<html data-deferred-styles ")
        .replaceAll('<link rel="stylesheet"', '<link rel="stylesheet" media="not all"');
      integrity["index.html"] = digest(entry.source);
      const metadata = ["manifest.webmanifest", "timer.svg"];
      const optional = [...metadata, ...fonts];
      const embedded: Record<string, string> = {};
      for (const file of optional) {
        const content = readFileSync(new URL(`../public/${file}`, import.meta.url));
        integrity[file] = digest(content);
        if (metadata.includes(file)) embedded[file] = content.toString("utf8");
      }
      const version = createHash("sha256").update(worker).update(JSON.stringify(integrity)).digest("hex");
      const manifest = { version, shell, optional, integrity, embedded };
      this.emitFile({
        type: "asset",
        fileName: "sw.js",
        source: `const build = ${JSON.stringify(manifest)};\n${worker}`,
      });
    },
  };
}
