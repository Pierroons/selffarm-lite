"""Les quatre couches qui écartent un scénario privé couvrent le MÊME ensemble de noms.

La règle vit dans la route : un nom qui porte un des motifs réservés, n'importe où
et sans égard à la casse, est privé. Trois autres couches doivent dire la même
chose — git, Docker, le déployeur — et elles en disaient trois différentes
(préfixe, suffixe, sous-chaîne). Un nom caché par l'application pouvait donc être
suivi par git, ou entrer dans le contexte de construction de l'image.

Chaque nom est posé à chaque couche, et les quatre réponses doivent coïncider.
Les noms sont factices : ils portent les motifs, pas le nom d'un scénario réel.
"""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest

from webapp.routes import dnja as route_dnja
from webapp.tests.test_deploy_rsync import _options as options_du_script

RACINE = Path(__file__).resolve().parents[2]

PRIVES = [
    "hypotheses-pierroons-a",      # préfixe : le seul cas que les quatre couches voyaient
    "mes-chiffres-perso",          # suffixe sans le préfixe « hypotheses- » : git le suivait
    "hypotheses-perso-2026",       # Docker l'embarquait
    "hypotheses-a-perso-b",        # motif au milieu : seule l'application le cachait
    "hypotheses-x-pierroons-y",
    "hypotheses-monperso",
    "hypotheses-PERSO-b",          # la casse
    "sous-dossier/hypotheses-perso-c",   # un sous-dossier : git le suivait, l'image l'embarquait
]
PUBLICS = ["hypotheses-demo-publique", "hypotheses-reel", "selffarm-catalogue", "sous-dossier/public"]


def _selon_la_route(nom: str) -> bool:
    return route_dnja._is_private_scenario(Path(nom).name)


def _selon_git(nom: str) -> bool:
    r = subprocess.run(["git", "-C", str(RACINE), "check-ignore", "-q", "--no-index",
                        f"examples/{nom}.yaml"], timeout=30, check=False)
    assert r.returncode in (0, 1), f"git check-ignore a échoué ({r.returncode})"
    return r.returncode == 0


def _motif_docker(motif: str) -> re.Pattern:
    """Un motif de .dockerignore en expression régulière : `**/` vaut zéro dossier ou
    plus, `*` ne traverse pas un `/`, les classes de caractères passent telles quelles."""
    out, i = "", 0
    while i < len(motif):
        if motif.startswith("**/", i):
            out, i = out + "(?:.*/)?", i + 3
        elif motif.startswith("**", i):
            out, i = out + ".*", i + 2
        elif motif[i] == "*":
            out, i = out + "[^/]*", i + 1
        elif motif[i] == "?":
            out, i = out + "[^/]", i + 1
        elif motif[i] == "[":
            j = motif.index("]", i)
            out, i = out + motif[i:j + 1], j + 1
        else:
            out, i = out + re.escape(motif[i]), i + 1
    return re.compile(out + "(?:/.*)?$")


def _selon_docker(nom: str) -> bool:
    """La DERNIÈRE règle qui correspond l'emporte, et une ligne `!…` réintègre : une
    négation ajoutée plus bas rouvrirait le contexte de construction sans bruit."""
    chemin, ecarte = f"examples/{nom}.yaml", False
    for brute in (RACINE / ".dockerignore").read_text(encoding="utf-8").splitlines():
        regle = brute.strip()
        if not regle or regle.startswith("#"):
            continue
        if _motif_docker(regle.lstrip("!").lstrip("/")).match(chemin):
            ecarte = not regle.startswith("!")
    return ecarte


def _selon_le_deployeur(nom: str, tmp_path: Path) -> bool:
    """Vrai si le fichier, présent dans le lot, n'arrive PAS sur la cible."""
    assert shutil.which("rsync"), "rsync est requis : c'est l'outil que le script emploie"
    lot, cible = tmp_path / "lot", tmp_path / "cible"
    fichier = lot / "examples" / f"{nom}.yaml"
    fichier.parent.mkdir(parents=True)
    cible.mkdir()
    fichier.write_text("x")
    subprocess.run(["rsync", *options_du_script(), f"{lot}/", f"{cible}/"], check=True, timeout=60)
    return not (cible / "examples" / f"{nom}.yaml").exists()


@pytest.mark.parametrize("nom", PRIVES)
def test_un_nom_prive_est_ecarte_par_les_quatre_couches(nom, tmp_path):
    reponses = {"route": _selon_la_route(nom), "git": _selon_git(nom),
                "docker": _selon_docker(nom), "déployeur": _selon_le_deployeur(nom, tmp_path)}
    assert all(reponses.values()), f"« {nom} » n'est pas écarté partout : {reponses}"


@pytest.mark.parametrize("nom", PUBLICS)
def test_un_nom_public_n_est_ecarte_par_aucune(nom, tmp_path):
    """La contrepartie : une règle trop large cacherait la démonstration elle-même."""
    reponses = {"route": _selon_la_route(nom), "git": _selon_git(nom),
                "docker": _selon_docker(nom), "déployeur": _selon_le_deployeur(nom, tmp_path)}
    assert not any(reponses.values()), f"« {nom} » est écarté à tort : {reponses}"


def test_ce_qui_n_est_pas_liste_n_est_pas_servi(tmp_path, monkeypatch):
    """La liste ne montre que « hypotheses-* » ; la barrière de chargement servait
    tout `examples/<nom>.yaml` par son adresse."""
    from fastapi import HTTPException
    (tmp_path / "selffarm-catalogue.yaml").write_text("horizon_annees: 4\n")
    monkeypatch.setattr(route_dnja, "EXAMPLES_DIR", tmp_path)
    with pytest.raises(HTTPException) as refus:
        route_dnja._load_example("selffarm-catalogue")
    assert refus.value.status_code == 404


@pytest.mark.parametrize("longueur", [101, 251, 5000])
def test_un_nom_trop_long_est_refuse_sans_toucher_au_disque(longueur):
    """À 251 caractères le système de fichiers levait OSError : 500 sur sept routes."""
    from fastapi import HTTPException
    with pytest.raises(HTTPException) as refus:
        route_dnja._load_example("hypotheses-" + "a" * (longueur - 11))
    assert refus.value.status_code == 404


def test_un_nom_a_la_borne_passe_la_barriere(tmp_path, monkeypatch):
    """La borne se juge des deux côtés : un seuil abaissé par erreur refuserait des noms
    honnêtes, et seul un test « trop long » ne le verrait pas."""
    from fastapi import HTTPException
    nom = "hypotheses-" + "a" * 89
    assert len(nom) == route_dnja._SLUG_MAX == 100
    (tmp_path / f"{nom}.yaml").write_text("horizon_annees: 4\n")
    monkeypatch.setattr(route_dnja, "EXAMPLES_DIR", tmp_path)
    with pytest.raises(Exception) as leve:
        route_dnja._load_example(nom)          # le YAML est incomplet : il échoue PLUS LOIN
    assert not isinstance(leve.value, HTTPException), "refusé à la barrière alors qu'il est à la borne"


def test_ce_qui_est_liste_se_charge(tmp_path, monkeypatch):
    """La réciproque de « ce qui n'est pas listé n'est pas servi » : la liste montrait des
    noms que le chargeur refuse — une espace, un caractère accentué, 101 caractères."""
    monkeypatch.setattr(route_dnja, "EXAMPLES_DIR", tmp_path)
    monkeypatch.setattr(route_dnja, "_LIBELLES_LOCAUX", tmp_path / "absent.json")
    for nom in ("hypotheses-ok", "hypotheses-avec espace", "hypotheses-été", "hypotheses-" + "a" * 90):
        (tmp_path / f"{nom}.yaml").write_text("{}\n")
    assert [e["slug"] for e in route_dnja._list_examples()] == ["hypotheses-ok"]


def test_un_dossier_ou_un_lien_casse_n_est_ni_liste_ni_servi(tmp_path, monkeypatch):
    """Un dossier nommé comme un scénario était listé puis rendait 500 ; un lien cassé
    était listé puis rendait 404."""
    from fastapi import HTTPException
    monkeypatch.setattr(route_dnja, "EXAMPLES_DIR", tmp_path)
    monkeypatch.setattr(route_dnja, "_LIBELLES_LOCAUX", tmp_path / "absent.json")
    (tmp_path / "hypotheses-dossier.yaml").mkdir()
    (tmp_path / "hypotheses-lien.yaml").symlink_to(tmp_path / "nulle-part.yaml")
    assert route_dnja._list_examples() == []
    for nom in ("hypotheses-dossier", "hypotheses-lien"):
        with pytest.raises(HTTPException) as refus:
            route_dnja._load_example(nom)
        assert refus.value.status_code == 404
