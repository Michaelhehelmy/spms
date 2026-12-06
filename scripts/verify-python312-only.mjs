#!/usr/bin/env node
// Verify CI uses Python 3.12 only; no 3.9/3.10/3.11 jobs.
import { readFileSync, readdirSync } from "node:fs";
import { join } from "node:path";

const workflows = readdirSync(".github/workflows").filter((f) => f.endsWith(".yml") || f.endsWith(".yaml"));
const bad = [];
for (const f of workflows) {
  const text = readFileSync(join(".github/workflows", f), "utf8");
  for (const v of ["3.9", "3.10", "3.11"]) {
    const re = new RegExp(`python-version:[ \\t]*["']?${v.replace(".", "\\.")}(["' \\t]|$)`, "m");
    if (re.test(text)) bad.push(`${f}: python-version ${v}`);
  }
  if (/matrix:\s*\n\s*python-version:\s*\[[^\]]*"3\.(9|10|11)"/m.test(text)) bad.push(`${f}: matrix includes old Python`);
}
if (bad.length) { console.error(bad.join("\n")); process.exit(1); }
console.log("PYTHON312_ONLY_OK");
