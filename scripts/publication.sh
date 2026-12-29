#!/usr/bin/env bash
# Règles de publication des images, appelées par .github/workflows/publish.yml.
#   publication.sh digest TAG
#       digest publié sous TAG ; rien si le tag n'existe pas.
#   publication.sh plan SHA DIGEST TAG…
#       parmi les tags de référence demandés, ceux qui peuvent désigner DIGEST :
#       « test » seulement si SHA est la tête actuelle de main ; une version
#       déjà publiée sous un autre digest est un refus (code 1).
# Au moindre doute (registre ou dépôt injoignable) : code 2, rien ne bouge.
set -euo pipefail

registry="${REGISTRY:-https://ghcr.io}"
repository="${REPOSITORY:-cerede2000/ddl-bridge-fr}"
remote="${REMOTE:-origin}"
accept='application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.v2+json, application/vnd.docker.distribution.manifest.list.v2+json'

doubt() {
  echo "publication : $*" >&2
  exit 2
}

digest() {
  local token headers status found
  token="$(curl -fsS "$registry/token?scope=repository:$repository:pull" | jq -er .token)" ||
    doubt "jeton du registre indisponible"
  headers="$(mktemp)"
  status="$(curl -sS --head -o "$headers" -w '%{http_code}' \
    -H "Authorization: Bearer $token" -H "Accept: $accept" \
    "$registry/v2/$repository/manifests/$1")" || doubt "registre injoignable"
  found="$(tr -d '\r' <"$headers" | sed -n 's/^docker-content-digest: *//Ip')"
  rm -f -- "$headers"
  case "$status" in
    200)
      [[ "$found" =~ ^sha256:[0-9a-f]{64}$ ]] || doubt "digest illisible pour $1"
      echo "$found"
      ;;
    404) ;;
    *) doubt "registre : HTTP $status pour $1" ;;
  esac
}

main_head() {
  local head
  head="$(git ls-remote --exit-code "$remote" refs/heads/main | cut -f1)" ||
    doubt "tête de main indisponible"
  echo "$head"
}

plan() {
  local sha="$1" wanted="$2" tag existing head
  shift 2
  local allowed=()
  for tag in "$@"; do
    if [ "$tag" = test ]; then
      head="$(main_head)"
      if [ "$head" != "$sha" ]; then
        echo "publication : test inchangé, $sha n'est pas la tête de main" >&2
        continue
      fi
    else
      existing="$(digest "$tag")"
      if [ -n "$existing" ] && [ "$existing" != "$wanted" ]; then
        echo "publication : $tag désigne déjà une autre image, refus de l'écraser" >&2
        exit 1
      fi
    fi
    allowed+=("$tag")
  done
  echo "${allowed[*]:-}"
}

case "${1:-}" in
  digest) digest "${2:?tag}" ;;
  plan) shift; plan "$@" ;;
  *)
    echo "usage : publication.sh digest TAG | plan SHA DIGEST TAG…" >&2
    exit 2
    ;;
esac
