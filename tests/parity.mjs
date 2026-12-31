/** The website must rank exactly like the Python tool: node tests/parity.mjs _site cases.json */
import { readFile } from "node:fs/promises";
import { pathToFileURL } from "node:url";
import { resolve } from "node:path";
import { differences } from "./parity_compare.mjs";

const [site, cases] = process.argv.slice(2).map((path) => resolve(path));
const json = async (path) => JSON.parse(await readFile(path, "utf-8"));
const { createAdvisor } = await import(pathToFileURL(`${site}/recommend.js`));
const advisor = createAdvisor(await json(`${site}/data/advice.json`), await json(`${site}/data/gamedata.json`));
const drafts = await json(cases);
const found = differences(advisor, drafts);
for (const line of found.slice(0, 20)) console.error(line);
console.log(`${drafts.length} drafts compared, ${found.length} differences`);
process.exit(found.length || !drafts.length ? 1 : 0);
