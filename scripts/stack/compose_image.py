"""Change la seule image d'un service dans un fichier Compose.

Exécuté dans un conteneur de l'image DDL Bridge (qui a PyYAML), sans réseau ni
montage : tout passe par l'entrée et la sortie standard.

    python -c "$(cat compose_image.py)" set SERVICE IMAGE   < compose.yml > nouveau.yml
    python -c "$(cat compose_image.py)" check SERVICE IMAGE < avant.json\\0après.json

« set » ne réécrit que les caractères de la valeur « image: » du service :
commentaires, variables, secrets et autres services restent à l'octet près.
« check » compare les configurations rendues par « docker compose config » : seule
l'image du service peut avoir changé.

Codes de sortie : 3, le service n'a pas de ligne « image: » dans ce fichier ;
4, modification refusée (la raison est sur la sortie d'erreur).
"""

import json
import sys

import yaml

ABSENT, REFUSED = 3, 4


class Refused(Exception):
    pass


def _entry(node, key):
    """(clé, valeur) d'une table YAML, ou None."""
    if isinstance(node, yaml.MappingNode):
        for name, value in node.value:
            if isinstance(name, yaml.ScalarNode) and name.value == key:
                return name, value
    return None


def set_image(text: str, service: str, image: str) -> str | None:
    """Le fichier avec la nouvelle image ; None si le service n'y déclare pas
    d'image."""
    if not image or any(c in image for c in " \t\r\n\"'#{}[],&*!|>%`"):
        raise Refused(f"référence d'image inattendue : {image!r}")
    bom = "\ufeff" if text.startswith("\ufeff") else ""
    text = text[len(bom) :]
    node = yaml.compose(text, Loader=yaml.SafeLoader)
    for key in ("services", service):
        found = _entry(node, key)
        if found is None:
            return None
        node = found[1]
    found = _entry(node, "image")
    if found is None:
        return None
    key, value = found
    start, end = value.start_mark.index, value.end_mark.index
    before = text[key.end_mark.index : start].strip() if start >= key.end_mark.index else ""
    written = text[start:end]
    # Une ancre ou un alias partage la valeur avec d'autres endroits du fichier.
    if before != ":" or not isinstance(value, yaml.ScalarNode) or written[:1] in "&*|>":
        raise Refused(f"image de « {service} » écrite par ancre, alias ou bloc")
    quote = value.style if value.style in ("'", '"') else ""
    return f"{bom}{text[:start]}{quote}{image}{quote}{text[end:]}"


def check(before: dict, after: dict, service: str, image: str) -> None:
    """Refuse si autre chose que l'image du service a changé."""
    try:
        old, new = before["services"][service], after["services"][service]
    except KeyError as missing:
        raise Refused(f"service {missing} absent de la configuration") from None
    if new.get("image") != image:
        raise Refused(f"« {service} » n'utiliserait pas {image}")
    old.pop("image", None)
    new.pop("image")
    changed = sorted(
        name
        for name in set(before["services"]) | set(after["services"])
        if before["services"].get(name) != after["services"].get(name)
    )
    if changed:
        raise Refused(f"d'autres réglages changeraient, services : {', '.join(changed)}")
    if before != after:
        raise Refused("d'autres réglages du projet changeraient")


def main(argv: list[str]) -> int:
    mode, service, image = argv
    data = sys.stdin.buffer.read()
    try:
        if mode == "set":
            result = set_image(data.decode("utf-8"), service, image)
            if result is None:
                return ABSENT
            sys.stdout.buffer.write(result.encode("utf-8"))
        elif mode == "check":
            before, after = (json.loads(part) for part in data.split(b"\0"))
            check(before, after, service, image)
        else:
            raise Refused(f"mode inconnu : {mode}")
    except Refused as reason:
        print(reason, file=sys.stderr)
        return REFUSED
    except (yaml.YAMLError, ValueError) as error:
        print(f"fichier Compose illisible ({type(error).__name__})", file=sys.stderr)
        return REFUSED
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
