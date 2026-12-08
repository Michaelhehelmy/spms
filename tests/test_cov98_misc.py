from __future__ import annotations

import pytest

from app_core import services
from app_core.assistant.workflow_engine import WorkflowEngine, WorkflowState
from app_core.services import read_models
from app_core.signature_compat import accepts_keyword, has_keyword_parameter, has_var_keyword, inspect_parameters


def test_signature_compat_inspectable_failure():
    with pytest.raises(TypeError): inspect_parameters(None)  # type: ignore
    def f(a, *, b=1): pass
    assert has_keyword_parameter(f, "a") and has_keyword_parameter(f, "b")
    assert not has_keyword_parameter(f, "c")
    assert not has_var_keyword(f)
    def kw(**kw): pass
    assert has_var_keyword(kw) and accepts_keyword(kw, "x")


def test_workflow_no_gate_and_terminal():
    eng = WorkflowEngine()
    st = WorkflowState(skill_id="s", current_state="x")
    assert eng._evaluate_gate(None, st, {}) == (True, "ok")
    brain = {"skills": [{"id": "s", "states": {"done": {"terminal": True}}, }]}
    st = WorkflowState(skill_id="s", current_state="done"); out = eng.advance(brain, st, event="x")
    assert out.status == "completed" and out.history[-1]["event"] == "complete"


def test_trace_barcode_requires_code():
    with pytest.raises(ValueError): read_models.trace_barcode(" ")


def test_trace_barcode_real(clean_db, monkeypatch):
    monkeypatch.setattr(services, "resolve_barcode", lambda code: {"type": "item", "code": code})
    assert read_models.trace_barcode(" x ")["code"] == "x"

def test_form_wrapper_whitespace_rejection():
    from ui.web.routes.accounting import _form_float, _form_optional_float
    from ui.web.routes.reservations import _form_float as res_form_float, _form_int as res_form_int
    with pytest.raises(ValueError): _form_float({"x": " "}, "x")
    with pytest.raises(ValueError): _form_optional_float({"x": " "}, "x")
    with pytest.raises(ValueError): res_form_float({"x": " "}, "x")
    with pytest.raises(ValueError): res_form_int({"x": " "}, "x")
