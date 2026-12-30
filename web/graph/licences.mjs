// Writes app/static/graph/THIRD-PARTY.txt: the notices of everything inside graph.js.
import { readdirSync, readFileSync, writeFileSync, existsSync } from "node:fs";

const skip = /^(esbuild|@esbuild|\.)/;
const parts = ["graph.js includes the following code.\n"];
const add = (name, text) => parts.push(`${"=".repeat(80)}\n${name}\n\n${text.trim()}\n`);
add("wiki-graph (src/core-anvaka-vs, changed) https://github.com/blinpete/wiki-graph", readFileSync("vs/LICENSE", "utf8"));
add("vs, which wiki-graph is based on https://github.com/anvaka/vs", readFileSync("vs/LICENSE-anvaka-vs", "utf8"));
for (const name of readdirSync("node_modules").filter((n) => !skip.test(n))) {
  const dir = `node_modules/${name}`;
  const about = JSON.parse(readFileSync(`${dir}/package.json`, "utf8"));
  const file = readdirSync(dir).find((f) => /^licen[cs]e/i.test(f));
  const who = typeof about.author === "string" ? about.author : about.author?.name || "";
  add(`${name} ${about.version} (${about.license}) ${about.homepage || ""}`, file ? readFileSync(`${dir}/${file}`, "utf8") : `${about.license} licence. Author: ${who.replace(/<.*?>/, "").trim()}`);
}
writeFileSync("../../app/static/graph/THIRD-PARTY.txt", parts.join("\n"));
