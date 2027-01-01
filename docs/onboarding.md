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

Point both at us in your DNS (CNAME records plus the verification TXT
records Cloudflare returns), then click **Verify**. Until **both**
hostnames verify, your slug address above keeps serving your site
normally. Once both are verified, your slug address automatically
301-redirects to your own domain everywhere — public pages to
`<your-domain>`, dashboard pages to `spms.<your-domain>`. Remove the
domain in Settings any time and the slug address serves again.
