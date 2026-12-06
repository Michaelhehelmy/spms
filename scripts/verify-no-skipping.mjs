#!/usr/bin/env node
// Verify no test skipping, coverage skipping, suppression shortcuts, or continue-on-error.
import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";

const bad = [
  "pragma: no cover",
  "pragma no cover",
  "pytest.skip",
  "pytest.importorskip",
  "pytest.mark.skip",
  "pytest.mark.skipif",
  "pytest.mark.xfail",
  "@pytest.mark.skip",
  "@pytest.mark.skipif",
  "skipif(",
  "nosem" + "grep",
  "exclude-" + "rule",
  "continue-on-error",
  "|| true",
];

function trackedFiles() {
  const out = execFileSync("git", ["ls-files", "-z"], { encoding: "utf8" });
  return out.split("\0").filter(Boolean).filter((f) => !f.startsWith(".agents/") && !f.startsWith(".unlazy/") && !f.endsWith("verify-no-skipping.mjs"));
}

const offenders = [];
const xfailRe = /\bxfail\b/;
for (const f of trackedFiles()) {
  if (f.includes("node_modules/") || f.endsWith(".lock")) continue;
  let text = "";
  try { text = readFileSync(f, "utf8"); } catch { continue; }
  if (xfailRe.test(text)) offenders.push(`${f}: xfail`);
  for (const needle of bad) {
    if (text.includes(needle)) offenders.push(`${f}: ${needle}`);
  }
}

if (offenders.length) {
  console.error(offenders.join("\n"));
  process.exit(1);
}
console.log("NO_SKIPPING_OK");
