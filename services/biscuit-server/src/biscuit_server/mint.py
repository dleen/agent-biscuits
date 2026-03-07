"""Biscuit token minting."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from biscuit_auth import BiscuitBuilder
from pydantic import BaseModel, Field

from .keys import KeyEntry

# Fixed support-agent authority — the server decides what a support agent can do.
AUTHORITY_DATALOG = """
right("customer_profile", "read");
right("order", "read");
right("refund", "create");
right("knowledge_base", "read");
max_refund_amount(50000);
check if time($time), $time < {expiration};
"""


class MintRequest(BaseModel):
    ttl_minutes: int = Field(default=60, ge=1, le=1440)


class MintResponse(BaseModel):
    token: str
    expires_at: str


def mint_token(key: KeyEntry, *, req: MintRequest) -> MintResponse:
    """Build and sign a Biscuit token with fixed support-agent authority."""
    exp_time = datetime.now(tz=UTC) + timedelta(minutes=req.ttl_minutes)
    builder = BiscuitBuilder(AUTHORITY_DATALOG, {"expiration": exp_time})
    token = builder.build(key.private_key)
    return MintResponse(token=token.to_base64(), expires_at=exp_time.isoformat())
