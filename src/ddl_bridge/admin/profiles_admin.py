"""Lecture, contrôle et remplacement de ``profiles.yaml``.

Le fichier reste la référence : le texte est écrit tel quel (commentaires
compris), après validation, sauvegarde de l'ancien et remplacement atomique. Le
rechargement à chaud habituel l'applique ensuite.
"""

from __future__ import annotations

import hashlib
import os
import tempfile
import time
from pathlib import Path

import yaml

from ddl_bridge.config_reload import profiles_file
from ddl_bridge.profiles import Profile, parse_profiles
from ddl_bridge.services import Services

KEPT_BACKUPS = 20
MAX_CONTENT = 128 * 1024  # bien au-delà d'un fichier de profils écrit à la main
MAX_PROFILES = 100


class ReadOnly(Exception):
    """Le montage de configuration n'accepte pas l'écriture."""


class Conflict(Exception):
    """Le fichier a changé depuis sa lecture."""


def path_of(services: Services) -> Path:
    """Le fichier en vigueur."""
    return profiles_file(services.settings.config_dir, services.settings.profiles_dir)


def read(services: Services) -> str:
    try:
        return path_of(services).read_text(encoding="utf-8")
    except FileNotFoundError:
        return ""


def digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def destination(services: Services) -> tuple[Path | None, str]:
    """(fichier à remplacer, "") ou (None, pourquoi la console n'écrit pas).

    Un lien symbolique n'est suivi que s'il reste dans son dossier et ne désigne
    ni les fournisseurs ni un plugin : sinon la console écrirait, avec des
    profils, un fichier qu'elle n'a pas à toucher.
    """
    path = services.settings.profiles_target
    target = path.resolve()
    if path.is_symlink():
        folder = path.parent.resolve()
        inside = target.is_relative_to(folder)
        protected = inside and (
            target.name == "providers.yaml" or target.relative_to(folder).parts[0] == "providers"
        )
        if not inside or protected:
            return None, "lien_inattendu"
    if target.is_dir() or not os.access(target.parent, os.W_OK):
        return None, "lecture_seule"
    if target.exists() and not os.access(target, os.W_OK):
        return None, "lecture_seule"
    return target, ""


def describe(profile: Profile) -> dict:
    return profile.model_dump(mode="json", exclude={"id"})


def effective(services: Services) -> dict:
    content = read(services)
    target, blocked = destination(services)
    return {
        "content": content,
        "hash": digest(content),
        "writable": target is not None,
        "write_blocked": blocked,
        "path": str(path_of(services)),
        "saved_to": str(services.settings.profiles_target),
        "newznab_profile": services.arr_profile.id,
        "profiles": {
            name: {
                "values": describe(profile),
                "declared": profile.model_dump(mode="json", exclude_defaults=True, exclude={"id"}),
                "variants": {k: v.id for k, v in profile.variants.items()},
            }
            for name, profile in services.profiles.items()
        },
        "reload": services.config_reload,
    }


def compare(services: Services, first: str, second: str) -> dict:
    a, b = services.profiles.get(first), services.profiles.get(second)
    if a is None or b is None:
        raise ValueError("profil inconnu")
    left, right = describe(a), describe(b)
    return {
        "differences": {
            key: {"a": left[key], "b": right[key]} for key in left if left[key] != right[key]
        }
    }


def _errors(exc: Exception) -> list[str]:
    """Des messages lisibles, sans recopier le document."""
    if isinstance(exc, yaml.YAMLError):
        mark = getattr(exc, "problem_mark", None)
        where = f" (ligne {mark.line + 1}, colonne {mark.column + 1})" if mark else ""
        return [f"YAML invalide{where}"]
    if hasattr(exc, "errors"):
        return [
            f"{'.'.join(str(p) for p in error['loc']) or 'profil'} : {error['msg']}"
            for error in exc.errors()[:20]
        ]
    return [str(exc)[:300]]


def _in_use(services: Services, removed: set[str]) -> list[str]:
    warnings = []
    for name in sorted(removed):
        tokens = services.db.count(
            "SELECT COUNT(*) FROM tokens WHERE profile = ? AND revoked_at IS NULL", (name,)
        )
        open_ = services.db.count(
            "SELECT COUNT(*) FROM deliveries WHERE profile = ? "
            "AND state IN ('pending', 'waiting_rdt', 'waiting_user')",
            (name,),
        )
        issued = services.db.count("SELECT COUNT(*) FROM posts WHERE profile = ?", (name,))
        if tokens or open_ or issued:
            warnings.append(
                f"profil « {name} » supprimé mais utilisé : {tokens} jeton(s) Stremio, "
                f"{open_} remise(s) en cours, {issued} NZB émis"
            )
    return warnings


def _parse(content: str) -> dict[str, Profile]:
    if len(content.encode()) > MAX_CONTENT:
        raise ValueError("fichier trop volumineux pour la console")
    # Quelques alias suffisent à faire exploser la mémoire à la lecture.
    if any(isinstance(e, yaml.AliasEvent) for e in yaml.parse(content, Loader=yaml.SafeLoader)):
        raise ValueError("les alias YAML (*nom) ne sont pas acceptés par la console")
    profiles = parse_profiles(content, strict=True)
    if len(profiles) > MAX_PROFILES:
        raise ValueError(f"plus de {MAX_PROFILES} profils")
    return profiles


def validate(services: Services, content: str) -> dict:
    try:
        profiles = _parse(content)
    except Exception as exc:
        return {"valid": False, "errors": _errors(exc), "warnings": []}
    current = services.profiles
    changed = {
        name: {key: {"avant": old[key], "après": new[key]} for key in new if old[key] != new[key]}
        for name in set(current) & set(profiles)
        if (old := describe(current[name])) != (new := describe(profiles[name]))
    }
    removed = set(current) - set(profiles)
    warnings = _in_use(services, removed)
    known = set(services.registry.instances)
    for name, profile in profiles.items():
        if missing := sorted({*profile.providers, *profile.provider_priority} - known):
            warnings.append(f"profil « {name} » : fournisseurs inconnus {', '.join(missing)}")
    return {
        "valid": True,
        "errors": [],
        "warnings": warnings,
        "added": sorted(set(profiles) - set(current)),
        "removed": sorted(removed),
        "changed": changed,
        "needs_confirmation": bool(_in_use(services, removed)),
    }


def _backup(services: Services, content: bytes) -> str:
    directory = services.settings.data_dir / "backups"
    directory.mkdir(parents=True, exist_ok=True)
    moment = time.strftime("%Y%m%d-%H%M%S", time.gmtime())
    name = f"profiles-{moment}-{time.time_ns() % 10**6:06d}.yaml"
    (directory / name).write_bytes(content)
    for old in sorted(directory.glob("profiles-*.yaml"))[:-KEPT_BACKUPS]:
        old.unlink(missing_ok=True)
    return name


def apply(services: Services, content: str, base_hash: str) -> dict:
    """Écriture synchrone : aucune autre requête ne s'intercale entre le contrôle
    de version et le remplacement."""
    if digest(read(services)) != base_hash:
        raise Conflict
    path, _ = destination(services)
    if path is None:
        raise ReadOnly
    previous = path_of(services)
    backup = _backup(services, previous.read_bytes()) if previous.is_file() else ""
    temporary = ""
    try:
        mode = path.stat().st_mode & 0o777 if path.is_file() else 0o644
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".profiles-", suffix=".tmp")
        with os.fdopen(handle, "wb") as stream:
            stream.write(content.encode())
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        os.replace(temporary, path)
    except OSError as exc:  # montage en lecture seule ou fichier monté seul
        if temporary:
            Path(temporary).unlink(missing_ok=True)
        raise ReadOnly from exc
    return {"backup": backup, "hash": digest(content)}
