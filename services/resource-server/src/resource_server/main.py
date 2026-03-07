from __future__ import annotations

import os
from contextlib import asynccontextmanager
from typing import Annotated

import httpx
from biscuit_auth import AuthorizationError, AuthorizerBuilder, Biscuit, Fact, PublicKey
from fastapi import Depends, FastAPI, Header, HTTPException, Request, status
from pydantic import BaseModel

BISCUIT_SERVER_URL = os.environ.get("BISCUIT_SERVER_URL", "http://biscuit-server:8000")


@asynccontextmanager
async def lifespan(app: FastAPI):
    async with httpx.AsyncClient() as client:
        resp = await client.get(f"{BISCUIT_SERVER_URL}/.well-known/biscuit-keys")
        resp.raise_for_status()
        app.state.public_key = PublicKey(resp.json()["public_key"])  # type: ignore[call-arg]
    yield


app = FastAPI(title="Resource Server", lifespan=lifespan)


# ---------------------------------------------------------------------------
# Auth
# ---------------------------------------------------------------------------


def get_public_key(request: Request) -> PublicKey:
    return request.app.state.public_key


def authorize(
    authorization: str | None,
    public_key: PublicKey,
    *,
    resource: str,
    operation: str,
    customer_id: str | None = None,
    order_id: str | None = None,
    refund_amount_cents: int | None = None,
) -> None:
    if not authorization or not authorization.startswith("Bearer "):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Bearer token required")
    token_str = authorization.removeprefix("Bearer ")

    try:
        token = Biscuit.from_base64(token_str, public_key)
    except Exception:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid token signature")

    builder = AuthorizerBuilder()
    builder.set_time()  # type: ignore[attr-defined]
    builder.add_fact(Fact("resource({r})", {"r": resource}))
    builder.add_fact(Fact("operation({o})", {"o": operation}))
    if customer_id is not None:
        builder.add_fact(Fact("customer_id({c})", {"c": customer_id}))
    if order_id is not None:
        builder.add_fact(Fact("order_id({o})", {"o": order_id}))
    if refund_amount_cents is not None:
        builder.add_fact(Fact("refund_amount({a})", {"a": refund_amount_cents}))

    builder.add_code(
        """
        deny if
            resource("refund"),
            operation("create"),
            refund_amount($amount),
            max_refund_amount($max),
            $amount > $max;
        allow if right($r, $o), resource($r), operation($o);
        """
    )

    auth = builder.build(token)
    try:
        auth.authorize()
    except AuthorizationError:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Token lacks required right")


# ---------------------------------------------------------------------------
# Mock data
# ---------------------------------------------------------------------------

CUSTOMERS: dict[str, dict] = {
    "C-9172": {
        "id": "C-9172",
        "name": "Alice Chen",
        "email": "alice.chen@example.com",
        "phone": "+1-555-0192",
        "member_since": "2022-01-15",
    }
}

ORDERS: dict[str, dict[str, dict]] = {
    "C-9172": {
        "ORD-4451": {
            "id": "ORD-4451",
            "customer_id": "C-9172",
            "status": "delivered",
            "items": [
                {
                    "sku": "WIDGET-DLX-100",
                    "name": "Deluxe Widget Set",
                    "qty": 1,
                    "unit_price_cents": 9999,
                }
            ],
            "total_cents": 9999,
            "created_at": "2024-03-01T10:00:00Z",
        }
    }
}

REFUNDS: dict[str, dict] = {}

KB_ARTICLES: list[dict] = [
    {
        "id": "KB-001",
        "title": "Return Policy",
        "content": (
            "Items can be returned within 30 days of delivery. "
            "Items must be in original, undamaged condition with original packaging."
        ),
    },
    {
        "id": "KB-002",
        "title": "Refund Policy",
        "content": (
            "Refunds are processed within 3-5 business days to the original payment method. "
            "Refunds up to $500 can be approved automatically. "
            "Larger refunds require manager review."
        ),
    },
    {
        "id": "KB-003",
        "title": "Damaged Items",
        "content": (
            "If you received a damaged item, contact support within 7 days of delivery. "
            "We will arrange a replacement or full refund at no extra cost. "
            "Please keep the damaged item until the case is resolved."
        ),
    },
]


# ---------------------------------------------------------------------------
# Request bodies
# ---------------------------------------------------------------------------


class RefundRequest(BaseModel):
    amount_cents: int
    reason: str


# ---------------------------------------------------------------------------
# Routes
# ---------------------------------------------------------------------------


@app.get("/health")
async def health():
    return {"status": "ok", "service": "resource-server"}


@app.get("/customers/{customer_id}")
async def get_customer_profile(
    customer_id: str,
    authorization: Annotated[str | None, Header()] = None,
    public_key: PublicKey = Depends(get_public_key),
):
    authorize(
        authorization,
        public_key,
        resource="customer_profile",
        operation="read",
        customer_id=customer_id,
    )
    if customer_id not in CUSTOMERS:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Customer not found")
    return CUSTOMERS[customer_id]


@app.get("/customers/{customer_id}/orders")
async def list_orders(
    customer_id: str,
    authorization: Annotated[str | None, Header()] = None,
    public_key: PublicKey = Depends(get_public_key),
):
    authorize(
        authorization,
        public_key,
        resource="order",
        operation="read",
        customer_id=customer_id,
    )
    orders = ORDERS.get(customer_id, {})
    return list(orders.values())


@app.get("/customers/{customer_id}/orders/{order_id}")
async def get_order(
    customer_id: str,
    order_id: str,
    authorization: Annotated[str | None, Header()] = None,
    public_key: PublicKey = Depends(get_public_key),
):
    authorize(
        authorization,
        public_key,
        resource="order",
        operation="read",
        customer_id=customer_id,
        order_id=order_id,
    )
    order = ORDERS.get(customer_id, {}).get(order_id)
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    return order


@app.post(
    "/customers/{customer_id}/orders/{order_id}/refund",
    status_code=status.HTTP_201_CREATED,
)
async def create_refund(
    customer_id: str,
    order_id: str,
    body: RefundRequest,
    authorization: Annotated[str | None, Header()] = None,
    public_key: PublicKey = Depends(get_public_key),
):
    authorize(
        authorization,
        public_key,
        resource="refund",
        operation="create",
        customer_id=customer_id,
        order_id=order_id,
        refund_amount_cents=body.amount_cents,
    )
    if ORDERS.get(customer_id, {}).get(order_id) is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Order not found")
    key = f"{customer_id}:{order_id}"
    refund = {
        "customer_id": customer_id,
        "order_id": order_id,
        "amount_cents": body.amount_cents,
        "reason": body.reason,
        "status": "approved",
    }
    REFUNDS[key] = refund
    return refund


@app.get("/kb/articles")
async def list_kb_articles(
    q: str | None = None,
    authorization: Annotated[str | None, Header()] = None,
    public_key: PublicKey = Depends(get_public_key),
):
    authorize(authorization, public_key, resource="knowledge_base", operation="read")
    if q:
        q_lower = q.lower()
        return [
            a
            for a in KB_ARTICLES
            if q_lower in a["title"].lower() or q_lower in a["content"].lower()
        ]
    return KB_ARTICLES
