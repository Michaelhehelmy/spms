#!/usr/bin/env python3
"""Validate SPMS/Co-Camp assistant dataset eval spec (v1.1).

Checks:
- JSON loads and matches expected top-level shape
- Optional JSON Schema validation (if jsonschema is installed)
- Controlled vocab enum compliance
- Unique case IDs; aliases resolve; critical IDs resolve
- No unknown/generic-placeholder data sources
- required_evidence present; basic action/safety consistency
- meta totals/distributions match cases
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter
from pathlib import Path


def load_json(path: Path):
    with path.open("r", encoding="utf-8") as f:
        return json.load(f)


def _schema_validate(data: dict, schema_path: Path, errors: list[str]) -> None:
    if not schema_path.exists():
        errors.append(f"schema missing: {schema_path}")
        return
    schema = load_json(schema_path)
    try:
        import jsonschema  # type: ignore
    except Exception:
        # stdlib fallback: minimal required-key checks already done below
        return
    try:
        jsonschema.Draft202012Validator(schema).validate(data)
    except Exception as e:
        errors.append(f"jsonschema: {e.message if hasattr(e, 'message') else e}")


def validate(data: dict, schema_path: Path | None = None) -> list[str]:
    errors: list[str] = []
    if not isinstance(data, dict):
        return ["root must be object"]

    required_top = ["meta", "controlled_vocab", "inventory", "app_tool_catalog", "answer_contracts", "coverage_targets", "dataset_definitions", "cases"]
    for k in required_top:
        if k not in data:
            errors.append(f"missing top-level key: {k}")
    if errors:
        return errors

    meta = data.get("meta") or {}
    vocab = data.get("controlled_vocab") or {}
    catalog = data.get("app_tool_catalog") or {}
    cases = data.get("cases") or []
    aliases = meta.get("aliases") or {}

    if schema_path is not None:
        _schema_validate(data, schema_path, errors)

    # controlled vocab sets
    domains = set(vocab.get("domains") or [])
    intents = set(vocab.get("intent_types") or [])
    modes = set(vocab.get("response_modes") or [])
    action_types = set(vocab.get("action_types") or [])
    case_categories = set(vocab.get("case_categories") or [])
    priorities = set(vocab.get("priorities") or [])

    # catalog sanity
    for k in ["read_tools", "action_tools", "assistant_endpoints"]:
        if not isinstance(catalog.get(k), list):
            errors.append(f"app_tool_catalog.{k} must be list")
    for t in catalog.get("read_tools") or []:
        for k in ["name", "description", "parameters", "how_to_use", "safety"]:
            if k not in t or t.get(k) in (None, ""):
                errors.append(f"read_tool missing {k}: {t.get('name')}")
    for t in catalog.get("action_tools") or []:
        for k in ["name", "execute_name", "description", "parameters", "prechecks", "how_to_use", "safety"]:
            if k not in t or t.get(k) in (None, ""):
                errors.append(f"action_tool missing {k}: {t.get('name')}")

    # cases
    ids = []
    for i, c in enumerate(cases):
        if not isinstance(c, dict):
            errors.append(f"case[{i}] not object")
            continue
        cid = c.get("case_id")
        if not cid:
            errors.append(f"case[{i}] missing case_id")
        else:
            ids.append(cid)
        for k in ["schema_version", "dataset", "tier", "case_category", "primary_domain", "secondary_domains", "intent_type", "response_mode", "action_type", "confirmation_required", "priority", "question", "data_sources", "required_evidence", "expected_answer_contract", "safety", "freshness", "localization"]:
            if k not in c:
                errors.append(f"{cid}: missing {k}")
        if c.get("primary_domain") and domains and c["primary_domain"] not in domains:
            errors.append(f"{cid}: unknown primary_domain {c['primary_domain']}")
        for sd in c.get("secondary_domains") or []:
            if domains and sd not in domains:
                errors.append(f"{cid}: unknown secondary_domain {sd}")
        if c.get("intent_type") and intents and c["intent_type"] not in intents:
            errors.append(f"{cid}: unknown intent_type {c['intent_type']}")
        if c.get("response_mode") and modes and c["response_mode"] not in modes:
            errors.append(f"{cid}: unknown response_mode {c['response_mode']}")
        if c.get("action_type") and action_types and c["action_type"] not in action_types:
            errors.append(f"{cid}: unknown action_type {c['action_type']}")
        if c.get("case_category") and case_categories and c["case_category"] not in case_categories:
            errors.append(f"{cid}: unknown case_category {c['case_category']}")
        if c.get("priority") and priorities and c["priority"] not in priorities:
            errors.append(f"{cid}: unknown priority {c['priority']}")
        ev = c.get("required_evidence")
        if not isinstance(ev, list) or not ev or not all(str(x).strip() for x in ev):
            errors.append(f"{cid}: required_evidence must be non-empty string list")
        ds = c.get("data_sources")
        if not isinstance(ds, list) or not ds:
            errors.append(f"{cid}: data_sources must be non-empty list")
        else:
            for s in ds:
                if "unknown" in str(s).lower():
                    errors.append(f"{cid}: generic/unknown data_source placeholder {s}")
                if not str(s).startswith(("spms.", "curated.", "external.", "user.")):
                    errors.append(f"{cid}: data_source must use canonical prefix {s}")
        # action/safety consistency
        at = c.get("action_type")
        cr = c.get("confirmation_required")
        if at in {"write_proposal", "write_execute"} and cr is not True:
            errors.append(f"{cid}: write action requires confirmation_required=true")
        if cr is True and at == "none":
            # allow only if explicitly documented as policy gate; flag
            pass
        if not isinstance(c.get("secondary_domains"), list):
            errors.append(f"{cid}: secondary_domains must be list")

    # unique ids
    dupes = [k for k, v in Counter(ids).items() if v > 1]
    if dupes:
        errors.append(f"duplicate case_ids: {dupes}")

    # duplicate question text (warning-level, reported as error only for identical tier+question+no multiturn context)
    qmap = {}
    for c in cases:
        q = str(c.get("question") or "").strip().lower()
        if not q:
            continue
        qmap.setdefault(q, []).append(c.get("case_id"))
    for q, cids in qmap.items():
        if len(cids) > 1:
            # multiturn cases can share short utterances; flag as warning in stderr via errors? keep as warning comment in output by returning warnings separately not supported; use soft error only when same tier
            tiers = [next((x.get('tier') for x in cases if x.get('case_id')==cid), None) for cid in cids]
            if len(set(tiers)) == 1 and tiers[0] != 'multiturn':
                errors.append(f"duplicate question in same tier {tiers[0]}: {cids}")

    id_set = set(ids)
    # aliases
    for k, v in (aliases or {}).items():
        canon = v.get("canonical") if isinstance(v, dict) else None
        if not canon:
            errors.append(f"alias {k} missing canonical")
        elif canon not in id_set:
            errors.append(f"alias {k} canonical missing in cases: {canon}")
        if k in id_set:
            errors.append(f"alias {k} should not also exist as case")

    # critical IDs resolve
    for cid in meta.get("critical_ids") or []:
        if cid not in id_set and cid not in aliases:
            errors.append(f"critical_id does not resolve: {cid}")

    # distributions
    if meta.get("total_cases") != len(cases):
        errors.append(f"meta.total_cases={meta.get('total_cases')} != actual {len(cases)}")
    tier_dist = dict(Counter(c.get("tier") for c in cases))
    dom_dist = dict(Counter(c.get("primary_domain") for c in cases))
    if meta.get("tier_distribution") != tier_dist:
        errors.append(f"meta.tier_distribution mismatch: {meta.get('tier_distribution')} != {tier_dist}")
    if meta.get("domain_distribution") != dom_dist:
        errors.append(f"meta.domain_distribution mismatch")

    return errors


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("path", nargs="?", default="data/datasets.json")
    ap.add_argument("--schema", default="data/datasets/schema/assistant_dataset_eval_spec_v1.schema.json")
    args = ap.parse_args()
    path = Path(args.path)
    schema = Path(args.schema)
    data = load_json(path)
    errors = validate(data, schema)
    if errors:
        print(f"INVALID: {path}", file=sys.stderr)
        for e in errors:
            print(f" - {e}", file=sys.stderr)
        return 1
    print(f"OK: {path} ({len(data.get('cases',[]))} cases)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
