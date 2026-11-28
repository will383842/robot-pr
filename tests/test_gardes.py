"""Tests de garde (bibliothèque standard seulement, sans installation)."""
import importlib.util
import sys
import json
import re
import shutil
import subprocess
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
RACINE = Path(__file__).resolve().parent.parent
WORKFLOWS = sorted((RACINE / ".github" / "workflows").glob("*.yml"))
MODELES = sorted((RACINE / "modeles").glob("*.yml"))
TOUS = WORKFLOWS + MODELES
CLE = "RELECTURE_APP_PRIVATE_KEY"

# Écritures autorisées par fichier (permissions du GITHUB_TOKEN, jamais celles de l'App).
ECRITURES_AUTORISEES = {
    "audit-fusions.yml": {"issues"},
    "etiquettes-sensibles.yml": {"pull-requests"},
}


def lire(chemin):
    return chemin.read_text(encoding="utf-8", errors="replace")


def sans_commentaires(texte):
    return "\n".join(re.sub(r"(^|\s)#.*$", "", l) for l in texte.splitlines())


class GardesWorkflows(unittest.TestCase):
    def test_fichiers_presents(self):
        noms = {p.name for p in WORKFLOWS}
        self.assertTrue({"relecture.yml", "audit-fusions.yml", "ci.yml"} <= noms)
        self.assertTrue(MODELES, "modèle etiquettes-sensibles.yml absent")

    def test_cle_seulement_dans_relecture(self):
        # Hors tests, README et documentation : aucun fichier ne cite la clé sauf relecture.yml.
        for dossier in (".github", "modeles", "outils", "config"):
            for p in (RACINE / dossier).rglob("*"):
                if not p.is_file() or "__pycache__" in p.parts:
                    continue
                contient = CLE in lire(p)
                if p.name == "relecture.yml":
                    self.assertTrue(contient, "relecture.yml doit référencer la clé")
                else:
                    self.assertFalse(contient, f"{p.relative_to(RACINE)} ne doit pas citer la clé")

    def test_cle_utilisee_via_secrets_dans_un_seul_pas(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertEqual(len(re.findall(r"secrets\." + CLE, t)), 1)
        self.assertNotIn("secrets: inherit", t)

    def test_aucun_pull_request_target(self):
        for p in TOUS:
            self.assertNotIn("pull_request_target", sans_commentaires(lire(p)), p.name)
            self.assertNotIn("workflow_run", sans_commentaires(lire(p)), p.name)

    def test_actions_epinglees_par_sha(self):
        for p in TOUS:
            for m in re.finditer(r"^\s*(?:-\s*)?uses:\s*(\S+)", lire(p), re.M):
                ref = m.group(1)
                if ref.startswith("./"):
                    continue
                self.assertRegex(ref, r"@[0-9a-f]{40}$", f"{p.name} : {ref} non épinglée par SHA")

    def test_permissions_minimales(self):
        for p in TOUS:
            t = sans_commentaires(lire(p))
            self.assertRegex(t, r"(?m)^permissions:", f"{p.name} : permissions de haut niveau absentes")
            self.assertNotIn("write-all", t)
            self.assertNotIn("read-all", t)
            ecritures = {k for k in re.findall(r"^\s+([a-z-]+):\s*write\s*$", t, re.M)
                         if not k.startswith("permission-")}  # entrées de l'action de jeton
            self.assertLessEqual(ecritures, ECRITURES_AUTORISEES.get(p.name, set()), p.name)
        ci = sans_commentaires(lire(RACINE / ".github/workflows/ci.yml"))
        self.assertNotRegex(ci, r":\s*write")

    def test_jamais_workflows_ni_actions_en_ecriture_dans_le_jeton(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        for interdit in ("permission-workflows", "permission-administration", "permission-secrets",
                         "permission-actions", "permission-contents: write"):
            self.assertNotIn(interdit, t)
        self.assertIn("permission-checks: write", t)

    def test_entrees_jamais_dans_un_shell(self):
        # Toute expression ${{ inputs.* }} ou github.event.* doit être affectée à une variable d'env
        # (ligne « NOM: ${{ ... }} »), jamais écrite dans un script.
        for p in TOUS:
            for i, ligne in enumerate(lire(p).splitlines(), 1):
                if re.search(r"\$\{\{\s*(inputs\.|github\.event\.|github\.head_ref)", ligne):
                    autorise = (
                        re.match(r"^\s+[A-Z_]+:\s*\$\{\{[^}]+\}\}\s*$", ligne)
                        or re.match(r"^\s*(run-name|group):", ligne)
                        or ligne.lstrip().startswith("if:")
                    )
                    self.assertTrue(autorise, f"{p.name}:{i} expression non affectée à l'env")

    def test_checkout_sans_identifiants(self):
        for p in TOUS:
            t = lire(p)
            self.assertEqual(
                len(re.findall(r"actions/checkout@", t)),
                len(re.findall(r"persist-credentials:\s*false", t)),
                p.name,
            )

    def test_pas_de_git_push(self):
        for p in TOUS:
            self.assertNotRegex(sans_commentaires(lire(p)), r"git\s+push", p.name)

    def test_relecture_acteur_configurable_et_garde(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("vars.RELECTURE_ACTEUR_AUTORISE", t)
        self.assertIn("github.triggering_actor", t)
        self.assertIn("refs/heads/main", t)
        self.assertIn("persist-credentials: false", t)
        self.assertIn("relecture-opus", t)
        self.assertIn("relecture-audit", t)

    def test_relecture_dispatch_sans_donnee_privee(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        entrees = set(re.findall(r"^      (\w+):\n        description", t, re.M))
        self.assertEqual(entrees, {"depot", "pr", "sha", "type", "empreinte"})

    def test_concurrence_commune_aux_deux_types(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        m = re.search(r"^concurrency:\n  group: (.+)\n  cancel-in-progress: (\w+)", t, re.M)
        self.assertIsNotNone(m)
        self.assertNotIn("inputs.type", m.group(1))
        self.assertIn("inputs.depot", m.group(1))
        self.assertIn("inputs.pr", m.group(1))
        self.assertEqual(m.group(2), "false")

    def test_app_client_id_et_permission_statuses(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("vars.RELECTURE_APP_CLIENT_ID", t)
        self.assertNotIn("RELECTURE_APP_ID", t)
        self.assertNotIn("RELECTURE_APP_ID", lire(RACINE / "README.md"))
        self.assertIn("permission-statuses: read", t)
        self.assertIn("Commit statuses", lire(RACINE / "README.md"))

    def test_validation_entrees_sans_grep_multiligne(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertNotRegex(t, r"printf '%s' \"\$(DEPOT|PR|SHA|EMPREINTE)\" \| grep")
        self.assertIn('[[ "$SHA" =~ ^[0-9a-f]{40}$ ]]', t)

    def test_ci_requise_et_statut_pending(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("ci_requis", t)
        self.assertIn('$2 == "completed" && $3 == "success"', t)
        self.assertIn('[ "$total" != "0" ] && [ "$etat" != "success" ]', t)

    def test_verdict_une_ligne_par_cle_cote_workflow(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("grep -Ec", t)
        self.assertIn("grep -Fxc", t)
        self.assertIn('[ "$n" = 1 ] && [ "$ok" = 1 ]', t)

    def test_check_runs_filtres_sur_notre_app_et_details_url(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("select(.app.slug == env.APP_SLUG)", t)
        self.assertIn("details_url", t)

    def test_audit_fusions_durcie(self):
        t = lire(RACINE / ".github/workflows/audit-fusions.yml")
        self.assertNotIn("-L 200", t)
        self.assertIn("--paginate", t)
        self.assertIn("baseRefName", t)
        self.assertIn("gh run list", t)
        self.assertIn("--status success", t)
        self.assertIn("26 hours ago", t)
        self.assertRegex(t, r"APP_SLUG\" \]; then\n\s+echo \"::error::")
        self.assertIn("AUDIT_AUTEURS_EXEMPTES", lire(RACINE / "README.md"))
        self.assertIn("JAMAIS will383842", lire(RACINE / "README.md"))

    def test_ci_lance_ces_tests(self):
        self.assertIn("unittest discover", lire(RACINE / ".github/workflows/ci.yml"))


class GardesConfiguration(unittest.TestCase):
    def setUp(self):
        self.cfg = json.loads(lire(RACINE / "config/chemins-sensibles.json"))

    def test_depots_et_categories(self):
        attendus = {
            "will383842/usine-axion-ia-public",
            "will383842/axion-crm-pro",
            "will383842/axion-ia",
            "will383842/studio-axion-ia-public",
        }
        self.assertEqual(set(self.cfg["depots"]), attendus)
        for nom, d in self.cfg["depots"].items():
            self.assertEqual(set(d["categories"]), {"argent", "donnees", "securite", "migration"}, nom)
            for cat, motifs in d["categories"].items():
                self.assertTrue(motifs, f"{nom}/{cat} vide")
                for m in motifs:
                    re.compile(m)

    def test_motifs_attrapent_des_chemins_connus(self):
        def cats(depot, chemin):
            return {c for c, ms in self.cfg["depots"][depot]["categories"].items()
                    if any(re.search(m, chemin) for m in ms)}
        self.assertIn("migration", cats("will383842/axion-ia", "prisma/migrations/2026_x/migration.sql"))
        self.assertIn("securite", cats("will383842/axion-ia", ".github/workflows/ci.yml"))
        self.assertIn("migration", cats("will383842/usine-axion-ia-public", "migrations/050-ecran-autonomie.sql"))
        self.assertIn("migration", cats("will383842/axion-crm-pro", "backend/database/migrations/x.php"))
        self.assertIn("securite", cats("will383842/studio-axion-ia-public", "src/services/auth.ts"))
        self.assertIn("argent", cats("will383842/axion-ia", "src/server/paiements-sortants/x.ts"))
        self.assertEqual(cats("will383842/axion-ia", "README.md"), set())
        ia, crm = "will383842/axion-ia", "will383842/axion-crm-pro"
        for chemin in ("src/auth.ts", "src/auth.config.ts", "prisma/migrations_fts/x.sql", "prisma/objets-sql-bruts.ts",
                       "prisma/scripts/a.ts", "docker/a.conf", "docker-compose.prod.yml", "Dockerfile.worker",
                       "package.json", "pnpm-lock.yaml", ".npmrc"):
            self.assertTrue(cats(ia, chemin), chemin)
        for chemin in ("backend/app/Http/Controllers/Api/Auth/Login.php", "backend/app/Services/Auth/X.php",
                       "backend/app/Providers/AuthServiceProvider.php", "backend/config/session.php",
                       "backend/routes/api.php", "backend/composer.json", "backend/composer.lock",
                       "docker-compose.prod.yml"):
            self.assertIn("securite", cats(crm, chemin), chemin)
        for depot in ("will383842/studio-axion-ia-public", "will383842/usine-axion-ia-public"):
            for chemin in ("package.json", "pnpm-lock.yaml"):
                self.assertIn("securite", cats(depot, chemin), f"{depot} {chemin}")
        self.assertEqual(cats(ia, "src/components/package.json.md"), set())

    def test_ci_requis_present_par_depot(self):
        for nom, d in self.cfg["depots"].items():
            self.assertTrue(d.get("ci_requis"), nom)
            self.assertTrue(all(isinstance(x, str) and x for x in d["ci_requis"]), nom)

    @unittest.skipUnless(shutil.which("jq"), "jq absent")
    def test_expression_jq_de_relecture(self):
        # L'expression exacte du workflow, exécutée par jq sur des chemins d'exemple.
        t = lire(RACINE / ".github/workflows/relecture.yml")
        m = re.search(r"cats=\$\(jq -r --arg d \"\$DEPOT\" --rawfile f \"\$d/fichiers.txt\" '\n(.*?)' config", t, re.S)
        self.assertIsNotNone(m)
        prog = m.group(1)
        fichiers = RACINE / "tests" / "_fichiers.tmp"
        fichiers.write_text("prisma/migrations/a/migration.sql\nREADME.md\n", encoding="utf-8")
        try:
            r = subprocess.run(
                ["jq", "-r", "--arg", "d", "will383842/axion-ia", "--rawfile", "f", str(fichiers),
                 prog, str(RACINE / "config/chemins-sensibles.json")],
                capture_output=True, text=True, encoding="utf-8")
        finally:
            fichiers.unlink()
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.strip(), "migration")


class GardesRuleset(unittest.TestCase):
    def test_ruleset_r4(self):
        r = json.loads(lire(RACINE / "outils/ruleset-r4.json"))
        self.assertEqual(r["enforcement"], "active")
        self.assertEqual(r["conditions"]["ref_name"]["include"], ["~DEFAULT_BRANCH"])
        regles = [x for x in r["rules"] if x["type"] == "required_status_checks"]
        self.assertEqual(len(regles), 1)
        contextes = {c["context"] for c in regles[0]["parameters"]["required_status_checks"]}
        self.assertEqual(contextes, {"relecture-opus", "relecture-audit"})
        for c in regles[0]["parameters"]["required_status_checks"]:
            self.assertIn("integration_id", c)
        for b in r["bypass_actors"]:
            self.assertEqual(b["bypass_mode"], "pull_request")


def charger_attester():
    spec = importlib.util.spec_from_file_location("attester", RACINE / "outils" / "attester-relecture.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


class Attester(unittest.TestCase):
    SHA = "a" * 40

    def setUp(self):
        self.m = charger_attester()

    def verdict(self, **ch):
        base = {"VERDICT": "BON", "MODELE": "opus", "TYPE": "opus", "DEPOT": "will383842/axion-ia",
                "PR": "12", "SHA": self.SHA}
        base.update(ch)
        return "\n".join(f"{k} : {v}" for k, v in base.items()) + "\n"

    def test_verdict_valide(self):
        self.assertEqual(self.m.valider_verdict(self.verdict(), "will383842/axion-ia", 12, self.SHA, "opus"), [])

    def test_verdict_refuse(self):
        for ch in ({"VERDICT": "DEFAUT"}, {"MODELE": "haiku"}, {"SHA": "b" * 40}, {"PR": "13"}, {"TYPE": "audit"}):
            self.assertTrue(self.m.valider_verdict(self.verdict(**ch), "will383842/axion-ia", 12, self.SHA, "opus"), ch)

    def test_modele_opus_et_sonnet_acceptes_pour_type_opus(self):
        for m in ("opus", "sonnet"):
            self.assertEqual(self.m.valider_verdict(self.verdict(MODELE=m), "will383842/axion-ia", 12, self.SHA, "opus"), [], m)

    def test_sonnet_refuse_pour_type_audit(self):
        v = self.verdict(MODELE="sonnet", TYPE="audit")
        self.assertTrue(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, "audit"))
        v = self.verdict(MODELE="opus", TYPE="audit")
        self.assertEqual(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, "audit"), [])

    def test_haiku_refuse(self):
        for t in ("opus", "audit"):
            v = self.verdict(MODELE="haiku", TYPE=t)
            self.assertTrue(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, t), t)

    def test_deux_lignes_modele_refusees(self):
        for a, b in (("opus", "sonnet"), ("sonnet", "opus"), ("sonnet", "sonnet"), ("opus", "opus")):
            v = self.verdict(MODELE=a) + f"MODELE : {b}\n"
            self.assertTrue(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, "opus"), (a, b))

    def test_workflow_sensibilite_sur_branche_par_defaut(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn(".default_branch", t)
        self.assertIn("compare/$defaut...$SHA?per_page=1", t)
        self.assertIn("gh api \"repos/$DEPOT/compare/", t)
        self.assertNotIn("--paginate \"repos/$DEPOT/compare", t)
        self.assertNotIn("pulls/$PR/files", t)
        self.assertIn("previous_filename", t)
        self.assertIn('"$n" -ge 300 ]', t)
        self.assertIn("la tête a changé pendant la vérification", t)

    def test_config_couvre_les_fichiers_de_garde(self):
        cfg = json.loads(lire(RACINE / "config/chemins-sensibles.json"))
        for depot, v in cfg["depots"].items():
            motifs = [re.compile(m) for m in v["categories"]["securite"]]
            for chemin in (".github/workflows/ci.yml", "Dockerfile", "Dockerfile.coolify-pull", "package.json",
                           "pnpm-lock.yaml", ".env", ".env.production", ".npmrc"):
                self.assertTrue(any(r.search(chemin) for r in motifs), (depot, chemin))
        axion = [re.compile(m) for cat in cfg["depots"]["will383842/axion-ia"]["categories"].values() for m in cat]
        for chemin in ("next.config.ts", "next.config.mjs", "src/lib/prisma.ts", "src/lib/redis.ts"):
            self.assertTrue(any(r.search(chemin) for r in axion), chemin)

    def test_workflow_sonnet_refuse_sur_pr_sensible(self):
        t = lire(RACINE / ".github/workflows/relecture.yml")
        self.assertIn("SENSIBLE: ${{ steps.pr.outputs.sensible }}", t)
        self.assertIn("PR sensible : relecture Opus exigée", t)
        self.assertIn('grep -Fxq -- "MODELE : sonnet"', t)
        self.assertIn('[ "$TYPE" = "opus" ] && grep -Fxq', t)
        self.assertIn("Relecture attestée ($MODELE)", t)
        self.assertNotIn("relecture-sonnet", t)

    def test_espaces_en_trop_refuses(self):
        for ligne in ("VERDICT : BON ", " VERDICT : BON", "	VERDICT : BON", "VERDICT  : BON", "VERDICT: BON"):
            v = self.verdict().replace("VERDICT : BON", ligne, 1)
            self.assertTrue(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, "opus"), repr(ligne))
        # fin de ligne CRLF seule : acceptée
        crlf = self.verdict().replace("\n", "\r\n")
        self.assertEqual(self.m.valider_verdict(crlf, "will383842/axion-ia", 12, self.SHA, "opus"), [])

    def test_cle_en_double_refusee(self):
        for extra in ("VERDICT : DANGER", "VERDICT : BON", "MODELE : sonnet", f"SHA : {'b' * 40}"):
            v = self.verdict() + extra + "\n"
            self.assertTrue(self.m.valider_verdict(v, "will383842/axion-ia", 12, self.SHA, "opus"), extra)

    def test_chemin_et_fins_de_ligne(self):
        self.assertEqual(self.m.chemin_journal("will383842/axion-ia", 12, self.SHA, "audit"),
                         f"relectures/axion-ia-12-{self.SHA}-audit.md")
        self.assertEqual(self.m.normaliser(b"a\r\nb\r\n"), b"a\nb\n")

    def test_script_utilise_input_et_verifie_non_vide(self):
        t = lire(RACINE / "outils/attester-relecture.py")
        self.assertIn('"--input"', t)
        self.assertIn("getsize", t)
        self.assertIn('"PUT"', t)
        self.assertNotIn("git push", t)

    def test_fichier_vide_refuse(self):
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "v.md")
            open(f, "w").close()
            self.assertEqual(self.m.main(["will383842/axion-ia", "12", f]), 2)


class DecisionSensibilite(unittest.TestCase):
    CAT = {"argent": ["^src/commandes/", "(?i)(facturation|stripe)"], "securite": ["^\\.github/"]}

    def setUp(self):
        self.m = charger_attester()

    def test_label_sensible(self):
        self.assertTrue(self.m.decider_sensible(["sensible:argent"], ["README.md"], self.CAT, 1))

    def test_chemin_sensible(self):
        self.assertTrue(self.m.decider_sensible([], ["src/commandes/a.ts"], self.CAT, 1))
        self.assertTrue(self.m.decider_sensible([], ["docs/Facturation.md"], self.CAT, 1))

    def test_ni_label_ni_chemin(self):
        self.assertFalse(self.m.decider_sensible(["autre"], ["README.md"], self.CAT, 1))

    def test_pr_surchargee(self):
        self.assertTrue(self.m.decider_sensible([], [], self.CAT, 3000))

    DEPOT = "will383842/usine-axion-ia-public"
    SHA = "e" * 40

    def faux(self, fichiers, labels=(), defaut="main", tete=None, compare_rc=0):
        """gh simulé ; enregistre les appels. fichiers : liste de (nom, ancien_nom|None)."""
        NL = chr(10)
        self.appels = []
        tete = tete or self.SHA

        def gh(args, entree=None):
            self.appels.append(list(args))
            u = args[2] if args[1] == "--paginate" else args[1]
            if u.endswith("/labels"):
                return 0, NL.join(labels), ""
            if "/compare/" in u:
                if compare_rc:
                    return 1, "", "erreur"
                page = {"files": [dict(filename=n, **({"previous_filename": o} if o else {})) for n, o in fichiers]}
                return 0, json.dumps(page), ""
            if u.endswith("/pulls/5"):
                return 0, tete + NL, ""
            if u == f"repos/{self.DEPOT}":
                return 0, defaut + NL, ""
            return 1, "", ""
        self.m.gh = gh

    def test_pr_non_sensible(self):
        self.faux([("README.md", None)])
        self.assertFalse(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_fichier_renomme_previous_filename(self):
        self.faux([("docs/ancien-nom-inoffensif.md", "src/auth/secret.ts")])
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_compare_sur_branche_par_defaut_pas_sur_la_base(self):
        self.faux([("README.md", None)], defaut="master")
        self.m.pr_sensible(self.DEPOT, 5, self.SHA)
        comp = [a for a in self.appels if any("/compare/" in x for x in a)]
        self.assertEqual(len(comp), 1)
        self.assertIn(f"repos/{self.DEPOT}/compare/master...{self.SHA}?per_page=1", comp[0])
        self.assertNotIn("--paginate", comp[0])
        self.assertFalse([a for a in self.appels if any(x.endswith("/pulls/5/files") for x in a)])

    def test_labels_pagines(self):
        self.faux([("README.md", None)], labels=["sensible:argent"])
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))
        lab = [a for a in self.appels if any(x.endswith("/labels") for x in a)]
        self.assertIn("--paginate", lab[0])

    def test_seconde_lecture_de_la_tete(self):
        self.faux([("README.md", None)], tete="f" * 40)
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))
        self.assertTrue([a for a in self.appels if a[1].endswith("/pulls/5") or a[-1:] == [".head.sha"]])

    def test_compare_en_echec_donne_sensible(self):
        self.faux([], compare_rc=1)
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_surcharge_300_fichiers(self):
        self.faux([(f"x/{i}.md", None) for i in range(300)])
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_299_fichiers_non_sensibles(self):
        self.faux([(f"x/{i}.md", None) for i in range(299)])
        self.assertFalse(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_lecture_en_echec_donne_sensible(self):
        self.m.gh = lambda args, entree=None: (1, "", "erreur")
        self.assertTrue(self.m.pr_sensible(self.DEPOT, 5, self.SHA))

    def test_depot_inconnu_donne_sensible(self):
        self.faux([("README.md", None)])
        self.assertTrue(self.m.pr_sensible("will383842/inconnu", 5, self.SHA))

    def test_main_sonnet_refuse_si_sensible_sans_put(self):
        sha = "d" * 40
        depot = "will383842/axion-ia"
        import tempfile, os
        with tempfile.TemporaryDirectory() as d:
            f = os.path.join(d, "v.md")
            with open(f, "w", encoding="utf-8", newline="") as fh:
                fh.write("".join(l + chr(10) for l in [f"VERDICT : BON", f"MODELE : sonnet", f"TYPE : opus", f"DEPOT : {depot}", f"PR : 12", f"SHA : {sha}"]))
            appels = []
            def gh(args, entree=None):
                appels.append(list(args))
                if args[:2] == ["api", f"repos/{depot}/pulls/12"]:
                    return 0, sha, ""
                return 1, "", "erreur"
            self.m.gh = gh
            self.assertEqual(self.m.main([depot, "12", f, "--sans-lancement"]), 8)
        self.assertFalse([a for a in appels if "PUT" in a])


class AttesterAvecGhSimule(unittest.TestCase):
    """main() avec gh simulé : aucun réseau."""
    SHA = "c" * 40
    DEPOT = "will383842/axion-ia"

    def setUp(self):
        import tempfile, os
        self.m = charger_attester()
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.fichier = os.path.join(self.tmp.name, "v.md")
        self.contenu = ("VERDICT : BON\nMODELE : opus\nTYPE : opus\n"
                        f"DEPOT : {self.DEPOT}\nPR : 12\nSHA : {self.SHA}\n")
        with open(self.fichier, "w", encoding="utf-8", newline="") as f:
            f.write(self.contenu)
        self.appels = []

    def faux_gh(self, existant):
        """existant : None = 404 au journal ; sinon texte déjà déposé."""
        def gh(args, entree=None):
            self.appels.append(list(args))
            if args[:2] == ["api", f"repos/{self.DEPOT}/pulls/12"]:
                return 0, self.SHA + "\n", ""
            if "-X" in args and "PUT" in args:
                self.assertIn("--input", args)
                return 0, "", ""
            if args[0] == "api" and "contents/relectures" in args[-1]:
                return (0, existant, "") if existant is not None else (1, "", "gh: Not Found (HTTP 404)")
            return 0, "", ""
        self.m.gh = gh

    def puts(self):
        return [a for a in self.appels if "PUT" in a]

    def test_chemin_put_quand_absent(self):
        self.faux_gh(None)
        self.assertEqual(self.m.main([self.DEPOT, "12", self.fichier, "--sans-lancement"]), 0)
        self.assertEqual(len(self.puts()), 1)
        self.assertIn(f"repos/{self.m.JOURNAL}/contents/relectures/axion-ia-12-{self.SHA}-opus.md", self.puts()[0])

    def test_meme_verdict_deja_depose_accepte_sans_put(self):
        self.faux_gh(self.contenu)
        self.assertEqual(self.m.main([self.DEPOT, "12", self.fichier, "--sans-lancement"]), 0)
        self.assertEqual(self.puts(), [])

    def test_verdict_different_refuse_sans_put(self):
        self.faux_gh(self.contenu.replace("PR : 12", "PR : 12 ") )
        self.assertEqual(self.m.main([self.DEPOT, "12", self.fichier, "--sans-lancement"]), 5)
        self.assertEqual(self.puts(), [])

    def test_verdict_double_refuse_avant_tout_depot(self):
        with open(self.fichier, "a", encoding="utf-8") as f:
            f.write("VERDICT : DANGER\n")
        self.faux_gh(None)
        self.assertEqual(self.m.main([self.DEPOT, "12", self.fichier, "--sans-lancement"]), 4)
        self.assertEqual(self.puts(), [])


if __name__ == "__main__":
    unittest.main()
