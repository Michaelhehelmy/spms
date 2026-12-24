#!/usr/bin/env bash
set +e
echo "=== ENV ALIASES ==="
grep -E 'SPMS_TENANT_HOST_ALIASES|SPMS_TENANT_BASE_DOMAIN|SPMS_TENANT_STRICT|SPMS_MODE|PAYMOB_' /etc/spms/spms.env 2>/dev/null || echo "(no env file or no matches)"
echo
echo "=== TENANT REGISTRY ==="
DB_PATH="${PM_DATA_DIR:-/var/lib/spms}/property_manager.db"
if [ -f "$DB_PATH" ]; then
  sqlite3 "$DB_PATH" "SELECT tenant_key, status, metadata_json FROM saas_tenants ORDER BY id;" 2>&1
else
  echo "DB not found at $DB_PATH"
fi
echo
echo "=== SERVICE STATUS ==="
systemctl status spms-web.service --no-pager 2>&1 | head -20
echo
echo "=== RECENT LOGS ==="
journalctl -u spms-web.service -n 80 --no-pager 2>&1
echo
echo "=== HEALTH ==="
curl -sS -m 10 http://127.0.0.1:8000/healthz 2>&1 || true
curl -sS -m 10 -o /dev/null -w "acacia.spmsos.com -> %{http_code}\n" -H 'Host: acacia.spmsos.com' http://127.0.0.1:8000/ 2>&1 || true
curl -sS -m 10 -o /dev/null -w "acaciacamp.com -> %{http_code}\n" -H 'Host: acaciacamp.com' http://127.0.0.1:8000/ 2>&1 || true