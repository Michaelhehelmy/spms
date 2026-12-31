"""Lightweight MCP-compatible read-only scaffold for SPMS assistant tools.

Exposes canonical assistant tool registry/services through a small internal
MCP-like interface (list_tools, call_tool). Optionally integrates with
fastmcp if it is installed, but fastmcp is not required.

Default safety posture:
- SPMS_MCP_ALLOW_WRITES=false (default)
- Only read-tier tools are exposed by default
- Write/action tools are hidden/denied when writes are disabled
"""

from __future__ import annotations

import argparse
import hmac
import importlib
import json
import os
import sys
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from starlette.requests import Request


WRITE_ENABLED_ENV = "SPMS_MCP_ALLOW_WRITES"

# Write-tier action tools. These are never enabled by default.
# ACTION_PLACEHOLDER_TOOLS keeps its public name as a generated view over
# canonical MCP action specs (app_core.action_registry); the actions are implemented.
from app_core import action_registry as _action_registry

ACTION_PLACEHOLDER_TOOLS: dict[str, dict[str, Any]] = _action_registry.mcp_action_tools()

# Generated canonical schemas exposed for MCP preview + execution consumers.
GENERATED_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.assistant_schemas()
PREVIEW_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.preview_schemas()
PROPOSAL_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.proposal_schemas()
EXECUTION_SCHEMAS: dict[str, dict[str, Any]] = _action_registry.execution_schemas()


def writes_enabled(env: dict[str, str] | None = None) -> bool:
    """Return True only when SPMS_MCP_ALLOW_WRITES is explicitly enabled."""
    source = os.environ if env is None else env
    val = str(source.get(WRITE_ENABLED_ENV, "false")).strip().lower()
    return val in {"1", "true", "yes", "on"}


def _ensure_registry_loaded() -> None:
    # Use canonical assistant executor/registry loading path.
    from app_core.assistant.executor import _ensure_registry

    _ensure_registry()


def _canonical_tools() -> list[dict[str, Any]]:
    _ensure_registry_loaded()
    from app_core.assistant.tool_registry import REGISTRY

    tools: list[dict[str, Any]] = []
    for item in REGISTRY.items():
        meta = dict(item.meta or {})
        tools.append(
            {
                "name": item.handler_id,
                "description": str(meta.get("description") or ""),
                "inputSchema": meta.get("parameters")
                if isinstance(meta.get("parameters"), dict)
                else {"type": "object", "properties": {}, "additionalProperties": True},
                "read_only": bool(meta.get("read_only", True)),
                "source": item.source,
            }
        )
    return tools


def _is_read_tool(tool: dict[str, Any]) -> bool:
    return bool(tool.get("read_only", True))


@dataclass
class MCPServer:
    """Small MCP-like interface over canonical assistant tools."""

    allow_writes: bool | None = None

    def _writes_enabled(self) -> bool:
        if self.allow_writes is None:
            return writes_enabled()
        return bool(self.allow_writes)

    def list_tools(self) -> list[dict[str, Any]]:
        """List MCP tool descriptors. Read-tier only by default."""
        allow_writes = self._writes_enabled()
        out: list[dict[str, Any]] = []
        for tool in _canonical_tools():
            if _is_read_tool(tool) or allow_writes:
                out.append(
                    {
                        "name": tool["name"],
                        "description": tool.get("description", ""),
                        "inputSchema": tool.get("inputSchema", {"type": "object", "properties": {}}),
                    }
                )

        # Always expose read-only MCP status
        out.append(
            {
                "name": "mcp_status",
                "description": "Get SPMS MCP server status, write mode, and exposed tool counts.",
                "inputSchema": {"type": "object", "properties": {}, "additionalProperties": False},
            }
        )

        if allow_writes:
            for tool in ACTION_PLACEHOLDER_TOOLS.values():
                out.append(
                    {
                        "name": tool["name"],
                        "description": tool["description"],
                        "inputSchema": tool["inputSchema"],
                    }
                )
        return out

    def _find_tool(self, name: str) -> dict[str, Any] | None:
        for tool in _canonical_tools():
            if tool.get("name") == name:
                return tool
        ph = ACTION_PLACEHOLDER_TOOLS.get(name)
        if ph:
            return dict(ph)
        return None

    def _call_action_tool(self, name: str, args: dict[str, Any], *, ctx: dict[str, Any]) -> dict[str, Any]:
        """Handle durable propose/confirm/cancel/get_action_status tools."""
        try:
            from app_core.assistant import actions
        except Exception as e:
            return {"ok": False, "error": "action_module_unavailable", "message": str(e), "tool": name}

        if name == "propose_action":
            action_type = str(args.get("action_type") or "").strip()
            action_args = args.get("args") if isinstance(args.get("args"), dict) else {}
            if not action_type:
                return {"ok": False, "error": "missing_action_type", "message": "action_type is required"}
            meta = actions.get_action_metadata(action_type)
            if str(meta.get("tier", "read")) == "read" and not action_type.startswith("preview_"):
                return {
                    "ok": False,
                    "error": "invalid_action_tier",
                    "message": f"Action '{action_type}' is not a write action",
                }
            proposal = actions.create_proposal(
                action_type,
                args=action_args,
                ui_context={**ctx, "source": "mcp", "actor": ctx.get("actor", "mcp"), "persist_pending_action": True},
                persist=True,
                idempotency_key=args.get("idempotency_key"),
                source="mcp",
                session_id=str(ctx.get("session_id") or ""),
                actor=str(ctx.get("actor") or "mcp"),
            )
            return {
                "ok": bool(proposal.get("ok", True)),
                "tool": name,
                "action": proposal,
                "action_id": proposal.get("action_id"),
            }

        if name == "get_action_status":
            action_id = str(args.get("action_id") or "").strip()
            if not action_id:
                return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}
            row = actions.get_pending_action(action_id)
            if not row:
                return {
                    "ok": False,
                    "error": "not_found",
                    "message": f"Action '{action_id}' not found",
                    "action_id": action_id,
                }
            return {"ok": True, "tool": name, "action_id": action_id, "action": row}

        if name == "cancel_action":
            action_id = str(args.get("action_id") or "").strip()
            if not action_id:
                return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}
            result = actions.cancel_pending_action_durable(
                action_id, reason=str(args.get("reason") or "cancelled_via_mcp")
            )
            return {"ok": bool(result.get("ok", False)), "tool": name, "action_id": action_id, "action": result}

        if name == "confirm_action":
            action_id = str(args.get("action_id") or "").strip()
            if not action_id:
                return {"ok": False, "error": "missing_action_id", "message": "action_id is required"}
            row = actions.get_pending_action(action_id)
            if not row:
                return {
                    "ok": False,
                    "error": "not_found",
                    "message": f"Action '{action_id}' not found",
                    "action_id": action_id,
                }

            # Ownership gate: only the actor/tenant that owns the pending action
            # may confirm or execute it. Blocks a different MCP actor/tenant from
            # executing an action it did not create.
            actor = str((ctx or {}).get("actor") or "").strip()
            tenant_id = str((ctx or {}).get("tenant_id") or "").strip()
            row_actor = str(row.get("actor") or "").strip()
            row_tenant = str(
                row.get("tenant_id")
                or row.get("tenant")
                or ((row.get("ui_context") or {}).get("tenant_id") if isinstance(row.get("ui_context"), dict) else "")
                or ""
            ).strip()
            if actor and row_actor and actor != row_actor:
                return {
                    "ok": False,
                    "error": "forbidden",
                    "message": "Actor does not own this pending action",
                    "action_id": action_id,
                }
            if tenant_id and row_tenant and tenant_id != row_tenant:
                return {
                    "ok": False,
                    "error": "forbidden",
                    "message": "Tenant does not own this pending action",
                    "action_id": action_id,
                }
            # P0-12: no ownership claim means no confirmation - an empty actor
            # context must not silently pass the ownership gate.
            if not actor:
                return {
                    "ok": False,
                    "error": "forbidden",
                    "message": "Actor context is required to confirm an action",
                    "action_id": action_id,
                }

            proofs_raw = args.get("proofs")
            proofs: dict[str, Any] = dict(proofs_raw) if isinstance(proofs_raw, dict) else {}
            # P0-4/P0-12: never fabricate confirmation. The caller must confirm
            # explicitly (proofs.confirmed/ui_confirmed/approved or confirm=true).
            if not (proofs.get("confirmed") or proofs.get("ui_confirmed") or proofs.get("approved")):
                if args.get("confirm") is True:
                    proofs["confirmed"] = True
                else:
                    return {
                        "ok": False,
                        "error": "proof_required",
                        "message": "Explicit confirmation is required (confirm=true or proofs.confirmed).",
                        "action_id": action_id,
                    }

            # Tier 2 / unlock-required actions need explicit password proof over MCP (no web session unlock).
            meta = {}
            meta_failed = False
            try:
                meta = actions.get_action_metadata(str(row.get("execute_action_type") or row.get("action_type") or ""))
            except Exception:
                # Unknown metadata must not downgrade the unlock requirement.
                meta_failed = True
            requires_unlock = (
                meta_failed
                or bool(row.get("requires_unlock"))
                or bool(meta.get("requires_unlock"))
                or str(meta.get("tier")) == "critical_write"
            )
            if requires_unlock:
                pw = (
                    proofs.get("password")
                    or proofs.get("service_password")
                    or proofs.get("proof_password")
                    or args.get("password")
                )
                if not pw:
                    return {
                        "ok": False,
                        "error": "proof_required",
                        "message": "This action requires service password proof. Provide proofs.password.",
                        "action_id": action_id,
                        "requires_unlock": True,
                    }
                try:
                    from app_core import services

                    if not services.verify_password(str(pw)):
                        return {
                            "ok": False,
                            "error": "invalid_proof",
                            "message": "Invalid service password proof.",
                            "action_id": action_id,
                            "requires_unlock": True,
                        }
                    # Forward the verified credential; the command layer re-verifies it.
                    proofs["password"] = str(pw)
                except Exception as e:
                    return {"ok": False, "error": "proof_check_failed", "message": str(e), "action_id": action_id}

            exec_result = actions.execute_pending_action(
                row,
                form_proofs=proofs,
                ui_context={
                    **ctx,
                    "source": "mcp",
                    "actor": actor,
                    "session_id": str(ctx.get("session_id") or ""),
                    # No web session unlock over MCP: unlock is proven by the
                    # verified service password forwarded in form_proofs.
                    "unlocked": False,
                },
                idempotency_key=args.get("idempotency_key") or row.get("idempotency_key"),
                source="mcp",
                persist=True,
            )
            return {
                "ok": bool(exec_result.get("ok", False)),
                "tool": name,
                "action_id": action_id,
                "result": exec_result,
            }

        return {"ok": False, "error": "unknown_action_tool", "message": f"Unknown action tool '{name}'", "tool": name}

    def call_tool(
        self, name: str, arguments: dict[str, Any] | None = None, *, ctx: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Call a tool by name, honoring ctx['tenant_id'] when present.

        File-per-tenant routing keys off the tenant contextvar, so an explicit
        MCP tenant is applied for the duration of the call (and always reset).
        """
        tenant_id = str((ctx or {}).get("tenant_id") or "").strip()
        if not tenant_id:
            return self._call_tool_dispatch(name, arguments, ctx=ctx)
        try:
            from app_core import tenant as _tenant

            token = _tenant.set_current_tenant_id(tenant_id)
        except Exception:
            return self._call_tool_dispatch(name, arguments, ctx=ctx)
        try:
            return self._call_tool_dispatch(name, arguments, ctx=ctx)
        finally:
            _tenant.reset_current_tenant_id(token)

    def _call_tool_dispatch(
        self, name: str, arguments: dict[str, Any] | None = None, *, ctx: dict[str, Any] | None = None
    ) -> dict[str, Any]:
        """Call a tool by name through canonical registry/executor.

        Write tools are denied when writes are disabled.
        """
        args = dict(arguments or {})
        allow_writes = self._writes_enabled()

        if name == "mcp_status":
            tools = self.list_tools()
            read_tools = [t for t in tools if t.get("name") not in ACTION_PLACEHOLDER_TOOLS]
            try:
                from app_core import commands as _commands

                canonical_action_count = len(_commands.action_names())
                generated_schema_count = len(_commands.generated_schemas())
            except Exception:
                canonical_action_count = 0
                generated_schema_count = 0
            return {
                "ok": True,
                "tool": "mcp_status",
                "write_enabled": allow_writes,
                "mode": "read_write" if allow_writes else "read_only",
                "default_mode": "read_only",
                "write_gate_env": WRITE_ENABLED_ENV,
                "exposed_tools": len(tools),
                "exposed_read_tools": len(read_tools),
                "exposed_action_tools": len([t for t in tools if t.get("name") in ACTION_PLACEHOLDER_TOOLS]),
                "action_tools": list(ACTION_PLACEHOLDER_TOOLS.keys()),
                "canonical_actions": canonical_action_count,
                "generated_schemas": generated_schema_count,
            }

        tool = self._find_tool(name)

        if tool is None:
            return {
                "ok": False,
                "error": "unknown_tool",
                "message": f"Tool '{name}' is not available",
                "tool": name,
            }

        if not _is_read_tool(tool) and not allow_writes:
            return {
                "ok": False,
                "error": "writes_disabled",
                "message": (
                    f"Tool '{name}' is write-tier and disabled. Set {WRITE_ENABLED_ENV}=true to enable write tools."
                ),
                "tool": name,
                "write_enabled": False,
            }

        if name in ACTION_PLACEHOLDER_TOOLS:
            return self._call_action_tool(name, args, ctx=dict(ctx or {}))

        # Canonical read/write execution path.
        from app_core.assistant.executor import execute

        result = execute(name, args, ctx=dict(ctx or {}))
        if isinstance(result, dict):
            return result
        return {"ok": True, "tool": name, "result": result}


_DEFAULT_SERVER = MCPServer()


def list_tools() -> list[dict[str, Any]]:
    return _DEFAULT_SERVER.list_tools()


def call_tool(
    name: str, arguments: dict[str, Any] | None = None, *, ctx: dict[str, Any] | None = None
) -> dict[str, Any]:
    return _DEFAULT_SERVER.call_tool(name, arguments, ctx=ctx)


def _register_mcp_tool(mcp: Any, tool_name: str, description: str, handler) -> bool:
    """Register with FastMCP by inspecting API shape, never by retrying TypeError."""
    from app_core.signature_compat import accepts_keyword

    # Canonical FastMCP `.tool(name=..., description=...)` decorator factory.
    tool_factory: Callable[..., Any] | None = getattr(mcp, "tool", None)
    if callable(tool_factory):
        if accepts_keyword(tool_factory, "name") and accepts_keyword(tool_factory, "description"):
            tool_factory(name=tool_name, description=description)(handler)
            return True

    # Explicit legacy adapter for FastMCP `.add_tool(fn, name=..., description=...)`.
    add_tool: Callable[..., Any] | None = getattr(mcp, "add_tool", None)
    if callable(add_tool):
        kwargs: dict[str, Any] = {}
        if accepts_keyword(add_tool, "name"):
            kwargs["name"] = tool_name
        if accepts_keyword(add_tool, "description"):
            kwargs["description"] = description
        add_tool(handler, **kwargs)
        return True

    # Explicit legacy adapter for bare `@mcp.tool` registration. Handler name
    # and docstring carry name/description; no failed call is retried.
    if callable(tool_factory):
        tool_factory()(handler)
        return True

    return False


def create_fastmcp_server(*, server_name: str = "spms-mcp-readonly"):
    """Optional FastMCP integration. Returns None if fastmcp is unavailable.

    The returned object is a FastMCP server with read-only tools registered by
    default. This is best-effort and intentionally lightweight.
    """
    try:
        fastmcp_module = importlib.import_module("fastmcp")
        FastMCP = getattr(fastmcp_module, "FastMCP")
    except Exception:
        return None

    mcp = FastMCP(server_name)
    server = MCPServer()

    for tool in server.list_tools():
        tool_name = tool["name"]
        description = str(tool.get("description", "") or "")

        def _make(tool_name: str = tool_name, description: str = description):
            def _call(arguments: dict[str, Any] | None = None) -> dict[str, Any]:
                return server.call_tool(tool_name, arguments or {}, ctx={"actor": "mcp:fastmcp"})

            _call.__name__ = tool_name
            _call.__doc__ = description
            return _call

        _register_mcp_tool(mcp, tool_name, description, _make())
    return mcp


def create_fastapi_router(*, server: MCPServer | None = None, prefix: str = "/mcp"):
    """Create a guarded FastAPI router for MCP tool access.

    Security defaults:
    - Read-only unless SPMS_MCP_ALLOW_WRITES=true and server allows writes.
    - If SPMS_MCP_HTTP_TOKEN is set, requests must include it via
      `Authorization: Bearer <token>` or `X-MCP-Token`.
    - Intended for trusted/private deployments behind reverse proxy/TLS.
    """
    try:
        from fastapi import APIRouter, Depends, Header, HTTPException
    except Exception as e:
        raise RuntimeError("FastAPI is required for create_fastapi_router") from e

    srv = server or MCPServer()
    router = APIRouter(prefix=prefix, tags=["mcp"])

    async def _auth(
        request: Request,
        authorization: str | None = Header(default=None),
        x_mcp_token: str | None = Header(default=None, alias="X-MCP-Token"),
    ) -> dict[str, Any]:
        expected = str(os.getenv("SPMS_MCP_HTTP_TOKEN", "")).strip()
        if not expected:
            raise HTTPException(status_code=401, detail="MCP HTTP token not configured")
        provided = ""
        if authorization and authorization.lower().startswith("bearer "):
            provided = authorization.split(" ", 1)[1].strip()
        if not provided and x_mcp_token:
            provided = str(x_mcp_token).strip()
        if not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="Invalid MCP token")
        # P3-7: the MCP surface is a plan-gated feature. The token above stays
        # mandatory; this additionally enforces the tenant's subscription plan
        # (local mode is unrestricted). Deny with the API error shape.
        from app_core import entitlements as _entitlements

        if not _entitlements.feature_allowed("mcp"):
            raise HTTPException(
                status_code=403,
                detail={"ok": False, "error": "feature_not_allowed", "feature": "mcp"},
            )
        return {"client": request.client.host if request.client else "", "transport": "http"}

    @router.get("/status")
    async def mcp_http_status(_ctx: dict[str, Any] = Depends(_auth)):
        return srv.call_tool("mcp_status", {})

    @router.get("/tools")
    async def mcp_http_list_tools(_ctx: dict[str, Any] = Depends(_auth)):
        return {"ok": True, "tools": srv.list_tools()}

    @router.post("/tools/{name}/call")
    async def mcp_http_call_tool(name: str, request: Request, _ctx: dict[str, Any] = Depends(_auth)):
        try:
            body = await request.json()
        except Exception:
            body = {}
        args = (
            body.get("arguments")
            if isinstance(body, dict) and isinstance(body.get("arguments"), dict)
            else (body if isinstance(body, dict) else {})
        )
        ctx = {**_ctx, "actor": f"mcp:http:{_ctx.get('client', '')}"}
        result = srv.call_tool(name, args, ctx=ctx)
        if result.get("error") == "unknown_tool":
            raise HTTPException(status_code=404, detail=result)
        return result

    return router


def _build_arg_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(description="SPMS MCP scaffold")
    p.add_argument("--list-tools", action="store_true", help="List available MCP tools as JSON")
    p.add_argument("--call", metavar="TOOL", help="Call a tool by name")
    p.add_argument("--args", default="{}", help="JSON arguments for --call")
    p.add_argument("--allow-writes", action="store_true", help="Override write gate for this process")
    p.add_argument(
        "--stdio", action="store_true", help="Run simple JSON-lines stdio loop (one request/response per line)"
    )
    return p


def main(argv: list[str] | None = None) -> int:
    parser = _build_arg_parser()
    ns = parser.parse_args(argv)
    server = MCPServer(allow_writes=True if ns.allow_writes else None)

    if ns.list_tools:
        print(json.dumps(server.list_tools(), indent=2, sort_keys=True))
        return 0

    if ns.call:
        try:
            args = json.loads(ns.args) if ns.args else {}
            if not isinstance(args, dict):
                raise ValueError("--args must be a JSON object")
        except Exception as e:
            print(json.dumps({"ok": False, "error": "invalid_args", "message": str(e)}))
            return 2
        print(json.dumps(server.call_tool(ns.call, args, ctx={"actor": "mcp:cli"}), indent=2, sort_keys=True, default=str))
        return 0

    if ns.stdio:
        for line in sys.stdin:
            line = line.strip()
            if not line:
                continue
            try:
                req = json.loads(line)
                if not isinstance(req, dict):
                    raise ValueError("request must be a JSON object")
                method = str(req.get("method") or "").strip().lower()
                if method in {"list_tools", "tools/list"}:
                    resp = {"ok": True, "tools": server.list_tools()}
                elif method in {"call_tool", "tools/call"}:
                    name = str(req.get("name") or req.get("tool") or "").strip()
                    arguments = (
                        req.get("arguments")
                        if isinstance(req.get("arguments"), dict)
                        else (req.get("args") if isinstance(req.get("args"), dict) else {})
                    )
                    resp = {"ok": True, "result": server.call_tool(name, arguments, ctx={"actor": "mcp:stdio"})}
                else:
                    # Convenience: treat {"name":...,"arguments":...} as call
                    name = str(req.get("name") or "").strip()
                    if name:
                        arguments = req.get("arguments") if isinstance(req.get("arguments"), dict) else {}
                        resp = {"ok": True, "result": server.call_tool(name, arguments, ctx={"actor": "mcp:stdio"})}
                    else:
                        resp = {"ok": False, "error": "unknown_method", "message": "Use method list_tools or call_tool"}
            except Exception as e:
                resp = {"ok": False, "error": "invalid_request", "message": str(e)}
            sys.stdout.write(json.dumps(resp, default=str) + "\n")
            sys.stdout.flush()
        return 0

    parser.print_help()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
