from __future__ import annotations

import builtins
import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from app_core.assistant import brain


def test_validate_brain_rejects_non_list_playbooks() -> None:
    data = brain.build_default_brain({})
    data["playbooks"] = {"not": "a list"}
    assert "playbooks must be a list" in brain.validate_brain(data)
    data["playbooks"] = None
    assert "playbooks must be a list" in brain.validate_brain(data)
    data["playbooks"] = []
    assert "playbooks must be a list" not in brain.validate_brain(data)


def test_normalize_brain_adds_missing_playbooks_when_default_lacks_key(monkeypatch: pytest.MonkeyPatch) -> None:
    original = brain.build_default_brain

    def minimal_default(tools: dict[str, dict[str, Any]] | None = None) -> dict[str, Any]:
        out = original(tools)
        out.pop("playbooks", None)
        return out

    monkeypatch.setattr(brain, "build_default_brain", minimal_default)
    out = brain.normalize_brain({"playbooks": "invalid"}, {})
    assert out["playbooks"] == []
    out = brain.normalize_brain({"playbooks": {"invalid": True}}, {})
    assert out["playbooks"] == []


def test_default_tools_returns_empty_when_tools_import_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    real_import = builtins.__import__

    def failing_import(
        name: str,
        globals: dict[str, Any] | None = None,
        locals: dict[str, Any] | None = None,
        fromlist: tuple[str, ...] = (),
        level: int = 0,
    ) -> Any:
        if name == "tools" or name.endswith(".tools") or name == "app_core.assistant.tools":
            raise RuntimeError("no tools")
        return real_import(name, globals, locals, fromlist, level)

    monkeypatch.setattr(builtins, "__import__", failing_import)
    assert brain._default_tools() == {}


def test_resolve_default_brain_path_all_paths(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    brain_path = tmp_path / "agent_brain.json"
    brain_path.write_text("{}", encoding="utf-8")

    # No active bundle path -> fallback.
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: SimpleNamespace(brain_path=None))
    assert brain._resolve_default_brain_path() == brain.BRAIN_PATH

    # Active bundle points at an existing file -> that path.
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: SimpleNamespace(brain_path=brain_path))
    assert brain._resolve_default_brain_path() == brain_path

    # Active bundle points at a missing file -> fallback.
    missing = tmp_path / "missing.json"
    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", lambda: SimpleNamespace(brain_path=missing))
    assert brain._resolve_default_brain_path() == brain.BRAIN_PATH

    def explode() -> SimpleNamespace:
        raise RuntimeError("bundle broken")

    monkeypatch.setattr("app_core.assistant.bundles.get_active_bundle", explode)
    assert brain._resolve_default_brain_path() == brain.BRAIN_PATH


def test_load_brain_default_build_when_missing_and_mtime_oserror(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(brain, "_BRAIN_CACHE", None)
    monkeypatch.setattr(brain, "_BRAIN_MTIME", None)

    missing = tmp_path / "missing-brain.json"
    loaded = brain.load_brain(missing, tools={}, force=True)
    assert loaded.data == brain.build_default_brain({})
    assert loaded.path == missing
    assert loaded.mtime is None

    valid = brain.build_default_brain({})
    valid_json = json.dumps(valid)

    class MtimeFailurePath:
        name = "mtime-failure-brain.json"

        def exists(self) -> bool:
            return True

        def stat(self) -> Any:
            raise OSError("stat denied")

        def read_text(self, encoding: str = "utf-8") -> str:
            return valid_json

        def __eq__(self, other: object) -> bool:
            return self is other

    fake_path = MtimeFailurePath()
    loaded = brain.load_brain(fake_path, tools={}, force=True)  # type: ignore[arg-type]
    assert loaded.data["version"] == brain.BRAIN_VERSION
    assert loaded.mtime is None
    assert loaded.path is fake_path  # type: ignore[comparison-overlap]


def test_save_brain_stat_oserror_sets_mtime_none(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    data = brain.build_default_brain({})

    # Subclass the concrete platform Path (PosixPath/WindowsPath) so 3.10's
    # Path.__new__ finds the inherited ``_flavour`` attribute.
    class StatFailurePath(type(Path())):
        def stat(self, *, follow_symlinks: bool = True) -> Any:  # type: ignore[override]
            raise OSError("stat denied after write")

    path = StatFailurePath(tmp_path / "brain-out" / "agent_brain.json")
    result = brain.save_brain(data, path=path)
    assert result == path
    assert os.path.exists(os.fspath(path)) is True
    with open(os.fspath(path), encoding="utf-8") as fh:
        assert json.load(fh) == data
    assert brain._BRAIN_MTIME is None
    assert brain._BRAIN_CACHE is not None
    assert brain._BRAIN_CACHE.mtime is None
    assert brain._BRAIN_CACHE.data == data
