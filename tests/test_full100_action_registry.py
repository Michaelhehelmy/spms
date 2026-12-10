from __future__ import annotations

import math
from dataclasses import replace
from typing import Any

import pytest

from app_core import action_registry as ar


def test_resolve_callable_all_paths() -> None:
    def fn() -> None:
        return None

    assert ar.resolve_callable(None) is None
    assert ar.resolve_callable(fn) is fn
    assert ar.resolve_callable("app_core.action_registry:resolve_callable") is ar.resolve_callable
    assert ar.resolve_callable("app_core.action_registry:no_such_attr") is None
    assert ar.resolve_callable("app_core.action_registry") is None
    assert ar.resolve_callable(":resolve_callable") is None
    assert ar.resolve_callable("app_core.action_registry:") is None
    assert ar.resolve_callable("") is None


def test_scalar_accessors_and_workflow_helpers() -> None:
    assert ar.executor_keys() == [s.execute_type for s in ar.CANONICAL_WRITES.values() if s.execute_type]
    assert ar.workflow_phase("") == ""
    assert ar.workflow_phase("nothing") == ""
    assert ar.workflow_phase("propose_x") == "propose"
    assert ar.workflow_phase("preview_x") == "preview"
    assert ar.workflow_phase("execute_x") == "execute"
    assert ar.normalize_aliases("no_such_action", "x") == ()
    assert ar.normalize_aliases("add_pos_item", "reservation_id") == ()
    assert ar.input_default("no_such_action", "x", default=3) == 3
    assert ar.input_default("add_pos_item", "reservation_id", default=3) == 3
    assert ar.input_default("complete_walkin_sale", "payment_type", default="x") == "Payment"


def test_float_checked_supported_and_unsupported_sources() -> None:
    assert ar._float_checked("1.5") == 1.5
    assert ar._float_checked(2) == 2.0
    assert ar._float_checked(2.5) == 2.5
    with pytest.raises(TypeError, match="Unsupported float conversion source: object"):
        ar._float_checked(object())
    with pytest.raises(ValueError):
        ar._float_checked("not-a-number")


def test_is_integer_input_full_matrix() -> None:
    assert ar._is_integer_input(True) is False
    assert ar._is_integer_input(False) is False
    assert ar._is_integer_input(1) is True
    assert ar._is_integer_input(10**100) is True
    assert ar._is_integer_input(1.0) is True
    assert ar._is_integer_input(1.5) is False
    assert ar._is_integer_input(float("nan")) is False
    assert ar._is_integer_input(float("inf")) is False
    assert ar._is_integer_input("1") is True
    assert ar._is_integer_input(" +1 ") is True
    assert ar._is_integer_input("-1") is True
    assert ar._is_integer_input("1.0") is False
    assert ar._is_integer_input("abc") is False
    assert ar._is_integer_input("") is False
    assert ar._is_integer_input("+") is False
    assert ar._is_integer_input("-") is False
    assert ar._is_integer_input(None) is False
    assert ar._is_integer_input(object()) is False

    class ExplodingFloat(float):
        def is_integer(self) -> bool:  # type: ignore[override]
            raise ValueError("boom")

    class OverflowFloat(float):
        def is_integer(self) -> bool:  # type: ignore[override]
            raise OverflowError("boom")

    assert ar._is_integer_input(ExplodingFloat(1.0)) is False
    assert ar._is_integer_input(OverflowFloat(1.0)) is False


def test_input_applies_restriction_matrix() -> None:
    inp = ar.ActionInputSpec(name="x", applies_to=())
    assert ar._input_applies(inp, "", "applies_to") is True
    assert ar._input_applies(inp, "x", "applies_to") is True

    restricted_none = ar.ActionInputSpec(name="x", applies_to=None)  # type: ignore[arg-type]
    assert ar._input_applies(restricted_none, "x", "applies_to") is True

    restricted = ar.ActionInputSpec(name="x", applies_to=("x",))
    assert ar._input_applies(restricted, "x", "applies_to") is True
    assert ar._input_applies(restricted, "propose_x", "applies_to") is True
    assert ar._input_applies(restricted, "", "applies_to") is True
    assert ar._input_applies(restricted, "x", "applies_to") is True

    phase_restricted = ar.ActionInputSpec(name="x", applies_to=("propose",))
    assert ar._input_applies(phase_restricted, "propose_x", "applies_to") is True
    assert ar._input_applies(phase_restricted, "preview_x", "applies_to") is False

    canonical_restricted = ar.ActionInputSpec(name="x", applies_to=("x",))
    assert ar._input_applies(canonical_restricted, "propose_x", "applies_to") is True

    at_restricted = ar.ActionInputSpec(name="x", applies_to=("propose_x",))
    assert ar._input_applies(at_restricted, "propose_x", "applies_to") is True
    assert ar._input_applies(at_restricted, "preview_x", "applies_to") is False


def test_json_schema_emits_all_validation_passthrough_keys() -> None:
    inp = ar.ActionInputSpec(
        name="x",
        schema_type="number",
        description="number x",
        has_default=True,
        default=1,
        validation={
            "minimum": 1,
            "maximum": 10,
            "exclusive_minimum": 2,
            "exclusiveMinimum": 3,
            "minLength": 4,
            "maxLength": 5,
            "minItems": 6,
            "maxItems": 7,
            "enum": [1, 2],
            "pattern": "^x$",
            "format": "email",
            "custom": "keep-me",
        },
        aliases=("y",),
        command_key="cmd_x",
        resolved_fallbacks=("a.b",),
        applies_to=("execute_x",),
    )
    schema = ar._json_schema_for_input(inp)
    assert schema["type"] == "number"
    assert schema["description"] == "number x"
    assert schema["default"] == 1
    assert schema["x-validation"]["custom"] == "keep-me"
    assert schema["minimum"] == 1
    assert schema["maximum"] == 10
    assert schema["exclusiveMinimum"] == 3
    assert schema["minLength"] == 4
    assert schema["maxLength"] == 5
    assert schema["minItems"] == 6
    assert schema["maxItems"] == 7
    assert schema["enum"] == [1, 2]
    assert schema["pattern"] == "^x$"
    assert schema["format"] == "email"
    assert schema["x-aliases"] == ["y"]
    assert schema["x-command-key"] == "cmd_x"
    assert schema["x-resolved-fallbacks"] == ["a.b"]
    assert schema["x-applies-to"] == ["execute_x"]


def test_assistant_schema_unknown_and_workflow_resolution(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ar.assistant_schema("no_such_action") is None
    assert ar.assistant_schema("") is None
    assert ar._workflow_for_phase("no_such_action", "preview") == ""

    spec = ar.UnifiedActionSpec(
        name="x",
        preview_type="preview_x",
        proposal_type="propose_x",
        execute_type="execute_x",
    )
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": spec})
    assert ar._workflow_for_phase("x", "preview") == "preview_x"
    assert ar._workflow_for_phase("x", "execute") == "execute_x"
    assert ar._workflow_for_phase("x", "propose") == "propose_x"
    assert ar._workflow_for_phase("x", "nonsense") == ""
    assert ar._workflow_for_phase("preview_x", "preview") == "preview_x"
    assert ar.proposal_schema("x") == ar.assistant_schema("propose_x")
    assert ar.proposal_schema("x") is not None
    assert ar.proposal_schema("no_such_action") is None


def test_proposal_schema_real_action() -> None:
    for name, spec in ar.CANONICAL_WRITES.items():
        if spec.proposal_type:
            schema = ar.proposal_schema(name)
            assert schema is not None
            assert schema["type"] == "object"
            assert ar.proposal_schema(spec.proposal_type) == schema
            return
    pytest.fail("no canonical write with proposal_type")


def test_schema_iterators_skip_missing_workflows_and_render_valid(monkeypatch: pytest.MonkeyPatch) -> None:
    empty = ar.UnifiedActionSpec(name="empty")
    preview = ar.UnifiedActionSpec(name="p", preview_type="preview_p")
    execution = ar.UnifiedActionSpec(name="e", execute_type="execute_e")
    proposal = ar.UnifiedActionSpec(name="pr", proposal_type="propose_pr")
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"empty": empty, "p": preview, "e": execution, "pr": proposal})

    previews = ar.preview_schemas()
    assert "preview_p" in previews
    assert len(previews) == 1

    executions = ar.execution_schemas()
    assert "execute_e" in executions
    assert len(executions) == 1

    proposals = ar.proposal_schemas()
    assert "propose_pr" in proposals
    assert len(proposals) == 1


def test_resolve_resolved_path_and_pick_input() -> None:
    assert ar.resolve_resolved_path(None, "a.b") is None
    assert ar.resolve_resolved_path({"a": 1}, "") is None
    assert ar.resolve_resolved_path({"a": 1}, "a.b") is None
    assert ar.resolve_resolved_path({"a": {"b": 1}}, "a.b") == 1
    assert ar.resolve_resolved_path({"a": {"b": 1}}, "a.b.c") is None
    assert ar.resolve_resolved_path({"a": {"b": 1}}, "a.") is None
    assert ar.resolve_resolved_path({"a": {"b": 1}}, "a.b") == 1

    assert ar.pick_input(None, "x", "x", default=4) == 4
    assert ar.pick_input([], "x", "x", default=4) == 4  # type: ignore[arg-type]
    assert ar.pick_input({}, "x", "x", default=4) == 4
    assert ar.pick_input({"x": None}, "x", "x", default=4) == 4
    assert ar.pick_input({"x": 0}, "x", "x", default=4) == 0
    assert ar.pick_input({"x": ""}, "x", "x", default=4) == ""


def make_validation_spec(inp: ar.ActionInputSpec) -> ar.UnifiedActionSpec:
    return ar.UnifiedActionSpec(name="x", inputs=(inp,))


def run_validation(monkeypatch: pytest.MonkeyPatch, inp: ar.ActionInputSpec, value: Any, action_type: str = "x") -> list[str]:
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": make_validation_spec(inp)})
    raw = {} if value is None else {"x": value}
    return ar.validate_action_inputs(action_type, raw)


def test_validate_action_inputs_empty_and_applicability(monkeypatch: pytest.MonkeyPatch) -> None:
    assert ar.validate_action_inputs("no_such_action", {}) == []
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": ar.UnifiedActionSpec(name="x")})
    assert ar.validate_action_inputs("x", {"x": 1}) == []
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": make_validation_spec(ar.ActionInputSpec(name="x"))})
    assert ar.validate_action_inputs("x", None) == []
    assert ar.validate_action_inputs("x", []) == []  # type: ignore[arg-type]


def test_validate_action_inputs_skip_not_applicable(monkeypatch: pytest.MonkeyPatch) -> None:
    inp = ar.ActionInputSpec(name="x", required=True, applies_to=("other",))
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": make_validation_spec(inp)})
    assert ar.validate_action_inputs("propose_x", {"x": "bad"}) == []


def test_validate_action_inputs_required_and_present_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    required = ar.ActionInputSpec(name="x", required=True)
    assert run_validation(monkeypatch, required, None) == ["x is required"]
    assert run_validation(monkeypatch, required, "") == ["x is required"]
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": make_validation_spec(required)})
    assert ar.validate_action_inputs("x", {"x": None}) == ["x is required"]
    assert run_validation(monkeypatch, required, "   ") == []  # unrestricted type: whitespace is present
    required_string = ar.ActionInputSpec(name="x", required=True, schema_type="string")
    assert run_validation(monkeypatch, required_string, "   ") == ["x is required"]
    optional = ar.ActionInputSpec(name="x")
    assert run_validation(monkeypatch, optional, None) == []
    assert run_validation(monkeypatch, optional, "") == []
    assert run_validation(monkeypatch, optional, "   ") == []


def test_validate_action_inputs_string(monkeypatch: pytest.MonkeyPatch) -> None:
    inp = ar.ActionInputSpec(name="x", schema_type="string")
    assert run_validation(monkeypatch, inp, "ok") == []
    assert run_validation(monkeypatch, inp, "") == []
    assert run_validation(monkeypatch, inp, 1) == ["x must be a string"]
    assert run_validation(monkeypatch, inp, True) == ["x must be a string"]
    assert run_validation(monkeypatch, inp, []) == ["x must be a string"]
    assert run_validation(monkeypatch, replace(inp, required=True), "   ") == ["x is required"]

    non_empty = ar.ActionInputSpec(name="x", schema_type="string", validation={"non_empty": True})
    assert run_validation(monkeypatch, non_empty, "x") == []
    assert run_validation(monkeypatch, non_empty, "   ") == []
    assert run_validation(monkeypatch, replace(non_empty, required=True), "   ") == ["x is required"]

    loose_non_empty = ar.ActionInputSpec(name="x", schema_type="", validation={"non_empty": True})
    assert run_validation(monkeypatch, loose_non_empty, "   ") == ["x is required"]


def test_validate_action_inputs_boolean_array_object(monkeypatch: pytest.MonkeyPatch) -> None:
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="boolean"), True) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="boolean"), 1) == ["x must be a boolean"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="boolean"), "true") == ["x must be a boolean"]

    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array"), [1]) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array"), (1,)) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array"), []) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array"), "x") == ["x must be an array"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array"), {}) == ["x must be an array"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array", validation={"non_empty": True}), []) == ["x is required"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="array", validation={"non_empty": True}), [1]) == []

    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="object"), {"a": 1}) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="object"), {}) == []
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="object"), []) == ["x must be an object"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="object", validation={"non_empty": True}), {}) == ["x is required"]
    assert run_validation(monkeypatch, ar.ActionInputSpec(name="x", schema_type="object", validation={"non_empty": True}), {"a": 1}) == []


def test_validate_action_inputs_integer_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    inp = ar.ActionInputSpec(name="x", schema_type="integer")
    for value in (0, 1, -1, "1", "-1", "+1", 1.0, " 1 "):
        assert run_validation(monkeypatch, inp, value) == [], value
    for value in (True, False, 1.5, "1.5", "abc", [], {}):
        assert run_validation(monkeypatch, inp, value) == ["x must be an integer"], value
    assert run_validation(monkeypatch, inp, 10**1000) == ["x must be finite"]
    # `_is_integer_input` accepts Unicode digits, but float() cannot convert this one;
    # conversion failure leaves numeric unset without appending a second error.
    assert run_validation(monkeypatch, inp, "²") == []

    assert run_validation(monkeypatch, replace(inp, validation={"minimum": 1}), 1) == []
    assert run_validation(monkeypatch, replace(inp, validation={"minimum": 1}), 0) == ["x must be >= 1"]
    assert run_validation(monkeypatch, replace(inp, validation={"exclusive_minimum": 1}), 1) == ["x must be > 1"]
    assert run_validation(monkeypatch, replace(inp, validation={"exclusive_minimum": 1}), 2) == []
    assert run_validation(monkeypatch, replace(inp, validation={"maximum": 1}), 1) == []
    assert run_validation(monkeypatch, replace(inp, validation={"maximum": 1}), 2) == ["x must be <= 1"]
    assert run_validation(monkeypatch, replace(inp, validation={"minimum": 1, "maximum": 3}), 2) == []


def test_validate_action_inputs_number_matrix(monkeypatch: pytest.MonkeyPatch) -> None:
    inp = ar.ActionInputSpec(name="x", schema_type="number")
    for value in (0, 1, -1, 1.5, "1.5", "-1", "+1", 1.0, " 1 "):
        assert run_validation(monkeypatch, inp, value) == [], value
    assert run_validation(monkeypatch, inp, True) == ["x must be numeric"]
    assert run_validation(monkeypatch, inp, False) == ["x must be numeric"]
    assert run_validation(monkeypatch, inp, "abc") == ["x must be numeric"]
    assert run_validation(monkeypatch, inp, object()) == ["x must be numeric"]
    assert run_validation(monkeypatch, inp, 10**1000) == ["x must be finite"]
    assert run_validation(monkeypatch, inp, "nan") == ["x must be finite"]
    assert run_validation(monkeypatch, inp, "inf") == ["x must be finite"]
    assert run_validation(monkeypatch, inp, "-inf") == ["x must be finite"]
    assert run_validation(monkeypatch, inp, float("nan")) == ["x must be finite"]
    assert run_validation(monkeypatch, inp, float("inf")) == ["x must be finite"]
    assert run_validation(monkeypatch, inp, float("-inf")) == ["x must be finite"]

    assert run_validation(monkeypatch, replace(inp, validation={"minimum": 1}), 1) == []
    assert run_validation(monkeypatch, replace(inp, validation={"minimum": 1}), 0.5) == ["x must be >= 1"]
    assert run_validation(monkeypatch, replace(inp, validation={"exclusive_minimum": 1}), 1) == ["x must be > 1"]
    assert run_validation(monkeypatch, replace(inp, validation={"exclusive_minimum": 1}), 1.5) == []
    assert run_validation(monkeypatch, replace(inp, validation={"maximum": 1}), 1) == []
    assert run_validation(monkeypatch, replace(inp, validation={"maximum": 1}), 1.5) == ["x must be <= 1"]


def test_validate_action_inputs_aliases_conflicts_and_types(monkeypatch: pytest.MonkeyPatch) -> None:
    inp = ar.ActionInputSpec(name="x", schema_type="integer", aliases=("y",), command_key="cmd_x")
    monkeypatch.setattr(ar, "CANONICAL_WRITES", {"x": make_validation_spec(inp)})
    assert ar.validate_action_inputs("x", {"y": 1}) == []
    assert ar.validate_action_inputs("x", {"cmd_x": 1}) == []
    assert ar.validate_action_inputs("x", {"x": 1, "y": 2}) == []
    assert ar.validate_action_inputs("x", {"x": None, "y": 2}) == []
    assert ar.validate_action_inputs("x", {"x": 1, "y": "bad"}) == []
    assert ar.validate_action_inputs("x", {"y": "bad"}) == ["x must be an integer"]
    assert ar.validate_action_inputs("x", {"x": "bad", "y": 1}) == ["x must be an integer"]
    assert ar.validate_action_inputs("x", {"x": None, "y": "bad"}) == ["x must be an integer"]


def test_registry_where_has_names(monkeypatch: pytest.MonkeyPatch) -> None:
    # The registry class is generated; exercise filters on real + synthetic specs.
    registry_cls = type(ar.UNIFIED)
    items = [
        ar.UnifiedActionSpec(name="a", kind="command", read_only=True, mcp_exposed=True),
        ar.UnifiedActionSpec(name="b", kind="read_tool", read_only=False, mcp_exposed=False),
        ar.UnifiedActionSpec(name="c", kind="mcp_action", read_only=True, mcp_exposed=False),
    ]
    reg = registry_cls()
    monkeypatch.setattr(reg, "_specs", {i.name: i for i in items}, raising=False)
    assert reg.has(" a ") is True
    assert reg.has("") is False
    assert reg.has(None) is False  # type: ignore[arg-type]
    assert reg.has("missing") is False
    assert reg.names() == ["a", "b", "c"]
    assert [s.name for s in reg.where()] == ["a", "b", "c"]
    assert [s.name for s in reg.where(kind="command")] == ["a"]
    assert [s.name for s in reg.where(read_only=True)] == ["a", "c"]
    assert [s.name for s in reg.where(read_only=False)] == ["b"]
    assert [s.name for s in reg.where(mcp_exposed=True)] == ["a"]
    assert [s.name for s in reg.where(mcp_exposed=False)] == ["b", "c"]
    assert [s.name for s in reg.where(kind="command", read_only=True, mcp_exposed=True)] == ["a"]
    assert reg.where(kind="command", read_only=True, mcp_exposed=False) == []


def test_validate_action_inputs_integer_finite_recheck_with_overridden_float(monkeypatch: pytest.MonkeyPatch) -> None:
    class ClaimedInteger(float):
        def is_integer(self) -> bool:  # type: ignore[override]
            return True

    inp = ar.ActionInputSpec(name="x", schema_type="integer")
    assert run_validation(monkeypatch, inp, ClaimedInteger(float("nan"))) == ["x must be finite"]
    assert run_validation(monkeypatch, inp, ClaimedInteger(float("inf"))) == ["x must be finite"]
    assert run_validation(monkeypatch, inp, ClaimedInteger(float("-inf"))) == ["x must be finite"]
