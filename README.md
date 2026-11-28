# robot-pr

Barrière de relecture des pull requests : un check-run posé par une GitHub App,
exigé par un ruleset, après dépôt d'une attestation de relecture dans un journal privé.

## Contenu

| Fichier | Rôle |
|---|---|
| `.github/workflows/relecture.yml` | `workflow_dispatch` : vérifie l'acteur, la tête de la PR, la CI et l'attestation, puis pose `relecture-opus` / `relecture-audit` |
| `.github/workflows/audit-fusions.yml` | quotidien : signale les fusions sans les deux checks (issue avec numéros seulement, alerte Telegram optionnelle) |
| `modeles/etiquettes-sensibles.yml` | modèle à copier dans chaque dépôt suivi (labels `sensible:*`) |
| `config/chemins-sensibles.json` | motifs de chemins sensibles par dépôt (argent, données, sécurité, migration) |
| `outils/attester-relecture.py` | dépose le verdict au journal par l'API puis lance `relecture.yml` |
| `outils/ruleset-r4.json` | ruleset « barrière-relecture » prêt à poser |
| `tests/` | tests de garde (clé seulement dans `relecture.yml`, pas de `pull_request_target`, actions épinglées par SHA, permissions minimales) |

## Réglages

- Variables du dépôt : `RELECTURE_APP_ID` (identifiant client de l'App), `RELECTURE_ACTEUR_AUTORISE` (logins séparés par des virgules ; vide = refus), `RELECTURE_APP_SLUG`, `AUDIT_DEPUIS` (AAAA-MM-JJ), `AUDIT_AUTEURS_EXEMPTES` (optionnel).
- Secret : `RELECTURE_APP_PRIVATE_KEY`, référencé uniquement par `relecture.yml`. Le placer dans l'environnement `relecture`, limité à la branche `main`.
- App de relecture : Checks en écriture, Pull requests en lecture, Contents en lecture ; installée sur les dépôts suivis et sur le dépôt du journal.
- Les entrées de `workflow_dispatch` ne contiennent que le dépôt, des numéros, le SHA et l'empreinte du verdict.

## Format du verdict (journal)

Fichier `relectures/<dépôt>-<PR>-<sha>-<type>.md`, avec ces lignes exactes :
`VERDICT : BON`, `MODELE : opus`, `TYPE : opus|audit`, `DEPOT : …`, `PR : …`, `SHA : …`.

## Ruleset

```
id=$(gh api apps/<slug-app-relecture> --jq .id)
sed "s/\"__ID_NUMERIQUE_APP_RELECTURE__\"/$id/" outils/ruleset-r4.json > r4.json
gh api -X POST repos/<proprietaire>/<depot>/rulesets --input r4.json
```

## Tests

```
python3 -I -X utf8 -m unittest discover -s tests -v
```
