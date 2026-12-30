# Audit indépendant de la 0.6.0 (`a15601d`) : suites données dans la 0.7.0

Les essais nommés passent sur des doubles. Aucun service réel (RDT Client,
débrideur, AllDebrid, lecteur) n'a été sollicité.

| Point | Avant | Après | Essais |
|---|---|---|---|
| AUD-01 (P1) découverte du débrideur et des hébergeurs | réglages fixes ; `grab` pour AllDebrid et Real-Debrid seulement | découverte natif/compatible, quatre débrideurs, diagnostics distincts, secours par les anciens réglages | `test_capabilities.py`, `lab/recette_test.sh` |
| AUD-02 (P1) réponses de RDT | une réponse mal typée pouvait passer pour valide | lecture stricte ; une réponse douteuse n'autorise aucune remise | `test_rdt_contract.py` |
| AUD-03 (P1) politique du renderer | une navigation hors des pages désignées n'était vue qu'à l'arrivée ; clés d'essai permises partout | services de vérification bloqués hors recette ; clés d'essai sur `private_hosts` seulement ; navigation HTTP hors pages refusée | `test_render_policy.py` |
| AUD-04 (P1) publication | une ancienne branche pouvait faire reculer `test` | `test` = tête de `main` seulement ; tags de commit jamais réécrits | `test_publication.py` |
| AUD-05 (P2) versions du SDK | versions mal formées ou trop récentes acceptées | `X.Y[.Z]`, même majeure, mineure ≤ 2 ; 1.0 et 1.1 inchangés | `test_audit_core.py` |
| AUD-06 (P2) session dérivée | limites par défaut retrouvées | limites et politique héritées ; domaines au repos oubliés | `test_audit_core.py` |
| AUD-07 (P2) identité des hébergeurs | `host_key` confondait des sites sans rapport | identité par domaines annoncés ou domaine enregistrable ; la clé de RDT reste à l'identique pour le regroupement | `test_audit_core.py` |
| AUD-08 (P2) reconnexions RDT | simultanées possibles | une seule partagée, refus non répété, aucun POST rejoué | `test_rdt_contract.py` |
| AUD-09 (P2) mémoire | verrous de remise gardés | libérés au dernier utilisateur, même après annulation | `test_rdt_contract.py` |
| AUD-10 (P2) recette en CI | manuelle | recette et ShellCheck en CI et avant publication | workflows |
| AUD-11 (P3) option retirée | `interaction_browser_hosts` invalidait les interactions | lue, sans effet | `test_audit_core.py` |

## Limites qui restent

- AUD-01 : forme de la liste Debrid-Link non vérifiée sur le service réel ; clé
  d'API RDT (PR 1100) non prise en charge.
- AUD-03 : en HTTPS, le filtre ne voit que l'hôte d'une navigation
  intermédiaire ; la vérification des chemins porte sur le départ et l'arrivée.
- AUD-04 : les règles sont testées avec un faux registre ; elles n'ont pas
  encore tourné sur GHCR.
