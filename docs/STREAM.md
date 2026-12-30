# Stream — remise de sources à AIOStreams (architecture cible)

**Statut : cible approuvée le 30/12/2026, intégration à réaliser.** La
candidate historique 0.7.0 contient encore le cache vidéo et une intégration
directe de MediaFlow. Cette page ne prétend pas qu'ils sont déjà retirés.

La décision de référence est [ARCHITECTURE.md](ARCHITECTURE.md). Le
Bridge ne sert aucun média, ne met aucune vidéo en cache et n'appelle
pas MediaFlow. Le consommateur AIOStreams ou le lecteur choisit son
éventuel proxy. Le Stream ne crée aucune tâche RDT.

## 1. Contrat de remise

- Un profil/jeton privé autorisé et une source correctement qualifiée.
- URL HTTP ou HLS réellement utilisable par le consommateur, nom, qualité,
  langue, taille si connue, identité et échéance utiles.
- En-têtes de lecture nécessaires, explicitement autorisés et non secrets.
- Refus explicite si une archive, un paquet ambigu, un lien intermédiaire
  ou une authentification non transmissible est fourni.
- Résolution officielle d'un lien seulement lorsque nécessaire et autorisée,
  via le service commun des débrideurs ; pas de client réservé à Stream.
- Aucun proxy, cache de blocs, FFmpeg ou relais de plages dans DDL Bridge.

Le contrat officiel Stremio autorise les en-têtes dans
`behaviorHints.proxyHeaders.request`, avec `notWebReady: true`.
Exemple de forme attendue, sur données synthétiques non utilisables en
production (ni preuve de prise en charge par AIOStreams) :

```json
{
  "streams": [
    {
      "name": "DDL Bridge",
      "description": "Fixture autorisée 720p",
      "url": "https://media.example/video.m3u8",
      "behaviorHints": {
        "filename": "fixture.m3u8",
        "notWebReady": true,
        "proxyHeaders": {
          "request": {
            "User-Agent": "FixturePlayer/1.0"
          }
        }
      }
    }
  ]
}
```

La liste autorisée et la validation de chaque valeur appartiennent au
noyau. Ne jamais publier un cookie, Authorization, une clé ou un jeton de
vérification. Une URL privée à durée limitée ne peut être remise qu'au
client explicitement autorisé ; ne pas l'inscrire dans les diagnostics.
Ne pas utiliser les en-têtes pour contourner un contrôle d'accès.

## 2. Raccordement cible

Dans AIOStreams, ajouter le manifeste privé DDL Bridge (Custom addon).
L'adresse du manifeste doit être joignable par AIOStreams et les
destinations de lecture doivent être joignables dans le périmètre
effectivement autorisé du lecteur ou de son proxy externe.
Configurer le proxy éventuel **dans AIOStreams**, pas dans DDL Bridge.

Les réglages exacts de profil et de jeton doivent être documentés à
partir du code réellement livré. Aucun champ de profil supplémentaire
n'est affirmé opérationnel sur cette branche documentaire.

## 3. Vérifier le contrat AIOStreams

Références :

- [Objet Stream du SDK Stremio](https://github.com/Stremio/stremio-addon-sdk/blob/master/docs/api/responses/stream.md)
- [AIOStreams](https://github.com/Viren070/AIOStreams)
- [Adaptateur Built-in à la révision examinée](https://github.com/Viren070/AIOStreams/blob/b175392801ec377ccb700cb2c397e39575f8c048/packages/core/src/proxy/builtin.ts)
- [Adaptateur MediaFlow à la révision examinée](https://github.com/Viren070/AIOStreams/blob/b175392801ec377ccb700cb2c397e39575f8c048/packages/core/src/proxy/mediaflow.ts)

Les adaptateurs examinés transportent des champs d'en-têtes internes ;
cela ne démontre pas à lui seul leur conservation depuis un addon tiers,
la prise en charge HLS complète, ni le débridage d'un lien brut.
Vérifier la révision réellement utilisée et tester, sur un média autorisé :

1. réponse JSON du Bridge, sans MediaFlow ;
2. conservation du résultat et des champs après agrégation AIOStreams ;
3. accès au manifeste HLS, sous-playlists, segments et pistes nécessaires
   par le consommateur, avec les en-têtes autorisés ;
4. absence de nom Docker non joignable en aval ;
5. lecture et seek effectués par le consommateur, sans transport par
   Bridge ;
6. absence d'une nouvelle tâche RDT.

En cas d'incompatibilité, publier un motif explicite et conserver les
sources admissibles. Une correction d'AIOStreams est un chantier distinct.
Ne pas recréer de proxy dans le Bridge pour contourner la limite.

## 4. Historique et retour arrière

La procédure d'activation du cache 4K et des variables Stream historiques
est conservée dans
[la documentation 0.7.0 au commit 3179c235](https://github.com/cerede2000/DDL-Bridge/blob/3179c23565f7bfbe484a7c97fda8062d4f40d813/docs/STREAM.md).
Elle n'est **plus une procédure d'installation recommandée**.

Ne modifier aucun Compose actif, ne supprimer aucun volume et ne
déployer aucune image sans accord. Documenter l'invalidation/retrait
des anciens réglages lors de la future implémentation.
