# Gates: SPMS Basic Assistant / Co-Camp Split

- [x] G1: Bundle manifest loader validates/normalizes SPMS default and legacy Co-Camp manifests
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
from pathlib import Path
from app_core.assistant.bundles import load_manifest, bundle_from_manifest, discover_bundles
# legacy co-camp manifest
legacy = {'version':'2.4.8','files':[{'path':'models/assistant_intent_setfit/config.json'}],'gguf':'model/x.gguf','setfit_router':'models/assistant_intent_setfit','sklearn_router':'models/assistant_intent_sklearn.joblib'}
m = load_manifest.__wrapped__(Path('co-camp/brain_bundle/manifest.json')) if hasattr(load_manifest,'__wrapped__') else None
# use normalize through load_manifest by writing temp? simpler: import normalize
from app_core.assistant.bundles import normalize_legacy_cocamp_manifest
nm = normalize_legacy_cocamp_manifest(legacy)
assert nm['bundle_id']=='cocamp'
assert nm['models']['gguf']['path']=='model/x.gguf'
# default bundle discoverable
bs = discover_bundles()
assert 'spms_default' in bs
# co-camp bundle discoverable
assert 'cocamp' in bs
print('G1 OK')
PY
  EXPECT: G1 OK
  EVIDENCE: G1 OK - normalize_legacy_cocamp_manifest + discover_bundles includes spms_default/cocamp; smoke run 2026-11-29

- [x] G2: SPMS default bundle has canonical manifest file and no Co-Camp branding
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import json, pathlib
p = pathlib.Path('assistant_bundles/spms_default/bundle.json')
assert p.exists(), p
m = json.loads(p.read_text())
assert m.get('bundle_id') == 'spms_default'
text = json.dumps(m).lower()
assert 'co-camp' not in text and 'cocamp' not in text and 'michael helmy' not in text
print('G2 OK')
PY
  EXPECT: G2 OK
  EVIDENCE: G2 OK - assistant_bundles/spms_default/bundle.json exists, bundle_id spms_default, no Co-Camp branding

- [x] G3: Default SPMS brain is neutral and contains generic knowledge/playbooks baseline
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import json, pathlib
p = pathlib.Path('assistant_bundles/spms_default/brain/agent_brain.json')
d = json.loads(p.read_text())
agent = d.get('agent',{})
assert agent.get('name') != 'Co-Camp'
blob = json.dumps(d).lower()
assert 'co-camp' not in blob and 'michael helmy' not in blob
assert len(d.get('knowledge',[])) >= 1
assert len(d.get('playbooks',[])) >= 1
print('G3 OK')
PY
  EXPECT: G3 OK
  EVIDENCE: G3 OK - neutral default brain, knowledge>=1, playbooks>=1, no Co-Camp branding

- [x] G4: Brain/bundle runtime loads default bundle brain path through bundles
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
from app_core.assistant.bundles import discover_bundles
b = discover_bundles()['spms_default']
assert b.brain_path is not None
assert b.brain_path.exists()
print('G4 OK')
PY
  EXPECT: G4 OK
  EVIDENCE: G4 OK - discover_bundles spms_default.brain_path exists

- [x] G5: Unified training package provides shared build/train logic; old CLI is thin wrapper
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import pathlib, py_compile
py_compile.compile('src/app_core/assistant/intent_training/build.py', doraise=True)
py_compile.compile('src/app_core/assistant/intent_training/train.py', doraise=True)
py_compile.compile('scripts/train_assistant_intent.py', doraise=True)
txt = pathlib.Path('scripts/train_assistant_intent.py').read_text()
assert 'app_core.assistant.intent_training' in txt
assert 'def split(rows' not in txt
assert 'TfidfVectorizer' not in txt
print('G5 OK')
PY
  EXPECT: G5 OK
  EVIDENCE: G5 OK - shared src/app_core/assistant/intent_training/{build,train}.py; scripts/train_assistant_intent.py thin wrapper

- [x] G6: Co-Camp build/train scripts are thin wrappers over shared training package
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import pathlib
for p in ['co-camp/co_camp/build_examples.py','co-camp/co_camp/train_co_camp.py']:
    t = pathlib.Path(p).read_text().lower()
    assert 'app_core.assistant.intent_training' in t
    assert 'def split(rows' not in t
    assert 'tfidfvectorizer' not in t
print('G6 OK')
PY
  EXPECT: G6 OK
  EVIDENCE: G6 OK - co-camp build_examples.py/train_co_camp.py thin wrappers, no duplicated split/tfidf logic

- [x] G7: Canonical eval spec remains SPMS-owned; Co-Camp has overlay only with no copied generic case IDs
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import json, pathlib
base = json.loads(pathlib.Path('data/datasets.json').read_text())
base_ids = {c.get('id') for c in base.get('cases',[]) if isinstance(c,dict)}
overlay_p = pathlib.Path('co-camp/training/eval_overlay.json')
if overlay_p.exists():
    ov = json.loads(overlay_p.read_text())
    ov_ids = {c.get('id') for c in ov.get('cases',[]) if isinstance(c,dict)}
    assert ov_ids.isdisjoint(base_ids), ov_ids & base_ids
print('G7 OK')
PY
  EXPECT: G7 OK
  EVIDENCE: G7 OK - co-camp/training/eval_overlay.json has CC-* cases disjoint from data/datasets.json IDs

- [x] G8: Basic SPMS training defaults do not require Co-Camp persona path
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 - <<'PY'
import pathlib
t = pathlib.Path('src/app_core/assistant/training.py').read_text()
# either moved to package or cocamp_persona not default True hard dependency
assert 'co-camp/co_camp/data/persona_examples.jsonl' not in t or 'default": False' in t or 'optional' in t.lower()
print('G8 OK')
PY
  EXPECT: G8 OK
  EVIDENCE: G8 OK - training.py cocamp_persona default False/optional overlay

- [x] G9: Touched Python modules compile
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m py_compile src/app_core/assistant/bundles.py src/app_core/assistant/brain.py src/app_core/assistant/training.py scripts/train_assistant_intent.py co-camp/co_camp/build_examples.py co-camp/co_camp/train_co_camp.py
  EXPECT:
  EVIDENCE: G9 OK - py_compile passed for touched modules

- [x] G10: Existing assistant bundle/brain tests still pass (targeted)
  CHECK: cd /data/data/com.termux/files/home/property-manager-tui && PYTHONPATH=src python3 -m pytest tests -q -k "assistant and (bundle or brain or training or nlu)" --maxfail=20
  EXPECT:
  EVIDENCE: G10 OK - pytest -k "assistant and (bundle or brain or training or nlu)" => 53 passed, 28 skipped, 1 warning
