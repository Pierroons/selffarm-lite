"""SelfFarm n'a pas de mot de passe : l'utilisateur doit lire cette limite AVANT d'ouvrir
l'application au réseau, dans chacun des trois textes qui mènent à ce geste.

Ces phrases ont déjà disparu une fois, emportées par un remplacement de section qui ne les
visait pas. Les mots attendus sont écrits ici, jamais lus depuis les fichiers contrôlés : un
banc qui dérive son attente de sa cible reste vert quand la cible se vide."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]

# Le texte lu juste avant le marché, celui du lecteur qui installe, et le dernier
# affiché avant que le port s'ouvre.
MODE_MARCHE = RACINE / "webapp" / "templates" / "pos" / "mode_marche.html"
INSTALL_DOCKER = RACINE / "INSTALL-DOCKER.md"
SERVE_LAN = RACINE / "serve-lan.sh"

# Les lieux de l'avertissement : un wifi qui n'est pas le tien.
LIEUX = ("marché", "coopérative", "gîte", "café")


def _lit(p: Path) -> str:
    assert p.is_file(), f"{p.relative_to(RACINE)} a disparu : ce banc ne contrôle plus rien"
    return p.read_text(encoding="utf-8")


def _bloc_d_alerte() -> str:
    """Le seul bloc d'alerte de la page du marché. Les mots de l'avertissement se trouvent
    aussi dans la carte d'astuces : les chercher dans la page entière ne prouverait rien."""
    blocs = re.findall(r'<div class="warn"[^>]*>(.*?)</div>', _lit(MODE_MARCHE), re.DOTALL)
    assert len(blocs) == 1, f"{len(blocs)} bloc(s) d'alerte dans mode_marche.html, attendu 1"
    return blocs[0]


@pytest.mark.parametrize("cible", [MODE_MARCHE, INSTALL_DOCKER], ids=lambda p: p.name)
def test_le_texte_nomme_les_lieux_du_wifi_qui_n_est_pas_le_tien(cible):
    texte = _bloc_d_alerte() if cible == MODE_MARCHE else _lit(cible)
    manquants = [lieu for lieu in LIEUX if lieu not in texte]
    assert not manquants, f"{cible.name} ne nomme plus : {', '.join(manquants)}"


@pytest.mark.parametrize("cible", [MODE_MARCHE, INSTALL_DOCKER], ids=lambda p: p.name)
def test_le_texte_dit_l_absence_de_mot_de_passe(cible):
    texte = _bloc_d_alerte() if cible == MODE_MARCHE else _lit(cible)
    assert "mot de passe" in texte, f"{cible.name} n'avertit plus qu'il n'y a pas de mot de passe"
    # Dire « pas de mot de passe » sans dire ce que cela coûte n'avertit de rien — et dire plus
    # que vrai fait douter du reste. Mesuré le 02/12/2026 avec un vrai téléphone : le réseau
    # reçoit 404 sur la compta. Le risque est l'écoute d'un réseau partagé.
    assert "ne reçoit que la caisse" in texte, f"{cible.name} ne dit plus ce que reçoit le réseau"
    assert re.search(r"se faire\s+passer pour ton téléphone", texte), \
        f"{cible.name} ne dit plus ce que peut celui qui écoute"
    assert "lit et modifie ta compta" not in texte, \
        f"{cible.name} exagère : depuis la garde, le réseau ne lit pas la compta"


def test_le_texte_du_marche_donne_l_issue_sans_wifi_du_lieu():
    """Un « jamais » sans solution se contourne : la page porte les deux réseaux à soi."""
    alerte = _bloc_d_alerte()
    assert "partage 4G" in alerte and "hotspot" in alerte, \
        "le bloc d'alerte ne propose plus le partage 4G ni le hotspot"
    assert "WiFi du lieu" in alerte, "le bloc d'alerte ne nomme plus le WiFi du lieu"


def test_le_texte_du_marche_ne_dit_plus_que_le_reseau_est_indifferent():
    assert "peu importe lequel" not in _lit(MODE_MARCHE), \
        "mode_marche.html dit à nouveau que le réseau est indifférent"


def test_install_docker_dit_qu_ufw_ne_referme_pas_un_port_publie():
    """Le dépôt livre `install-ufw.sh` : sans cette phrase, le lecteur croit son port fermé."""
    texte = _lit(INSTALL_DOCKER)
    assert "ne compte pas sur le pare-feu" in texte, \
        "INSTALL-DOCKER.md ne dit plus de ne pas compter sur le pare-feu"
    # Sans la raison, le lecteur n'a pas de quoi juger son propre cas.
    assert "avant celles d'ufw" in texte, \
        "INSTALL-DOCKER.md ne dit plus POURQUOI : Docker écrit ses règles avant celles d'ufw"


def test_serve_lan_ne_repete_pas_l_avertissement_du_demarrage():
    """L'absence de mot de passe est annoncée par le point d'entrée, au démarrage de toute
    écoute large — c'est tenu par `test_garde.py`. Mesuré le 02/12/2026 au premier lancement
    réel : `serve-lan.sh` la répétait juste au-dessus, en d'autres mots."""
    lignes = [l for l in _lit(SERVE_LAN).splitlines()
              if l.lstrip().startswith("echo") and "mot de passe" in l]
    assert not lignes, f"serve-lan.sh répète l'avertissement du point d'entrée : {lignes}"


def test_serve_lan_dit_quoi_regarder_quand_le_telephone_n_ouvre_pas_l_adresse():
    """Mesuré le 02/12/2026 : un pare-feu par VPN sur le téléphone bloquait le réseau local,
    et rien ne le laissait deviner."""
    lignes = " ".join(l for l in _lit(SERVE_LAN).splitlines() if l.lstrip().startswith("echo"))
    for attendu in ("même réseau que ce PC", "VPN ou un pare-feu sur le téléphone", "réseau local"):
        assert attendu in lignes, f"serve-lan.sh n'affiche plus : {attendu!r}"


# ── La page d'appairage : ce que le mécanisme ne protège pas ────────────────
# Le secret d'appareil voyage en clair dans l'en-tête, à chaque requête. L'exploitant doit
# le lire sur la page où il ouvre son coffre, pas seulement dans une docstring.

PAGE_APPAIRAGE = "/pos/coffre/appairer"


def _page(client, monkeypatch, situation: str) -> str:
    import selffarm_env
    monkeypatch.setattr(selffarm_env, "situation", lambda: situation)
    r = client.get(PAGE_APPAIRAGE)
    assert r.status_code == 200, r.text[:120]
    return r.text


def test_la_page_d_appairage_dit_que_le_secret_circule_en_clair(client, monkeypatch):
    page = _page(client, monkeypatch, "reseau")
    for attendu in ("en\n    clair", "agir à la place du téléphone", "ne peut donc pas lire tes"):
        assert attendu in page, f"la page n'affirme plus : {attendu!r}"
    manquants = [lieu for lieu in LIEUX[:2] + ("café",) if lieu not in page]
    assert not manquants, f"la page ne nomme plus : {', '.join(manquants)}"


def test_hors_reseau_la_page_n_affiche_pas_une_limite_qui_ne_s_applique_pas(client, monkeypatch):
    """Le témoin : sans lui, un encadré affiché partout passerait le test précédent."""
    page = _page(client, monkeypatch, "local")
    assert "agir à la place du téléphone" not in page
    assert "ne sert que cette machine" in page, "la page ne dit plus qu'un téléphone ne peut pas la joindre"


# ── Le README dit qui peut joindre SelfFarm ─────────────────────────────────
# Relevé par une relecture indépendante du lot 0.5.0 : `SELFFARM_SITUATION` et `SELFFARM_NOMS`
# n'apparaissaient que dans le code. Derrière un frontal, tout rendait 421 sans que rien dise
# pourquoi, et `relais` fermait l'application à sa propre machine sans que rien le dise.

README = RACINE / "README.md"


def test_le_readme_decrit_les_trois_situations():
    texte = _lit(README)
    for attendu in ("SELFFARM_SITUATION=reseau", "SELFFARM_SITUATION=relais", "SELFFARM_NOMS",
                    "SELFFARM_CONTENEUR=1", "421", "seule caisse", "proxy_set_header Host"):
        assert attendu in texte, f"le README ne dit plus : {attendu!r}"
    assert "lit et modifie ta compta" not in texte
    # Faux sous un `Host` en adresse IP — mesuré par les deux relectures du lot 0.5.0.
    assert "sans lui, chaque requête est" not in re.sub(r"\s+", " ", texte)


# ── Ce que l'écouteur lit ───────────────────────────────────────────────────
# Relevé par une relecture indépendante du lot 0.5.0 : le marché déposé (ventes, montants, noms de
# clients) traverse le réseau en clair, et aucun texte ne le disait.

@pytest.mark.parametrize("cible", [MODE_MARCHE, INSTALL_DOCKER, README], ids=lambda p: p.name)
def test_le_texte_dit_que_l_ecouteur_lit_les_ventes_deposees(cible):
    texte = _bloc_d_alerte() if cible == MODE_MARCHE else _lit(cible)
    assert re.search(r"lire\s+les\s+(?:>\s*)?ventes", texte), f"{cible.name} ne dit plus que les ventes se lisent"
    assert re.search(r"noms\s+de\s+(?:>\s*)?clients", texte), f"{cible.name} ne dit plus que les noms de clients passent"


def test_la_page_d_appairage_dit_que_l_ecouteur_lit_les_marches(client, monkeypatch):
    assert "Il lit aussi les marchés que le téléphone dépose" in _page(client, monkeypatch, "reseau")


def test_le_readme_ne_promet_pas_une_caisse_hors_ligne_qui_ne_se_rouvre_pas():
    """En http://, aucun service worker ne s'installe (mesuré le 02/12/2026 sur un vrai
    téléphone) : la caisse continue sans réseau tant que sa page reste ouverte, pas au-delà."""
    texte = _lit(README)
    assert not re.search(r"hors[- ]ligne", texte, re.IGNORECASE), "le README promet une caisse hors ligne"
    assert texte.count("tant que sa page reste ouverte") == 2, "les deux descriptions de la caisse portent la condition"


def test_serve_lan_vide_une_declaration_de_conteneur_heritee():
    """`serve-lan.sh` déclare `reseau` : une `SELFFARM_CONTENEUR=1` héritée du shell ferait
    annoncer « dans un conteneur » au démarrage (mutant survivant de la relecture Mythos)."""
    assert re.search(r"^\s*SELFFARM_CONTENEUR=\s*\\$", _lit(SERVE_LAN), re.MULTILINE), \
        "serve-lan.sh ne vide plus SELFFARM_CONTENEUR"
