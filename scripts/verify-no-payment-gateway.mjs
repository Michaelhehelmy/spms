#!/usr/bin/env node
import { readFileSync, existsSync } from 'node:fs';
import { execSync } from 'node:child_process';

const banned = /stripe|paypal|braintree|authorize\.net|adyen|klarna|checkout\.com|square(?:up)?\.com|SPMS_BILLING_ADAPTER|SPMS_STRIPE_|app_core\.billing|api\/billing\/webhook|saas_billing_events/i;
// Paymob is an optional, env-gated integration (not old Stripe scaffolding).
const paymobAllowed = /paymob|PAYMOB_/i;
const files = execSync('git ls-files', { encoding: 'utf8' }).split(/\r?\n/).filter(Boolean);
const scan = files.filter((f) => (/^(src|ui|scripts|tests|deploy|docs|\.github)\//.test(f) || f === '.env.cloud.example') && !f.includes('__pycache__') && f !== 'scripts/verify-no-payment-gateway.mjs');
const hits = [];
for (const f of scan) {
  let text = '';
  try { text = readFileSync(f, 'utf8'); } catch { continue; }
  // Allow docs/tests stating absence, Paymob-specific references, not implementations.
  if (banned.test(text) && !paymobAllowed.test(text) && !(/no (stripe|external payment|payment gateway)|not in tables|scaffolding removed|STRIPE.*removed|STRIPE.*not/i.test(text))) {
    hits.push(f);
  }
}
if (existsSync('src/app_core/billing.py')) hits.push('src/app_core/billing.py');
if (hits.length) { console.error('payment gateway remnants:', [...new Set(hits)].join(', ')); process.exit(1); }
// Manual payments remain.
const services = readFileSync('src/app_core/services/_monolith.py', 'utf8');
if (!/def record_payment\(/.test(services)) { console.error('manual record_payment missing'); process.exit(1); }
console.log('NO_PAYMENT_GATEWAY_OK');
