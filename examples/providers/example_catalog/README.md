# Exemple de fournisseur externe

```bash
cp -r examples/providers/example_catalog config/providers/
```

Puis dans `config/providers.yaml`, après relecture du code :

```yaml
providers:
  - id: exemple
    type: example_catalog
    enabled: true
    trusted: true
    config:
      path: /config/providers/example_catalog/sample.csv
```

Aucune reconstruction d'image ni `pip` n'est nécessaire.
