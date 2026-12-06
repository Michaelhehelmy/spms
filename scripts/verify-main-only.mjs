#!/usr/bin/env node
// Verify only main remains; oracle.key local untracked chmod600; .unlazy not tracked.
import { execFileSync } from "node:child_process";
import { statSync, existsSync } from "node:fs";

function out(cmd, args) {
  return execFileSync(cmd, args, { encoding: "utf8" }).trim();
}

const localBranches = out("git", ["branch", "--format=%(refname:short)"]).split("\n").filter(Boolean).filter((b) => b !== "(no branch)");
const remoteBranches = out("git", ["branch", "-r", "--format=%(refname:short)"]).split("\n").filter(Boolean)
  .filter((b) => !b.includes("HEAD") && b !== "origin/HEAD");
const problems = [];
if (localBranches.length !== 1 || localBranches[0] !== "main") problems.push(`local branches: ${localBranches.join(", ")}`);
if (remoteBranches.some((b) => b !== "origin/main")) problems.push(`remote branches: ${remoteBranches.join(", ")}`);
const trackedUnlazy = out("git", ["ls-files", ".unlazy"]);
if (trackedUnlazy) problems.push(`.unlazy tracked: ${trackedUnlazy}`);
const trackedOracle = out("git", ["ls-files", "oracle.key"]);
if (trackedOracle) problems.push("oracle.key tracked");
if (!existsSync("oracle.key")) problems.push("oracle.key missing locally");
else {
  const mode = statSync("oracle.key").mode & 0o777;
  if (mode !== 0o600) problems.push(`oracle.key mode ${mode.toString(8)}`);
}
if (problems.length) { console.error(problems.join("\n")); process.exit(1); }
console.log("MAIN_ONLY_OK");
