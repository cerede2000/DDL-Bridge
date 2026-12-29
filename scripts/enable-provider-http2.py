"""Édition minimale de providers.yaml, sortie sur stdout (possiblement sensible).

À exécuter avec le Python du bridge, fichier d'origine monté en lecture seule.
La sortie doit être redirigée vers un fichier temporaire protégé, jamais affichée.
"""

from __future__ import annotations

import copy
import sys
from pathlib import Path

import yaml


def enable_http2(source: str, provider_id: str) -> str:
    data = yaml.safe_load(source)
    if not isinstance(data, dict) or not isinstance(data.get("providers"), list):
        raise ValueError("providers.yaml invalide")
    providers = data["providers"]
    matches = [
        index
        for index, provider in enumerate(providers)
        if isinstance(provider, dict) and provider.get("id") == provider_id
    ]
    if len(matches) != 1:
        raise ValueError("instance absente ou identifiant en double")
    index = matches[0]
    entry = providers[index]
    if entry.get("type") != provider_id:
        raise ValueError("type inattendu")
    root = yaml.compose(source)
    if not isinstance(root, yaml.MappingNode):
        raise ValueError("structure YAML non prise en charge")
    entries = [v for k, v in root.value if k.value == "providers"]
    if len(entries) != 1 or not isinstance(entries[0], yaml.SequenceNode):
        raise ValueError("structure providers non prise en charge")
    node = entries[0].value[index]
    if not isinstance(node, yaml.MappingNode) or node.flow_style:
        raise ValueError("instance YAML en bloc attendue")
    fields = {k.value: (k, v) for k, v in node.value}
    if len(fields) != len(node.value) or "<<" in fields:
        raise ValueError("clé en double ou fusion YAML")
    if "allow_http2" in fields:
        _, value = fields["allow_http2"]
        if not isinstance(entry["allow_http2"], bool):
            raise ValueError("allow_http2 existant invalide")
        if entry["allow_http2"]:
            return source
        start, end = value.start_mark.index, value.end_mark.index
        if source[start:end].lower() != "false":
            raise ValueError("valeur booléenne non canonique : éditer manuellement")
        modified = source[:start] + "true" + source[end:]
    else:
        key, _ = fields["config"]
        position = key.start_mark.index
        line_start = source.rfind("\n", 0, position) + 1
        indent = source[line_start:position]
        if not indent or indent.strip(" "):
            raise ValueError("config doit commencer sur sa propre ligne indentée")
        newline = "\r\n" if "\r\n" in source else "\n"
        modified = (
            source[:line_start] + indent + "allow_http2: true" + newline + source[line_start:]
        )
    expected = copy.deepcopy(data)
    expected["providers"][index]["allow_http2"] = True
    if yaml.safe_load(modified) != expected:
        raise ValueError("modification non limitée à allow_http2")
    return modified


def main():
    if len(sys.argv) != 3:
        raise SystemExit("usage : script providers.yaml ID")
    try:
        source = Path(sys.argv[1]).read_bytes().decode("utf-8")
        modified = enable_http2(source, sys.argv[2])
    except (OSError, ValueError, KeyError, TypeError, yaml.YAMLError):
        # Les erreurs PyYAML peuvent recopier une ligne avec un secret.
        raise SystemExit("Fichier non modifié : configuration non prise en charge") from None
    sys.stdout.buffer.write(modified.encode("utf-8"))


if __name__ == "__main__":
    main()
