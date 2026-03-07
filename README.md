# Agent Biscuits

**Least-privilege authorization for AI agent systems using [Biscuit tokens](https://www.biscuitsec.org/).**

When you give an AI agent a set of API credentials, it can do everything those
credentials allow. If the agent is handling a refund for one customer, it could
just as easily read another customer's data, issue an unauthorized refund, or
pass its full credentials to a sub-agent that does the same.

Biscuit tokens solve this with a key property: **anyone can add restrictions to
a token, but nobody can remove them**. A token that starts with broad access
can be progressively narrowed as it flows through a chain of agents — each one
receiving only the authority it needs, cryptographically enforced.

This repo demonstrates the pattern with a customer support scenario.

## The Scenario

A customer, Alice Chen, received a damaged item and wants a refund. The system
handles her request through a chain of agents, each with progressively
restricted tokens:

```mermaid
graph LR
    Client["Client App"]
    BS["Biscuit Server"]
    Agent["Support Agent"]
    Sub1["KB Lookup<br/>Sub-agent"]
    Sub2["Refund<br/>Sub-agent"]
    RS["Resource Server"]

    BS -- "1. Mint broad token" --> Client
    Client -- "2. Attenuate to customer<br/>+ short expiry" --> Agent
    Agent -- "3a. Attenuate to<br/>read-only KB" --> Sub1
    Agent -- "3b. Attenuate to refund<br/>on specific order,<br/>capped at $50" --> Sub2
    Sub1 -- "4a. Search KB" --> RS
    Sub2 -- "4b. Create refund" --> RS
```

## Three Layers of Attenuation

### Layer 1: Minting — the Biscuit Server decides what support agents can do

The biscuit server mints a token with a fixed set of rights for support agents.
This is the broadest the token will ever be:

```
right("customer_profile", "read");
right("order", "read");
right("refund", "create");
right("knowledge_base", "read");
max_refund_amount(50000);          // $500 hard cap
check if time($time), $time < 2024-03-06T10:00:00Z;
```

```mermaid
sequenceDiagram
    participant Client
    participant BiscuitServer

    Client->>BiscuitServer: POST /mint {ttl_minutes: 60}
    BiscuitServer->>BiscuitServer: Build authority block with<br/>rights + $500 refund cap + expiry
    BiscuitServer-->>Client: {token: "En0KEwoEMTIzN...", expires_at: "..."}
```

### Layer 2: Client-side attenuation — scope to this customer's session

Before handing the token to an agent, the client application narrows it.
The agent is handling Alice Chen's ticket, so it should only see her data:

```python
from agent_biscuits_sdk import attenuate_to_customer, attenuate_with_expiry

# Lock to Alice's account — the agent can never access another customer
token = attenuate_to_customer(token, "C-9172", public_key)

# Short-lived session — 10 minutes, not the original 60
token = attenuate_with_expiry(token, now + timedelta(minutes=10), public_key)
```

Each call appends a new block to the token. The token now has three blocks:

| Block | Source | Check |
|-------|--------|-------|
| Authority | Biscuit server | Rights, $500 cap, 1hr expiry |
| Block 1 | Client | `check if customer_id("C-9172")` |
| Block 2 | Client | `check if time($t), $t < <10min>` |

```mermaid
sequenceDiagram
    participant Client
    participant AgentServer

    Note over Client: Token has authority block<br/>with broad support-agent rights

    Client->>Client: attenuate_to_customer(token, "C-9172")
    Note over Client: + Block 1: check if customer_id("C-9172")

    Client->>Client: attenuate_with_expiry(token, now + 10min)
    Note over Client: + Block 2: check if time($t), $t < 10min

    Client->>AgentServer: POST /launch {task: "Handle damaged item...", token: "..."}
    Note over AgentServer: Agent receives token scoped to<br/>Alice Chen with 10min window
```

### Layer 3: Agent-side attenuation — least-privilege sub-agents

The support agent needs to look up the refund policy and then process a refund.
Instead of doing both with its full token, it delegates to specialized
sub-agents with further-restricted tokens:

```mermaid
sequenceDiagram
    participant Agent as Support Agent
    participant Sub1 as KB Sub-agent
    participant Sub2 as Refund Sub-agent
    participant RS as Resource Server

    Note over Agent: Token: customer_profile/read, order/read,<br/>refund/create, knowledge_base/read<br/>Scoped to C-9172, 10min expiry

    Agent->>Agent: attenuate_token(token,<br/>allowed_resources=["knowledge_base"],<br/>allowed_operations=["read"])
    Note over Agent: + Block 3: resource ∈ [knowledge_base], operation ∈ [read]

    Agent->>Sub1: launch_subagent("Look up refund policy")
    Sub1->>RS: GET /kb/articles?q=refund [attenuated token]
    RS-->>Sub1: [{title: "Refund Policy", ...}]
    Sub1-->>Agent: "Refunds up to $500 auto-approved..."

    Agent->>Agent: attenuate_token(token,<br/>allowed_resources=["refund"],<br/>allowed_operations=["create"],<br/>order_id="ORD-4451",<br/>max_refund_cents=5000)
    Note over Agent: + Block 3: resource ∈ [refund], operation ∈ [create]<br/>+ check if order_id("ORD-4451")<br/>+ check if refund_amount ≤ 5000

    Agent->>Sub2: launch_subagent("Refund $49.99 for damaged widget")
    Sub2->>RS: POST /customers/C-9172/orders/ORD-4451/refund<br/>{amount_cents: 4999} [attenuated token]
    RS-->>Sub2: {status: "approved", amount_cents: 4999}
    Sub2-->>Agent: "Refund of $49.99 approved"
```

The KB sub-agent **cannot** issue refunds — its token only allows
`knowledge_base/read`. The refund sub-agent **cannot** read customer data, access
a different order, or approve more than $50 — all enforced cryptographically by
the token itself, not by trusting the agent's code.

## What Happens When a Token Is Rejected

The resource server validates every request against all blocks in the token.
Here's what enforcement looks like for the refund sub-agent:

```mermaid
sequenceDiagram
    participant Sub as Refund Sub-agent
    participant RS as Resource Server

    Note over Sub: Tries to read customer profile<br/>(not in its allowed_resources)

    Sub->>RS: GET /customers/C-9172 [token]
    RS->>RS: Authorizer checks token blocks:<br/>Block 3 says resource ∈ ["refund"]<br/>but request resource = "customer_profile"
    RS-->>Sub: 403 Forbidden

    Note over Sub: Tries a $600 refund<br/>(exceeds its $50 cap)

    Sub->>RS: POST .../refund {amount_cents: 60000} [token]
    RS->>RS: Block 3 says refund_amount ≤ 5000<br/>but request amount = 60000
    RS-->>Sub: 403 Forbidden

    Note over Sub: Tries $49.99 on the correct order ✓

    Sub->>RS: POST .../ORD-4451/refund {amount_cents: 4999} [token]
    RS->>RS: All checks pass:<br/>✓ resource("refund") ∈ allowed<br/>✓ operation("create") ∈ allowed<br/>✓ customer_id("C-9172") matches<br/>✓ order_id("ORD-4451") matches<br/>✓ 4999 ≤ 5000 (sub-agent cap)<br/>✓ 4999 ≤ 50000 (authority cap)
    RS-->>Sub: 201 Created {status: "approved"}
```

## Architecture

```
agent-biscuits/
├── services/
│   ├── biscuit-server/     # Mints tokens, publishes public key
│   ├── agent-server/       # Runs Claude agents with tool access
│   └── resource-server/    # Protected API — validates tokens on every request
├── packages/
│   └── sdk/                # Client library for minting + attenuation
└── tests/
    └── integration/        # End-to-end tests against live services
```

Three services, all FastAPI, orchestrated with Docker Compose:

| Service | Port | Role |
|---------|------|------|
| **biscuit-server** | 8001 | Generates keypair on startup, mints tokens, serves public key at `/.well-known/biscuit-keys` |
| **agent-server** | 8002 | Receives a task + token, spins up a Claude agent with tools that use the token for API calls |
| **resource-server** | 8003 | Customer support API — validates the Biscuit token on every request using the authorizer |

## Running

```bash
# Start all services
docker compose up --build

# Run integration tests (services must be running)
uv run pytest tests/integration/ -v
```

The integration tests verify the full attenuation chain without needing an
Anthropic API key — they test token minting, authorization enforcement, customer
scoping, read-only attenuation, refund caps, and expiry directly against the
resource server.

## Demo Trust Model (Important)

This repository is a local demo of Biscuit attenuation semantics, not a
production authentication architecture.

- The `biscuit-server` `/mint` endpoint is intentionally unauthenticated in this
  demo.
- Assumption: a single trusted operator is running the stack locally (for
  example on a laptop), and only trusted local processes can call `/mint`.
- If you expose these services beyond a trusted local environment, you must add
  caller authentication/authorization in front of `/mint` (and likely mTLS or
  another service-to-service trust mechanism).

## OAuth + Biscuit (Hybrid Model)

Biscuit is not a replacement for OAuth/OIDC in most real deployments. They
solve different layers of the problem and work well together.

- OAuth/OIDC remains the edge protocol for identity, consent, audience,
  federation, and token lifecycle (introspection/revocation).
- Biscuit is an internal capability token for fine-grained delegation and
  offline attenuation between services/agents.
- Common pattern: validate OAuth at a gateway/STS, mint a short-lived Biscuit
  for the target API, then attenuate that Biscuit for sub-tasks.
- Resource servers verify Biscuit locally for per-request authorization, while
  OAuth remains the system of record for grants and session validity.
- Biscuit is still bearer-style by default, so use short TTLs and pair with
  sender-constrained OAuth (DPoP or mTLS) when replay risk matters.

## Key Concepts

**Biscuit tokens** are bearer tokens built from a chain of cryptographic blocks.
The first block (authority) is signed by the issuer. Subsequent blocks can be
appended by anyone — each one can only add restrictions, never remove them.

**Attenuation** is the act of appending a block. It requires no secret keys.
The client, the agent, or any intermediary can attenuate a token before passing
it along. The restrictions accumulate: every block's checks must pass for a
request to be authorized.

**The authorizer** runs on the resource server. It combines the token's blocks
with facts about the current request (which resource, which operation, which
customer) and evaluates all checks. If any check in any block fails, the
request is denied.

This makes Biscuit tokens ideal for agent delegation chains — each layer of
delegation narrows the token's scope, and no agent can exceed the authority
it was given.
