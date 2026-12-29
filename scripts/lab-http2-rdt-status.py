"""Suivi en lecture seule d'une tâche RDT existante, sans remise de liens."""

from __future__ import annotations

import asyncio
import sys
import time
from uuid import UUID

from ddl_bridge.config import load_settings
from ddl_bridge.integrations.rdt import RdtClient


async def main():
    if len(sys.argv) != 4 or sys.argv[2] not in ("radarr", "sonarr"):
        raise ValueError("usage: script GUID radarr|sonarr timeout_secondes")
    guid = str(UUID(sys.argv[1]))
    category = sys.argv[2]
    deadline = time.monotonic() + int(sys.argv[3])
    settings = load_settings()
    client = RdtClient(
        settings.rdt_base_url,
        settings.rdt_username,
        settings.rdt_password,
        timeout=settings.rdt_timeout,
    )
    try:
        while time.monotonic() < deadline:
            response = await client._call("GET", f"/Api/Torrents/Get/{guid}")
            if response.status != 200:
                print(f"RDT HTTP {response.status}")
                return 1
            task = response.json()
            if (
                str(task.get("torrentId", "")).lower() != guid
                or task.get("category") != category
                or task.get("type") not in (2, "Ddl")
            ):
                print("Identité, catégorie ou type DDL inattendu")
                return 1
            downloads = task.get("downloads")
            if not isinstance(downloads, list) or "completed" not in task or "error" not in task:
                print("Réponse incomplète")
                return 1
            errors = bool(task["error"]) or any(d.get("error") for d in downloads)
            completed = bool(task["completed"])
            print(
                f"{guid} {category} links={len(downloads)} completed={completed} error={errors}",
                flush=True,
            )
            if errors:
                return 1
            if completed:
                return 0 if downloads else 1
            await asyncio.sleep(5)
        print("Délai dépassé")
        return 1
    finally:
        await client.close()


if __name__ == "__main__":
    try:
        sys.exit(asyncio.run(main()))
    except Exception as exc:
        # Aucun message d'exception RDT susceptible de porter un lien ou secret.
        raise SystemExit(f"Suivi interrompu ({type(exc).__name__})") from None
