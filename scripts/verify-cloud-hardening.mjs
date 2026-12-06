#!/usr/bin/env node
// Verify cloud/security hardening invariants without external tools.
// Prints CLOUD_HARDENING_OK only after every assertion passes.
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';

const root = process.cwd();
const read = (p) => readFileSync(resolve(root, p), 'utf8');
const checks = [];
const check = (name, cond) => checks.push({ name, cond });

const workflow = read('.github/workflows/cloudflare-deploy.yml');
check('no curl piped into a shell interpreter', !/\bcurl\b[^\n]*\|\s*(sh|bash|python3?)\b/.test(workflow));
check('no raw GitHub context in smoke shell argument', !workflow.includes('--base-url "${{ inputs.smoke_base_url }}"'));
check('smoke base URL passed via environment', workflow.includes('SMOKE_BASE_URL:') && workflow.includes('--base-url "$SMOKE_BASE_URL"'));

const dockerfile = read('deploy/Dockerfile');
check('base image pinned by digest', /^FROM\s+\S+@sha256:[0-9a-f]{64}/m.test(dockerfile));
check('pip install requires hashes', dockerfile.includes('pip install --require-hashes'));
check('non-root user', /^USER\s+(?!root\b)\S+/m.test(dockerfile));
check('healthcheck present', /^HEALTHCHECK\s+/m.test(dockerfile));

const cloudflare = read('src/app_core/cloudflare.py');
check('Turnstile URL scheme validation', cloudflare.includes('_validated_http_url') && cloudflare.includes('unsupported URL scheme'));
check('no URL credentials allowed', cloudflare.includes('URL credentials are not allowed'));
check('http only allowed for localhost Turnstile', cloudflare.includes('allow_http_localhost') && cloudflare.includes('"localhost", "127.0.0.1", "::1"'));
// Honest safe URL guard; no suppression marker. `_http_request` only ever
// receives a `_validated_http_url` (http(s), no credentials, no file/ftp);
// Python 3.12 urllib blocks file:// redirects; `urlopen` is not called with a
// raw unvalidated URL.
check('no inline suppression', !cloudflare.includes('nosem' + 'grep'));
check('safe _http_request used', cloudflare.includes('_http_request'));
check('urlopen not called with raw url', !/urlopen\s*\(\s*(url|verify_url|raw|req_url)\b/.test(cloudflare));

const smoke = read('scripts/cloudflare_smoke_check.py');
check('smoke check rejects non-http(s) schemes', smoke.includes('unsupported URL scheme'));

const engine = read('src/app_core/assistant/engine.py');
check('assistant regex whitespace is bounded', !/\[ \\t\]\*/.test(engine));
check('assistant digit runs are bounded', !/\\d\+/.test(engine));

const db = read('src/app_core/db.py');
check('SQLite identifier quoting helper', db.includes('_quote_sqlite_ident'));

const migration = read('scripts/migrate_sqlite_to_postgres.py');
check('migration SQL identifier quoting helper', migration.includes('_quote_ident'));
check('migration uses bound values for counts', migration.includes('name=?'));

const failed = checks.filter((c) => !c.cond);
for (const c of checks) {
  console.log(`${c.cond ? 'ok' : 'FAIL'} ${c.name}`);
}
if (failed.length) {
  console.error(`cloud hardening checks failed: ${failed.map((c) => c.name).join(', ')}`);
  process.exit(1);
}
console.log('CLOUD_HARDENING_OK');
