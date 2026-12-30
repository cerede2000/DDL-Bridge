"""Remise des liens à la tâche DDL que RDT Client a créée lui-même.

Seule la tâche dont ``postUrl`` est celle émise par le bridge est alimentée, et
seulement quand RDT l'annonce lui-même en attente de liens
(``TorrentDtoMapper.GetStatusText``). Au moindre doute, rien n'est envoyé.
Le bridge ne crée jamais de tâche (pas de ``UploadDdlLinks``) et ne télécharge
rien. États : pending → waiting_rdt → submitted, ou waiting_user, expired,
failed.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import re
import time
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import AbstractAsyncContextManager, asynccontextmanager, nullcontext
from dataclasses import dataclass
from urllib.parse import quote, urlsplit

from ddl_bridge.db.database import Database
from ddl_bridge.net.http import DomainLimiter, FetchError, SafeHttp
from ddl_bridge.net.safety import BlockedDestination, HostPolicy

log = logging.getLogger("ddl_bridge.rdt")

DDL_TYPE = 2  # DownloadType.Ddl
DEBRID_ERROR = 99  # TorrentStatus.Error
WAITING_FOR_LINKS = "Waiting for links"
OPEN_STATES = ("pending", "waiting_rdt", "waiting_user")
FINAL_STATES = ("submitted", "expired", "failed")
MAX_POST_ATTEMPTS = 3
# Après un envoi sans réponse, une tâche neuve n'est servie que passé ce délai,
# très supérieur à celui d'une requête à RDT. L'envoi en suspens vise l'ancienne
# tâche : il ne peut pas alimenter la nouvelle.
REPLAY_HOLD = 120.0
# Après une annulation à la console, un même téléchargement du NZB ne réarme rien.
CANCEL_HOLD = 3600.0
# Refus qu'aucune attente ne lèvera : il faut un nouveau grab.
PERMANENT_REFUSALS = frozenset({"profil_supprime", "fichier_substitue", "release_inconnue"})
# ``TorrentStatus`` : RDT le sérialise en nombre, certaines versions par son nom.
DEBRID_STATUS_NAMES = frozenset(
    {
        "Queued",
        "Processing",
        "WaitingForFileSelection",
        "Downloading",
        "Finished",
        "Uploading",
        "Error",
    }
)
_GUID = re.compile(r"[0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12}")


class _StaleDelivery(Exception):
    """Une autre opération a modifié la génération persistée."""


class RdtError(Exception):
    """Erreur de l'API RDT ; message sans secret ni lien."""

    def __init__(self, message: str, status: int | None = None) -> None:
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class DdlItem:
    torrent_id: str
    post_url: str
    category: str
    status: str  # ``statusText`` : le texte d'erreur quand il y en a une
    error: str
    completed: bool
    downloads: int  # téléchargements déjà créés (liens acceptés)
    counted: int  # ``downloadsCount``, qui doit dire la même chose
    from_file: bool
    debrid_error: bool
    complete_answer: bool  # tous les champs nécessaires à la décision sont là
    bytes_done: int = 0  # avancement annoncé par RDT, pour l'affichage seulement
    bytes_total: int = 0

    @property
    def fed(self) -> bool:
        return self.downloads > 0

    @classmethod
    def parse(cls, data: object) -> DdlItem:
        """Lecture stricte de ``TorrentDto``. Une réponse qui n'identifie pas la
        tâche est refusée ; un champ absent ou d'un autre type rend la réponse
        incomplète, et rien n'est envoyé. Les champs inconnus sont ignorés.
        """
        if not isinstance(data, dict):
            raise RdtError("réponse de tâche invalide")
        kind = data.get("type")
        if not (kind == "Ddl" or (_is_count(kind) and kind == DDL_TYPE)):
            raise RdtError("la tâche trouvée n'est pas un téléchargement direct")
        torrent_id, post_url = data.get("torrentId"), data.get("postUrl")
        if not isinstance(torrent_id, str) or not _GUID.fullmatch(torrent_id):
            raise RdtError("réponse de tâche sans identifiant valide")
        if post_url is not None and not isinstance(post_url, str):
            raise RdtError("réponse de tâche sans URL d'origine valide")
        downloads, status = data.get("downloads"), data.get("statusText")
        count, category = data.get("downloadsCount"), data.get("category")
        error, completed = data.get("error"), data.get("completed")
        from_file, debrid = data.get("isFile"), data.get("rdStatus")
        parts = downloads if isinstance(downloads, list) else []
        complete = (
            isinstance(downloads, list)
            and all(_is_download(part, torrent_id) for part in downloads)
            and isinstance(status, str)
            and _is_count(count)
            and all(name in data for name in ("category", "completed", "error"))
            and (category is None or isinstance(category, str))
            and (error is None or isinstance(error, str))
            and (completed is None or (isinstance(completed, str) and bool(completed)))
            and isinstance(from_file, bool)
            and (
                debrid is None
                or _is_count(debrid)
                or (isinstance(debrid, str) and debrid in DEBRID_STATUS_NAMES)
            )
        )

        def total(field: str) -> int:
            values = [p.get(field) for p in parts if isinstance(p, dict)]
            return sum(_count_or_zero(v) for v in values)

        return cls(
            torrent_id=torrent_id,
            post_url=post_url or "",
            category=category if isinstance(category, str) else "",
            status=status if isinstance(status, str) else "",
            error=error.strip() if isinstance(error, str) else "",
            completed=completed is not None,
            downloads=len(parts),
            counted=_count_or_zero(count),
            from_file=from_file is not False,
            debrid_error=debrid in (DEBRID_ERROR, "Error"),
            complete_answer=complete,
            bytes_done=total("bytesDone"),
            bytes_total=total("bytesTotal"),
        )


def _is_count(value: object) -> bool:
    """Entier positif ou nul ; ``true`` n'en est pas un."""
    return type(value) is int and value >= 0


def _count_or_zero(value: object) -> int:
    return value if isinstance(value, int) and _is_count(value) else 0


def _is_download(part: object, torrent_id: str) -> bool:
    if not isinstance(part, dict):
        return False
    owner = part.get("torrentId")
    return owner is None or (isinstance(owner, str) and owner.lower() == torrent_id.lower())


def assess(item: DdlItem, categories: tuple[str, ...]) -> tuple[str, str]:
    """(décision, motif). « feed » : envoyer ; « done » : déjà alimentée ;
    « wait » : relire plus tard ; « fail » : abandonner jusqu'à un nouveau grab.
    """
    if not item.complete_answer or item.counted != item.downloads:
        return "wait", "reponse_rdt_incomplete"
    if categories and item.category.lower() not in categories:
        return "fail", "categorie_inattendue"
    if item.from_file:
        return "fail", "tache_hors_postUrl"
    if item.fed:
        return "done", "tache_en_erreur" if item.error else ""
    if item.error:
        # Une tâche terminée en erreur ne redemandera pas de liens.
        return ("fail" if item.completed else "wait"), "tache_en_erreur"
    if item.completed:
        return "fail", "tache_terminee_sans_liens"
    if item.debrid_error:
        return "wait", "erreur_debrideur"
    if item.counted != 0 or item.status != WAITING_FOR_LINKS:
        return "wait", "statut_inattendu"
    return "feed", ""


class RdtClient:
    def __init__(
        self, base_url: str, username: str, password: str, *, timeout: float = 10.0
    ) -> None:
        self.base = base_url.rstrip("/")
        self.username = username
        self.password = password
        host = urlsplit(base_url).hostname or ""
        self.http = SafeHttp(
            HostPolicy((host,), frozenset({host})),
            DomainLimiter(2),
            timeout=timeout,
            max_attempts=1,
        )
        self._session = 0  # numéro de la session ouverte par le bridge
        self._renewal: asyncio.Task | None = None

    async def close(self) -> None:
        if self._renewal is not None:
            self._renewal.cancel()
            await asyncio.gather(self._renewal, return_exceptions=True)
        await self.http.close()

    async def login(self) -> None:
        response = await self.http.post(
            f"{self.base}/Api/Authentication/Login",
            json_body={"userName": self.username, "password": self.password},
            follow_redirects=False,
        )
        if response.status != 200:
            raise RdtError(f"connexion refusée (HTTP {response.status})")

    async def _renew(self, seen: int) -> None:
        """Une seule reconnexion pour tous les appels refusés avec la même
        session ; son échec vaut pour tous ceux qui l'attendaient."""
        if seen != self._session:
            return  # un autre appel l'a déjà renouvelée
        task = self._renewal
        if task is None or task.done():
            task = self._renewal = asyncio.create_task(self._reconnect())
            task.add_done_callback(_retrieve)
        await asyncio.shield(task)

    async def _reconnect(self) -> None:
        await self.login()
        self._session += 1

    async def _call(self, method: str, path: str, **kwargs):
        seen = self._session
        response = await self.http.request(
            method, f"{self.base}{path}", follow_redirects=False, **kwargs
        )
        # rdt-client 2.0.147 répond 403 (et non 401) sans session.
        if response.status in (401, 403) and self.username and method == "GET":
            await self._renew(seen)
            response = await self.http.request(
                method, f"{self.base}{path}", follow_redirects=False, **kwargs
            )
        if response.status in (401, 403):
            raise RdtError("authentification refusée", response.status)
        return response

    async def direct_downloads(self):
        """Capacités natives ; 404 : ce RDT Client ne les expose pas."""
        return await self._call("GET", "/Api/Capabilities/DirectDownloads")

    async def profile(self):
        """Débrideur actif et version. Contient le nom du compte : ne pas journaliser."""
        return await self._call("GET", "/Api/Settings/Profile")

    async def get_ddl(self, post_url: str) -> DdlItem | None:
        response = await self._call("GET", f"/Api/Torrents/Ddl?postUrl={quote(post_url, safe='')}")
        if response.status == 404:
            return None
        if response.status != 200:
            raise RdtError(f"lecture de la tâche : HTTP {response.status}")
        return DdlItem.parse(response.json())

    async def add_links(self, torrent_id: str, links: list[str]) -> tuple[int, str]:
        """(statut HTTP, message d'erreur court). ``links`` est une chaîne. Un
        200 qui ne désigne pas la tâche visée ne confirme rien : statut 0.
        """
        response = await self._call(
            "POST",
            "/Api/Torrents/DdlLinks",
            json_body={"torrentId": torrent_id, "links": "\n".join(links)},
        )
        if response.status != 200:
            return response.status, response.text()[:200]
        try:
            body = response.json()
        except ValueError:
            body = None
        confirmed = body.get("torrentId") if isinstance(body, dict) else None
        if not isinstance(confirmed, str) or confirmed.lower() != torrent_id.lower():
            return 0, "reponse_non_confirmee"
        return 200, ""


@dataclass
class Delivery:
    post_url: str
    profile: str
    release_id: str
    title: str
    state: str
    torrent_id: str | None
    attempts: int
    next_attempt_at: float
    deadline_at: float
    post_attempted_at: float | None
    notified_at: float | None
    detail: str
    post_attempts: int
    generation: int
    send_state: str
    attempt_id: str | None
    selected_sources: str


class SelectedLinks(list[str]):
    """Liste compatible avec les anciens appelants et provenance interne des liens."""

    def __init__(self) -> None:
        super().__init__()
        self.sources: dict[str, str] = {}  # release_id → provider_id
        self.resolutions: list = []  # ce qui a été vérifié, pour le dernier contrôle


# (release_id, profil) → liens d'hébergeur à jour, ou raison de l'échec.
LinkSource = Callable[[str, str], Awaitable[tuple[list[str], str]]]
Notifier = Callable[[str], Awaitable[None]]


class DeliveryService:
    def __init__(
        self,
        db: Database,
        client: RdtClient | None,
        links_for: LinkSource,
        *,
        categories: tuple[str, ...] = ("sonarr", "radarr"),
        deadline: int = 86400,
        poll: float = 5.0,
        notify: Notifier | None = None,
        refusal: Callable[[str, str], str] | None = None,
        uncertain_hold: float = 30.0,
        recheck: Callable[[list[str]], str] | None = None,
        config_lease: Callable[[], AbstractAsyncContextManager] | None = None,
    ) -> None:
        self.db = db
        self.client = client
        self.links_for = links_for
        self.categories = tuple(c.lower() for c in categories)
        self.deadline = deadline
        self.poll = poll
        self.notify = notify
        self.refusal = refusal
        self.recheck = recheck
        self.uncertain_hold = uncertain_hold
        self.config_lease = config_lease
        self._locks: dict[str, tuple[asyncio.Lock, int]] = {}  # postUrl → (verrou, usagers)
        self.reconcile()

    @asynccontextmanager
    async def _serialized(self, post_url: str) -> AsyncIterator[None]:
        """Un traitement à la fois par tâche ; le verrou disparaît avec son
        dernier usager."""
        lock, users = self._locks.get(post_url) or (asyncio.Lock(), 0)
        self._locks[post_url] = (lock, users + 1)
        try:
            async with lock:
                yield
        finally:
            users = self._locks[post_url][1] - 1
            if users:
                self._locks[post_url] = (lock, users)
            else:
                del self._locks[post_url]

    # -- enregistrement --------------------------------------------------

    def post_url(self, profile: str, release_id: str, base: str) -> str:
        """URL canonique, stable et sans jeton ; persistée à la première émission."""
        row = self.db.fetchone(
            "SELECT post_url FROM posts WHERE profile = ? AND release_id = ?",
            (profile, release_id),
        )
        if row:
            return row["post_url"]
        url = f"{_canonical_base(base)}/releases/{quote(profile, safe='')}/{release_id}"
        self.db.execute(
            "INSERT OR IGNORE INTO posts (profile, release_id, post_url, created_at) "
            "VALUES (?, ?, ?, ?)",
            (profile, release_id, url, time.time()),
        )
        return url

    def expect(self, post_url: str, profile: str, release_id: str, title: str) -> bool:
        """Note qu'un NZB a été émis. Un nouveau grab relance une remise terminée
        et prolonge une remise en cours. Ce qui a pu être envoyé reste noté avec sa
        tâche : seule une tâche RDT neuve pourra recevoir des liens (``_read``).
        Faux si la remise vient d'être annulée à la console.
        """
        now = time.time()
        self.db.execute(
            "INSERT INTO deliveries (post_url, profile, release_id, title, state, "
            "next_attempt_at, deadline_at, created_at, updated_at) "
            "VALUES (?, ?, ?, ?, 'pending', ?, ?, ?, ?) "
            "ON CONFLICT(post_url) DO UPDATE SET state = 'pending', attempts = 0, "
            "next_attempt_at = excluded.next_attempt_at, deadline_at = excluded.deadline_at, "
            "notified_at = NULL, detail = '', updated_at = excluded.updated_at, "
            "torrent_id = CASE WHEN send_state = 'none' THEN NULL ELSE torrent_id END, "
            "post_attempted_at = CASE WHEN send_state = 'none' THEN NULL "
            "ELSE post_attempted_at END, "
            "post_attempts = CASE WHEN send_state = 'none' THEN 0 ELSE post_attempts END, "
            "generation = generation + 1 "
            "WHERE (deliveries.state IN ('expired', 'failed', 'submitted') "
            "OR deliveries.send_state != 'none') "
            "AND (deliveries.detail != 'annulation_admin' OR deliveries.updated_at < ?)",
            (
                post_url,
                profile,
                release_id,
                title,
                now + 1,
                now + self.deadline,
                now,
                now,
                now - CANCEL_HOLD,
            ),
        )
        self.db.execute(
            "UPDATE deliveries SET deadline_at = ?, next_attempt_at = ?, attempts = 0, "
            "generation = generation + 1 "
            "WHERE post_url = ? AND state IN (?, ?, ?) AND send_state = 'none' "
            "AND post_attempted_at IS NULL",
            (now + self.deadline, now + 1, post_url, *OPEN_STATES),
        )
        current = self.get(post_url)
        return current is not None and current.detail != "annulation_admin"

    def reconcile(self) -> None:
        """Une version antérieure (retour arrière) ignore l'état d'envoi : le
        recaler sur ce qu'elle a réellement écrit.
        """
        self.db.execute(
            "UPDATE deliveries SET send_state = 'accepted', generation = generation + 1 "
            "WHERE state = 'submitted' AND send_state != 'accepted'"
        )
        # Aucune trace d'envoi : un nouveau grab de l'ancienne version a tout
        # remis à zéro, ou n'a jamais rien envoyé.
        self.db.execute(
            "UPDATE deliveries SET send_state = 'none', torrent_id = NULL, "
            "generation = generation + 1 WHERE state != 'submitted' "
            "AND send_state != 'none' AND post_attempted_at IS NULL AND post_attempts = 0"
        )
        self.db.execute(
            "UPDATE deliveries SET send_state = 'uncertain', generation = generation + 1 "
            "WHERE state != 'submitted' AND send_state = 'none' "
            "AND (post_attempted_at IS NOT NULL OR post_attempts > 0)"
        )
        # « accepté » avec un envoi daté mais sans confirmation : l'ancienne
        # version a pu renvoyer sans réponse. Mieux vaut le signaler que de
        # conclure à un succès.
        self.db.execute(
            "UPDATE deliveries SET send_state = 'uncertain', generation = generation + 1 "
            "WHERE state NOT IN ('submitted', 'pending') AND send_state = 'accepted' "
            "AND post_attempted_at IS NOT NULL"
        )

    def get(self, post_url: str) -> Delivery | None:
        row = self.db.fetchone("SELECT * FROM deliveries WHERE post_url = ?", (post_url,))
        return self._row(row) if row else None

    def list(self, limit: int = 100) -> list[Delivery]:
        rows = self.db.fetchall(
            "SELECT * FROM deliveries ORDER BY updated_at DESC LIMIT ?", (limit,)
        )
        return [self._row(r) for r in rows]

    @staticmethod
    def _row(row) -> Delivery:
        return Delivery(**{k: row[k] for k in Delivery.__dataclass_fields__})

    def _update(self, post_url: str, **values) -> None:
        values["updated_at"] = time.time()
        columns = ", ".join(f"{k} = ?" for k in values)  # noms fixés par le code
        self.db.execute(
            f"UPDATE deliveries SET {columns}, generation = generation + 1 WHERE post_url = ?",  # noqa: S608
            (*values.values(), post_url),
        )

    def _transition(self, delivery: Delivery, **values) -> None:
        """CAS SQLite : aucune écriture d'un worker sur un instantané périmé."""
        values["updated_at"] = time.time()
        columns = ", ".join(f"{key} = ?" for key in values)
        count = self.db.execute(
            f"UPDATE deliveries SET {columns}, generation = generation + 1 "  # noqa: S608
            "WHERE post_url = ? AND generation = ?",
            (*values.values(), delivery.post_url, delivery.generation),
        )
        if count != 1:
            raise _StaleDelivery
        delivery.generation += 1
        for key, value in values.items():
            if key != "updated_at":
                setattr(delivery, key, value)

    def _held(self, delivery: Delivery) -> bool:
        """Aucune échéance ne constitue une preuve de non-acceptation."""
        return delivery.send_state == "uncertain"

    def _later(self, delivery: Delivery, state: str, detail: str) -> None:
        if self._held(delivery):
            detail = "envoi_incertain"  # ne pas oublier l'envoi en suspens
        delay = min(300.0, self.poll * 1.6 ** min(delivery.attempts, 12))
        delay *= 0.8 + random.random() * 0.4  # noqa: S311 - gigue
        self._transition(
            delivery,
            state=state,
            detail=detail,
            attempts=delivery.attempts + 1,
            next_attempt_at=time.time() + delay,
        )

    # -- traitement ------------------------------------------------------

    async def run_due(self) -> int:
        rows = self.db.fetchall(
            "SELECT post_url FROM deliveries WHERE state IN (?, ?, ?) AND next_attempt_at <= ? "
            "ORDER BY next_attempt_at LIMIT 20",
            (*OPEN_STATES, time.time()),
        )
        for row in rows:
            await self.process(row["post_url"])
        return len(rows)

    async def process(self, post_url: str) -> str:
        lease = self.config_lease() if self.config_lease else nullcontext()
        async with self._serialized(post_url), lease:
            delivery = self.get(post_url)
            if delivery is None or delivery.state not in OPEN_STATES or self.client is None:
                return delivery.state if delivery else "inconnu"
            try:
                try:
                    await self._step(delivery)
                except (RdtError, FetchError, BlockedDestination, ValueError) as exc:
                    self._later(delivery, delivery.state, f"rdt_indisponible:{type(exc).__name__}")
                    log.warning("remise en attente : %s", type(exc).__name__)
                    self._expire(delivery)
            except _StaleDelivery:
                # Le worker qui détient la génération récente poursuit la réconciliation.
                pass
            return self.get(post_url).state  # type: ignore[union-attr]

    def _expire(self, delivery: Delivery | None) -> bool:
        if delivery and delivery.state in OPEN_STATES and time.time() >= delivery.deadline_at:
            if self._held(delivery):
                return False  # seule la lecture de RDT reste permise
            detail = delivery.detail or "echeance"
            if delivery.state == "pending":
                # Jamais vue chez RDT : client mal routé ou NZB envoyé en addurl.
                detail = "tache_introuvable_verifier_client_sabnzbd_et_addfile"
            self._transition(delivery, state="expired", detail=detail)
            return True
        return False

    async def _step(self, delivery: Delivery) -> None:
        if self._expire(delivery):
            return
        item = await self._read(delivery)
        if item is None:
            return
        if self._held(delivery):  # seulement relire la tâche, sans renvoyer
            if time.time() >= (delivery.post_attempted_at or 0.0) + self.uncertain_hold:
                await self._waiting_user(delivery, "envoi_incertain")
            else:
                self._later(delivery, "waiting_rdt", delivery.detail)
            return
        links, reason = await self.links_for(delivery.release_id, delivery.profile)
        if not links:
            await self._refused(delivery, reason or "aucun_lien")
            return
        if delivery.post_attempts >= MAX_POST_ATTEMPTS:
            self._transition(delivery, state="failed", detail="envois_epuises")
            return
        # La vérification des liens prend du temps : la tâche est relue juste
        # avant l'envoi.
        item = await self._read(delivery)
        if item is None or self._expire(delivery):
            return
        # Dernier contrôle, sans rien attendre entre lui et l'envoi.
        sources = links.sources if isinstance(links, SelectedLinks) else {}
        if self.refusal:
            for ident in dict.fromkeys((delivery.release_id, *sources)):
                if reason := self.refusal(ident, delivery.profile):
                    await self._refused(delivery, reason)
                    return
        # Le débrideur de RDT ou son compte ont pu changer pendant la vérification.
        if self.recheck and (reason := self.recheck(links)):
            await self._refused(delivery, reason)
            return
        # Trace avant l'envoi : après une coupure, on relit la tâche d'abord.
        self._transition(
            delivery,
            state="waiting_rdt",
            send_state="uncertain",
            attempt_id=uuid.uuid4().hex,
            selected_sources=json.dumps(sources, sort_keys=True),
            post_attempted_at=time.time(),
            post_attempts=delivery.post_attempts + 1,
            torrent_id=item.torrent_id,
            # Tant qu'aucune réponse n'est lue, l'envoi peut avoir abouti, même
            # si le processus s'arrête ici.
            detail="envoi_incertain",
        )
        try:
            status, _message = await self.client.add_links(item.torrent_id, links)  # type: ignore[union-attr]
        except FetchError:
            self._later(delivery, "waiting_rdt", "envoi_incertain")
            return
        if status == 200:
            self._transition(delivery, state="submitted", send_state="accepted", detail="remis")
            log.info(
                "liens remis à RDT (%d) édition=%s via=%s",
                len(links),
                delivery.release_id[:12],
                ",".join(f"{name}:{ident[:12]}" for ident, name in sources.items()) or "-",
            )
            return
        after = await self.client.get_ddl(delivery.post_url)  # type: ignore[union-attr]
        if (
            after
            and after.post_url == delivery.post_url
            and after.torrent_id == item.torrent_id
            and assess(after, self.categories)[0] == "done"
        ):
            self._transition(
                delivery, state="submitted", send_state="accepted", detail="deja_alimentee"
            )
        else:
            # Aucun statut d'erreur seul ne certifie que RDT n'a rien enregistré.
            self._later(delivery, "waiting_rdt", "envoi_incertain")

    async def _read(self, delivery: Delivery) -> DdlItem | None:
        """La tâche si elle attend bien des liens, sinon l'état est mis à jour."""
        item = await self.client.get_ddl(delivery.post_url)  # type: ignore[union-attr]
        if item is None:
            if delivery.state == "pending":
                self._later(delivery, "pending", "tache_pas_encore_creee")
            elif delivery.post_attempted_at:
                self._transition(delivery, state="failed", detail="tache_supprimee_apres_envoi")
            elif delivery.torrent_id:
                self._transition(delivery, state="failed", detail="tache_disparue")
            else:
                self._later(delivery, "pending", "tache_disparue")
            return None
        if item.post_url != delivery.post_url or not item.torrent_id:
            self._transition(delivery, state="failed", detail="identite_divergente")
            return None
        if delivery.state == "pending" and self._new_task(delivery, item):
            # Un nouveau grab a créé une autre tâche : elle n'a jamais rien reçu.
            self._transition(
                delivery,
                send_state="none",
                attempt_id=None,
                selected_sources="{}",
                post_attempted_at=None,
                post_attempts=0,
                torrent_id=None,
                detail="",
            )
        if delivery.torrent_id not in (None, item.torrent_id):
            self._transition(
                delivery,
                state="failed",
                detail="tache_remplacee_apres_envoi"
                if delivery.post_attempted_at
                else "tache_remplacee",
            )
            return None
        decision, reason = assess(item, self.categories)
        if decision == "done":
            # Réconciliation : envoi précédent abouti, ou saisie manuelle.
            detail = "confirme" if delivery.post_attempted_at else "alimentee_hors_bridge"
            self._transition(
                delivery,
                state="submitted",
                send_state="accepted",
                torrent_id=item.torrent_id,
                detail=f"{detail}_{reason}" if reason else detail,
            )
        elif decision == "fail":
            self._transition(delivery, state="failed", torrent_id=item.torrent_id, detail=reason)
        elif decision == "wait":
            self._transition(delivery, torrent_id=item.torrent_id)
            self._later(delivery, "waiting_rdt", reason)
        elif delivery.send_state == "accepted":  # la même tâche a déjà reçu ses liens
            self._transition(
                delivery, state="submitted", torrent_id=item.torrent_id, detail="deja_remise"
            )
        else:
            if delivery.state == "pending" or delivery.torrent_id is None:
                self._transition(delivery, state="waiting_rdt", torrent_id=item.torrent_id)
            return item
        return None

    @staticmethod
    def _new_task(delivery: Delivery, item: DdlItem) -> bool:
        """Une autre tâche que celle qui a pu recevoir les liens. Après un envoi
        sans réponse, seulement une fois que celui-ci ne peut plus être en vol.
        """
        if delivery.send_state == "none" or not delivery.torrent_id:
            return False
        if item.torrent_id == delivery.torrent_id:
            return False
        return (
            delivery.send_state == "accepted"
            or time.time() >= (delivery.post_attempted_at or 0.0) + REPLAY_HOLD
        )

    async def _refused(self, delivery: Delivery, reason: str) -> None:
        if reason in PERMANENT_REFUSALS:
            self._transition(delivery, state="failed", detail=reason)
        else:
            await self._waiting_user(delivery, reason)

    async def _waiting_user(self, delivery: Delivery, reason: str) -> None:
        self._later(delivery, "waiting_user", reason)
        if self.notify and not delivery.notified_at:
            self._transition(delivery, notified_at=time.time())
            try:
                await self.notify(delivery.title)
            except Exception as exc:
                log.warning("notification impossible (%s)", type(exc).__name__)

    async def run_forever(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await self.run_due()
            except Exception as exc:  # la boucle ne doit pas mourir
                log.error("boucle de remise : %s", type(exc).__name__)
            try:
                await asyncio.wait_for(stop.wait(), min(self.poll, 2.0))
            except TimeoutError:
                pass


def _retrieve(task: asyncio.Task) -> None:
    """Un échec dont plus personne n'attend le résultat n'est pas une alerte."""
    if not task.cancelled():
        task.exception()


def _canonical_base(base: str) -> str:
    """Même forme que ``new Uri(x).ToString()`` chez RDT : schéma et hôte en
    minuscules, port par défaut retiré.
    """
    parts = urlsplit(base.rstrip("/"))
    host = (parts.hostname or "").lower()
    if ":" in host:
        host = f"[{host}]"
    default = 443 if parts.scheme == "https" else 80
    port = f":{parts.port}" if parts.port and parts.port != default else ""
    return f"{parts.scheme.lower()}://{host}{port}{parts.path.rstrip('/')}"
