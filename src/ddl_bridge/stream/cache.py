"""Cache disque par blocs, pour servir un gros fichier sans le télécharger entier.

Un fichier est une suite de blocs de taille fixe. Seuls les blocs complets sont
écrits (``.part`` puis renommage) ; un bloc en cours de réception sert ses
lecteurs depuis la mémoire. Les octets ne sont jamais transformés.

Garanties : un seul appel amont par bloc quel que soit le nombre de lecteurs ;
une adresse renouvelée ne mélange jamais les octets de deux fichiers (taille et
validateur, sinon comparaison d'un échantillon déjà en cache, et au moindre
doute tout est invalidé) ; rien n'est préalloué ; un disque plein ou un plafond
atteint fait passer les octets sans les garder.
"""

from __future__ import annotations

import asyncio
import hashlib
import itertools
import json
import logging
import math
import os
import re
import secrets
import shutil
import time
from collections import Counter, deque
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import nullcontext
from dataclasses import dataclass, field, replace
from functools import partial
from pathlib import Path

import httpx

from ddl_bridge.net.http import FetchError, SafeHttp
from ddl_bridge.net.safety import BlockedDestination

log = logging.getLogger("ddl_bridge.cache")

CHUNK = 256 * 1024
SAMPLE = 64 * 1024
BACK_BLOCKS = 2  # gardés derrière la position de lecture
PREFETCH_SLOTS = 3  # lectures d'avance simultanées, toutes sessions
MAX_ORPHANS = 4  # blocs demandés puis abandonnés, achevés tout de même
MAX_AHEAD_BLOCKS = 128
_EXPIRED = (401, 403, 404, 410)
SAMPLE_AGAIN = 600.0  # sans validateur, même adresse : revérifier après ce délai
STORE_RETRY = 30.0  # sans lecture d'avance après un bloc qui n'a pas pu être gardé
# Les seuls fichiers qu'un répertoire du cache peut contenir.
_OURS = re.compile(r"meta\.(json|part)|([0-9a-f]{8}-)?\d{1,9}\.(blk|part)")
# Les octets doivent être ceux de la plage : aucune réponse compressée.
_PLAIN = {"Accept-Encoding": "identity"}


class CacheError(Exception):
    """``code`` : diagnostic, sans adresse."""

    def __init__(self, code: str) -> None:
        super().__init__(code)
        self.code = code


class _Expired(Exception):
    pass


class _Changed(Exception):
    """La source annonce un autre fichier que celui qui est en cache."""


def _encoded(response: httpx.Response) -> bool:
    return response.headers.get("content-encoding", "").strip().lower() not in ("", "identity")


@dataclass
class Source:
    """Où lire le fichier en ce moment. L'adresse n'est jamais écrite."""

    url: str
    size: int
    http: SafeHttp
    validator: str = ""  # ETag fort, sinon Last-Modified
    content_type: str = "application/octet-stream"


Renew = Callable[[], Awaitable[Source]]


class _Fetch:
    def __init__(self, index: int, length: int) -> None:
        self.index = index
        self.length = length
        self.buffer = bytearray()
        self.done = False
        self.error = ""
        self.waiters = 0
        self.demanded = False  # un lecteur l'a réclamé : il sera gardé
        self.started = False  # la source est interrogée (sinon : en attente d'une place)
        self.progress = asyncio.Event()
        self.task: asyncio.Task | None = None

    def advance(self) -> None:
        self.progress.set()
        self.progress = asyncio.Event()


@dataclass(eq=False)
class CachedFile:
    key: str
    path: Path
    size: int
    block: int
    validator: str = ""
    used: float = 0.0
    generation: int = 0  # changé quand le contenu en cache ne vaut plus
    # Préfixe des blocs sur disque, changé à chaque invalidation : une écriture
    # qui se termine en retard n'est jamais reprise.
    tag: str = field(default_factory=lambda: secrets.token_hex(4))
    opening: int = 0  # vérifications d'identité en cours : ne pas balayer
    checked: float = 0.0  # dernière vérification d'identité
    no_ahead_until: float = 0.0
    source: Source | None = None
    renew: Renew | None = None
    blocks: dict[int, float] = field(default_factory=dict)  # index → dernier usage
    pins: Counter = field(default_factory=Counter)
    fetches: dict[int, _Fetch] = field(default_factory=dict)
    windows: dict[int, tuple[int, int]] = field(default_factory=dict)  # lecteur → voulu
    renewing: asyncio.Lock = field(default_factory=asyncio.Lock)

    def length(self, index: int) -> int:
        return min(self.block, self.size - index * self.block)

    @property
    def count(self) -> int:
        return math.ceil(self.size / self.block)

    @property
    def cached_bytes(self) -> int:
        return sum(self.length(i) for i in self.blocks)

    def blk(self, index: int) -> Path:
        return self.path / f"{self.tag}-{index}.blk"

    def wanted(self, index: int, back: int = 0) -> bool:
        return any(first - back <= index <= last for first, last in self.windows.values())


class BlockCache:
    def __init__(
        self,
        directory: Path,
        *,
        max_bytes: int,
        session_bytes: int,
        block: int,
        readahead_seconds: float,
        min_free: int,
        idle_ttl: float,
        clock: Callable[[], float] = time.time,
        disk_free: Callable[[Path], int] = lambda p: shutil.disk_usage(p).free,
    ) -> None:
        self.directory = directory
        self.max_bytes = max_bytes
        self.session_bytes = min(session_bytes, max_bytes)
        self.block = block
        self.readahead_seconds = readahead_seconds
        self.min_free = min_free
        self.idle_ttl = idle_ttl
        self.clock = clock
        self.disk_free = disk_free
        self.files: dict[str, CachedFile] = {}
        self.bytes = 0
        self.readers = 0
        self.stats: Counter[str] = Counter()
        self.errors: Counter[str] = Counter()
        self.rates: deque[int] = deque(maxlen=50)  # débit amont, octets par seconde
        self._ids = itertools.count(1)
        self._slots = asyncio.Semaphore(PREFETCH_SLOTS)
        self._tasks: set[asyncio.Task] = set()
        self.disabled = ""

    # -- cycle de vie -----------------------------------------------------

    def start(self) -> None:
        """Reprendre les blocs complets d'un arrêt précédent ; effacer le reste.
        Ne démarre pas sur un dossier inutilisable ou sans la réserve d'espace."""
        try:
            self.directory.mkdir(parents=True, exist_ok=True)
            entries = list(self.directory.iterdir())
            probe = self.directory / ".essai"
            _write(self.directory / ".essai.part", probe, b"ok")
            probe.unlink()
        except OSError as exc:
            self._disable("repertoire_inaccessible", type(exc).__name__)
            return
        for entry in entries:
            if not _is_key(entry.name):
                continue
            try:
                self._adopt(entry)
            except OSError as exc:  # laissé en place : il ne sera pas servi
                log.warning("cache : entrée ignorée (%s)", type(exc).__name__)
        while self.bytes > self.max_bytes and self._evict_one():
            pass
        try:
            free = self.disk_free(self.directory)
        except OSError as exc:
            self._disable("repertoire_inaccessible", type(exc).__name__)
            return
        if free + self.bytes < self.min_free + self.block:
            self._disable("espace_insuffisant", "réserve d'espace libre non disponible")

    def _disable(self, code: str, detail: str) -> None:
        self.disabled = code
        log.error("cache désactivé : %s (%s)", code, detail)

    def _adopt(self, entry: Path) -> None:
        """Seul un répertoire qui ne contient que des fichiers du cache est repris
        ou effacé : tout autre est laissé tel quel."""
        if entry.is_symlink() or not entry.is_dir():
            return
        items = list(entry.iterdir())
        if not all(_OURS.fullmatch(i.name) and i.is_file() for i in items):
            return
        found = self._load(entry)
        if found is None:
            shutil.rmtree(entry, ignore_errors=True)
        else:
            self.files[found.key] = found
            self.bytes += found.cached_bytes

    def _load(self, path: Path) -> CachedFile | None:
        try:
            meta = json.loads((path / "meta.json").read_text(encoding="utf-8"))
            size, block = int(meta["size"]), int(meta["block"])
            validator, used = str(meta["validator"]), float(meta["used"])
            tag = str(meta["tag"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        if block != self.block or size <= 0 or not re.fullmatch(r"[0-9a-f]{8}", tag):
            return None
        found = CachedFile(path.name, path, size, block, validator, used, tag=tag)
        for item in path.iterdir():
            if item.name == "meta.json":
                continue
            ours, _, number = item.stem.partition("-")
            index = int(number) if ours == tag and number.isdigit() else -1
            if (
                item.suffix == ".blk"
                and 0 <= index < found.count
                and item.stat().st_size == found.length(index)
            ):
                found.blocks[index] = used
            else:  # interrompu en cours d'écriture, ou d'un contenu invalidé
                item.unlink(missing_ok=True)
        return found

    async def close(self) -> None:
        for task in list(self._tasks):
            task.cancel()
        await asyncio.gather(*self._tasks, return_exceptions=True)
        for found in self.files.values():
            self._write_meta(found)

    def sweep(self) -> None:
        """Retirer les fichiers que personne ne lit depuis un moment."""
        limit = self.clock() - self.idle_ttl
        for found in list(self.files.values()):
            busy = found.windows or found.fetches or found.opening
            if not busy and found.used < limit:
                self.bytes -= found.cached_bytes
                shutil.rmtree(found.path, ignore_errors=True)
                del self.files[found.key]
                self.stats["expired_files"] += 1

    # -- ouverture et identité --------------------------------------------

    async def open(self, identity: str, source: Source, renew: Renew) -> CachedFile:
        """``identity`` désigne le fichier choisi (release et nom), pas son adresse."""
        key = hashlib.sha256(identity.encode()).hexdigest()[:40]
        found = self.files.get(key)
        if found is None:
            path = self.directory / key
            found = self.files[key] = CachedFile(
                key, path, source.size, self.block, source.validator, checked=self.clock()
            )
        else:
            found.used = self.clock()
            found.opening += 1
            try:
                # Taille et validateur sont comparés à chaque ouverture ; seul
                # l'échantillon est réservé à une adresse qui a changé.
                comparable = bool(found.validator and source.validator)
                changed = found.size != source.size or (
                    comparable and found.validator != source.validator
                )
                moved = found.source is None or found.source.url != source.url
                stale = not comparable and self.clock() - found.checked > SAMPLE_AGAIN
                if not changed and (moved or stale):
                    changed = not await self._same_file(found, source)
                    found.checked = self.clock()
            finally:
                found.opening -= 1
            if changed:
                self._invalidate(found, source)
            found.validator = source.validator
        found.source, found.renew = source, renew
        found.used = self.clock()
        return found

    async def _same_file(self, found: CachedFile, source: Source) -> bool:
        if found.size != source.size:
            return False
        if found.validator and source.validator:
            return found.validator == source.validator
        if not found.blocks and not found.fetches:
            return True
        if not found.blocks:
            return False
        # Sans validateur commun : un échantillon déjà en cache doit concorder.
        index = min(found.blocks)
        length = min(SAMPLE, found.length(index))
        start = index * found.block
        try:
            kept = await asyncio.to_thread(_read, found.blk(index), 0, length)
            headers = {"Range": f"bytes={start}-{start + length - 1}", **_PLAIN}
            async with source.http.stream(source.url, headers=headers) as response:
                if response.status_code != 206 or _encoded(response):
                    return False
                received = bytearray()
                async for chunk in response.aiter_raw():
                    received += chunk
                    if len(received) >= length:
                        break
        except (OSError, FetchError, BlockedDestination, httpx.HTTPError):
            return False
        return bytes(received[:length]) == kept

    def _invalidate(self, found: CachedFile, source: Source) -> None:
        found.generation += 1
        for fetch in list(found.fetches.values()):
            # La tâche qui a constaté le changement se termine d'elle-même.
            if fetch.task is not None and fetch.task is not asyncio.current_task():
                fetch.task.cancel()
        found.fetches.clear()
        self.bytes -= found.cached_bytes
        found.blocks.clear()
        shutil.rmtree(found.path, ignore_errors=True)
        found.tag = secrets.token_hex(4)
        found.size, found.validator = source.size, source.validator
        self.stats["invalidations"] += 1

    # -- lecture ----------------------------------------------------------

    async def read(
        self,
        found: CachedFile,
        start: int,
        end: int,
        *,
        alive: Callable[[], bool] | None = None,
    ) -> AsyncIterator[bytes]:
        """Octets ``[start, end]``. ``alive`` est revérifié à chaque bloc : un
        jeton révoqué arrête la lecture en cours."""
        reader = next(self._ids)
        generation = found.generation
        began, delivered = self.clock(), 0
        self.readers += 1
        position = start
        try:
            while position <= end:
                if found.generation != generation:
                    raise CacheError("fichier_modifie")
                if alive is not None and not alive():
                    raise CacheError("acces_revoque")
                index, offset = divmod(position, found.block)
                length = min(end - position + 1, found.length(index) - offset)
                ahead = self._ahead(found, delivered, self.clock() - began)
                found.windows[reader] = (index, min(index + ahead, end // found.block))
                found.used = self.clock()
                if index in found.blocks:
                    data = await self._kept(found, index, offset, length)
                    if data is None:
                        continue  # bloc disparu ou illisible : redemandé à la source
                    self.stats["cache_bytes"] += length
                    self._fill(found)
                    for piece in range(0, length, CHUNK):
                        yield data[piece : piece + CHUNK]
                else:
                    fetch = self._fetch(found, index, demanded=True)
                    fetch.waiters += 1
                    self._fill(found)
                    try:
                        sent = 0
                        while sent < length:
                            have = len(fetch.buffer) - offset - sent
                            if have > 0:
                                first = offset + sent
                                size = min(have, length - sent, CHUNK)
                                sent += size
                                yield bytes(fetch.buffer[first : first + size])
                                continue
                            if fetch.error:
                                raise CacheError(fetch.error)
                            if fetch.done:
                                raise CacheError("lecture_tronquee")
                            await fetch.progress.wait()
                    finally:
                        fetch.waiters -= 1
                position += length
                delivered += length
        except CacheError as exc:
            self.errors[exc.code] += 1
            raise
        finally:
            found.windows.pop(reader, None)
            found.used = self.clock()
            self.readers -= 1
            self._drop_unwanted(found)

    def _ahead(self, found: CachedFile, delivered: int, elapsed: float) -> int:
        """Blocs d'avance : ce que le lecteur consomme pendant la durée voulue."""
        rate = delivered / elapsed if elapsed >= 2 else 0.0
        wanted = math.ceil(rate * self.readahead_seconds / found.block)
        ceiling = max(1, self.session_bytes // found.block // 2)
        return max(1, min(wanted or 2, ceiling, MAX_AHEAD_BLOCKS))

    async def _kept(self, found: CachedFile, index: int, offset: int, length: int) -> bytes | None:
        found.pins[index] += 1
        try:
            data = await asyncio.to_thread(_read, found.blk(index), offset, length)
        except OSError:
            data = b""
        finally:
            found.pins[index] -= 1
        if len(data) != length:
            self._forget(found, index)
            self.stats["disk_errors"] += 1
            return None
        found.blocks[index] = self.clock()
        return data

    def _fill(self, found: CachedFile) -> None:
        """Lire d'avance, dans les fenêtres des lecteurs seulement."""
        if self.clock() < found.no_ahead_until:
            return  # ce qui ne peut pas être gardé serait redemandé sans fin
        running = sum(not f.waiters for f in found.fetches.values())
        for first, last in list(found.windows.values()):
            for index in range(first + 1, min(last + 1, found.count)):
                if running >= PREFETCH_SLOTS:
                    return
                if index not in found.blocks and index not in found.fetches:
                    self._fetch(found, index, demanded=False)
                    running += 1

    def _drop_unwanted(self, found: CachedFile) -> None:
        """Après un déplacement ou un arrêt, abandonner la lecture d'avance que
        plus personne n'attend, sauf un bloc presque reçu. Un bloc réclamé est
        achevé (le lecteur y reviendra), dans la limite de ``MAX_ORPHANS``."""
        orphans = 0
        for index, fetch in reversed(list(found.fetches.items())):
            if fetch.waiters or found.wanted(index) or len(fetch.buffer) * 2 > fetch.length:
                continue
            if fetch.demanded:
                orphans += 1
                if orphans <= MAX_ORPHANS:
                    continue
            if fetch.task is not None:
                fetch.task.cancel()
            del found.fetches[index]
            self.stats["cancelled_fetches"] += 1

    def _fetch(self, found: CachedFile, index: int, *, demanded: bool) -> _Fetch:
        fetch = found.fetches.get(index)
        if fetch is not None and demanded and not fetch.started and not fetch.waiters:
            # Une lecture d'avance encore en file d'attente ne retarde personne.
            if fetch.task is not None:
                fetch.task.cancel()
            fetch = None
        if fetch is None:
            fetch = found.fetches[index] = _Fetch(index, found.length(index))
            fetch.task = asyncio.create_task(self._download(found, fetch, demanded))
            self._tasks.add(fetch.task)
            fetch.task.add_done_callback(partial(self._settle, found, fetch))
        fetch.demanded |= demanded
        return fetch

    def _settle(self, found: CachedFile, fetch: _Fetch, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if not fetch.done:  # annulée avant d'avoir commencé : libérer les lecteurs
            fetch.error, fetch.done = "lecture_annulee", True
            fetch.advance()
            if found.fetches.get(fetch.index) is fetch:
                del found.fetches[fetch.index]

    async def _download(self, found: CachedFile, fetch: _Fetch, demanded: bool) -> None:
        generation = found.generation
        try:
            # Ce qu'un lecteur attend passe devant la lecture d'avance.
            async with nullcontext() if demanded else self._slots:
                fetch.started = True
                await self._complete(found, fetch)
            if found.generation == generation and not await self._store(
                found, fetch.index, bytes(fetch.buffer)
            ):
                found.no_ahead_until = self.clock() + STORE_RETRY
        except CacheError as exc:
            fetch.error = exc.code
            if not fetch.waiters:
                self.errors[exc.code] += 1
        except asyncio.CancelledError:
            fetch.error = "lecture_annulee"
            raise
        except Exception as exc:  # jamais de lecteur en attente sans fin
            log.warning("lecture d'un bloc : %s", type(exc).__name__)
            fetch.error = "erreur_reseau"
        finally:
            fetch.done = True
            fetch.advance()
            if found.fetches.get(fetch.index) is fetch:
                del found.fetches[fetch.index]
        if not fetch.error:
            self._fill(found)

    async def _complete(self, found: CachedFile, fetch: _Fetch) -> None:
        """Recevoir le bloc ; reprendre où il s'est arrêté si la connexion casse,
        et renouveler une fois une adresse expirée."""
        began = time.monotonic()
        await self._receive(found, fetch)
        if (elapsed := time.monotonic() - began) > 0.05:
            self.rates.append(int(fetch.length / elapsed))

    async def _receive(self, found: CachedFile, fetch: _Fetch) -> None:
        renewed, failures = False, 0
        while len(fetch.buffer) < fetch.length:
            source = found.source
            assert source is not None
            before = len(fetch.buffer)
            try:
                await self._pull(found, source, fetch)
            except _Expired:
                if renewed:
                    raise CacheError("lien_expire") from None
                renewed = True
                await self._renew(found, source)
            except _Changed:
                await self._discard(found, source)
                raise CacheError("fichier_modifie") from None
            except (FetchError, httpx.HTTPError):
                failures += 1
            except BlockedDestination:
                raise CacheError("destination_refusee") from None
            else:
                failures += len(fetch.buffer) == before
            if failures > 2:
                raise CacheError("erreur_reseau")

    async def _pull(self, found: CachedFile, source: Source, fetch: _Fetch) -> None:
        origin_ = fetch.index * found.block
        start, end = origin_ + len(fetch.buffer), origin_ + fetch.length - 1
        headers = {"Range": f"bytes={start}-{end}", **_PLAIN}
        async with source.http.stream(source.url, headers=headers) as response:
            status = response.status_code
            if status in _EXPIRED:
                raise _Expired
            if status == 429:
                raise CacheError("limite_hebergeur")
            if status == 200:  # la plage est ignorée : ne pas lire tout le fichier
                raise CacheError("plage_ignoree")
            if status != 206 or _encoded(response):
                raise CacheError("erreur_reseau")
            strong = found.validator.startswith('"')
            seen = response.headers.get("etag" if strong else "last-modified", "")[:200]
            if found.validator and seen and seen != found.validator:
                if not strong or seen.startswith('"'):
                    raise _Changed
            expected = f"bytes {start}-{end}/{found.size}"
            if response.headers.get("content-range", "").strip() != expected:
                raise CacheError("fichier_modifie")
            async for chunk in response.aiter_raw(CHUNK):
                room = fetch.length - len(fetch.buffer)
                fetch.buffer += chunk[:room]
                self.stats["upstream_bytes"] += min(len(chunk), room)
                fetch.advance()
                if len(chunk) >= room:
                    break

    async def _discard(self, found: CachedFile, stale: Source) -> None:
        """Le fichier a changé sous la même adresse : redemander une adresse à
        jour, et dans tous les cas ne rien garder de ce qui est en cache."""
        generation = found.generation
        try:
            await self._renew(found, stale)
        except CacheError:
            pass  # le refus rendu au lecteur est « fichier_modifie »
        if found.generation == generation:
            latest = found.source or stale
            self._invalidate(found, replace(latest, validator=""))

    async def _renew(self, found: CachedFile, stale: Source) -> None:
        async with found.renewing:
            if found.source is not stale:
                return  # déjà renouvelée par une autre lecture
            if found.renew is None:
                raise CacheError("lien_expire")
            try:
                source = await found.renew()
            except CacheError:
                raise
            except Exception as exc:
                raise CacheError(getattr(exc, "code", "lien_expire")) from None
            self.stats["renewals"] += 1
            if not await self._same_file(found, source):
                self._invalidate(found, source)
                found.source = source
                raise CacheError("fichier_modifie")
            found.source = source

    # -- disque -----------------------------------------------------------

    async def _store(self, found: CachedFile, index: int, data: bytes) -> bool:
        """Faux : le bloc n'a pas pu être gardé."""
        if index in found.blocks:
            return True
        if self.disabled or not self._make_room(found, len(data)):
            self.stats["not_stored"] += 1
            return False
        generation = found.generation
        target = found.blk(index)
        part = target.with_suffix(".part")
        self.bytes += len(data)  # réservé avant d'écrire
        try:
            await asyncio.to_thread(_write, part, target, data)
        except OSError as exc:
            self.bytes -= len(data)
            part.unlink(missing_ok=True)
            self.stats["disk_errors"] += 1
            log.warning("cache : bloc non écrit (%s)", type(exc).__name__)
            return False
        except asyncio.CancelledError:
            self.bytes -= len(data)
            raise
        if found.generation != generation or self.files.get(found.key) is not found:
            self.bytes -= len(data)
            target.unlink(missing_ok=True)
            return True  # contenu invalidé entre-temps
        found.blocks[index] = self.clock()
        self.stats["stored_blocks"] += 1
        self._write_meta(found)
        return True

    def _write_meta(self, found: CachedFile) -> None:
        if not found.blocks:
            return
        meta = {
            "size": found.size,
            "block": found.block,
            "validator": found.validator,
            "used": found.used,
            "tag": found.tag,
        }
        try:
            _write(found.path / "meta.part", found.path / "meta.json", json.dumps(meta).encode())
        except OSError:
            self.stats["disk_errors"] += 1

    def _make_room(self, found: CachedFile, length: int) -> bool:
        while found.cached_bytes + length > self.session_bytes:
            if not self._evict_one(found):
                return False
        while self.bytes + length > self.max_bytes:
            if not self._evict_one():
                return False
        try:
            while self.disk_free(self.directory) - length < self.min_free:
                if not self._evict_one():
                    return False
        except OSError:
            return False
        return True

    def _evict_one(self, only: CachedFile | None = None) -> bool:
        """Le bloc le plus anciennement utilisé que personne ne lit ni n'attend."""
        candidates = [
            (used, file.key, index)
            for file in ([only] if only else self.files.values())
            for index, used in file.blocks.items()
            if not file.pins[index] and not file.wanted(index, BACK_BLOCKS)
        ]
        if not candidates:
            return False
        _, key, index = min(candidates)
        self._forget(self.files[key], index)
        self.stats["evictions"] += 1
        return True

    def _forget(self, found: CachedFile, index: int) -> None:
        if found.blocks.pop(index, None) is not None:
            self.bytes -= found.length(index)
        found.blk(index).unlink(missing_ok=True)

    def status(self) -> dict:
        return {
            "disabled": self.disabled,
            "used_bytes": self.bytes,
            "max_bytes": self.max_bytes,
            "session_max_bytes": self.session_bytes,
            "block_bytes": self.block,
            "files": len(self.files),
            "blocks": sum(len(f.blocks) for f in self.files.values()),
            "active_readers": self.readers,
            "pending_blocks": sum(len(f.fetches) for f in self.files.values()),
            "upstream_bytes_per_second": list(self.rates),
            "errors": dict(self.errors),
            **{
                name: self.stats[name]
                for name in (
                    "cache_bytes",
                    "upstream_bytes",
                    "stored_blocks",
                    "not_stored",
                    "evictions",
                    "expired_files",
                    "invalidations",
                    "renewals",
                    "cancelled_fetches",
                    "disk_errors",
                )
            },
        }


def _is_key(name: str) -> bool:
    return len(name) == 40 and all(c in "0123456789abcdef" for c in name)


def _read(path: Path, offset: int, length: int) -> bytes:
    with path.open("rb") as handle:
        handle.seek(offset)
        return handle.read(length)


def _write(part: Path, target: Path, data: bytes) -> None:
    part.parent.mkdir(parents=True, exist_ok=True)
    with part.open("wb") as handle:
        handle.write(data)
    os.replace(part, target)
