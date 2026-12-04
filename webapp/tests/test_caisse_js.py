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


# ── Le code de vérification : le même des deux côtés ────────────────────────
# Relevé par une relecture indépendante du lot 0.5.0 : deux présentations s'affichaient toutes
# deux « Android » sur la page du PC — celle d'un tiers qui aurait photographié le QR et celle
# du vrai téléphone étaient indiscernables.

def test_le_telephone_et_le_pc_calculent_le_meme_code(verdict):
    from self_pos.devices import code_de_verification
    for appareil, code_js in verdict["codes"].items():
        assert code_js == code_de_verification(appareil), f"{appareil!r} : JS {code_js!r}"
    assert verdict["codes"]["3f2a91c04b7e4d2e9f1a"] == "3F2 A91"


def test_le_telephone_annonce_son_code_et_le_garde_a_l_ecran(verdict):
    v = verdict["presentation"]
    assert "3F2 A91" in v["message"], v["message"]
    assert v["ecrans"] == ["coffre"], "la caisse doit passer sur l'écran où le code reste affiché"
    assert "garde" in v["ecran_final"] and "3F2 A91" not in v["ecran_final"], \
        "une fois confirmé, l'écran du coffre doit montrer le coffre, plus le code d'attente"


def test_l_ecran_du_coffre_montre_le_code_jusqu_a_la_confirmation(verdict):
    v = verdict["ecran"]
    assert "ABC DEF" in v["attente"] and "aucun autre" in v["attente"]
    assert "ABC DEF" not in v["apres"], "le code reste affiché après l'appairage"


# ── Les réglages ne proposent plus d'adresse que rien ne lit ────────────────
# Relevé par une relecture indépendante du lot 0.5.0 : le réglage « URL PC » enregistrait une
# adresse que le démarrage écrasait par celle de la page, et une autre adresse ne pouvait plus
# répondre ; la caisse annonçait alors « PC injoignable » alors que le PC répondait.

def test_les_reglages_disent_quel_pc_repond_sans_champ_mort(verdict):
    r = verdict["reglages"]
    assert "http://pc.invalid:8003" in r, "les réglages ne disent plus quel PC répond"
    # D'autres champs sont légitimes (l'import du catalogue) : c'est le champ d'adresse qui ne l'est plus.
    assert 'type="url"' not in r and "pcUrlInput" not in r, "un champ d'adresse revient alors que rien ne le lit"


# ── Ce que le PC répond, et ce que la caisse en fait ────────────────────────
# Mesuré par les deux relectures du lot 0.5.0 : une erreur HTTP du PC (500, 403…) arrêtait
# l'attente sans un mot, et aucun scénario ne jouait les refus 401 et 410.

def test_une_erreur_du_pc_n_arrete_plus_l_attente_en_silence(verdict):
    v = verdict["erreur"]
    assert v["avis"] == 1, "trois erreurs d'affilée doivent prévenir une fois"
    assert v["coffre"], "l'attente s'est arrêtée sur l'erreur au lieu de réessayer"


@pytest.mark.parametrize("code", ["401", "410"])
def test_un_refus_du_pc_efface_l_attente_et_le_dit(verdict, code):
    v = verdict["refus" + code]
    assert v["efface"] and v["dit"] and not v["coffre"], v


def test_l_attente_est_effacee_avant_l_accuse_de_reception(verdict):
    """Rangée, la clé rend l'attente sans objet : la garder relancerait une demande au retour."""
    assert verdict["erreur"]["appairage_a_la_recue"] is False


def test_la_caisse_n_affiche_la_version_qu_appairee(verdict):
    """Servie à tout visiteur du réseau, la version lui disait quelle version attaquer."""
    assert "9.9.9-essai" in verdict["version_appaire"]
    assert "9.9.9" not in verdict["version_inconnu"]
