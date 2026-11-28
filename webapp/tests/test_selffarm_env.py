"""`SELFFARM_ENV` se lit à un seul endroit, normalisé, sur un vocabulaire fermé.

Il avait huit lecteurs et un seul normalisait la casse. Une faute de casse ne
dégradait donc pas tous les lecteurs dans le même sens : la sauvegarde levait sa
lecture seule de démonstration pendant que la compta se fermait, et les
scénarios nominatifs s'affichaient sans le bandeau qui les annonce.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path

import pytest
import selffarm_env

from webapp.routes import backup as route_backup
from webapp.routes import dnja as route_dnja

RACINE = Path(__file__).resolve().parents[2]


@pytest.mark.parametrize("brut,attendu", [
    ("demo", "demo"), ("DEMO", "demo"), ("Demo", "demo"), (" demo ", "demo"), ("demo\n", "demo"),
    ("perso", "perso"), ("PERSO", "perso"), ("dev", "dev"), ("prod", "prod"),
])
def test_la_valeur_est_normalisee(monkeypatch, brut, attendu):
    monkeypatch.setenv("SELFFARM_ENV", brut)
    assert selffarm_env.mode() == attendu


def test_absente_vaut_prod(monkeypatch):
    monkeypatch.delenv("SELFFARM_ENV", raising=False)
    assert selffarm_env.mode() == "prod"


@pytest.mark.parametrize("brut", ["", "demmo", "perso ;", "demo,perso", "production", "1"])
def test_une_valeur_inconnue_vaut_prod_et_le_dit(monkeypatch, caplog, brut):
    """Une faute de frappe n'ouvre aucun mode, et elle ne passe pas inaperçue."""
    monkeypatch.setenv("SELFFARM_ENV", brut)
    monkeypatch.setattr(selffarm_env, "_deja_signale", set())
    with caplog.at_level(logging.WARNING, logger="selffarm_env"):
        assert selffarm_env.mode() == "prod"
    assert "n'est pas un mode connu" in caplog.text


@pytest.mark.parametrize("brut", ["DEMO", "Demo", " demo "])
def test_la_sauvegarde_reste_en_lecture_seule_quelle_que_soit_la_casse(monkeypatch, brut):
    """Le seul lecteur qui devenait PLUS permissif : avec `DEMO`, il levait la
    lecture seule sur une instance que l'opérateur croyait en démonstration."""
    monkeypatch.setenv("SELFFARM_ENV", brut)
    assert route_backup._is_demo() is True


@pytest.mark.parametrize("brut", ["PERSO", "Perso"])
def test_le_bandeau_et_les_scenarios_lisent_la_meme_valeur(monkeypatch, brut):
    """Les scénarios nominatifs s'ouvraient avec `PERSO` pendant que le bandeau,
    qui teste `env == 'perso'` sur la valeur brute, restait éteint."""
    monkeypatch.setenv("SELFFARM_ENV", brut)
    assert route_dnja._perso_env() is True
    assert selffarm_env.mode() == "perso"      # la valeur que main.py donne aux gabarits
    assert "ENV_NAME = selffarm_env.mode()" in (RACINE / "webapp" / "main.py").read_text(encoding="utf-8")


def test_aucun_autre_lecteur_de_la_variable():
    """Canari : un neuvième lecteur écrit à la main rouvrirait l'écart. Seul le
    module `selffarm_env` lit la variable ; le reste du code l'appelle."""
    lecteur = re.compile(r"""(environ|getenv)[^\n]*SELFFARM_ENV["']""")
    coupables = []
    for base in ("webapp", "modules", "scripts"):
        for f in (RACINE / base).rglob("*.py"):
            rel = f.relative_to(RACINE).as_posix()
            if "/tests/" in rel or rel.startswith("modules/selffarm_env/") or ".egg-info" in rel:
                continue
            if lecteur.search(f.read_text(encoding="utf-8", errors="ignore")):
                coupables.append(rel)
    assert not coupables, f"SELFFARM_ENV est lu en direct dans : {coupables}"
