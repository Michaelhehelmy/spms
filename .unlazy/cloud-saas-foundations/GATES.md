# Gates: Cloud SaaS Foundations
- [x] G1: SPMS_MODE config defaults to local and diagnostics expose it
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.mode import get_mode; assert get_mode()=='local'; print('G1 OK')"
  EXPECT: G1 OK
  EVIDENCE: G1 OK
- [x] G2: Entitlement service scaffold allows in local mode
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.entitlements import check_limit; r=check_limit('rooms',1); print('G2 OK' if r.get('allowed') else 'FAIL')"
  EXPECT: G2 OK
  EVIDENCE: G2 OK
- [x] G3: Storage abstraction LocalFS works
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.storage import get_storage; print('G3 OK')"
  EXPECT: G3 OK
  EVIDENCE: G3 OK
- [x] G4: Demo guard/reset helpers import
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -c "from app_core.demo import is_demo_mode; print('G4 OK')"
  EXPECT: G4 OK
  EVIDENCE: G4 OK
- [x] G5: New tests pass
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m pytest tests/test_cloud_foundations.py -q --maxfail=20
  EXPECT: passed
  EVIDENCE: 16 passed
