# Mise à jour des métadonnées du plugin externe FS24

Ce correctif s'applique à la version du plugin externe 1.1.3 déjà installée.
Il ne distribue pas le plugin lui-même et ne modifie ni ses opérations réseau,
ni les contrôles d'accès, ni les résolveurs.

Le plugin reste monté sous /config/providers/fs24 ; il n'est pas incorporé
dans l'image du cœur. Sauvegarder le plugin, vérifier l'application
(`patch --dry-run -d /chemin/de/config -p1 < metadata-1.1.4.patch`),
puis appliquer le correctif à froid. Une recréation de DDL-Bridge est nécessaire
pour mettre à jour le code Python du plugin et l'image du cœur. Les fichiers
YAML seront ensuite rechargés automatiquement.

Voir [EXPLOITATION.md](../../docs/EXPLOITATION.md).
