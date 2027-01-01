# Onboarding — your SPMS OS addresses

After you register at `https://spmsos.com/register` and verify your email,
your workspace is live at:

- **Public page:** `https://<your-slug>.spmsos.com`
- **Dashboard (app):** `https://<your-slug>.spmsos.com/spms`

Sign in there with the super password you chose during registration
(and save the one-time recovery codes shown right after setup).

## Adding your own domain (optional)

In the dashboard go to **Settings → Domains** and add your domain.
We register two hostnames with Cloudflare for SaaS:

- `<your-domain>` — your public site
- `spms.<your-domain>` — your dashboard

Your public site is served at `<your-domain>` as soon as the domain is
registered. The rest depends on where your domain lives:

- **Domain in our Cloudflare account:** we set everything up
  automatically — DNS records and certificates included. No DNS work for
  you; just add the domain in Settings → Domains and wait for it to go
  live (usually minutes).
- **Domain elsewhere:** point both hostnames at us in your DNS (CNAME
  records plus any verification records shown in Settings → Domains),
  then click **Verify** if needed. We check automatically and mark the
  domain verified once Cloudflare confirms it.

Until **both** hostnames verify, your slug address above keeps serving
your site normally. Once both are verified, your slug address
automatically 301-redirects to your own domain everywhere — public pages
to `<your-domain>`, dashboard pages to `spms.<your-domain>`. Remove the
domain in Settings any time and the slug address serves again.

Prefer not to touch DNS at all? If your domain is in our Cloudflare
account, our team can also add and provision it for you from the operator
console — same automatic setup, zero work on your side.
