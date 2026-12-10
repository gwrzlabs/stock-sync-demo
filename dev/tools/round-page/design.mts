// Design-round page. From the repo root:
//   node dev/tools/round-page/design.mts <body.html> <out-dir> [--title "Page title"]
// The body is free-form markup on the dz- classes in skins/design.css: each call a .block[data-ask] with
// .head > .letter + h3 and .choose > .opt buttons, each question a .q[data-ask] whose first <b> starts "1. ".
// The answer pen and ask.js attach to those, as in the audit report. A media/ folder beside the body is copied.
// Writes <out-dir>/index.html (no skeleton, for the Artifact publish) and preview.html for opening from disk.
import { cpSync, existsSync, mkdirSync, readFileSync, writeFileSync } from "node:fs";
import { dirname, join, resolve } from "node:path";

const HERE = import.meta.dirname;
const [input, out] = process.argv.slice(2);
if (!input || !out) throw new Error('usage: design.mts <body.html> <out-dir> [--title "Page title"]');
const t = process.argv.indexOf("--title");
const title = t > 0 ? process.argv[t + 1]! : "Design round";
const read = (p: string) => readFileSync(join(HERE, p), "utf8");
const css = read("skins/base.css") + read("skins/notion.css") + read("skins/design.css");
const pen = readFileSync(join(HERE, "answer-pen.html"), "utf8");
// The gray tab icon every throwaway page shares (the global favicon skill's throwaway.svg).
const ICON = "data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 48 48'%3E%3Crect width='48' height='48' rx='11' fill='%236b7280'/%3E%3Cpath d='M14.5 9h13l6 6v24h-19z' fill='none' stroke='%23ffffff' stroke-width='3.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3Cpath d='M20 24h8.5M20 31h8.5' fill='none' stroke='%23ffffff' stroke-width='3.8' stroke-linecap='round' stroke-linejoin='round'/%3E%3C/svg%3E";
const html = `<title>${title}</title>
<link rel="icon" type="image/svg+xml" href="${ICON}">
<meta name="viewport" content="width=device-width, initial-scale=1">
<style>${css}</style>
${readFileSync(input, "utf8")}
${pen}
<script>${read("ask.js")}</script>
`;
mkdirSync(out, { recursive: true });
writeFileSync(join(out, "index.html"), html);
writeFileSync(join(out, "preview.html"), `<!doctype html><meta charset="utf-8">${html}`);
const media = join(dirname(input), "media");
if (existsSync(media) && resolve(media) !== resolve(out, "media")) cpSync(media, join(out, "media"), { recursive: true });
console.log(`wrote ${join(out, "index.html")}`);
