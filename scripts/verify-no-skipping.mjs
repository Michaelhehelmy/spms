#!/usr/bin/env node
// Verify no test skipping, coverage skipping, suppression shortcuts, or continue-on-error.
//
// Policy (P7): two patterns are intentional and allowed:
// - `pytest.importorskip(...)` for optional dependencies (e.g. the e2e suite
//   without Playwright). It must name the missing module, not swallow arbitrary errors.
// - `# pragma: no cover` only on non-executable guards and only with a stated
//   reason after a dash (e.g. `# pragma: no cover - Windows only`).
import { readFileSync } from "node:fs";
import { execFileSync } from "node:child_process";

const bad = [
  "pragma no cover",
  "pytest.skip",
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

const pragmaRe = /#\s*pragma:\s*no cover\b/;
const pragmaWithReasonRe = /#\s*pragma:\s*no cover\s*[-:]\s*\S/;

function trackedFiles() {
  const out = execFileSync("git", ["ls-files", "-z"], { encoding: "utf8" });
  return out.split("\0").filter(Boolean).filter((f) => !f.startsWith(".agents/") && !f.startsWith(".unlazy/") && !f.endsWith("verify-no-skipping.mjs"));
}

const offenders = [];
const xfailRe = /\bxfail\b/;
for (const f of trackedFiles()) {
  // Documentation may quote the patterns this script forbids; only code/config is checked.
  if (f.includes("node_modules/") || f.endsWith(".lock") || f.endsWith(".md")) continue;
  let text = "";
  try { text = readFileSync(f, "utf8"); } catch { continue; }
  if (xfailRe.test(text)) offenders.push(`${f}: xfail`);
  for (const needle of bad) {
    if (text.includes(needle)) offenders.push(`${f}: ${needle}`);
  }
  if (f.endsWith(".py")) {
    text.split("\n").forEach((line, i) => {
      if (pragmaRe.test(line) && !pragmaWithReasonRe.test(line)) {
        offenders.push(`${f}:${i + 1}: pragma no cover without a stated reason`);
      }
    });
  }
}

if (offenders.length) {
  console.error(offenders.join("\n"));
  process.exit(1);
}
console.log("NO_SKIPPING_OK");
