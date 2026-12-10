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
const html = `<title>${title}</title>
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
