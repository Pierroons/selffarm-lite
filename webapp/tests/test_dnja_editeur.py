"""L'éditeur de scénario : une saisie invalide est refusée en 422, jamais en 500, et
l'enregistrement écrit un scénario relisible sans en écraser un autre."""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest

from webapp.routes import dnja as route_dnja

EXEMPLES = Path(__file__).resolve().parents[2] / "examples"
SOURCE = "hypotheses-demo-publique"


@pytest.fixture
def exemples(tmp_path, monkeypatch):
    shutil.copy(EXEMPLES / f"{SOURCE}.yaml", tmp_path / f"{SOURCE}.yaml")
    monkeypatch.setattr(route_dnja, "EXAMPLES_DIR", tmp_path)
    monkeypatch.setattr(route_dnja, "_LIBELLES_LOCAUX", tmp_path / "absent.json")
    return tmp_path


@pytest.mark.parametrize("champs", [
    {"act_0_quantite": "abc"}, {"act_0_surface_ha": "-5"}, {"act_0_prix": "1e400"},
    {"act_0_prix": "nan"}, {"act_0_surface_ha": "inf"},
])
def test_une_saisie_invalide_est_un_422(client, exemples, champs):
    r = client.post("/dnja/editor/calcul", data={"source_slug": SOURCE, **champs})
    assert r.status_code == 422, r.text[:200]


def test_un_calcul_ordinaire_passe(client, exemples):
    assert client.post("/dnja/editor/calcul", data={"source_slug": SOURCE}).status_code == 200


def _enregistre(client, nom):
    return client.post("/dnja/editor/save", data={"source_slug": SOURCE}, headers={"HX-Prompt": nom})


def test_l_enregistrement_ecrit_un_scenario_que_l_application_relit(client, exemples):
    assert _enregistre(client, "essai").status_code == 200
    assert (exemples / "hypotheses-essai.yaml").is_file()
    assert route_dnja._load_example("hypotheses-essai") is not None
    assert "hypotheses-essai" in {e["slug"] for e in route_dnja._list_examples()}


def test_l_enregistrement_n_ecrase_pas_un_scenario_existant(client, exemples):
    avant = (exemples / f"{SOURCE}.yaml").read_bytes()
    assert _enregistre(client, "demo-publique").status_code == 409
    assert (exemples / f"{SOURCE}.yaml").read_bytes() == avant


def test_un_nom_trop_long_n_ecrit_rien(client, exemples):
    assert _enregistre(client, "x" * 200).status_code == 400
    assert sorted(p.name for p in exemples.iterdir()) == [f"{SOURCE}.yaml"]


def test_un_dossier_en_lecture_seule_ne_fait_pas_tomber_la_route(client, exemples):
    exemples.chmod(0o555)
    try:
        assert _enregistre(client, "essai").status_code == 503
    finally:
        exemples.chmod(0o755)


@pytest.mark.parametrize("nom", ["personnel-2027", "pierroons-essai", "mon-perso"])
def test_un_nom_que_la_liste_cacherait_n_est_pas_enregistre(client, exemples, monkeypatch, nom):
    """Sinon « enregistré » pour un scénario absent de la liste, au PDF en 404, et impossible à réécrire."""
    monkeypatch.setattr(route_dnja, "_perso_env", lambda: False)
    assert _enregistre(client, nom).status_code == 400
    assert sorted(p.name for p in exemples.iterdir()) == [f"{SOURCE}.yaml"]


def test_ce_qui_est_enregistre_est_liste(client, exemples, monkeypatch):
    monkeypatch.setattr(route_dnja, "_perso_env", lambda: False)
    assert _enregistre(client, "saison-2027").status_code == 200
    assert "hypotheses-saison-2027" in {e["slug"] for e in route_dnja._list_examples()}
