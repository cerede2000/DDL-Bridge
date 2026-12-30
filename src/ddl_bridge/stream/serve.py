"""Réponses HTTP servies par le cache (RFC 9110, plages d'octets).

- ``HEAD`` et ``GET`` sans plage : 200 ;
- une plage fermée, ouverte ou suffixe : 206 et ``Content-Range`` ;
- plage hors du fichier, ou plusieurs plages : 416 (la RFC autorise à refuser) ;
- syntaxe ou unité inconnue, ``If-Range`` périmé : la plage est ignorée, 200.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Callable

from fastapi import Response
from fastapi.responses import StreamingResponse

from ddl_bridge.stream.cache import BlockCache, CachedFile, CacheError

log = logging.getLogger("ddl_bridge.cache")

MAX_READERS = 16
_SINGLE = re.compile(r"(\d{0,18})-(\d{0,18})")
_STATUS = {
    "lien_expire": 502,
    "fichier_modifie": 409,
    "acces_revoque": 404,
    "limite_hebergeur": 503,
    "plage_ignoree": 502,
    "erreur_reseau": 502,
    "destination_refusee": 502,
    "lecture_tronquee": 502,
    "lecture_annulee": 503,
}


class Unsatisfiable(Exception):
    pass


def requested_range(header: str | None, size: int) -> tuple[int, int] | None:
    """(début, fin) inclus, ou ``None`` pour le fichier entier."""
    if not header:
        return None
    unit, sep, spec = header.partition("=")
    if not sep or unit.strip().lower() != "bytes":
        return None
    parts = [p.strip() for p in spec.split(",") if p.strip()]
    matches = [_SINGLE.fullmatch(p) for p in parts]
    if not parts or not all(m and any(m.groups()) for m in matches):
        return None
    if len(parts) > 1:
        raise Unsatisfiable
    first, last = matches[0].groups()  # type: ignore[union-attr]
    if not first:
        length = int(last)
        if not length or not size:
            raise Unsatisfiable
        return max(0, size - length), size - 1
    start = int(first)
    end = int(last) if last else size - 1
    if last and end < start:
        return None
    if start >= size:
        raise Unsatisfiable
    return start, min(end, size - 1)


class Meter:
    """Mesures de lecture, sans rien qui désigne un fichier."""

    def __init__(self, max_bytes_per_second: float = 0.0) -> None:
        self.max_rate = max_bytes_per_second  # par lecture ; 0 : sans limite
        self.refusals: Counter[str] = Counter()
        self.recent: deque[dict] = deque(maxlen=50)  # dernières demandes de lecture
        self.first_byte: deque[float] = deque(maxlen=50)
        self.throughput: deque[float] = deque(maxlen=50)  # octets par seconde
        self.player_bytes = 0
        self.responses = 0

    def status(self) -> dict:
        return {
            "responses": self.responses,
            "player_bytes": self.player_bytes,
            "first_byte_seconds": list(self.first_byte),
            "player_bytes_per_second": [int(v) for v in self.throughput],
            "max_bytes_per_second": int(self.max_rate),
            "refusals": dict(self.refusals),
            "recent": list(self.recent),
        }

    async def pace(self, sent: int, began: float) -> None:
        """Attendre ce qu'il faut pour ne pas dépasser le débit permis."""
        if self.max_rate:
            early = sent / self.max_rate - (time.monotonic() - began)
            if early > 0:
                await asyncio.sleep(early)


def etag(found: CachedFile) -> str:
    raw = f"{found.key}:{found.validator}:{found.size}:{found.generation}"
    return f'"{hashlib.sha256(raw.encode()).hexdigest()[:32]}"'


async def serve(
    cache: BlockCache,
    found: CachedFile,
    meter: Meter,
    *,
    head: bool,
    range_header: str | None,
    if_range: str | None,
    content_type: str,
    alive: Callable[[], bool] | None = None,
) -> Response:
    size, tag = found.size, etag(found)
    # Jamais un type que le navigateur exécuterait sur l'origine de la console.
    if not (content_type.startswith("video/") or content_type == "application/octet-stream"):
        content_type = "video/x-matroska"
    headers = {
        "X-Content-Type-Options": "nosniff",
        "Content-Security-Policy": "default-src 'none'; sandbox",
        "Accept-Ranges": "bytes",
        "ETag": tag,
        "Cache-Control": "private, no-store",
        "X-DDL-Stream-Cache": "on",
    }
    if head:
        headers["Content-Length"] = str(size)
        return Response(media_type=content_type, headers=headers)
    try:
        wanted = requested_range(range_header, size) if if_range in (None, tag) else None
    except Unsatisfiable:
        return Response(status_code=416, headers={**headers, "Content-Range": f"bytes */{size}"})
    status = 200
    start, end = 0, size - 1
    if wanted is not None:
        status, (start, end) = 206, wanted
        headers["Content-Range"] = f"bytes {start}-{end}/{size}"
    headers["Content-Length"] = str(end - start + 1)
    if cache.readers >= MAX_READERS:
        return Response(status_code=503, headers={"Retry-After": "5"})
    began = time.monotonic()
    chunks = cache.read(found, start, end, alive=alive)
    try:  # une erreur avant le premier octet mérite son propre statut
        first = await anext(chunks)
    except StopAsyncIteration:
        first = b""
    except CacheError as exc:
        return Response(
            status_code=_STATUS.get(exc.code, 502), headers={"X-DDL-Stream-Error": exc.code}
        )
    meter.responses += 1
    meter.first_byte.append(round(time.monotonic() - began, 4))
    return StreamingResponse(
        _body(chunks, first, meter, began),
        status_code=status,
        media_type=content_type,
        headers=headers,
    )


async def _body(
    chunks: AsyncIterator[bytes], first: bytes, meter: Meter, began: float
) -> AsyncIterator[bytes]:
    sent = len(first)
    try:
        yield first
        async for piece in chunks:
            await meter.pace(sent, began)
            sent += len(piece)
            yield piece
    except CacheError as exc:
        # La réponse est partie : la couper net, le lecteur redemandera.
        log.warning("lecture interrompue : %s", exc.code)
        raise
    finally:
        await chunks.aclose()  # type: ignore[attr-defined]
        meter.player_bytes += sent
        elapsed = time.monotonic() - began
        if elapsed > 0.5:
            meter.throughput.append(sent / elapsed)
