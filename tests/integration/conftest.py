"""Pytest fixtures for agent-biscuits integration tests."""

from __future__ import annotations

import os
from typing import Generator

import httpx
import pytest


@pytest.fixture(scope="session")
def biscuit_url() -> str:
    return os.environ.get("BISCUIT_URL", "http://localhost:8001")


@pytest.fixture(scope="session")
def resource_url() -> str:
    return os.environ.get("RESOURCE_URL", "http://localhost:8003")


@pytest.fixture(scope="session")
def agent_url() -> str:
    return os.environ.get("AGENT_URL", "http://localhost:8002")


@pytest.fixture(scope="session")
def biscuit_http(biscuit_url: str) -> Generator[httpx.Client, None, None]:
    with httpx.Client(base_url=biscuit_url) as client:
        yield client


@pytest.fixture(scope="session")
def resource_http(resource_url: str) -> Generator[httpx.Client, None, None]:
    with httpx.Client(base_url=resource_url) as client:
        yield client


@pytest.fixture(scope="session")
def biscuit_public_key(biscuit_url: str) -> str:
    """Fetch the public key string from the biscuit-server."""
    response = httpx.get(f"{biscuit_url}/.well-known/biscuit-keys", timeout=5)
    response.raise_for_status()
    return response.json()["public_key"]


@pytest.fixture(scope="session", autouse=True)
def require_services(biscuit_url: str, resource_url: str, agent_url: str) -> None:
    """Skip all tests if any service is unreachable."""
    for url, name in [
        (biscuit_url, "biscuit-server"),
        (resource_url, "resource-server"),
        (agent_url, "agent-server"),
    ]:
        try:
            httpx.get(f"{url}/health", timeout=2).raise_for_status()
        except (httpx.HTTPError, OSError) as exc:
            pytest.skip(f"{name} not reachable at {url}: {exc}")


@pytest.fixture(scope="session")
def read_write_token(biscuit_http: httpx.Client) -> str:
    """Pre-minted support-agent token with full authority."""
    resp = biscuit_http.post("/mint", json={"ttl_minutes": 60})
    resp.raise_for_status()
    return resp.json()["token"]
