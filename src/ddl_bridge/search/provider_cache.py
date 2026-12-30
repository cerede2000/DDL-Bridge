"""Cache SQLite des résultats de chaque fournisseur.

La clé désigne une source (instance, version, configuration, donc contexte
d'autorisation) et une question (type, identifiants, titre, année, saison,
épisode). Elle n'est qu'une empreinte : aucun identifiant ni secret n'y est
lisible. Les profils n'en font pas partie : ils filtrent après lecture.
"""

from __future__ import annotations

import hashlib
import json
import re
import time

from ddl_bridge.db.database import Database
from ddl_bridge.parsing.text import normalize_title
from ddl_bridge.providers.registry import Instance
from ddl_bridge.sdk import SearchQuery

CACHE_FORMAT = 7  # à incrémenter quand l'identité ou le filtrage changent
STATES = ("positive", "empty", "partial", "error")
MAX_VARIANTS = 4  # titre préféré, original, anglais et un alias


def query_kind(query: SearchQuery) -> str:
    if query.episode is not None:
        return "episode"
    if query.season is not None:
        return "season"
    return query.media_type.value if query.media_type else "general"


def canonical_query(query: SearchQuery) -> dict:
    """Ce que la source voit de la question, sous une forme comparable."""
    media = query.media
    titles = media.all_titles() if media else ()
    return {
        "kind": query_kind(query),
        "type": query.media_type.value if query.media_type else None,
        "imdb": media.imdb_id if media else None,
        "tmdb": media.tmdb_id if media else None,
        "title": normalize_title(media.title) if media else "",
        "titles": sorted({t for t in map(normalize_title, titles) if t}),
        "year": media.year if media else None,
        "season": query.season,
        "episode": query.episode,
        "text": normalize_title(query.text),
        # fr-FR ne reprend jamais la réponse de en-US ni de fr-CA : la langue et
        # l'ordre des titres cherchés en font partie.
        "language": query.language,
        "order": [normalize_title(t) for t in query.titles_by_preference()[:MAX_VARIANTS]]
        if query.language
        else [],
    }


def provider_key(instance: Instance, query: SearchQuery, secrets: str = "") -> str:
    """``secrets`` : contenu actuel des fichiers de secrets, relus par les sources
    à chaque appel."""
    parts = [
        CACHE_FORMAT,
        instance.id,
        instance.manifest.version,
        instance.fingerprint,
        instance.code_digest,
        instance.render_cache_key,
        secrets,
        canonical_query(query),
    ]
    # Ajouté seulement aux instances préqualifiées : les clés des autres restent.
    if inspection := instance.inspection_key():
        parts.append(inspection)
    raw = json.dumps(parts, sort_keys=True)
    return hashlib.sha256(raw.encode()).hexdigest()


class ProviderCache:
    def __init__(self, db: Database, max_entries: int = 5000) -> None:
        self.db = db
        self.max_entries = max_entries

    def get(self, key: str) -> tuple[list[str], dict] | None:
        row = self.db.fetchone(
            "SELECT release_ids, report FROM provider_cache WHERE key = ? AND expires_at > ?",
            (key, time.time()),
        )
        if not row:
            return None
        return json.loads(row["release_ids"]), json.loads(row["report"])

    def put(
        self,
        key: str,
        instance: str,
        query: SearchQuery,
        state: str,
        release_ids: list[str],
        report: dict,
        ttl: float,
    ) -> None:
        if ttl <= 0:
            self.db.execute("DELETE FROM provider_cache WHERE key = ?", (key,))
            return
        wanted = canonical_query(query)
        now = time.time()
        self.db.execute(
            "INSERT OR REPLACE INTO provider_cache (key, provider, kind, media_type, imdb_id, "
            "tmdb_id, title, year, season, episode, state, release_ids, report, created_at, "
            "expires_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                key,
                instance,
                wanted["kind"],
                wanted["type"],
                wanted["imdb"],
                wanted["tmdb"],
                wanted["title"] or wanted["text"],
                wanted["year"],
                wanted["season"],
                wanted["episode"],
                state,
                json.dumps(release_ids),
                json.dumps(report),
                now,
                now + ttl,
            ),
        )
        self.trim()

    def trim(self) -> None:
        """Borne la taille du cache : les entrées les plus anciennes partent."""
        excess = self.count() - self.max_entries
        if excess > 0:
            self.db.execute(
                "DELETE FROM provider_cache WHERE key IN "
                "(SELECT key FROM provider_cache ORDER BY created_at, key LIMIT ?)",
                (excess,),
            )

    def count(self) -> int:
        return self.db.fetchall("SELECT COUNT(*) AS n FROM provider_cache")[0]["n"]

    # -- exploration et invalidation --------------------------------------
    # Aucune de ces opérations ne touche aux releases, aux identités de posts ni
    # aux remises RDT.

    @staticmethod
    def _where(
        provider: str = "", media: str = "", state: str = "", expired: bool | None = None
    ) -> tuple[str, list]:
        clauses: list[str] = []
        params: list = []
        if provider:
            clauses.append("provider = ?")
            params.append(provider)
        if media:
            text = media.strip()
            if re.fullmatch(r"(?i)tt[0-9]{1,10}", text):
                clauses.append("imdb_id = ?")
                params.append(text.lower())
            elif re.fullmatch(r"(?i)tmdb:[0-9]{1,9}", text):
                clauses.append("tmdb_id = ?")
                params.append(int(text[5:]))
            else:
                wanted = normalize_title(text)
                clauses.append("title LIKE ?")
                params.append(f"%{wanted}%" if wanted else "\x00")
        if state:
            clauses.append("state = ?")
            params.append(state)
        if expired is not None:
            clauses.append("expires_at <= ?" if expired else "expires_at > ?")
            params.append(time.time())
        return (" WHERE " + " AND ".join(clauses)) if clauses else "", params

    def entries(self, *, limit: int = 50, offset: int = 0, **filters) -> tuple[list[dict], int]:
        where, params = self._where(**filters)
        total = self.db.fetchall(
            f"SELECT COUNT(*) AS n FROM provider_cache{where}",  # noqa: S608 - clauses fixes
            params,
        )[0]["n"]
        rows = self.db.fetchall(
            "SELECT key, provider, kind, media_type, imdb_id, tmdb_id, title, year, season, "  # noqa: S608
            f"episode, state, release_ids, created_at, expires_at FROM provider_cache{where} "
            "ORDER BY created_at DESC, key LIMIT ? OFFSET ?",
            (*params, max(1, min(limit, 200)), max(0, offset)),
        )
        now = time.time()
        found = []
        for row in rows:
            entry = {k: row[k] for k in row.keys() if k != "release_ids"}  # noqa: SIM118
            entry["results"] = len(json.loads(row["release_ids"]))
            entry["age_seconds"] = int(now - row["created_at"])
            entry["expires_in_seconds"] = int(row["expires_at"] - now)
            found.append(entry)
        return found, total

    def statistics(self) -> dict:
        now = time.time()
        states = {state: 0 for state in STATES}
        providers: dict[str, int] = {}
        expired = 0
        for row in self.db.fetchall(
            "SELECT provider, state, expires_at <= ? AS old, COUNT(*) AS n FROM provider_cache "
            "GROUP BY provider, state, old",
            (now,),
        ):
            states[row["state"]] = states.get(row["state"], 0) + row["n"]
            providers[row["provider"]] = providers.get(row["provider"], 0) + row["n"]
            expired += row["n"] if row["old"] else 0
        return {
            "entries": sum(states.values()),
            "expired": expired,
            "states": states,
            "providers": providers,
            "max_entries": self.max_entries,
        }

    def delete(self, key: str) -> int:
        return self.db.execute("DELETE FROM provider_cache WHERE key = ?", (key,))

    def invalidate(self, *, provider: str = "", media: str = "") -> int:
        """Ciblée : un fournisseur, un média, ou les deux. Sans critère : rien."""
        if not (provider or media):
            return 0
        where, params = self._where(provider=provider, media=media)
        return self.db.execute(f"DELETE FROM provider_cache{where}", params)  # noqa: S608

    def clear(self) -> int:
        return self.db.execute("DELETE FROM provider_cache")

    def forget_failures(self, provider: str) -> int:
        return self.db.execute(
            "DELETE FROM provider_cache WHERE provider = ? AND state IN ('error', 'partial')",
            (provider,),
        )

    def purge_expired(self) -> int:
        return self.db.execute("DELETE FROM provider_cache WHERE expires_at <= ?", (time.time(),))
