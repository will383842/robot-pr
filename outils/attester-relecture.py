#!/usr/bin/env python3
"""Attestation de relecture : dépose le verdict au journal privé puis lance relecture.yml.

Usage :
    python -I -X utf8 outils/attester-relecture.py <dépôt> <PR> <fichier-verdict> [--type opus|audit]

Le fichier de verdict doit contenir, chacune sur sa ligne :
    VERDICT : BON
    MODELE : opus        (ou sonnet pour le type opus ; audit exige opus)
    TYPE : opus          (ou audit, comme --type)
    DEPOT : <proprietaire/nom>
    PR : <numéro>
    SHA : <tête actuelle de la PR>

Règle du 28/11 : relecture Sonnet par défaut, Opus pour ce qui est sensible. Ce script
accepte MODELE opus ou sonnet pour le type opus, et seulement opus pour le type audit.
Il ne connaît pas la sensibilité de la PR : c'est relecture.yml qui refuse « sonnet »
sur une PR sensible.

Le verdict COMPLET est déposé dans le dépôt privé du journal, par l'API, en PUT
fichier par fichier avec --input (règle du 28/11 : jamais de commit depuis un clone).
Seuls des numéros et l'empreinte SHA-256 sont passés au workflow public.
"""
import argparse
import base64
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile

JOURNAL = "will383842/axion-plans-prive"
DEPOT_ROBOT = "will383842/robot-pr"
RE_DEPOT = re.compile(r"^will383842/[A-Za-z0-9._-]+$")
RE_SHA = re.compile(r"^[0-9a-f]{40}$")


def normaliser(octets: bytes) -> bytes:
    """Fins de ligne LF : l'empreinte porte sur les octets réellement déposés."""
    return octets.replace(b"\r\n", b"\n")


MODELES_PAR_TYPE = {"opus": ("opus", "sonnet"), "audit": ("opus",)}
CLES = ("VERDICT", "MODELE", "TYPE", "DEPOT", "PR", "SHA")
RE_LIGNE_CLE = re.compile(r"^\s*(" + "|".join(CLES) + r")\s*:")


def valider_verdict(texte: str, depot: str, pr: int, sha: str, type_: str) -> list:
    """Renvoie la liste des anomalies (vide = verdict valide).

    Exactement UNE ligne par clé, identique à l'attendue, sans espace en trop :
    même règle que le contrôle shell de relecture.yml.
    MODELE : opus ou sonnet pour le type opus ; opus seulement pour le type audit.
    """
    lignes = {l.rstrip("\r") for l in texte.splitlines()}
    toutes = [l.rstrip("\r") for l in texte.splitlines()]
    modeles = MODELES_PAR_TYPE.get(type_, ("opus",))
    modele = next((m for m in modeles if f"MODELE : {m}" in lignes), modeles[0])
    attendues = {
        "VERDICT": "VERDICT : BON",
        "MODELE": f"MODELE : {modele}",
        "TYPE": f"TYPE : {type_}",
        "DEPOT": f"DEPOT : {depot}",
        "PR": f"PR : {pr}",
        "SHA": f"SHA : {sha}",
    }
    anomalies = []
    for cle, attendue in attendues.items():
        trouvees = [l for l in toutes if (m := RE_LIGNE_CLE.match(l)) and m.group(1) == cle]
        if len(trouvees) != 1 or trouvees[0] != attendue or attendue not in lignes:
            anomalies.append(attendue)
    return anomalies


SEUIL_SURCHARGE = 300  # le compare GitHub plafonne à 300 fichiers ; même seuil que l'étape « pr » de relecture.yml


def decider_sensible(labels, fichiers, categories, changed_files) -> bool:
    """Même règle que l'étape « Vérifier la PR, la tête et la CI » de relecture.yml.

    Sensible si : un label commence par « sensible », OU 300 fichiers ou plus, OU un
    fichier (ou son ancien nom) correspond à un motif d'une catégorie du dépôt.
    """
    if any(l.startswith("sensible") for l in labels):
        return True
    if changed_files >= SEUIL_SURCHARGE:
        return True
    for motifs in categories.values():
        for motif in motifs:
            rx = re.compile(motif)
            if any(rx.search(f) for f in fichiers):
                return True
    return False


def charger_config() -> dict:
    local = os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir, "config", "chemins-sensibles.json")
    if os.path.isfile(local):
        with open(local, encoding="utf-8") as f:
            return json.load(f)
    rc, sortie, _ = gh(["api", "-H", "Accept: application/vnd.github.raw+json",
                        f"repos/{DEPOT_ROBOT}/contents/config/chemins-sensibles.json"])
    if rc != 0:
        raise RuntimeError("configuration illisible")
    return json.loads(sortie)


def _objets_json(texte: str) -> list:
    """Sortie de « gh api --paginate » : objets JSON concaténés, un par page."""
    dec, i, objs = json.JSONDecoder(), 0, []
    texte = texte.strip()
    while i < len(texte):
        obj, i = dec.raw_decode(texte, i)
        objs.append(obj)
        while i < len(texte) and texte[i].isspace():
            i += 1
    return objs


def pr_sensible(depot: str, pr: int, sha: str) -> bool:
    """True si la PR est sensible OU si la lecture échoue (refus par prudence).

    Même règle que relecture.yml : fichiers = écart entre la BRANCHE PAR DÉFAUT du dépôt
    et le SHA de tête (jamais la base choisie par la PR), puis seconde lecture de la tête.
    """
    try:
        categories = charger_config()["depots"][depot]["categories"]
        rc, defaut, _ = gh(["api", f"repos/{depot}", "--jq", ".default_branch"])
        defaut = defaut.strip()
        if rc != 0 or not re.fullmatch(r"[A-Za-z0-9._/-]+", defaut):
            return True
        rc, s, _ = gh(["api", f"repos/{depot}/compare/{defaut}...{sha}?per_page=1"])
        if rc != 0:
            return True
        fichiers, total = [], 0
        for page in _objets_json(s):
            for f in page.get("files") or []:
                total += 1
                fichiers.append(f["filename"])
                if f.get("previous_filename"):
                    fichiers.append(f["previous_filename"])
        rc, s, _ = gh(["api", "--paginate", f"repos/{depot}/issues/{pr}/labels", "--jq", ".[].name"])
        if rc != 0:
            return True
        labels = [l for l in s.splitlines() if l]
        sensible = decider_sensible(labels, fichiers, categories, total)
        # Seconde lecture : la tête ne doit pas avoir bougé pendant le calcul.
        rc, s, _ = gh(["api", f"repos/{depot}/pulls/{pr}", "--jq", ".head.sha"])
        if rc != 0 or s.strip() != sha:
            return True
        return sensible
    except Exception:
        return True


def chemin_journal(depot: str, pr: int, sha: str, type_: str) -> str:
    nom = depot.split("/", 1)[1]
    return f"relectures/{nom}-{pr}-{sha}-{type_}.md"


def gh(args, entree=None):
    r = subprocess.run(["gh", *args], capture_output=True, text=True, encoding="utf-8", input=entree)
    return r.returncode, r.stdout, r.stderr


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("depot")
    p.add_argument("pr", type=int)
    p.add_argument("verdict")
    p.add_argument("--type", dest="type_", choices=["opus", "audit"], default="opus")
    p.add_argument("--sans-lancement", action="store_true", help="dépose le verdict sans lancer relecture.yml")
    a = p.parse_args(argv)

    if not RE_DEPOT.match(a.depot):
        print("ERREUR : dépôt invalide", file=sys.stderr)
        return 2
    if not os.path.isfile(a.verdict) or os.path.getsize(a.verdict) == 0:
        print("ERREUR : fichier de verdict absent ou vide", file=sys.stderr)
        return 2
    with open(a.verdict, "rb") as f:
        octets = normaliser(f.read())
    if not octets.strip():
        print("ERREUR : verdict vide", file=sys.stderr)
        return 2
    try:
        texte = octets.decode("utf-8")
    except UnicodeDecodeError:
        print("ERREUR : le verdict doit être en UTF-8", file=sys.stderr)
        return 2

    rc, sortie, err = gh(["api", f"repos/{a.depot}/pulls/{a.pr}", "--jq", ".head.sha"])
    sha = sortie.strip()
    if rc != 0 or not RE_SHA.match(sha):
        print("ERREUR : tête de la PR introuvable", file=sys.stderr)
        return 3

    manquantes = valider_verdict(texte, a.depot, a.pr, sha, a.type_)
    if manquantes:
        print("ERREUR : lignes obligatoires absentes ou périmées du verdict :", file=sys.stderr)
        for m in manquantes:
            print("  - " + m, file=sys.stderr)
        return 4

    if a.type_ == "opus" and "MODELE : sonnet" in texte.splitlines():
        if pr_sensible(a.depot, a.pr, sha):
            print("ERREUR : PR sensible : relecture Opus exigée", file=sys.stderr)
            return 8

    empreinte = hashlib.sha256(octets).hexdigest()
    chemin = chemin_journal(a.depot, a.pr, sha, a.type_)
    url = f"repos/{JOURNAL}/contents/{chemin}"

    # Le journal est immuable : on refuse d'écraser un verdict différent.
    rc, sortie, err = gh(["api", "-H", "Accept: application/vnd.github.raw+json", url])
    if rc == 0:
        if hashlib.sha256(sortie.encode("utf-8")).hexdigest() != empreinte:
            print("ERREUR : un verdict différent existe déjà pour cette tête", file=sys.stderr)
            return 5
        print("Verdict déjà déposé, identique.")
    elif "404" not in err and "Not Found" not in err:
        print("ERREUR : lecture du journal impossible", file=sys.stderr)
        return 5
    else:
        charge = {
            "message": f"relecture {a.depot.split('/', 1)[1]}#{a.pr} {a.type_}",
            "content": base64.b64encode(octets).decode("ascii"),
        }
        with tempfile.TemporaryDirectory() as d:
            fichier = os.path.join(d, "charge.json")
            with open(fichier, "w", encoding="utf-8") as f:
                json.dump(charge, f)
            if os.path.getsize(fichier) == 0:
                print("ERREUR : charge vide, rien n'est envoyé", file=sys.stderr)
                return 6
            rc, _, err = gh(["api", "-X", "PUT", url, "--input", fichier])
        if rc != 0:
            print("ERREUR : dépôt au journal refusé", file=sys.stderr)
            return 6
        print("Verdict déposé au journal privé.")

    if a.sans_lancement:
        print(f"Empreinte : {empreinte}")
        return 0

    rc, _, err = gh([
        "workflow", "run", "relecture.yml", "-R", DEPOT_ROBOT, "--ref", "main",
        "-f", f"depot={a.depot}", "-f", f"pr={a.pr}", "-f", f"sha={sha}",
        "-f", f"type={a.type_}", "-f", f"empreinte={empreinte}",
    ])
    if rc != 0:
        print("ERREUR : lancement de relecture.yml refusé", file=sys.stderr)
        return 7
    print(f"relecture.yml lancé (PR {a.pr}, type {a.type_}, empreinte {empreinte}).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
