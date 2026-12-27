import { existsSync, readFileSync } from "node:fs";
import { defineConfig } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";
import { offline } from "./scripts/offline";
import { standalone } from "./scripts/standalone";

// The optional webfonts are installed locally by scripts/setup-fonts.sh.
const fonts = [
  ["Geist", "400", "Geist-Regular.woff2"],
  ["Geist", "500", "Geist-Medium.woff2"],
  ["Geist", "600", "Geist-SemiBold.woff2"],
  ["Geist Mono", "400", "GeistMono-Regular.woff2"],
  ["Satoshi", "400 700", "Satoshi-Variable.woff2"],
  ["Smiley Sans", "400", "SmileySans-Oblique.woff2"],
  ["LXGW WenKai", "400", "LXGWWenKai.subset.woff2"],
  ["Noto Sans SC", "400", "NotoSansSC-Regular.subset.woff2"],
  ["Noto Serif SC", "400", "NotoSerifSC-Regular.subset.woff2"],
  ["MiSans", "400", "MiSans-Regular.subset.woff2"],
].filter(([, , file]) => {
  const path = new URL(`./public/fonts/${file}`, import.meta.url);
  if (!existsSync(path)) return false;
  const data = readFileSync(path);
  return data.length >= 48 && data.toString("ascii", 0, 4) === "wOF2" && data.readUInt32BE(8) === data.length;
});

export default defineConfig({
  base: "./",
  plugins: [
    react(),
    tailwindcss(),
    {
      name: "local-fonts",
      transformIndexHtml() {
        if (!fonts.length) return;
        const css = fonts.map(([family, weight, file]) =>
          `@font-face{font-family:"${family}";font-weight:${weight};font-display:swap;src:url("./fonts/${file}") format("woff2")}`
        ).join("\n");
        return [{ tag: "style", attrs: { "data-local-fonts": true }, children: css, injectTo: "head" }];
      },
    },
    standalone(),
    // Hash the final website entry after the standalone plugin adds its digest.
    offline(fonts.map(([, , file]) => `fonts/${file}`)),
  ],
});
