import logging
from contextlib import asynccontextmanager

from biscuit_auth import KeyPair
from fastapi import FastAPI

from .keys import KeyEntry
from .mint import MintRequest, MintResponse, mint_token

logger = logging.getLogger(__name__)


@asynccontextmanager
async def lifespan(app: FastAPI):
    kp = KeyPair()
    app.state.key = KeyEntry(private_key=kp.private_key, public_key=kp.public_key)
    logger.info("Generated fresh in-memory biscuit keypair")
    yield


APP = FastAPI(lifespan=lifespan)


@APP.get("/.well-known/biscuit-keys")
async def biscuit_keys():
    key = APP.state.key
    return {"public_key": repr(key.public_key)}


@APP.post("/mint")
async def mint(body: MintRequest) -> MintResponse:
    key = APP.state.key
    return mint_token(key, req=body)


@APP.get("/health")
async def healthcheck() -> str:
    return "OK"
