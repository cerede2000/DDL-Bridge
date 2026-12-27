#!/bin/sh
# Dépose un bundle Git complet (toutes les branches) dans le dossier partagé.
set -eu
dest="${1:-/mnt/project-files/ddl-bridge-fr/ddl-bridge-fr.bundle}"
tmp="$(mktemp -u).bundle"
git bundle create "$tmp" --all >/dev/null 2>&1
git bundle verify "$tmp" >/dev/null 2>&1
cp "$tmp" "$dest"
rm -f "$tmp"
echo "bundle : $dest ($(git log -1 --format=%h))"
