"""Rechargement transactionnel de la configuration locale."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

MAX_CONFIG_BYTES = 1024 * 1024
CONFIG_FILES = ("profiles.yaml", "providers.yaml")
Snapshot = tuple[bytes | None, bytes | None]


def profiles_file(directory: Path, profiles_dir: Path | None = None) -> Path:
    """Le profiles.yaml en vigueur : celui du dossier dédié dès qu'il existe,
    sinon celui de la configuration.
    """
    if profiles_dir is not None:
        dedicated = profiles_dir / CONFIG_FILES[0]
        if dedicated.exists() or dedicated.is_symlink():
            return dedicated
    return directory / CONFIG_FILES[0]


def snapshot(directory: Path, profiles_dir: Path | None = None) -> Snapshot:
    def read(path: Path) -> bytes | None:
        try:
            with path.open("rb") as stream:
                raw = stream.read(MAX_CONFIG_BYTES + 1)
        except FileNotFoundError:
            return None
        if len(raw) > MAX_CONFIG_BYTES:
            raise ValueError("configuration trop volumineuse")
        return raw

    return read(profiles_file(directory, profiles_dir)), read(directory / CONFIG_FILES[1])


class ConfigGate:
    """Laisse finir les requêtes en cours avant de commuter les fournisseurs."""

    def __init__(self) -> None:
        self.condition = asyncio.Condition()
        self.readers = 0
        self.writers = 0
        self.writing = False

    @asynccontextmanager
    async def read(self) -> AsyncIterator[None]:
        async with self.condition:
            await self.condition.wait_for(lambda: not self.writing and not self.writers)
            self.readers += 1
        try:
            yield
        finally:
            async with self.condition:
                self.readers -= 1
                self.condition.notify_all()

    @asynccontextmanager
    async def write(self) -> AsyncIterator[None]:
        async with self.condition:
            self.writers += 1
            try:
                await self.condition.wait_for(lambda: not self.writing and not self.readers)
                self.writing = True
            finally:
                self.writers -= 1
                self.condition.notify_all()
        try:
            yield
        finally:
            async with self.condition:
                self.writing = False
                self.condition.notify_all()
