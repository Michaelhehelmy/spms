# Custom domain DNS instructions (Cloudflare for SaaS)

Tenants (or operators) can serve a camp on their own domain (e.g.
`booking.example.com`) using Cloudflare for SaaS custom hostnames on the
`spmsos.com` zone.

## Operator setup (once per zone)

1. In the `spmsos.com` zone, create a proxied fallback origin record, e.g.
   `fallback.spmsos.com` CNAME → `<tunnel-id>.cfargotunnel.com`.
2. Designate it as the Custom Hostnames fallback origin (SSL/TLS → Custom
   Hostnames).
3. Set `CLOUDFLARE_API_TOKEN` and `CLOUDFLARE_ZONE_ID` (spmsos zone) in the
   app environment so the in-app lifecycle helpers can call the API.

## Tenant-facing DNS steps

1. In the app, open **Settings → Custom domains** and register the desired
   hostname (e.g. `booking.example.com`).
2. The app calls the Cloudflare for SaaS API, which returns an ownership
   verification record. Add the DNS records Cloudflare requires:
   - A CNAME from the tenant hostname to the fallback origin:
     `booking.example.com` → `fallback.spmsos.com`
   - The verification TXT record returned by Cloudflare
     (`_cf-custom-hostname.<domain>` → provided token), or the HTTP
     challenge token if HTTP validation is used.
3. Click **Verify** in the app (or wait for automatic validation). Cloudflare
   will issue the TLS certificate once DNS is correct.
4. Poll **Get status** / refresh the page until the status is `active`.
5. The app stores the hostname in `tenant_aliases`, so routing resolves the
   tenant from the Host header automatically.

## Removing a domain

Use **Settings → Custom domains → Remove**. This revokes the certificate in
Cloudflare and deletes the local alias row.

## Troubleshooting

- Status stuck on `pending`: confirm the CNAME and TXT records are in place
  and proxied/not proxied as Cloudflare requires; then trigger **Verify**
  again.
- `moved` status: the hostname was moved to another account; it is deleted
  after 7 days.
- Unknown custom host returns 404 from the app until the alias row exists and
  the tenant is provisioned.
EOF