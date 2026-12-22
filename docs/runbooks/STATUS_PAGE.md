# Runbook: Status Page

How the hosted service communicates availability to tenants and the public.

## What exists

- No status page hosting is set up in this repository. Recommended options:
  a static page on Cloudflare Pages/Workers (same account as the edge), or a
  hosted status service. Decide and record the URL before launch.
- The app's own health endpoints (`/health`, `/healthz`, `/readyz`) are the
  technical source; the status page is the human-facing summary.

## Suggested components

Keep it short and honest:

| Component | What it covers |
| --- | --- |
| Tenant app | `<tenant>.spmsos.com` sign-in and authenticated app |
| Public pages & booking | `<tenant>.spmsos.com/public`, `/api/public/*` |
| Registration & email | `app.spmsos.com/register`, verification/reset emails |
| Backups & data protection | Delayed/failed backups (internal, but disclose if it affects RPO) |

## States

- **Operational** - normal.
- **Degraded** - working with reduced performance or a single tenant affected.
- **Partial outage** - a component down (e.g. public pages) while the app runs.
- **Major outage** - all tenants down or data safety at risk.
- **Maintenance** - planned window announced in advance.

## Update cadence

1. On detection (or within 15 minutes of a SEV1/SEV2): "Investigating".
2. When the cause is known: "Identified" with a short, non-sensitive summary.
3. After mitigation: "Monitoring" with next update time.
4. When verified: "Resolved" + short summary; follow up with a postmortem
   when tenant impact was significant.

Never include tenant names beyond the affected one, secrets, stack traces, or
speculation in public updates.

## Who updates it

- The incident commander (or on-call if none declared) owns the status page
  during an incident.
- The launch owner maintains history and component definitions afterwards.
- Keep a log of updates in the incident document for the postmortem.

## Templates

```text
[Investigating] We are investigating reports of <symptom> affecting <component>.
Updates at <time>.

[Identified] <Component> is unavailable due to <non-sensitive cause>. We are
applying a fix; tenants may see <symptom>. Next update: <time>.

[Monitoring] A fix has been applied and <component> is recovering. We are
monitoring for 30 minutes. Next update: <time>.

[Resolved] <Component> is operating normally. Total impact: <duration>.
```

## Before launch

- [ ] Pick and create the status page (URL recorded in README/launch notes).
- [ ] Define who can post and how (credentials in the team vault).
- [ ] Rehearse one update during the pilot.
