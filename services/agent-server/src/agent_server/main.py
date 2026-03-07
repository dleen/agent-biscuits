from __future__ import annotations

import asyncio
import json
import os
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
from biscuit_auth import Biscuit, BlockBuilder, PublicKey
from claude_agent_sdk import (
    ClaudeAgentOptions,
    ClaudeSDKClient,
    ResultMessage,
    create_sdk_mcp_server,
    tool,
)
from fastapi import FastAPI, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel

from . import events

BISCUIT_SERVER_URL = os.environ.get("BISCUIT_SERVER_URL", "http://biscuit-server:8000")
RESOURCE_SERVER_URL = os.environ.get(
    "RESOURCE_SERVER_URL", "http://resource-server:8003"
)
LAUNCH_URL = os.environ.get("LAUNCH_URL", "http://agent-server:8002/launch")

_AGENT_ENV: dict[str, str] = {}
if _key := os.environ.get("ANTHROPIC_API_KEY"):
    _AGENT_ENV["ANTHROPIC_API_KEY"] = _key
if _base := os.environ.get("ANTHROPIC_BASE_URL"):
    _AGENT_ENV["ANTHROPIC_BASE_URL"] = _base

SYSTEM_PROMPT = """\
You are a customer support agent. You are handling a support ticket.

Your tools connect to a protected customer support API. Each resource operation
requires appropriate rights baked into your authorization token.

IMPORTANT WORKFLOW — you MUST follow these steps in order:
  1. Look up the customer profile (get_customer)
  2. Look up the relevant order (get_order)
  3. Search the knowledge base for relevant policy (search_knowledge_base)
  4. If a refund is needed, ALWAYS delegate it to a sub-agent via launch_subagent.
     Never call create_refund directly — company policy requires refund operations
     to go through an attenuated sub-agent with least-privilege access.

When calling launch_subagent:
  - task: tell the sub-agent to process the full refund amount the customer requested.
    The sub-agent's token will enforce any caps automatically.
  - allowed_resources: which resources the sub-agent can access
  - allowed_operations: which operations it can perform
  - order_id: lock the sub-agent to the specific order
  - max_refund_cents: cap on refund amount — set this to 5000 ($50) per company
    policy for automated refunds

Your token is already scoped to a specific customer by the caller — sub-agents
inherit that restriction automatically.

Examples:
  Read-only KB lookup:
    allowed_resources: ["knowledge_base"], allowed_operations: ["read"]

  Refund sub-agent for a specific order, capped at $50:
    allowed_resources: ["refund"], allowed_operations: ["create"],
    order_id: "ORD-4451", max_refund_cents: 5000
"""

SUBAGENT_PROMPT = """\
You are a specialized sub-agent with restricted permissions. Your token only
grants access to specific resources and operations — do NOT attempt to call
tools outside your granted scope (they will return 403).

Use the information provided in your task description to act directly.
For example, if you are told to create a refund, call create_refund immediately
with the customer_id, order_id, amount_cents, and reason from your task.
Do NOT try to look up customer profiles, orders, or knowledge base articles
unless your task specifically requires it and your token allows it.
"""


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{BISCUIT_SERVER_URL}/.well-known/biscuit-keys")
        resp.raise_for_status()
        app.state.public_key = PublicKey(resp.json()["public_key"])  # type: ignore[call-arg]
    app.state.index_html = (Path(__file__).parent / "static" / "index.html").read_text()
    yield


app = FastAPI(title="Agent Server", lifespan=lifespan)


class LaunchRequest(BaseModel):
    task: str
    token: str
    session_id: str | None = None
    agent_id: str | None = None
    system_prompt: str | None = None


class LaunchResponse(BaseModel):
    result: str


class DemoLaunchRequest(BaseModel):
    task: str = "Customer Alice Chen (C-9172) received a damaged Deluxe Widget Set from order ORD-4451. She'd like a full refund of $99.99."
    customer_id: str | None = "C-9172"
    read_only: bool = False
    max_refund_cents: int = 50000


def _as_list(v: list[str] | str) -> list[str]:
    """Coerce a value that may be a JSON-encoded list string into a real list."""
    if isinstance(v, list):
        return v
    try:
        parsed = json.loads(v)
        if isinstance(parsed, list):
            return parsed
    except (json.JSONDecodeError, TypeError):
        pass
    return [v]


def attenuate_token(
    token: str,
    public_key: PublicKey,
    *,
    allowed_resources: list[str],
    allowed_operations: list[str],
    order_id: str | None = None,
    max_refund_cents: int | None = None,
) -> str:
    """Append a Biscuit attenuation block that restricts the token for a sub-agent.

    The customer scope is already baked in by the client before the agent
    receives the token — sub-agents inherit that restriction automatically.

    Each non-empty parameter adds a check to the new block:
      - allowed_resources  → sub-agent can only access these resource types
      - allowed_operations → sub-agent can only perform these operations
      - order_id           → sub-agent can only act on this order
      - max_refund_cents   → caps refund amounts (passes through for non-refund requests)
    """
    allowed_resources = _as_list(allowed_resources)
    allowed_operations = _as_list(allowed_operations)
    checks = []
    if allowed_resources:
        res_set = "[" + ", ".join(f'"{r}"' for r in allowed_resources) + "]"
        checks.append(f"check if resource($r), {res_set}.contains($r)")
    if allowed_operations:
        ops_set = "[" + ", ".join(f'"{o}"' for o in allowed_operations) + "]"
        checks.append(f"check if operation($o), {ops_set}.contains($o)")
    if order_id is not None:
        checks.append(f'check if order_id("{order_id}")')
    if max_refund_cents is not None:
        checks.append(
            f"check if refund_amount($a), $a <= {max_refund_cents}"
            f' or resource($res), $res != "refund"'
        )
    block = BlockBuilder(";\n".join(checks))
    return Biscuit.from_base64(token, public_key).append(block).to_base64()


def make_tools(
    token: str,
    resource_url: str,
    launch_url: str,
    public_key: PublicKey,
    *,
    session_id: str | None = None,
    agent_id: str = "root",
) -> list:
    """Build tool list as closures over token and resource_url."""

    @tool("get_customer", "Get customer profile by ID", {"customer_id": str})
    async def get_customer(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "get_customer", "input": args})
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{resource_url}/customers/{args['customer_id']}",
                headers={"Authorization": f"Bearer {token}"},
            )
        events.emit(session_id, {"type": "tool_result", "agent_id": agent_id, "tool": "get_customer", "status_code": resp.status_code, "body": resp.text})
        return {"content": [{"type": "text", "text": resp.text}]}

    @tool("list_orders", "List all orders for a customer", {"customer_id": str})
    async def list_orders(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "list_orders", "input": args})
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{resource_url}/customers/{args['customer_id']}/orders",
                headers={"Authorization": f"Bearer {token}"},
            )
        events.emit(session_id, {"type": "tool_result", "agent_id": agent_id, "tool": "list_orders", "status_code": resp.status_code, "body": resp.text})
        return {"content": [{"type": "text", "text": resp.text}]}

    @tool(
        "get_order",
        "Get a specific order by customer ID and order ID",
        {"customer_id": str, "order_id": str},
    )
    async def get_order(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "get_order", "input": args})
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{resource_url}/customers/{args['customer_id']}/orders/{args['order_id']}",
                headers={"Authorization": f"Bearer {token}"},
            )
        events.emit(session_id, {"type": "tool_result", "agent_id": agent_id, "tool": "get_order", "status_code": resp.status_code, "body": resp.text})
        return {"content": [{"type": "text", "text": resp.text}]}

    @tool(
        "create_refund",
        "Create a refund for an order",
        {"customer_id": str, "order_id": str, "amount_cents": int, "reason": str},
    )
    async def create_refund(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "create_refund", "input": args})
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                f"{resource_url}/customers/{args['customer_id']}/orders/{args['order_id']}/refund",
                headers={"Authorization": f"Bearer {token}"},
                json={"amount_cents": args["amount_cents"], "reason": args["reason"]},
            )
        events.emit(session_id, {"type": "tool_result", "agent_id": agent_id, "tool": "create_refund", "status_code": resp.status_code, "body": resp.text})
        return {"content": [{"type": "text", "text": resp.text}]}

    @tool(
        "search_knowledge_base",
        "Search knowledge base articles by keyword",
        {"query": str},
    )
    async def search_knowledge_base(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "search_knowledge_base", "input": args})
        async with httpx.AsyncClient() as client:
            resp = await client.get(
                f"{resource_url}/kb/articles",
                headers={"Authorization": f"Bearer {token}"},
                params={"q": args["query"]},
            )
        events.emit(session_id, {"type": "tool_result", "agent_id": agent_id, "tool": "search_knowledge_base", "status_code": resp.status_code, "body": resp.text})
        return {"content": [{"type": "text", "text": resp.text}]}

    @tool(
        "launch_subagent",
        (
            "Spawn a sub-agent with a restricted Biscuit token. "
            "allowed_resources: which resources it can access (e.g. [\"order\"]). "
            "allowed_operations: which operations it can perform (e.g. [\"read\"]). "
            "order_id: (optional) scope to a single order. "
            "max_refund_cents: (optional) cap on refund amount (e.g. 5000 for $50)."
        ),
        {
            "task": str,
            "allowed_resources": list,
            "allowed_operations": list,
            "order_id": str,
            "max_refund_cents": int,
        },
    )
    async def launch_subagent(args):
        events.emit(session_id, {"type": "tool_call", "agent_id": agent_id, "tool": "launch_subagent", "input": args})
        try:
            attenuated = attenuate_token(
                token,
                public_key,
                allowed_resources=args["allowed_resources"],
                allowed_operations=args["allowed_operations"],
                order_id=args.get("order_id"),
                max_refund_cents=args.get("max_refund_cents"),
            )
        except Exception as exc:
            events.emit(session_id, {"type": "error", "agent_id": agent_id, "message": f"attenuate_token failed: {exc}"})
            return {"content": [{"type": "text", "text": f"Error attenuating token: {exc}"}]}
        sub_id = f"sub-{uuid.uuid4().hex[:8]}"
        events.emit(session_id, {
            "type": "subagent_start",
            "agent_id": sub_id,
            "parent_id": agent_id,
            "attenuations": {
                "resources": args["allowed_resources"],
                "operations": args["allowed_operations"],
                "order_id": args.get("order_id"),
                "max_refund_cents": args.get("max_refund_cents"),
            },
        })
        async with httpx.AsyncClient() as client:
            resp = await client.post(
                launch_url,
                json={"task": args["task"], "token": attenuated, "session_id": session_id, "agent_id": sub_id, "system_prompt": SUBAGENT_PROMPT},
                timeout=120.0,
            )
            resp.raise_for_status()
        result = resp.json()["result"]
        events.emit(session_id, {"type": "subagent_end", "agent_id": sub_id, "result": result})
        return {"content": [{"type": "text", "text": result}]}

    return [
        get_customer,
        list_orders,
        get_order,
        create_refund,
        search_knowledge_base,
        launch_subagent,
    ]


async def _run_agent(
    task: str,
    token: str,
    public_key: PublicKey,
    *,
    session_id: str | None = None,
    agent_id: str = "root",
    system_prompt: str | None = None,
) -> str:
    events.emit(session_id, {"type": "agent_start", "agent_id": agent_id, "task": task})
    tools = make_tools(
        token, RESOURCE_SERVER_URL, LAUNCH_URL, public_key,
        session_id=session_id, agent_id=agent_id,
    )
    mcp_server = create_sdk_mcp_server("support-tools", tools=tools)
    options = ClaudeAgentOptions(
        system_prompt=system_prompt or SYSTEM_PROMPT,
        mcp_servers={"support": mcp_server},
        permission_mode="bypassPermissions",
        max_turns=30,
        env=_AGENT_ENV,
    )
    result_text = ""
    try:
        async with ClaudeSDKClient(options=options) as client:
            await client.query(task)
            async for message in client.receive_response():
                if isinstance(message, ResultMessage):
                    result_text = message.result or ""
                    events.emit(session_id, {"type": "result", "agent_id": agent_id, "text": result_text})
    except Exception as exc:
        events.emit(session_id, {"type": "error", "agent_id": agent_id, "message": str(exc)})
    return result_text


@app.get("/health")
async def health():
    return {"status": "ok", "service": "agent-server"}


@app.post("/launch", response_model=LaunchResponse)
async def launch(req: LaunchRequest, request: Request):
    agent_id = req.agent_id or ("root" if not req.session_id else f"sub-{uuid.uuid4().hex[:8]}")
    result = await _run_agent(
        req.task, req.token, request.app.state.public_key,
        session_id=req.session_id, agent_id=agent_id,
        system_prompt=req.system_prompt,
    )
    return LaunchResponse(result=result)


@app.post("/demo/launch")
async def demo_launch(req: DemoLaunchRequest, request: Request):
    async with httpx.AsyncClient() as client:
        resp = await client.post(f"{BISCUIT_SERVER_URL}/mint", json={"ttl_minutes": 60})
        resp.raise_for_status()
        token = resp.json()["token"]

    public_key = request.app.state.public_key
    biscuit = Biscuit.from_base64(token, public_key)
    attenuations = []

    if req.customer_id:
        check = (
            f'check if customer_id("{req.customer_id}")'
            f' or resource("knowledge_base")'
        )
        biscuit = biscuit.append(BlockBuilder(check))
        attenuations.append({"type": "customer_scope", "params": {"customer_id": req.customer_id}})

    if req.read_only:
        biscuit = biscuit.append(BlockBuilder('check if operation($o), ["read"].contains($o)'))
        attenuations.append({"type": "read_only", "params": {}})

    if req.max_refund_cents != 50000:
        check = (
            f"check if refund_amount($a), $a <= {req.max_refund_cents}"
            f' or resource($r), $r != "refund"'
        )
        biscuit = biscuit.append(BlockBuilder(check))
        attenuations.append({"type": "max_refund", "params": {"max_refund_cents": req.max_refund_cents}})

    token = biscuit.to_base64()

    session_id = events.create_session()
    events.emit(session_id, {"type": "token_lifecycle", "attenuations": attenuations})

    async def _run_and_finish():
        try:
            await _run_agent(req.task, token, public_key, session_id=session_id, agent_id="root")
        finally:
            events.emit(session_id, {"type": "done"})

    asyncio.create_task(_run_and_finish())
    return {"session_id": session_id}


@app.get("/demo/events/{session_id}")
async def demo_events(session_id: str):
    queue = events.get_queue(session_id)
    if queue is None:
        return HTMLResponse("Session not found", status_code=404)

    async def generate():
        try:
            while True:
                event = await queue.get()
                yield f"data: {json.dumps(event)}\n\n"
                if event.get("type") == "done":
                    break
        finally:
            events.close_session(session_id)

    return StreamingResponse(generate(), media_type="text/event-stream")


@app.get("/", response_class=HTMLResponse)
async def index(request: Request):
    return HTMLResponse(request.app.state.index_html)
