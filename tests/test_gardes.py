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
        for ch in ({"VERDICT": "DEFAUT"}, {"MODELE": "sonnet"}, {"SHA": "b" * 40}, {"PR": "13"}, {"TYPE": "audit"}):
            self.assertTrue(self.m.valider_verdict(self.verdict(**ch), "will383842/axion-ia", 12, self.SHA, "opus"), ch)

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


if __name__ == "__main__":
    unittest.main()
