# Recette après mise à jour

Sur l'installation réelle, après la procédure d'[INSTALLATION.md](INSTALLATION.md).
Cocher au fur et à mesure.

1. **Version** : `/version` annonce `0.2.2` et le commit de l'image.
2. **Démarrage** : `docker compose logs ddl-bridge` sans `ERROR` ni `Traceback` ;
   `docker compose exec ddl-bridge ddl-bridge check` : chaque fournisseur chargé.
3. **Prowlarr** : test de l'indexeur réussi ; une recherche manuelle depuis
   Radarr et une depuis Sonarr rendent des résultats.
4. **Identité** : une release déjà vue avant la mise à jour garde son GUID
   (Radarr ne la propose pas comme nouvelle). Son titre peut s'enrichir
   (`DV.HDR10+`, `Atmos`).
5. **Grab** : un téléchargement de Radarr ou Sonarr arrive dans RDT, une seule
   tâche, liens remis, import réussi.
6. **Remises en cours** avant la mise à jour : toujours présentes (console,
   RDT Client) et non dupliquées.
7. **Stremio** : manifeste installé inchangé ; un film et un épisode se lisent.
8. **Console** `/admin/` : connexion ; tableau de bord ; recherche de diagnostic
   d'un titre connu ; un test de fournisseur avec un titre.
9. **HTTP/2** : page Fournisseurs, « HTTP négocié » conforme à `allow_http2`.
10. **Cache** : la même recherche deux fois affiche « Cache : oui » la seconde.
11. **Rechargement** : modifier `profiles.yaml`, attendre quelques secondes,
    vérifier la génération sur le tableau de bord.
12. **Diagnostic** : chercher dans la console un titre jamais demandé ; il
    n'apparaît pas dans le flux (recherche Prowlarr sans critère).
13. **Limites** : avec `max_results: 1` sur le profil `arr`, une recherche dont
    la meilleure version est indisponible rend la suivante.
14. **Profils dédiés** (si `PROFILES_DIR`) : enregistrer depuis la console ;
    `providers.yaml` et les plugins restent en lecture seule.
15. **Source lente** : avec deux fournisseurs, une source qui ne répond plus ne
    vide pas les résultats de l'autre.
16. **Autres services** : après `update.sh`, `docker compose ps` montre que seul
    `ddl-bridge` a été recréé.

En cas d'échec : export de diagnostic (page Maintenance) puis retour arrière.
