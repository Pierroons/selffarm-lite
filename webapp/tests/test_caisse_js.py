"""La caisse du téléphone, éprouvée par son comportement : `harnais_caisse.js` évalue deux
sections de `mobile.js` dans Node, avec un faux navigateur, et joue les scénarios.

Mesuré le 03/12/2026 sur un vrai téléphone : un seul raté réseau pendant l'attente de la
confirmation y mettait fin en silence — l'appairage restait bloqué jusqu'au rechargement de la
caisse ; et quand un pare-feu du téléphone coupait le réseau local, la caisse n'affichait qu'un
« PC ✗ ». Un contrôle sur le texte du script ne tiendrait ni l'un ni l'autre : une `return`
déplacée ou un `break` le passeraient."""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
MOBILE = RACINE / "webapp" / "static" / "pos" / "mobile.js"
HARNAIS = Path(__file__).with_name("harnais_caisse.js")


@pytest.fixture(scope="module")
def verdict() -> dict:
    node = shutil.which("node")
    assert node, "node est requis pour éprouver le JavaScript de la caisse"
    r = subprocess.run([node, str(HARNAIS), str(MOBILE)], capture_output=True, text=True,
                       timeout=60, check=False)
    assert r.returncode == 0, f"le harnais a échoué :\n{r.stderr[-2000:]}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_un_rate_reseau_n_interrompt_plus_l_attente(verdict):
    """Le scénario de l'épreuve : ratés et « pas encore » mêlés, puis la confirmation."""
    v = verdict["rate"]
    assert v["coffre"], "la clé n'a pas été rangée : un raté réseau a mis fin à l'attente"
    assert v["cles"] == 5 and v["recue"]


def test_trois_rates_d_affilee_previennent_une_fois(verdict):
    v = verdict["trois"]
    assert v["avis"] == 1, f"{v['avis']} avis « PC injoignable » pour quatre ratés d'affilée"
    assert v["coffre"]


def test_une_seule_attente_a_la_fois(verdict):
    """L'ouverture de la caisse et son retour au premier plan peuvent lancer l'attente deux
    fois : deux boucles rangeraient la clé deux fois et doubleraient les requêtes."""
    v = verdict["unique"]
    assert (v["cles"], v["coffres"]) == (3, 1), v


def test_l_attente_reprend_quand_la_caisse_revient_au_premier_plan(verdict):
    """Un écran éteint suspend les minuteries de la page : sans cette reprise, il fallait
    recharger la caisse pour finir l'appairage."""
    v = verdict["retour"]
    assert v["ecouteurs"] == 1 and v["coffre"], v


def test_une_attente_epuisee_le_dit(verdict):
    v = verdict["epuisee"]
    assert v["cles"] == 90
    assert "pas confirmé" in v["dernier"], v["dernier"]


def test_pc_injoignable_la_caisse_dit_quoi_regarder(verdict):
    v = verdict["aide"]
    assert len(v["d_elle_meme"]) == 1, f"aide donnée {len(v['d_elle_meme'])} fois en deux échecs"
    for attendu in ("même réseau", "VPN ou un pare-feu", "réseau local", "pare-feu du PC"):
        assert attendu in v["d_elle_meme"][0], f"l'aide ne dit plus : {attendu!r}"
    assert v["au_bouton"] and v["au_bouton"][-1] == v["d_elle_meme"][0], \
        "le bouton d'état du PC ne redonne pas l'aide"
