import { createHash } from "node:crypto";
import type { Plugin } from "vite";

/** Build a second, self-contained document for opening from disk without a server. */
export function standalone(): Plugin {
  return {
    name: "pomodoro-standalone",
    apply: "build",
    enforce: "post",
    generateBundle(_, bundle) {
      const entry = bundle["index.html"];
      if (entry?.type !== "asset" || typeof entry.source !== "string") {
        this.error("Missing HTML entry for the standalone timer");
      }
      // Installation metadata and optional fonts are only for the website.
      const html = entry.source
        .replace("<html ", "<html data-standalone ")
        .replace(/\s*<link rel="(?:manifest|icon)"[^>]*>/g, "")
        .replace(/<style\b[^>]*data-local-fonts[^>]*>[^]*?<\/style>/gi, "")
        .replace(/<script\b[^>]*\bsrc="\.\/([^"]+)"[^>]*><\/script>/g, (_, path) => {
          const script = bundle[path];
          if (script?.type !== "chunk" || script.imports.length || script.dynamicImports.length) {
            this.error(`Standalone script must be a single bundle: ${path}`);
          }
          return `<script type="module">${script.code.replace(/<\/script/gi, "<\\/script")}</script>`;
        })
        .replace(/<link\b[^>]*\bhref="\.\/([^"]+\.css)"[^>]*>/g, (_, path) => {
          const style = bundle[path];
          if (style?.type !== "asset" || typeof style.source !== "string") {
            this.error(`Missing standalone stylesheet: ${path}`);
          }
          return `<style>${style.source.replace(/<\/style/gi, "<\\/style")}</style>`;
        });
      if (!html.includes('<script type="module">') || !html.includes("<style>") ||
          /<(script|link)\b[^>]+\b(src|href)=|@font-face/i.test(html)) {
        this.error("Standalone timer still contains external assets");
      }
      this.emitFile({ type: "asset", fileName: "pomodoro.html", source: html });
      // The web page can verify an on-demand download without precaching it.
      const digest = createHash("sha256").update(html).digest("base64");
      // The web entry needs to reach its retry link in the first chunk.
      entry.source = entry.source
        .replace(/\s*<script data-file-recovery>[^]*?<\/script>/, "")
        .replace("<html ", `<html data-portable-integrity="sha256-${digest}" `);
    },
  };
}
