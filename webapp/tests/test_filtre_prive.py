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

import fnmatch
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
]
PUBLICS = ["hypotheses-demo-publique", "hypotheses-reel", "selffarm-catalogue"]


def _selon_la_route(nom: str) -> bool:
    return route_dnja._is_private_scenario(nom)


def _selon_git(nom: str) -> bool:
    r = subprocess.run(["git", "-C", str(RACINE), "check-ignore", "-q", "--no-index",
                        f"examples/{nom}.yaml"], timeout=30, check=False)
    assert r.returncode in (0, 1), f"git check-ignore a échoué ({r.returncode})"
    return r.returncode == 0


def _selon_docker(nom: str) -> bool:
    motifs = [l.strip() for l in (RACINE / ".dockerignore").read_text(encoding="utf-8").splitlines()
              if l.strip().startswith("examples/")]
    assert motifs, "aucun motif examples/ dans .dockerignore : la mesure serait vide"
    return any(fnmatch.fnmatchcase(f"examples/{nom}.yaml", m) for m in motifs)


def _selon_le_deployeur(nom: str, tmp_path: Path) -> bool:
    """Vrai si le fichier, présent dans le lot, n'arrive PAS sur la cible."""
    assert shutil.which("rsync"), "rsync est requis : c'est l'outil que le script emploie"
    lot, cible = tmp_path / "lot", tmp_path / "cible"
    (lot / "examples").mkdir(parents=True)
    cible.mkdir()
    (lot / "examples" / f"{nom}.yaml").write_text("x")
    subprocess.run(["rsync", "-a", *options_du_script(), f"{lot}/", f"{cible}/"], check=True, timeout=60)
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
