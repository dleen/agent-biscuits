"""Integration tests for the agent-biscuits service stack.

All tests run against live services (biscuit-server, resource-server,
agent-server).  Each test is independent and creates its own items as needed.
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

import httpx
import pytest
from biscuit_auth import BlockBuilder, PublicKey, UnverifiedBiscuit


def _auth(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def _attenuate(token: str, check: str, public_key: str, params: dict | None = None) -> str:
    """Append a single Datalog check block to a biscuit token."""
    block = BlockBuilder(check) if params is None else BlockBuilder(check, params)
    return UnverifiedBiscuit.from_base64(token).append(block).verify(PublicKey(public_key)).to_base64()  # type: ignore[call-arg]


# ---------------------------------------------------------------------------
# Health checks
# ---------------------------------------------------------------------------


def test_health_checks(
    biscuit_url: str,
    resource_url: str,
    agent_url: str,
) -> None:
    """All three services respond with healthy status."""
    biscuit_resp = httpx.get(f"{biscuit_url}/health")
    assert biscuit_resp.status_code == 200

    resource_resp = httpx.get(f"{resource_url}/health")
    assert resource_resp.status_code == 200
    assert resource_resp.json()["status"] == "ok"

    agent_resp = httpx.get(f"{agent_url}/health")
    assert agent_resp.status_code == 200
    assert agent_resp.json()["status"] == "ok"


# ---------------------------------------------------------------------------
# Mint endpoint
# ---------------------------------------------------------------------------


def test_mint_returns_token(biscuit_http: httpx.Client) -> None:
    """The mint endpoint returns a non-empty base64 token string."""
    resp = biscuit_http.post("/mint", json={"ttl_minutes": 60})
    resp.raise_for_status()
    token = resp.json()["token"]
    assert isinstance(token, str)
    assert len(token) > 0


# ---------------------------------------------------------------------------
# Read operations
# ---------------------------------------------------------------------------


def test_read_customer_and_orders(
    resource_http: httpx.Client,
    read_write_token: str,
) -> None:
    """A valid token can read customer profile and orders."""
    resp = resource_http.get("/customers/C-9172", headers=_auth(read_write_token))
    resp.raise_for_status()
    customer = resp.json()
    assert customer["id"] == "C-9172"
    assert customer["name"] == "Alice Chen"

    resp = resource_http.get("/customers/C-9172/orders", headers=_auth(read_write_token))
    resp.raise_for_status()
    orders = resp.json()
    assert len(orders) > 0
    assert orders[0]["id"] == "ORD-4451"

    resp = resource_http.get(
        "/customers/C-9172/orders/ORD-4451", headers=_auth(read_write_token)
    )
    resp.raise_for_status()
    order = resp.json()
    assert order["id"] == "ORD-4451"
    assert order["total_cents"] == 9999


def test_search_knowledge_base(
    resource_http: httpx.Client,
    read_write_token: str,
) -> None:
    """Knowledge base search returns matching articles."""
    resp = resource_http.get(
        "/kb/articles", headers=_auth(read_write_token), params={"q": "refund"}
    )
    resp.raise_for_status()
    results = resp.json()
    assert len(results) > 0
    assert any("Refund" in a["title"] for a in results)


# ---------------------------------------------------------------------------
# Refund with amount cap
# ---------------------------------------------------------------------------


def test_create_refund(
    resource_http: httpx.Client,
    read_write_token: str,
) -> None:
    """A refund within the max amount succeeds."""
    resp = resource_http.post(
        "/customers/C-9172/orders/ORD-4451/refund",
        headers=_auth(read_write_token),
        json={"amount_cents": 2500, "reason": "damaged item"},
    )
    resp.raise_for_status()
    refund = resp.json()
    assert refund["status"] == "approved"
    assert refund["amount_cents"] == 2500


def test_refund_over_cap_rejected(
    resource_http: httpx.Client,
    read_write_token: str,
) -> None:
    """A refund exceeding max_refund_amount is rejected with 403."""
    resp = resource_http.post(
        "/customers/C-9172/orders/ORD-4451/refund",
        headers=_auth(read_write_token),
        json={"amount_cents": 99999, "reason": "too much"},
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# No token -> 401
# ---------------------------------------------------------------------------


def test_no_token_returns_401(resource_url: str) -> None:
    """Requests without an Authorization header receive 401."""
    resp = httpx.get(f"{resource_url}/customers/C-9172")
    assert resp.status_code == 401


# ---------------------------------------------------------------------------
# Client-side: customer scoping
# ---------------------------------------------------------------------------


def test_customer_attenuation(
    resource_http: httpx.Client,
    read_write_token: str,
    biscuit_public_key: str,
) -> None:
    """A token scoped to customer C-9172 can't access other customers."""
    scoped_token = _attenuate(
        read_write_token, 'check if customer_id("C-9172")', biscuit_public_key
    )

    # Same customer should work
    resp = resource_http.get("/customers/C-9172", headers=_auth(scoped_token))
    resp.raise_for_status()

    # Different customer should be forbidden
    resp = resource_http.get("/customers/C-0000", headers=_auth(scoped_token))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Client-side: read-only attenuation -> write rejected
# ---------------------------------------------------------------------------


def test_read_attenuation(
    resource_http: httpx.Client,
    read_write_token: str,
    biscuit_public_key: str,
) -> None:
    """Attenuating a token to read-only makes refund creation return 403."""
    read_only_token = _attenuate(
        read_write_token,
        'check if operation($o), ["read"].contains($o)',
        biscuit_public_key,
    )

    # Read should still work
    resp = resource_http.get("/customers/C-9172", headers=_auth(read_only_token))
    resp.raise_for_status()

    # Write should be forbidden
    resp = resource_http.post(
        "/customers/C-9172/orders/ORD-4451/refund",
        headers=_auth(read_only_token),
        json={"amount_cents": 100, "reason": "test"},
    )
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Expiry attenuation -> 403
# ---------------------------------------------------------------------------


def test_expiry_attenuation(
    resource_http: httpx.Client,
    read_write_token: str,
    biscuit_public_key: str,
) -> None:
    """A token attenuated with a past expiry is rejected with 403."""
    expiry = datetime.now(UTC) - timedelta(minutes=1)
    expired_token = _attenuate(
        read_write_token,
        "check if time($t), $t < {expiry}",
        biscuit_public_key,
        params={"expiry": expiry},
    )

    resp = resource_http.get("/customers/C-9172", headers=_auth(expired_token))
    assert resp.status_code == 403
