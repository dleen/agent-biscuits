# Biscuit Attenuation DSL for Customer Support Agent Delegation

**Date:** 2026-03-06
**Status:** Draft

## Overview

This document defines the Biscuit token attenuation model for the agent-biscuits PoC. The domain is a **Customer Support Agent** that handles support tickets with access to customer PII, orders, refunds, shipping, and payment methods. Sub-agents receive progressively narrower tokens via cryptographic attenuation — each block can only restrict, never expand, the authority granted by previous blocks.

### Why this domain?

Over-permissioning a support agent has real consequences: leaking PII, issuing unauthorized refunds, modifying shipping on unrelated orders. Hierarchical delegation is natural — a main agent spawns sub-agents for refunds, shipping lookups, and knowledge-base searches, each needing only a sliver of the parent's authority.

---

## 1. Resource Taxonomy

| Resource Type      | Base Path                                      | Operations               | Notes                                    |
| ------------------ | ---------------------------------------------- | ------------------------ | ---------------------------------------- |
| `customer_profile` | `/customers/{customer_id}`                     | `read`, `update`         | PII: name, email, phone, address         |
| `order`            | `/customers/{customer_id}/orders/{order_id}`   | `read`                   | Order details, line items, totals        |
| `refund`           | `/customers/{customer_id}/orders/{order_id}/refund` | `read`, `create`    | Initiate or view refund on an order      |
| `shipping`         | `/customers/{customer_id}/orders/{order_id}/shipping` | `read`, `update`  | Tracking info, address changes           |
| `payment_method`   | `/customers/{customer_id}/payment-methods/{pm_id}` | `read`              | Masked card info, billing address        |
| `knowledge_base`   | `/kb/articles/{article_id}`                    | `read`                   | Support articles — not customer-scoped   |
| `ticket`           | `/tickets/{ticket_id}`                         | `read`, `update`         | Support ticket lifecycle                 |

### Path parameter → ambient fact mapping

| Path parameter   | Ambient fact                  |
| ---------------- | ----------------------------- |
| `{customer_id}`  | `customer_id({customer_id})`  |
| `{order_id}`     | `order_id({order_id})`        |
| `{ticket_id}`    | `ticket_id({ticket_id})`      |

The `knowledge_base` resource is **not customer-scoped** — it has no `customer_id` in its path. This is important for the attenuation chain: a check that requires `customer_id` must exempt `knowledge_base` access.

---

## 2. Biscuit Fact Vocabulary

### Authority facts (baked into the token by the biscuit-server)

| Fact                                              | Meaning                                          |
| ------------------------------------------------- | ------------------------------------------------ |
| `right({resource}, {operation})`                  | Bearer may perform `operation` on `resource` type |
| `max_refund_amount({cents})`                      | Maximum refund amount in cents                   |

**Example authority block facts:**

```
right("customer_profile", "read");
right("customer_profile", "update");
right("order", "read");
right("refund", "read");
right("refund", "create");
right("shipping", "read");
right("shipping", "update");
right("payment_method", "read");
right("knowledge_base", "read");
right("ticket", "read");
right("ticket", "update");
max_refund_amount(50000);
```

### Ambient facts (injected by the resource-server authorizer at request time)

| Fact                       | Source                                  |
| -------------------------- | --------------------------------------- |
| `resource({type})`         | Derived from the matched route          |
| `operation({op})`          | Derived from HTTP method + route        |
| `customer_id({id})`        | Extracted from URL path parameter       |
| `order_id({id})`           | Extracted from URL path parameter       |
| `ticket_id({id})`          | Extracted from URL path parameter       |
| `refund_amount({cents})`   | Extracted from request body (refund create only) |
| `time({timestamp})`        | Current wall-clock time (via `set_time()`)       |

---

## 3. Authorizer Policies (Resource-Server)

The resource-server builds an `AuthorizerBuilder` per request. The pattern extends the existing `require_right` dependency in `resource_server/main.py`.

### Ambient fact injection

```python
builder = AuthorizerBuilder()
builder.set_time()
builder.add_fact(Fact("resource({r})", {"r": resource_type}))
builder.add_fact(Fact("operation({op})", {"op": operation}))

# Path parameters — only added when present in the route
if customer_id:
    builder.add_fact(Fact("customer_id({id})", {"id": customer_id}))
if order_id:
    builder.add_fact(Fact("order_id({id})", {"id": order_id}))
if ticket_id:
    builder.add_fact(Fact("ticket_id({id})", {"id": ticket_id}))

# Request body parameters — only for specific operations
if resource_type == "refund" and operation == "create":
    builder.add_fact(Fact("refund_amount({cents})", {"cents": refund_amount_cents}))
```

### Authorizer allow policy

```
// Base authorization: token must grant the right for this resource+operation
allow if right($r, $o), resource($r), operation($o);
```

### Authorizer deny policy (refund amount cap)

```
// Deny refund creation if amount exceeds token's max
deny if
    resource("refund"),
    operation("create"),
    refund_amount($amount),
    max_refund_amount($max),
    $amount > $max;
```

The authorizer evaluates `deny` rules before `allow` rules. A refund request for $60 against a token with `max_refund_amount(5000)` (i.e., $50.00) will be denied before the `allow` rule is reached.

### Full authorizer Datalog (added via `add_code`)

```datalog
deny if
    resource("refund"),
    operation("create"),
    refund_amount($amount),
    max_refund_amount($max),
    $amount > $max;

allow if right($r, $o), resource($r), operation($o);
```

---

## 4. Attenuation Chain

### Level 0 — Root Token (Platform Operator)

Minted by the biscuit-server. Grants full access to all resource types with an 8-hour TTL and a $500 refund cap.

**Authority block** (block 0, signed by biscuit-server private key):

```datalog
// Identity & metadata
kid("bk1");
environment("production");

// Full resource access
right("customer_profile", "read");
right("customer_profile", "update");
right("order", "read");
right("refund", "read");
right("refund", "create");
right("shipping", "read");
right("shipping", "update");
right("payment_method", "read");
right("knowledge_base", "read");
right("ticket", "read");
right("ticket", "update");

// Refund cap
max_refund_amount(50000);

// 8-hour TTL
check if time($time), $time < 2026-03-06T20:00:00Z;
```

**biscuit-python `MintRequest`:**

```json
{
  "facts": [
    {"name": "right", "terms": ["customer_profile", "read"]},
    {"name": "right", "terms": ["customer_profile", "update"]},
    {"name": "right", "terms": ["order", "read"]},
    {"name": "right", "terms": ["refund", "read"]},
    {"name": "right", "terms": ["refund", "create"]},
    {"name": "right", "terms": ["shipping", "read"]},
    {"name": "right", "terms": ["shipping", "update"]},
    {"name": "right", "terms": ["payment_method", "read"]},
    {"name": "right", "terms": ["knowledge_base", "read"]},
    {"name": "right", "terms": ["ticket", "read"]},
    {"name": "right", "terms": ["ticket", "update"]},
    {"name": "max_refund_amount", "terms": ["50000"]}
  ],
  "ttl_minutes": 480
}
```

> **Note:** The current `MintRequest` model treats all terms as strings. The `max_refund_amount` fact needs integer terms for Datalog comparison (`$amount > $max`). This will require extending the mint API to support typed terms — see [Implementation Note](#implementation-notes) below.

---

### Level 1 — Main Support Agent

The platform operator attenuates the root token to create a token scoped to a specific customer and ticket. The main agent can access all resource types for customer `C-9172` and ticket `TKT-20240306-001`, plus the (unscoped) knowledge base. TTL is narrowed to 1 hour.

**Block 1** (appended by agent-server via `token.append()`):

```datalog
// Scope to customer C-9172 — except knowledge_base which is unscoped
check if
    customer_id("C-9172"),
    resource($r),
    !["knowledge_base"].contains($r);
check if
    resource("knowledge_base");

// Scope to ticket TKT-20240306-001
check if ticket_id("TKT-20240306-001");

// 1-hour TTL (tighter than the authority block's 8hr)
check if time($time), $time < 2026-03-06T13:00:00Z;
```

**Wait — Datalog OR-check pattern.** Biscuit checks are conjunctive (all must pass). To express "customer_id must be C-9172 **OR** resource must be knowledge_base", we cannot use a single `check if` with `or`. Instead we use a **negative constraint** approach:

The check `check if customer_id("C-9172"), resource($r), !["knowledge_base"].contains($r)` would fail for KB requests because `customer_id` isn't provided as an ambient fact for KB routes.

**Corrected approach — use `check if` with alternatives:**

```datalog
// Customer-scoped resources require customer_id("C-9172")
// Knowledge base is exempt (no customer_id in path)
check if resource("knowledge_base");
check if customer_id("C-9172");
```

**Problem:** Both checks must pass (conjunction). For a KB request, `customer_id("C-9172")` would fail because the authorizer doesn't inject `customer_id` for KB routes.

**Correct approach — single check with OR via set operations:**

Biscuit Datalog supports OR within a single `check if` by listing alternative conditions separated by `or`:

```datalog
check if resource("knowledge_base") or customer_id("C-9172");
```

This passes if **either** condition is met. For a KB request, `resource("knowledge_base")` is true. For a customer-scoped request, `customer_id("C-9172")` is true.

**Final Block 1:**

```datalog
// Scope to customer C-9172 OR knowledge_base (which is unscoped)
check if resource("knowledge_base") or customer_id("C-9172");

// Scope to ticket — only applies when ticket_id is in the ambient facts
// (KB and order routes don't have ticket_id, so we need the same OR pattern)
check if resource("knowledge_base") or resource("order") or resource("refund")
         or resource("shipping") or resource("payment_method") or resource("customer_profile")
         or ticket_id("TKT-20240306-001");

// 1-hour TTL
check if time($time), $time < 2026-03-06T13:00:00Z;
```

**Simplified ticket check.** Since `ticket_id` is only an ambient fact on ticket routes, the ticket check is simpler — we just need to ensure that when a ticket *is* being accessed, it's the right one:

```datalog
check if resource("knowledge_base") or customer_id("C-9172");
check if !["ticket"].contains(resource($r)) or ticket_id("TKT-20240306-001");
check if time($time), $time < 2026-03-06T13:00:00Z;
```

**But** Biscuit Datalog doesn't support negation like `!["ticket"].contains(...)` in that form. Let's use the straightforward OR pattern:

**Final Block 1 (definitive):**

```datalog
// Must be accessing customer C-9172's data, or the knowledge base
check if resource("knowledge_base") or customer_id("C-9172");

// If accessing a ticket, it must be this one
check if ticket_id("TKT-20240306-001") or
         resource("customer_profile") or resource("order") or
         resource("refund") or resource("shipping") or
         resource("payment_method") or resource("knowledge_base");

// 1-hour TTL
check if time($time), $time < 2026-03-06T13:00:00Z;
```

**biscuit-python attenuation code:**

```python
from biscuit_auth import Biscuit, BlockBuilder

block = BlockBuilder("""
    check if resource("knowledge_base") or customer_id("C-9172");
    check if ticket_id("TKT-20240306-001") or
             resource("customer_profile") or resource("order") or
             resource("refund") or resource("shipping") or
             resource("payment_method") or resource("knowledge_base");
    check if time($time), $time < {expiration};
""", { "expiration": datetime(2026, 3, 6, 13, 0, 0, tzinfo=UTC) })

attenuated_token = parent_token.append(block)
```

---

### Level 2a — Refund Sub-Agent

The main agent spawns a sub-agent to process a refund on order `ORD-4451`. It can only read refund status and create refunds, capped at $50, with a 5-minute TTL.

**Block 2a** (appended to the Level 1 token):

```datalog
// Only refund operations
check if resource("refund");

// Only on order ORD-4451
check if order_id("ORD-4451");

// Only read and create
check if operation("read") or operation("create");

// Refund amount cap: $50 (5000 cents)
check if refund_amount($amount), $amount <= 5000;
check if operation("read") or refund_amount($amount);

// 5-minute TTL
check if time($time), $time < 2026-03-06T12:05:00Z;
```

**Refinement on refund_amount check.** The `refund_amount` ambient fact is only injected on `refund/create` requests. A `refund/read` request won't have it, so `check if refund_amount($amount), $amount <= 5000` would fail on reads.

**Corrected Block 2a:**

```datalog
// Only refund operations
check if resource("refund");

// Only on order ORD-4451
check if order_id("ORD-4451");

// Only read and create
check if operation("read") or operation("create");

// Refund cap: $50 — only enforced when refund_amount is present (create)
// The authorizer's deny rule handles this via max_refund_amount.
// We add a tighter max_refund_amount here to override the authority's $500 cap.
// But wait — attenuation blocks cannot add authority facts.
// Instead, we use a check:
check if operation("read") or refund_amount($amount), $amount <= 5000;

// 5-minute TTL
check if time($time), $time < 2026-03-06T12:05:00Z;
```

The check `check if operation("read") or refund_amount($amount), $amount <= 5000` means:
- On a read: `operation("read")` is true, check passes.
- On a create with $35 (3500 cents): `refund_amount(3500), 3500 <= 5000` is true, check passes.
- On a create with $60 (6000 cents): `operation("read")` is false, `6000 <= 5000` is false, check **fails**.

> **Note:** The `or` in biscuit Datalog binds loosely — `operation("read") or refund_amount($amount), $amount <= 5000` means `operation("read") or (refund_amount($amount), $amount <= 5000)`. Each alternative in the OR is a full conjunction.

**biscuit-python attenuation code:**

```python
block = BlockBuilder("""
    check if resource("refund");
    check if order_id("ORD-4451");
    check if operation("read") or operation("create");
    check if operation("read") or refund_amount($amount), $amount <= 5000;
    check if time($time), $time < {expiration};
""", { "expiration": datetime(2026, 3, 6, 12, 5, 0, tzinfo=UTC) })

refund_token = level1_token.append(block)
```

---

### Level 2b — Shipping Sub-Agent

Read-only shipping access for order `ORD-4451`, 10-minute TTL.

**Block 2b** (appended to the Level 1 token):

```datalog
// Only shipping resource
check if resource("shipping");

// Only on order ORD-4451
check if order_id("ORD-4451");

// Read-only
check if operation("read");

// 10-minute TTL
check if time($time), $time < 2026-03-06T12:10:00Z;
```

**biscuit-python attenuation code:**

```python
block = BlockBuilder("""
    check if resource("shipping");
    check if order_id("ORD-4451");
    check if operation("read");
    check if time($time), $time < {expiration};
""", { "expiration": datetime(2026, 3, 6, 12, 10, 0, tzinfo=UTC) })

shipping_token = level1_token.append(block)
```

---

### Level 2c — Knowledge Base Sub-Agent

Read-only knowledge base access, 30-minute TTL.

**Block 2c** (appended to the Level 1 token):

```datalog
// Only knowledge_base resource
check if resource("knowledge_base");

// Read-only
check if operation("read");

// 30-minute TTL
check if time($time), $time < 2026-03-06T12:30:00Z;
```

**biscuit-python attenuation code:**

```python
block = BlockBuilder("""
    check if resource("knowledge_base");
    check if operation("read");
    check if time($time), $time < {expiration};
""", { "expiration": datetime(2026, 3, 6, 12, 30, 0, tzinfo=UTC) })

kb_token = level1_token.append(block)
```

---

### Attenuation Chain Summary

```
Block 0 (Authority)          Block 1 (Main Agent)           Block 2a/2b/2c (Sub-Agents)
┌─────────────────────┐      ┌──────────────────────┐       ┌───────────────────────┐
│ right(*, *)         │      │ check customer_id    │       │ check resource        │
│ max_refund 50000    │ ───► │   OR knowledge_base  │ ───►  │ check order_id        │
│ TTL 8hr             │      │ check ticket_id      │       │ check operation       │
│                     │      │   OR non-ticket res   │       │ check refund_amount   │
│ Signed by root key  │      │ TTL 1hr              │       │ TTL 5-30min           │
└─────────────────────┘      └──────────────────────┘       └───────────────────────┘
     Cannot expand ──────────── Can only restrict ──────────── Can only restrict
```

All checks from **all blocks** must pass. Block 2a's `check if resource("refund")` intersects with Block 1's `check if resource("knowledge_base") or customer_id("C-9172")` — the refund sub-agent can only access `refund` resources for customer `C-9172`.

---

## 5. End-to-End Walkthrough: $35 Refund on Order ORD-4451

### Scenario

Customer `C-9172` calls support about ticket `TKT-20240306-001`. The main agent determines a $35 refund is appropriate for order `ORD-4451` and delegates to the refund sub-agent.

### Step 1: Token chain

The refund sub-agent holds a token with 3 blocks:
- **Block 0** (authority): full rights, `max_refund_amount(50000)`, 8hr TTL
- **Block 1** (main agent): scoped to `C-9172` / `TKT-20240306-001`, 1hr TTL
- **Block 2a** (refund agent): scoped to `refund` resource, order `ORD-4451`, read/create, ≤$50, 5min TTL

### Step 2: HTTP request

```
POST /customers/C-9172/orders/ORD-4451/refund
Authorization: Bearer <base64-encoded-biscuit>
Content-Type: application/json

{"amount_cents": 3500, "reason": "Damaged item per ticket TKT-20240306-001"}
```

### Step 3: Resource-server authorizer setup

The resource-server extracts route parameters and builds the authorizer:

```python
builder = AuthorizerBuilder()
builder.set_time()                                              # time(2026-03-06T12:02:30Z)
builder.add_fact(Fact("resource({r})", {"r": "refund"}))        # resource("refund")
builder.add_fact(Fact("operation({op})", {"op": "create"}))     # operation("create")
builder.add_fact(Fact("customer_id({id})", {"id": "C-9172"}))   # customer_id("C-9172")
builder.add_fact(Fact("order_id({id})", {"id": "ORD-4451"}))    # order_id("ORD-4451")
builder.add_fact(Fact("refund_amount({c})", {"c": 3500}))       # refund_amount(3500)

builder.add_code("""
    deny if resource("refund"), operation("create"),
           refund_amount($amount), max_refund_amount($max),
           $amount > $max;
    allow if right($r, $o), resource($r), operation($o);
""")
```

### Step 4: Authorization checks

The authorizer verifies every check from every block plus the authorizer's own policies.

| # | Check | Ambient facts used | Result |
|---|-------|--------------------|--------|
| **Block 0** | | | |
| 0.1 | `check if time($time), $time < 2026-03-06T20:00:00Z` | `time(2026-03-06T12:02:30Z)` | PASS (12:02 < 20:00) |
| **Block 1** | | | |
| 1.1 | `check if resource("knowledge_base") or customer_id("C-9172")` | `customer_id("C-9172")` | PASS (second alternative matches) |
| 1.2 | `check if ticket_id("TKT-20240306-001") or resource("customer_profile") or resource("order") or resource("refund") or ...` | `resource("refund")` | PASS (`resource("refund")` matches) |
| 1.3 | `check if time($time), $time < 2026-03-06T13:00:00Z` | `time(2026-03-06T12:02:30Z)` | PASS (12:02 < 13:00) |
| **Block 2a** | | | |
| 2a.1 | `check if resource("refund")` | `resource("refund")` | PASS |
| 2a.2 | `check if order_id("ORD-4451")` | `order_id("ORD-4451")` | PASS |
| 2a.3 | `check if operation("read") or operation("create")` | `operation("create")` | PASS (second alternative) |
| 2a.4 | `check if operation("read") or refund_amount($amount), $amount <= 5000` | `refund_amount(3500)` | PASS (3500 <= 5000) |
| 2a.5 | `check if time($time), $time < 2026-03-06T12:05:00Z` | `time(2026-03-06T12:02:30Z)` | PASS (12:02 < 12:05) |
| **Authorizer deny** | | | |
| D.1 | `deny if resource("refund"), operation("create"), refund_amount($amount), max_refund_amount($max), $amount > $max` | `refund_amount(3500)`, `max_refund_amount(50000)` | NOT TRIGGERED (3500 < 50000) |
| **Authorizer allow** | | | |
| A.1 | `allow if right($r, $o), resource($r), operation($o)` | `resource("refund")`, `operation("create")`, `right("refund", "create")` from Block 0 | PASS |

**Result: Authorized.** The $35 refund proceeds.

### What if the refund were $60?

Check 2a.4 would fail: `refund_amount(6000), 6000 <= 5000` is false, and `operation("read")` is also false for a create operation. Authorization fails at Block 2a — the sub-agent's own restriction catches it before the authorizer's deny rule (which uses the authority's $500 cap) is even relevant.

### What if the sub-agent tried to access shipping?

Check 2a.1 would fail: `resource("shipping")` does not match `check if resource("refund")`. Authorization fails at Block 2a.

---

## 6. Security Analysis

### Blast Radius Table

| Token Level | Can Access | Cannot Access | Max Refund | TTL | Blast Radius |
|-------------|-----------|---------------|------------|-----|-------------|
| **L0 (Root)** | All 7 resource types, all operations, all customers | Nothing restricted (except refund cap) | $500 | 8hr | Full platform — compromise leaks all customer PII, enables mass refunds |
| **L1 (Main Agent)** | All 7 resource types for customer C-9172 only; ticket TKT-20240306-001 only | Other customers' data; other tickets | $500 | 1hr | Single customer's data — PII, orders, payment methods for C-9172 only |
| **L2a (Refund)** | `refund` read/create on order ORD-4451 for C-9172 | All other resources; other orders; refund > $50 | $50 | 5min | Single refund on one order — max financial exposure $50 |
| **L2b (Shipping)** | `shipping` read on order ORD-4451 for C-9172 | All writes; all other resources; other orders | N/A | 10min | Read-only shipping info for one order |
| **L2c (KB)** | `knowledge_base` read | All customer data; all writes | N/A | 30min | Public knowledge articles only — zero customer data exposure |

### What each sub-agent explicitly **cannot** do

**Refund sub-agent (L2a):**
- Read customer profile (PII) — blocked by `check if resource("refund")`
- Read payment methods — blocked by `check if resource("refund")`
- Update shipping address — blocked by `check if resource("refund")`
- Issue refund > $50 — blocked by `check if ... refund_amount($amount), $amount <= 5000`
- Issue refund on a different order — blocked by `check if order_id("ORD-4451")`
- Access a different customer — blocked by Block 1's `check if ... customer_id("C-9172")`
- Operate after 5 minutes — blocked by Block 2a's TTL check

**Shipping sub-agent (L2b):**
- Read customer profile (PII) — blocked by `check if resource("shipping")`
- Read or create refunds — blocked by `check if resource("shipping")`
- Update shipping address — blocked by `check if operation("read")`
- Access a different order — blocked by `check if order_id("ORD-4451")`
- Access a different customer — blocked by Block 1's customer check

**KB sub-agent (L2c):**
- Access ANY customer data — blocked by `check if resource("knowledge_base")`
- Write to the knowledge base — blocked by `check if operation("read")`
- Access tickets, orders, refunds, profiles — blocked by resource check

### Defense in depth

Each restriction is enforced **cryptographically**. An attenuated block can only add checks — it cannot remove `right()` facts from the authority block or remove checks from earlier blocks. Even if a sub-agent's code is fully compromised, it cannot:

1. **Forge a wider token** — attenuation blocks are signed with the token's internal key chain; only the authority block is signed by the root key.
2. **Remove restrictions** — the Biscuit format is append-only; blocks cannot be deleted.
3. **Extend TTL** — a new block's TTL check can only be equal to or tighter than the enclosing block's check, because all checks must pass.
4. **Exceed refund caps** — the sub-agent's own check (`$amount <= 5000`) is stricter than the authority's `max_refund_amount(50000)`, and both are enforced.

---

## Implementation Notes

### Typed terms in MintRequest

The current `MintRequest.FactDef` model uses `terms: list[str]`. For the `max_refund_amount` fact to work with Datalog integer comparison (`$amount > $max`), the mint API needs to support integer terms. Options:

1. **Tagged union terms** — `terms: list[str | int]` with Pydantic discriminated union
2. **Typed term objects** — `terms: list[{"type": "string"|"integer", "value": ...}]`
3. **Convention-based** — terms matching `^\d+$` are automatically treated as integers

Option 1 is simplest and sufficient for the PoC. The `_build_fact` function already uses parameterized `Fact()` construction, which handles type-safe substitution.

### Attenuation API

The agent-server needs an endpoint to attenuate tokens:

```
POST /attenuate
Authorization: Bearer <parent-token>
Content-Type: application/json

{
  "checks": [
    "check if resource(\"refund\")",
    "check if order_id(\"ORD-4451\")",
    "check if operation(\"read\") or operation(\"create\")",
    "check if operation(\"read\") or refund_amount($amount), $amount <= 5000",
    "check if time($time), $time < 2026-03-06T12:05:00Z"
  ]
}
```

The endpoint deserializes the parent token (no signature verification needed — attenuation works on any valid Biscuit), appends a new block with the provided checks, and returns the attenuated token. The resource-server verifies the full chain at request time.

### `BlockBuilder` usage

biscuit-python's `BlockBuilder` accepts Datalog code as a string with parameter substitution:

```python
from biscuit_auth import BlockBuilder
from datetime import datetime, UTC

block = BlockBuilder(
    "check if time($time), $time < {exp};",
    {"exp": datetime(2026, 3, 6, 12, 5, 0, tzinfo=UTC)}
)
attenuated = parent_token.append(block)
```

The `{exp}` placeholder is replaced with a properly typed Datalog value — `datetime` objects become Datalog `date` values, integers stay as integers, strings are quoted. This is the same pattern used in `mint.py:_build_fact`.
