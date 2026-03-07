from __future__ import annotations

from dataclasses import dataclass

from biscuit_auth import PrivateKey, PublicKey


@dataclass
class KeyEntry:
    private_key: PrivateKey
    public_key: PublicKey
