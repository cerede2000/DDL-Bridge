# Code tiers

## WACustom (MIT)

`src/ddl_bridge/parsing/text.py` et les tables de langues, de qualité et de
source de `src/ddl_bridge/parsing/release.py` sont adaptées de
[dydy13014/wacustom](https://github.com/dydy13014/wacustom) (commit a08b03a).

```
MIT License

Copyright (c) 2025 spel
Copyright (c) 2025 10ho

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Ranger (MIT)

Le coupe-circuit par source, le classement par critères ordonnés et une partie
des marqueurs de formats (`search/health.py`, `search/ranking.py`,
`parsing/release.py`) s'inspirent de
[vatax3/ranger](https://github.com/vatax3/ranger) (commit 9885d8a) et ont été
réécrits pour le bridge.

```
Copyright (c) 2026 vatax3
Copyright (c) 2025 spel
Copyright (c) 2025 10ho
```

Licence MIT, dont le texte figure à la section précédente.

## DDLArr Suite (MIT)

`metadata/wikidata.py` adapte l'interrogation de Wikidata, et plusieurs cas
d'essai (`tests/test_ddlarr_cases.py`) adaptent ceux de
[z-m-g/ddlarr-suite](https://github.com/z-m-g/ddlarr-suite) (commit 76e9982) ;
détail dans [docs/ETUDE-DDLARR.md](docs/ETUDE-DDLARR.md).

```
Copyright (c) 2024 z-m-g
```

Licence MIT, dont le texte figure à la première section.

## Wikidata

Les titres obtenus à l'exécution viennent de [Wikidata](https://www.wikidata.org)
(données sous CC0), interrogé selon sa politique d'agent utilisateur.

## Dépendances Python distribuées dans l'image

Versions verrouillées dans `uv.lock`, non modifiées. Le texte complet de chaque
licence est dans l'image, sous
`/app/.venv/lib/python3.12/site-packages/<paquet>.dist-info/`.

| Paquet | Version | Licence |
|---|---|---|
| annotated-doc | 0.0.7 | MIT |
| annotated-types | 0.8.0 | MIT |
| anyio | 4.16.0 | MIT |
| certifi | 2026.11.20 | MPL-2.0 |
| click | 8.5.1 | BSD-3-Clause |
| defusedxml | 0.7.1 | PSF |
| fastapi | 0.169.1 | MIT |
| h11 | 0.16.0 | MIT |
| h2 | 4.4.1 | MIT |
| hpack | 4.2.0 | MIT |
| httpcore | 1.0.9 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| hyperframe | 6.2.1 | MIT |
| idna | 3.22 | BSD-3-Clause |
| opentelemetry-api | 1.46.2 | Apache-2.0 |
| pydantic | 2.14.4 | MIT |
| pydantic-core | 2.50.5 | MIT |
| pyyaml | 6.0.5 | MIT |
| starlette | 1.11.2 | BSD-3-Clause |
| typing-extensions | 4.16.0 | PSF-2.0 |
| typing-inspection | 0.4.5 | MIT |
| uvicorn | 0.58.0 | BSD-3-Clause |

`certifi` (liste d'autorités de certification) est sous MPL-2.0 : ses sources
sont publiées sur <https://github.com/certifi/python-certifi>. `opentelemetry-api`
est imposé par FastAPI ; seule l'interface est présente, sans SDK ni exportateur,
et aucune télémétrie n'est envoyée.

## Image de base

`python:3.12-slim-bookworm` (image officielle Docker, épinglée dans le
`Dockerfile`) : CPython sous licence PSF
(`/usr/local/lib/python3.12/LICENSE.txt`) et paquets Debian, chacun avec sa
mention dans `/usr/share/doc/<paquet>/copyright`. Les sources Debian
correspondantes sont disponibles sur <https://sources.debian.org>.

## Média d'essai

`ddl_bridge/testing/assets/sample.mp4` est une séquence de synthèse de quelques
kilo-octets produite avec FFmpeg ; elle ne contient aucune œuvre.

## Non distribués

Les images citées par `compose.yaml` et par le banc (FlareSolverr, RDT Client,
Prowlarr, Sonarr, Radarr, AIOStreams) sont tirées de leurs éditeurs et gardent
leurs licences. Les autres dépôts étudiés n'ont servi qu'à comprendre des
contrats d'interface ; aucun code n'en est copié (`docs/upstream.md`).
