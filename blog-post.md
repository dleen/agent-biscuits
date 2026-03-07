# Don't Trust the Sub-Agent: Biscuit Tokens for Agentic Least-Privilege

Your AI agent just spawned a sub-agent to look up a knowledge base article. That sub-agent is holding the same API token as the parent — one that can also issue refunds, read customer PII, and modify orders. The sub-agent only needed to *read*. You just gave it the keys to the kingdom.

This is the authorization gap in agentic systems today: **agents delegate freely, but tokens don't attenuate.** Every sub-agent, every tool call, every hop in the chain carries the same broad credentials the user started with. The further you get from the human, the more trust you're placing in code that has less and less context about what it should actually be doing.

The standard fix? Hope the LLM follows its system prompt. That's behavioral trust, not cryptographic enforcement.

[Biscuit tokens](https://www.biscuitsec.org/) offer a better primitive. They're bearer tokens with a unique property: **anyone can add restrictions, but nobody can remove them.** Each hop in an agent chain can narrow the token's scope — and the narrowing is cryptographically irreversible. No callback to the issuer. No shared secret. Just append a block and pass it on.

I built [a demo](https://github.com/dleen/agent-biscuits) to show what this looks like in practice.

## The Setup: A Customer Support Agent

The scenario is straightforward. A customer — Alice Chen — received a damaged item and wants a refund. A support agent handles it, but company policy says refund operations must go through a dedicated sub-agent with restricted permissions.

Three services:

- **Biscuit Server** — mints tokens, publishes its public key at `/.well-known/biscuit-keys`
- **Agent Server** — runs Claude-powered agents, attenuates tokens before delegating
- **Resource Server** — protected API (customers, orders, refunds, knowledge base), validates every request against the token

The interesting part isn't the services themselves. It's what happens to the token at each step.

## Layer 1: Minting — The Broadest Token

The biscuit server mints a token with the full set of support-agent rights:

```datalog
right("customer_profile", "read");
right("order", "read");
right("refund", "create");
right("knowledge_base", "read");
max_refund_amount(50000);   // $500 hard cap
check if time($time), $time < {expiration};
```

This is the authority block — signed by the root private key. It defines the ceiling. No subsequent attenuation can grant rights beyond this.

## Layer 2: Client-Side — Scoping to the Session

Before handing the token to the agent, the client narrows it to this specific customer and session:

```python
# Scope to Alice's customer ID
check = 'check if customer_id("C-9172") or resource("knowledge_base")'
biscuit = biscuit.append(BlockBuilder(check))

# Add a 10-minute expiry
check = f"check if time($t), $t < {ten_minutes_from_now}"
biscuit = biscuit.append(BlockBuilder(check))
```

The token now has three blocks: Authority + Customer Scope + Expiry. The agent can only access Alice's data, and the token dies in 10 minutes. These restrictions are cryptographically sealed — the agent cannot undo them.

## Layer 3: Agent-Side — Least-Privilege Sub-Agents

This is where it gets interesting. The support agent looks up Alice's profile, finds the order, checks the knowledge base, then decides a refund is warranted. But instead of issuing the refund directly, it spawns a sub-agent with a *further-attenuated* token:

```mermaid
sequenceDiagram
    participant Client as Client App
    participant BS as Biscuit Server
    participant AS as Support Agent
    participant Sub as Refund Sub-Agent
    participant RS as Resource Server

    Client->>BS: POST /mint
    BS-->>Client: Token (authority block)

    Client->>Client: Attenuate: customer_id("C-9172") + 10min TTL
    Client->>AS: Launch agent with scoped token

    AS->>RS: GET /customers/C-9172 (token: 3 blocks)
    RS-->>AS: ✅ Alice Chen's profile

    AS->>RS: GET /customers/C-9172/orders/ORD-4451 (token: 3 blocks)
    RS-->>AS: ✅ Order details ($99.99 Deluxe Widget Set)

    AS->>RS: GET /kb/articles?q=damaged (token: 3 blocks)
    RS-->>AS: ✅ Damaged Items policy

    Note over AS: Refund needed. Attenuate token for sub-agent.

    AS->>AS: Append block: resource("refund"), operation("create"),<br/>order_id("ORD-4451"), max_refund ≤ $50

    AS->>Sub: Launch sub-agent with 4-block token

    Sub->>RS: POST /orders/ORD-4451/refund $50 (token: 4 blocks)
    Note over RS: ✅ right("refund","create") exists<br/>✅ customer_id("C-9172")<br/>✅ order_id("ORD-4451")<br/>✅ $50 ≤ $50 cap<br/>✅ within TTL
    RS-->>Sub: 201 Created — refund approved
```

The attenuation code is simple — it just appends Datalog checks to the existing token:

```python
def attenuate_token(token, public_key, *, allowed_resources,
                    allowed_operations, order_id=None,
                    max_refund_cents=None):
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
```

The refund sub-agent gets a token that can *only* create a refund on order ORD-4451, for customer C-9172, capped at $50, expiring in 10 minutes. It mathematically cannot read customer PII, browse other orders, or issue a larger refund. Not because the system prompt says so — because the *cryptography* says so.

## What the Sub-Agent *Can't* Do

Here's the blast radius table — what each token level permits:

| Level | Can Access | Cannot Access | Max Refund |
|-------|-----------|---------------|------------|
| L0 (Minted) | All resource types, all customers | — | $500 |
| L1 (Support Agent) | All resources for C-9172 only | Other customers | $500 |
| L2 (Refund Sub-Agent) | `refund/create` on ORD-4451 only | Customer PII, other orders, KB | $50 |

If the sub-agent's LLM goes off-script and tries to read Alice's profile:

```
GET /customers/C-9172
→ 403 Forbidden (token only allows resource("refund"))
```

If a prompt injection tries to issue a $10,000 refund:

```
POST /orders/ORD-4451/refund  {"amount_cents": 1000000}
→ 403 Forbidden (refund_amount > max_refund_amount)
```

If something tries to remove the restrictions:

```
→ Impossible. Blocks are append-only, each signed with a chained ephemeral key.
```

## Why Biscuits, Not JWTs?

JWTs are immutable. A JWT that says "Alice, full access" says exactly that at every hop. To narrow the scope, you'd need to call back to the issuer for a new token — which defeats the purpose of decentralized delegation.

Biscuits solve this with three properties:

1. **Offline attenuation.** Any holder can append a restriction block without calling the issuer. This is an O(1) local crypto operation (sign a block with an ephemeral key).
2. **Append-only structure.** Each block is signed with a key chained from the previous block. You can only add restrictions, never remove them.
3. **Single verification key.** Every service verifies tokens with the same root public key, fetched from `/.well-known/biscuit-keys`. No shared secrets.

As [Thomas Ptacek put it](https://fly.io/blog/api-tokens-a-tedious-survey/#biscuits), Biscuits are "what you'd get if you sat down to write an over-long blog post, did all the research, and then decided instead to write a cryptographic token to address the shortcomings of every other token." They build on Google's Macaroons but replace HMAC chains with public-key cryptography and replace simple boolean caveats with Datalog — a logic language where [rendered caveats read like policy documents](https://www.biscuitsec.org/).

## The Verification Side

The resource server doesn't need to know about agents or delegation chains. It just verifies the token against the current request:

```python
def authorize(authorization, public_key, *, resource, operation,
              customer_id=None, order_id=None, refund_amount_cents=None):
    token = Biscuit.from_base64(authorization.removeprefix("Bearer "), public_key)

    builder = AuthorizerBuilder()
    builder.set_time()
    builder.add_fact(Fact("resource({r})", {"r": resource}))
    builder.add_fact(Fact("operation({o})", {"o": operation}))
    if customer_id:
        builder.add_fact(Fact("customer_id({c})", {"c": customer_id}))
    if order_id:
        builder.add_fact(Fact("order_id({o})", {"o": order_id}))
    if refund_amount_cents:
        builder.add_fact(Fact("refund_amount({a})", {"a": refund_amount_cents}))

    builder.add_code("""
        deny if resource("refund"), operation("create"),
               refund_amount($amount), max_refund_amount($max), $amount > $max;
        allow if right($r, $o), resource($r), operation($o);
    """)

    auth = builder.build(token)
    auth.authorize()  # Raises AuthorizationError if any check fails
```

The authorizer injects facts about *this* request (what resource, what operation, which customer). Biscuit evaluates everything in a single Datalog pass — the authority facts, every attenuation block's checks, and the authorizer's allow/deny policies. All checks from all blocks must pass. One failure anywhere → rejected.

## Why Attenuate Sub-Agents but Not the Lead Agent?

This isn't a moral judgment about trust — it's the [Principle of Least Privilege](https://arxiv.org/abs/2602.11865) applied to dynamic systems. The lead agent has a direct relationship with the human user: its behavior is closest to the source of oversight, and it's directly accountable for the outcome. As the chain lengthens (A → B → C), the human's ability to monitor what's happening drops off sharply.

Each delegation also introduces a new point of potential failure. A compromised or confused sub-agent three levels deep may not understand the overarching safety constraints of the original goal — the paper [*Intelligent AI Delegation*](https://arxiv.org/abs/2602.11865) calls this *semantic drift*. But it doesn't matter how much context is lost if the token itself enforces the boundaries. A sub-agent that can only issue a $50 refund on one specific order can only fail within that sandbox, regardless of what its LLM decides to try.

The lead agent needs broad permissions because it's solving a broad problem — understanding the customer's situation, looking up data, deciding what to do. The sub-agent needs narrow permissions because it's executing a narrow, verifiable sub-task. The token should reflect that.

## The Bigger Picture

Today's agent frameworks treat authorization as an afterthought — the agent gets a token at the start and every sub-agent, tool call, and downstream request reuses it unchanged. This is the token equivalent of running everything as root.

Biscuit tokens flip this. Every delegation point becomes an attenuation point. The token *shrinks* as it moves through the system:

```
User          → broad authority (all support operations)
  Agent       → scoped to one customer, time-limited
    Sub-agent → one operation, one order, capped amount, tighter TTL
```

No service in the chain needs to call back to the issuer. No service needs to trust the LLM's behavior. The restrictions are in the token itself, verified locally with a public key.

As Fly.io [found with Macaroons](https://fly.io/blog/operationalizing-macaroons/): you're "only ever transmitting the least amount of privilege needed for what you're actually doing, even if the token you were issued was an admin token." That's least-privilege by construction, not by convention.

For agents spawning agents spawning agents, that's the only kind that counts.

---

*The [demo code](https://github.com/dleen/agent-biscuits) runs three services in Docker Compose with a browser UI that streams token lifecycle events, tool calls, and sub-agent spawns in real time. The [Biscuit spec](https://www.biscuitsec.org/) has implementations in Rust, Go, Python, Java, and more.*
