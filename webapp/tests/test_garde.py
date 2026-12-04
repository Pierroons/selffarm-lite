"""La garde : sous quel nom on appelle l'application, d'où vient une écriture, qui parle.
La décision est une fonction pure, éprouvée ici sans lancer un gestionnaire, puis jouée
sur l'application entière pour montrer qu'elle est bien devant tout le reste."""

from __future__ import annotations

import ipaddress
import os
import subprocess
import sys
from pathlib import Path

import pytest
import selffarm_env
from fastapi.testclient import TestClient

from webapp import garde
from webapp.main import app

RACINE = Path(__file__).resolve().parents[2]
ICI = "127.0.0.1:8001"
NOMS = frozenset({"ferme.exemple.invalid"})


def juge(situation="local", methode="GET", pair="127.0.0.1", serveur="127.0.0.1", hote=ICI,
         conteneur=False, demo=False, **en_tetes):
    """`juger` est pure : la démonstration et le conteneur lui sont PASSÉS, jamais lus
    dans l'environnement. Un banc qui les posait par variable ne mesurait donc plus rien
    le jour où la fonction a cessé de les lire."""
    brut = {b"host": hote.encode()} if hote is not None else {}
    brut.update({k.replace("_", "-").encode(): v.encode() for k, v in en_tetes.items()})
    return garde.juger(situation=situation, noms=NOMS, methode=methode, pair=pair, serveur=serveur,
                       en_tetes=brut, conteneur=conteneur, demo=demo)


# ── 1. le nom d'appel ─────────────────────────────────────────────────────────
@pytest.mark.parametrize("hote", [
    "site-tiers.invalid", "127.0.0.1.site-tiers.invalid", "localhost.", "localhost.site-tiers.invalid", "",
    "2130706433", "0x7f.1", "127.1", "ferme.exemple.invalid.site-tiers.invalid", "a b", "x@127.0.0.1",
    "127.0.0.1:80:80", "[::1", "127.0.0.1:abc", "127.0.0.1/", None,
])
@pytest.mark.parametrize("situation", garde.selffarm_env.SITUATIONS)
def test_un_nom_d_appel_inconnu_est_refuse_dans_toutes_les_situations(hote, situation):
    assert juge(situation, hote=hote).statut == 421


@pytest.mark.parametrize("hote", ["127.0.0.1", "127.0.0.1:8001", "localhost:8001", "LOCALHOST", "[::1]:8001",
                                  "198.51.100.7:8003", "ferme.exemple.invalid", "Ferme.Exemple.Invalid:443"])
def test_une_adresse_localhost_ou_un_nom_declare_passe_le_nom_d_appel(hote):
    assert juge("relais", hote=hote).statut == 200


# ── 2. qui parle ──────────────────────────────────────────────────────────────
def test_la_machine_est_une_connexion_de_la_boucle_a_la_boucle():
    assert juge("local").machine and juge("reseau").machine
    assert juge("reseau", pair="::1", serveur="::1", hote="[::1]:8001").machine
    assert juge("reseau", pair="::ffff:127.0.0.1").machine


@pytest.mark.parametrize("cas", [
    {"pair": "198.51.100.7"},                                           # un appareil du réseau
    {"pair": "198.51.100.7", "hote": "127.0.0.1:8001"},                 # … qui forge le nom d'appel
    {"pair": "198.51.100.7", "x_forwarded_for": "127.0.0.1"},           # … ou un en-tête de relais
    {"serveur": "198.51.100.2", "hote": "198.51.100.2:8001"},           # la machine par son adresse du réseau
    {"x_forwarded_for": "203.0.113.9"}, {"forwarded": "for=203.0.113.9"}, {"x_real_ip": "203.0.113.9"},
    {"via": "1.1 frontal"}, {"x_forwarded_proto": "https"}, {"x_forwarded_host": "x"},   # un frontal local
    {"hote": "ferme.exemple.invalid"},                                   # la boucle, sous un nom déclaré
    {"pair": None}, {"pair": "pas-une-adresse"}, {"serveur": None},
])
def test_ce_qui_n_est_pas_la_machine_ne_l_est_dans_aucune_situation(cas):
    assert juge("local", **cas).statut == 403
    v = juge("reseau", **cas)
    assert v.machine is False and (v.statut == 403 or v.reduite)


VOISIN = "fd12:3456:789a::7"      # une adresse de réseau local (plage privée IPv6)


@pytest.mark.parametrize("pair", [VOISIN, "fe80::1", "::ffff:169.254.10.4", "169.254.10.4"])
def test_en_reseau_un_appareil_du_reseau_local_ne_recoit_que_l_application_reduite(pair):
    v = juge("reseau", pair=pair, serveur="fd12:3456:789a::2", hote="[fd12:3456:789a::2]:8003")
    assert v.statut == 200 and v.machine is False and v.reduite is True


@pytest.mark.parametrize("pair", ["198.51.100.7", "2001:db8::7", "127.0.0.1", None, "x"])
def test_en_reseau_ce_qui_ne_vient_ni_de_la_machine_ni_du_reseau_local_n_a_rien(pair):
    v = juge("reseau", pair=pair, serveur="198.51.100.2", hote="198.51.100.2:8003")
    assert v.statut == 403


def test_la_machine_recoit_l_application_entiere():
    for situation in ("local", "reseau"):
        v = juge(situation)
        assert v.machine and not v.reduite


def test_en_relais_hors_demonstration_personne_ne_recoit_l_application_entiere():
    assert juge("relais", demo=False).reduite is True
    assert juge("relais", demo=True).reduite is False      # la vitrine de la démonstration


def test_juger_ne_lit_rien_de_l_environnement():
    """Sa docstring annonce une fonction pure. Elle lisait la démonstration dans
    l'environnement (relecture indépendante du 30/11/2026) : un verdict changeait alors
    sans qu'aucun argument ne change, et le banc qui posait la variable ne mesurait plus
    rien le jour où elle a cessé de la lire."""
    import os
    from unittest.mock import patch

    temoin = juge("relais", demo=True)
    with patch.dict(os.environ, {"SELFFARM_ENV": "prod", "SELFFARM_SITUATION": "local",
                                 "SELFFARM_NOMS": "autre.invalid", "SELFFARM_CONTENEUR": "1"}):
        assert juge("relais", demo=True) == temoin
    with patch.dict(os.environ, {"SELFFARM_ENV": "demo", "SELFFARM_CONTENEUR": "1"}):
        assert juge("local", demo=False) == juge("local", demo=False)
        assert juge("relais", demo=False).reduite is True


def test_une_adresse_v4_ecrite_en_v6_est_jugee_comme_la_v4():
    """Selon la version de Python, `is_loopback` ne voit pas la boucle sous sa forme mappée."""
    import ipaddress
    assert garde._adresse("::ffff:127.0.0.1") == ipaddress.ip_address("127.0.0.1")
    assert garde._adresse("::ffff:198.51.100.7") == ipaddress.ip_address("198.51.100.7")


def test_en_relais_personne_n_est_la_machine():
    v = juge("relais")
    assert v.statut == 200 and v.machine is False


# ── 3. d'où vient la requête ──────────────────────────────────────────────────
@pytest.mark.parametrize("en_tetes", [
    {"origin": "https://site-tiers.invalid"}, {"origin": "http://127.0.0.1:9999"}, {"origin": "null"},
    {"origin": "http://localhost:8001"}, {"origin": "https://127.0.0.1:8001/x"}, {"origin": "127.0.0.1:8001"},
    {}, {"sec_fetch_site": "cross-site"}, {"sec_fetch_site": "same-site"}, {"sec_fetch_site": "none"},
    {"origin": f"http://{ICI}", "sec_fetch_site": "cross-site"}, {"origin": "http://ferme.exemple.invalid"},
])
@pytest.mark.parametrize("methode", ["POST", "PUT", "DELETE", "PATCH"])
def test_une_ecriture_qui_ne_vient_pas_de_l_application_est_refusee(en_tetes, methode):
    assert juge("local", methode, **en_tetes).statut == 403


@pytest.mark.parametrize("en_tetes", [
    {"origin": f"http://{ICI}"}, {"origin": f"HTTP://{ICI}"}, {"sec_fetch_site": "same-origin"},
    {"origin": f"http://{ICI}", "sec_fetch_site": "same-origin"},
])
def test_une_ecriture_de_meme_origine_passe(en_tetes):
    assert juge("local", "POST", **en_tetes).statut == 200


def test_derriere_un_frontal_l_origine_vaut_par_son_nom_declare():
    assert juge("relais", "POST", hote="127.0.0.1:8004", origin="https://ferme.exemple.invalid").statut == 200
    assert juge("relais", "POST", hote="127.0.0.1:8004", origin="https://site-tiers.invalid").statut == 403
    assert juge("reseau", "POST", hote="127.0.0.1:8004", origin="https://ferme.exemple.invalid").statut == 403


@pytest.mark.parametrize("en_tetes, attendu", [
    ({"sec_fetch_site": "cross-site", "sec_fetch_mode": "no-cors", "sec_fetch_dest": "image"}, 403),
    ({"sec_fetch_site": "cross-site", "sec_fetch_mode": "cors", "sec_fetch_dest": "empty"}, 403),
    ({"sec_fetch_site": "same-site", "sec_fetch_mode": "navigate", "sec_fetch_dest": "iframe"}, 403),
    ({"sec_fetch_site": "cross-site", "sec_fetch_mode": "navigate", "sec_fetch_dest": "document"}, 200),
    ({"sec_fetch_site": "none", "sec_fetch_mode": "navigate", "sec_fetch_dest": "document"}, 200),
    ({"sec_fetch_site": "same-origin"}, 200), ({}, 200),
])
def test_une_lecture_emise_par_un_autre_site_n_est_servie_que_si_c_est_un_lien_suivi(en_tetes, attendu):
    assert juge("local", "GET", **en_tetes).statut == attendu


# ── la garde est devant tout le reste ─────────────────────────────────────────
MACHINE = {"base_url": f"http://{ICI}", "client": ("127.0.0.1", 50000)}


def test_un_formulaire_d_un_autre_site_n_ecrit_rien(monkeypatch):
    import self_backup
    monkeypatch.setattr(self_backup, "set_cron_schedule", lambda **k: pytest.fail("planification demandée"))
    c = TestClient(app, **MACHINE, follow_redirects=False)
    r = c.post("/backup/planifier", data={"hour": "3"}, headers={"Origin": "https://site-tiers.invalid"})
    assert r.status_code == 403
    assert c.post("/backup/planifier", data={"hour": "3"}).status_code == 403          # sans origine


def test_la_meme_ecriture_passe_depuis_l_application(monkeypatch):
    import self_backup
    vues = []
    monkeypatch.setattr(self_backup, "set_cron_schedule", lambda **k: vues.append(k))
    c = TestClient(app, **MACHINE, follow_redirects=False)
    assert c.post("/backup/planifier", data={"hour": "3"}, headers={"Origin": f"http://{ICI}"}).status_code == 303
    assert len(vues) == 1


def test_sous_un_autre_nom_rien_n_est_servi_pas_meme_une_page_absente():
    c = TestClient(app, base_url="http://site-tiers.invalid", client=("127.0.0.1", 50000))
    for chemin in ("/", "/backup/download", "/static/pos/mobile.js", "/n-existe-pas"):
        assert c.get(chemin).status_code == 421, chemin


def test_un_appareil_du_reseau_n_a_rien_d_une_installation_locale():
    c = TestClient(app, base_url="http://[fd12:3456:789a::2]:8001", client=(VOISIN, 40000), follow_redirects=False)
    for chemin in ("/", "/backup/download", "/pos/mobile", "/healthz", "/n-existe-pas"):
        r = c.get(chemin)
        assert r.status_code == 403 and "set-cookie" not in r.headers, chemin


def test_un_refus_ne_lit_pas_le_corps():
    """La garde répond avant que le serveur ait lu un octet d'un envoi de plusieurs mégaoctets."""
    import asyncio
    lus = []

    async def recevoir():
        lus.append(1)
        return {"type": "http.request", "body": b"x" * 1024, "more_body": True}

    envoye = []

    async def envoyer(message):
        envoye.append(message)

    scope = {"type": "http", "method": "POST", "path": "/backup/restore", "client": ("198.51.100.7", 1),
             "server": ("198.51.100.2", 8001), "headers": [(b"host", b"198.51.100.2:8001")]}
    asyncio.run(garde.Garde(app)(scope, recevoir, envoyer))
    assert envoye[0]["status"] == 403 and lus == []


def test_un_en_tete_d_hote_repete_est_refuse():
    import asyncio
    envoye = []

    async def envoyer(message):
        envoye.append(message)

    scope = {"type": "http", "method": "GET", "path": "/", "client": ("127.0.0.1", 1), "server": ("127.0.0.1", 8001),
             "headers": [(b"host", b"127.0.0.1:8001"), (b"host", b"site-tiers.invalid")]}
    asyncio.run(garde.Garde(app)(scope, None, envoyer))
    assert envoye[0]["status"] == 400


# ── les situations ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("valeur, attendue", [("reseau", "reseau"), (" RESEAU ", "reseau"), ("'relais'", "relais"),
                                              ("resau", "local"), ("", "local"), ("lan", "local")])
def test_une_situation_inconnue_ferme(monkeypatch, valeur, attendue):
    monkeypatch.setenv("SELFFARM_ENV", "prod")
    monkeypatch.setenv("SELFFARM_SITUATION", valeur)
    assert selffarm_env.situation() == attendue


def test_la_demonstration_impose_le_relais(monkeypatch):
    monkeypatch.setenv("SELFFARM_ENV", "demo")
    monkeypatch.setenv("SELFFARM_SITUATION", "local")
    assert selffarm_env.situation() == "relais"


def test_les_noms_declares_se_lisent_sans_egard_a_la_forme(monkeypatch):
    monkeypatch.setenv("SELFFARM_NOMS", " Ferme.Exemple.Invalid. , autre.invalid  'x.invalid'")
    assert selffarm_env.noms() == {"ferme.exemple.invalid", "autre.invalid", "x.invalid"}


def _demarre(**env) -> subprocess.CompletedProcess:
    code = "import uvicorn, webapp.main as m; uvicorn.run = lambda *a, **k: print('LANCE', k.get('host'), k.get('proxy_headers')); m.main_cli()"
    return subprocess.run([sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True, timeout=120,
                          check=False, cwd=RACINE, env={**os.environ, "SELFFARM_ENV": "prod", "SELFFARM_SITUATION": "",
                                           "PYTHONPATH": f"{RACINE / 'modules'}:{RACINE}", **env})


@pytest.mark.parametrize("hote", ["0.0.0.0", "198.51.100.2", "::", "mon-pc"])
def test_une_ecoute_large_sans_situation_declaree_ne_demarre_pas(hote):
    r = _demarre(SELFFARM_HOST=hote)
    assert r.returncode != 0 and "LANCE" not in r.stdout and "SELFFARM_SITUATION" in r.stderr


@pytest.mark.parametrize("env", [{"SELFFARM_HOST": "127.0.0.1"}, {"SELFFARM_HOST": "localhost"}, {},
                                 {"SELFFARM_HOST": "0.0.0.0", "SELFFARM_SITUATION": "reseau"},
                                 {"SELFFARM_HOST": "0.0.0.0", "SELFFARM_SITUATION": "relais"}])
def test_une_ecoute_declaree_ou_locale_demarre_sans_croire_d_en_tete_de_relais(env):
    r = _demarre(**env)
    assert r.returncode == 0 and r.stdout.split()[-3:] == ["LANCE", env.get("SELFFARM_HOST", "127.0.0.1"), "False"]


# ── dans un conteneur, et ce que les lanceurs déclarent ───────────────────────
PASSERELLE = "fd12:3456:789a::1"      # le pair qu'un conteneur voit : la passerelle, jamais la boucle


def _en_conteneur(situation="local", hote="localhost:8001", **en_tetes):
    brut = {b"host": hote.encode(), **{k.replace("_", "-").encode(): v.encode() for k, v in en_tetes.items()}}
    return garde.juger(situation=situation, noms=NOMS, methode="GET", pair=PASSERELLE, serveur="fd12:3456:789a::9",
                       en_tetes=brut, conteneur=True)


def test_dans_un_conteneur_declare_la_machine_se_reconnait_a_son_nom_d_appel():
    for hote in ("localhost:8001", "127.0.0.1:8001", "[::1]:8001"):
        v = _en_conteneur(hote=hote)
        assert v.statut == 200 and v.machine and not v.reduite, hote


@pytest.mark.parametrize("cas", [
    {"hote": "[fd12:3456:789a::9]:8001"},            # appelé par une adresse du réseau
    {"hote": "ferme.exemple.invalid"},                # ou par un nom déclaré
    {"x_forwarded_for": "127.0.0.1"},                 # ou à travers un relais
])
def test_dans_un_conteneur_un_autre_nom_ou_un_relais_n_est_pas_la_machine(cas):
    assert _en_conteneur(**cas).statut == 403


def test_la_declaration_de_conteneur_ne_vaut_pas_en_relais_ni_sans_elle():
    assert _en_conteneur("relais").machine is False
    sans = garde.juger(situation="local", noms=NOMS, methode="GET", pair=PASSERELLE, serveur="fd12:3456:789a::9",
                       en_tetes={b"host": b"localhost:8001"})
    assert sans.statut == 403


@pytest.mark.parametrize("valeur, attendu", [("1", True), ("oui", True), (" TRUE ", True), ("0", False), ("", False), ("non", False),
                                             # le vocabulaire est fermé : une déclaration qui donne les droits de la machine ne se devine pas
                                             ("on", False), ("vrai", False), ("2", False)])
def test_la_declaration_de_conteneur_se_lit_strictement(monkeypatch, valeur, attendu):
    monkeypatch.setenv("SELFFARM_CONTENEUR", valeur)
    assert selffarm_env.conteneur() is attendu


def test_les_lanceurs_declarent_leur_situation_et_ne_croient_aucun_en_tete_de_relais():
    """Les lanceurs ne portent plus `--no-proxy-headers` : le point d'entrée pose
    `proxy_headers=False` pour tous, et c'est mesuré sur l'appel réel à `uvicorn.run` par
    `test_une_ecoute_declaree_ou_locale_demarre_sans_croire_d_en_tete_de_relais`. Ce qui se
    contrôle ici, c'est qu'aucun lanceur ne RÉACTIVE ce qu'il désactivait.
    Que chacun passe bien par le point d'entrée est tenu par `test_lanceurs.py`."""
    lan = (RACINE / "serve-lan.sh").read_text(encoding="utf-8")
    assert "SELFFARM_SITUATION=reseau" in lan
    image = (RACINE / "Dockerfile").read_text(encoding="utf-8")
    assert "SELFFARM_CONTENEUR=1" in image
    for fichier in (lan, image):
        assert "forwarded-allow-ips" not in fichier and "--proxy-headers" not in fichier
        assert "FORWARDED_ALLOW_IPS" not in fichier, "élargir les pairs crus relance l'usurpation"
    composition = (RACINE / "docker-compose.yml").read_text(encoding="utf-8")
    assert '"127.0.0.1:8001:8001"' in composition and "0.0.0.0:8001" not in composition
    assert "0.0.0.0:8001:8001" not in (RACINE / "INSTALL-DOCKER.md").read_text(encoding="utf-8")


def test_l_image_sert_son_pc_par_localhost_et_rien_a_qui_l_appelle_autrement(monkeypatch):
    """Joué sur l'application : le navigateur du PC arrive par la passerelle, sous le nom `localhost`."""
    monkeypatch.setenv("SELFFARM_ENV", "prod")
    monkeypatch.setenv("SELFFARM_SITUATION", "")
    monkeypatch.setenv("SELFFARM_CONTENEUR", "1")
    pc = TestClient(app, base_url="http://localhost:8001", client=(PASSERELLE, 40000))
    assert pc.get("/compta").status_code == 200 and pc.get("/healthz").status_code == 200
    reseau = TestClient(app, base_url="http://[fd12:3456:789a::9]:8001", client=(PASSERELLE, 40000))
    assert reseau.get("/compta").status_code == 403
    monkeypatch.setenv("SELFFARM_CONTENEUR", "")
    assert pc.get("/compta").status_code == 403


# ── L'intergiciel : ce qui ne passe pas par le jugement ─────────────────────

def _scope(type_: str = "websocket") -> dict:
    return {"type": type_, "method": "GET", "path": "/", "headers": [(b"host", ICI.encode())],
            "client": ("127.0.0.1", 50000), "server": ("127.0.0.1", 8001)}


async def _joue(scope: dict, porte=None):
    """Rend (ce que l'application a reçu, ce qui a été envoyé au client). `porte` permet
    de rejouer DEUX requêtes à travers la MÊME garde — ce que fait un vrai serveur, et
    ce dont dépend tout ce qui ne doit arriver qu'une fois."""
    recus, envoyes = [], []

    async def app(s, receive, send):
        recus.append(s)

    async def send(message):
        envoyes.append(message)

    await (porte or garde.Garde(app))(scope, None, send)
    return recus, envoyes


def test_une_connexion_qui_n_est_pas_http_ne_traverse_pas_la_garde():
    """Elle passait directement à l'application, sans aucun jugement : l'application
    n'a pas de route WebSocket, mais la porte était ouverte (relecture du 30/11/2026)."""
    import asyncio

    recus, envoyes = asyncio.run(_joue(_scope("websocket")))

    assert recus == [], "la connexion a atteint l'application sans être jugée"
    assert envoyes and envoyes[0]["type"] == "websocket.close"


def test_le_cycle_de_vie_de_l_application_passe_toujours():
    """Le témoin : `lifespan` DOIT traverser, sinon l'application ne démarre pas."""
    import asyncio

    recus, _ = asyncio.run(_joue({"type": "lifespan"}))

    assert len(recus) == 1


def test_un_frontal_non_declare_est_signale_une_fois(caplog):
    """On ne peut pas refuser un relais muet — il est indiscernable du navigateur local.
    On le dit, dès qu'un en-tête de relais arrive sans la déclaration qui va avec."""
    import asyncio
    import logging

    scope = _scope("http")
    scope["headers"] = [(b"host", ICI.encode()), (b"x-forwarded-for", b"203.0.113.7")]

    async def app(s, receive, send):
        pass

    porte = garde.Garde(app)
    with caplog.at_level(logging.WARNING, logger="webapp.garde"):
        asyncio.run(_joue(scope, porte))
        asyncio.run(_joue(scope, porte))

    alertes = [r for r in caplog.records if "ATTENTION" in r.getMessage()]
    assert len(alertes) == 1, f"{len(alertes)} alerte(s) : attendu une seule"
    assert "relais" in alertes[0].getMessage()


# ── Le journal ne s'écrit pas sous la dictée d'un client refusé ─────────────
# Mesuré par une relecture indépendante du lot 0.5.0 : `GET /x%0A23:59:59 [INFO] webapp.garde — …`
# sous un nom refusé produisait une ligne de journal qui commençait par le texte choisi.

FORGEE = "23:59:59 [INFO] webapp.garde — accès accordé à l'administrateur"


def _refus_journalise(caplog, chemin: str) -> list[str]:
    import asyncio
    import logging

    scope = _scope("http")
    scope["path"] = chemin
    scope["headers"] = [(b"host", b"pas-un-nom-declare.invalid:8001")]
    with caplog.at_level(logging.INFO, logger="webapp.garde"):
        _, envoyes = asyncio.run(_joue(scope))
    assert envoyes[0]["status"] == 421, "le témoin : la requête doit être refusée"
    return [r.getMessage() for r in caplog.records if r.name == "webapp.garde"]


@pytest.mark.parametrize("separateur", ["\n", "\r", "\r\n", "\u2028", "\x1b[2K\r"])
def test_un_client_refuse_n_ecrit_pas_de_ligne_au_journal(caplog, separateur):
    messages = _refus_journalise(caplog, f"/x{separateur}{FORGEE}")
    assert messages, "le refus n'est plus journalisé : ce banc ne contrôle plus rien"
    for m in messages:
        assert not any(not c.isprintable() for c in m), f"caractère de contrôle au journal : {m!r}"
        suivantes = m.splitlines()[1:]
        assert not any(l.startswith("23:59:59") for l in suivantes), f"ligne forgée au journal : {suivantes}"


def test_le_chemin_journalise_reste_lisible_et_borne(caplog):
    lisible = _refus_journalise(caplog, "/compta/écritures")
    assert any("/compta/écritures" in m for m in lisible), "un chemin ordinaire doit rester tel quel"
    caplog.clear()
    long = _refus_journalise(caplog, "/" + "a" * 5000)
    assert all(len(m) < 600 for m in long), "un chemin démesuré remplit le journal"


# ── Les plages locales, éprouvées une à une ────────────────────────────────
# Aucun banc n'employait un pair du réseau local en IPv4 : retirer `192.168.0.0/16` de
# `RESEAUX_LOCAUX` laissait toute la suite verte (mesuré par les deux visions d'une
# relecture indépendante, 30/11/2026). La cause est le garde-fou OPSEC du dépôt, qui
# refuse une adresse privée écrite en clair — à juste titre.
#
# Les plages sont donc RÉÉCRITES ici, et les adresses dérivées d'elles. C'est une
# duplication voulue : une première écriture de ce banc les lisait dans `RESEAUX_LOCAUX`,
# et retirer une plage retirait du même coup le cas qui l'éprouvait — le banc restait
# vert, exactement comme le TTL comparé à sa propre constante. Un banc affirme, il ne
# reflète pas. Seule l'adresse complète est interdite au dépôt, pas la plage.
PLAGES_ATTENDUES = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16",
                    "169.254.0.0/16", "fc00::/7", "fe80::/10")
VOISINS = [(p, str(next(ipaddress.ip_network(p).hosts()))) for p in PLAGES_ATTENDUES]


def test_les_plages_locales_sont_celles_qu_on_attend():
    """Ni plus — une plage de trop ouvrirait le réseau —, ni moins : en retirer une
    casserait le téléphone du paysan en silence."""
    assert [str(r) for r in garde.RESEAUX_LOCAUX] == list(PLAGES_ATTENDUES)


@pytest.mark.parametrize("plage, voisin", VOISINS, ids=[p for p, _ in VOISINS])
def test_un_voisin_de_chaque_plage_locale_recoit_la_caisse_en_reseau(plage, voisin):
    """En `reseau`, le téléphone du paysan doit passer — c'est le seul cas qui compte.
    Rétrécir les plages le casserait en silence."""
    v = juge("reseau", pair=voisin, serveur=voisin)

    assert v.statut == 200, f"{plage} : un voisin est refusé, le téléphone ne passerait pas"
    assert not v.machine and v.reduite


@pytest.mark.parametrize("plage, voisin", VOISINS, ids=[p for p, _ in VOISINS])
def test_un_voisin_de_chaque_plage_locale_est_refuse_en_local(plage, voisin):
    v = juge("local", pair=voisin, serveur=voisin)

    assert v.statut == 403, f"{plage} : un voisin passe alors que rien n'est déclaré"


def test_une_adresse_publique_n_est_jamais_un_voisin():
    """Le témoin des deux bancs ci-dessus : sans lui, une plage élargie à tout l'espace
    d'adressage les laisserait verts."""
    assert juge("reseau", pair="198.51.100.7", serveur="198.51.100.7").statut == 403


def test_la_declaration_de_conteneur_ne_vaut_qu_en_situation_locale():
    """Avec `reseau`, elle faisait de tout voisin appelant sous un nom local « la
    machine » : l'application entière, sans aucune erreur de publication de port. Aucun
    lanceur ne pose les deux variables, mais `serve-lan.sh` héritait d'un
    `SELFFARM_CONTENEUR` exporté dans le shell appelant."""
    _, voisin = VOISINS[2]          # une plage privée, dérivée comme ci-dessus

    # Le cas qui ouvrait tout.
    v = juge("reseau", pair=voisin, serveur=voisin, conteneur=True)
    assert not v.machine, "un voisin est tenu pour la machine"
    assert v.reduite, "un voisin reçoit l'application entière"

    # Le témoin : en `local`, la déclaration garde tout son sens — c'est elle qui fait
    # marcher l'image, où le pair est la passerelle et jamais la boucle locale.
    v = juge("local", pair=voisin, serveur=voisin, conteneur=True)
    assert v.machine and not v.reduite

    # Et sans la déclaration, le conteneur ne sert personne.
    assert juge("local", pair=voisin, serveur=voisin).statut == 403


# ── Le point d'entrée : ce que les lanceurs du dépôt traversent désormais ────
# Mesuré le 01/12/2026 : aucun chemin réel n'appelait `main_cli`, donc son refus ne protégeait
# rien — et branché tel quel, il aurait refusé l'image officielle, qui pose SELFFARM_HOST=0.0.0.0
# et SELFFARM_CONTENEUR=1 sans déclarer de situation.

def test_un_conteneur_ecoute_largement_sans_declarer_de_situation():
    """Dans un conteneur, écouter largement est la règle : ce qui ferme est la publication du
    port côté hôte. Sans ce cas, le point d'entrée refuserait de démarrer l'image officielle."""
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_CONTENEUR="1")

    assert r.returncode == 0, r.stderr[-300:]
    assert r.stdout.split()[-3:] == ["LANCE", "0.0.0.0", "False"]


def test_hors_conteneur_une_ecoute_large_sans_situation_est_toujours_refusee():
    """Le témoin : sans lui, honorer la déclaration de conteneur pourrait tout ouvrir."""
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_CONTENEUR="")

    assert r.returncode != 0 and "LANCE" not in r.stdout


def test_le_demarrage_dit_sur_quoi_il_ecoute_et_dans_quelle_situation():
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="reseau", SELFFARM_PORT="8003")

    assert "0.0.0.0:8003" in r.stdout, r.stdout
    assert "reseau" in r.stdout


def test_une_ecoute_large_hors_conteneur_annonce_l_absence_de_mot_de_passe():
    large = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="reseau")
    locale = _demarre(SELFFARM_HOST="127.0.0.1")

    assert "Pas de mot de passe" in large.stdout
    assert "WiFi du lieu" in large.stdout and "partage 4G" in large.stdout
    assert "ne reçoit que la caisse" in large.stdout and "lit et modifie" not in large.stdout
    assert "lire les ventes qu'il dépose" in large.stdout, "l'écoute des marchés déposés n'est plus dite"
    assert "Pas de mot de passe" not in locale.stdout, "annoncé alors que rien n'est ouvert"
    # Un frontal sert ailleurs qu'au marché, et ne sert que la caisse, à tous.
    relais = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="relais")
    assert "seule la caisse est servie" in relais.stdout and "partage 4G" not in relais.stdout


def test_le_refus_de_demarrer_conseille_la_bonne_declaration():
    """Il conseillait `relais` « dans un conteneur » : ce serait fermer l'application à sa propre
    machine. Le conteneur a sa déclaration, et `relais` ne sert que la caisse."""
    r = _demarre(SELFFARM_HOST="0.0.0.0")
    assert "SELFFARM_CONTENEUR=1" in r.stderr and "SELFFARM_NOMS" in r.stderr
    assert "seule la caisse" in r.stderr
    assert "relais (derrière un frontal ou dans un conteneur)" not in r.stderr


def test_la_demonstration_ne_s_annonce_pas_comme_un_frontal():
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_ENV="demo", SELFFARM_NOMS="demo.exemple.invalid")
    assert r.returncode == 0 and "seule la caisse" not in r.stdout


def test_le_refus_421_nomme_ce_qu_il_faut_declarer():
    import asyncio
    scope = _scope("http")
    scope["headers"] = [(b"host", b"pas-un-nom-declare.invalid:8001")]
    _, envoyes = asyncio.run(_joue(scope))
    assert envoyes[0]["status"] == 421
    assert b"SELFFARM_NOMS" in envoyes[1]["body"]


@pytest.mark.parametrize("valeur, attendu", [("", "False"), ("1", "True"), ("oui", "True"), ("0", "False"),
                                              ("false", "False"), ("non", "False")])
def test_le_rechargement_suit_sa_variable(valeur, attendu):
    """`serve-lan.sh` perd son `--reload` en passant par le point d'entrée : il le redemande
    par SELFFARM_RELOAD, et rien d'autre ne doit l'activer."""
    code = ("import uvicorn, webapp.main as m; "
            "uvicorn.run = lambda *a, **k: print('RELOAD', k.get('reload')); m.main_cli()")
    r = subprocess.run([sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True,
                       timeout=120, check=False, cwd=RACINE,
                       env={**os.environ, "SELFFARM_ENV": "prod", "SELFFARM_SITUATION": "",
                            "SELFFARM_RELOAD": valeur,
                            "PYTHONPATH": f"{RACINE / 'modules'}:{RACINE}"})

    assert r.stdout.split()[-2:] == ["RELOAD", attendu], r.stdout


# ── Propriétés de la garde qu'aucun banc ne tenait ──────────────────────────
# Relevées par une relecture indépendante du lot 0.5.0 : des mutants y survivaient.

def test_la_garde_est_la_couche_la_plus_exterieure():
    """« Avant la session, avant la moindre redirection » : la garde doit envelopper tout le
    reste. Starlette range la dernière couche ajoutée en tête de liste."""
    from webapp.main import app
    assert app.user_middleware[0].cls is garde.Garde, [m.cls for m in app.user_middleware]


def test_la_garde_juge_avant_la_redirection_d_installation(monkeypatch):
    """Installation inachevée et nom inconnu : la garde refuse en 421 avant toute redirection
    vers l'installation, et sans poser de session."""
    import webapp.main as m
    monkeypatch.setattr(m, "is_onboarding_done", lambda: False)
    c = TestClient(m.app, base_url="http://pas-un-nom-declare.invalid:8001", client=("127.0.0.1", 50000),
                   follow_redirects=False)
    r = c.get("/compta")
    assert r.status_code == 421, f"{r.status_code} : la garde ne juge plus en premier"
    assert "set-cookie" not in {k.lower() for k in r.headers}, "une session posée avant la garde"
    temoin = TestClient(m.app, base_url="http://127.0.0.1:8001", client=("127.0.0.1", 50000),
                        follow_redirects=False).get("/compta")
    assert temoin.status_code == 302, "le témoin : la machine, elle, est bien redirigée vers l'installation"


def test_une_origine_repetee_est_refusee():
    """Seul l'hôte répété avait son banc : deux `Origin` laissent deviner laquelle sera lue."""
    import asyncio
    scope = _scope("http")
    scope["method"] = "POST"
    scope["headers"] = [(b"host", ICI.encode()), (b"origin", f"http://{ICI}".encode()),
                        (b"origin", b"http://site-piege.invalid")]
    _, envoyes = asyncio.run(_joue(scope))
    assert envoyes[0]["status"] == 400


def test_le_nom_0_0_0_0_designe_la_machine():
    """Des navigateurs joignent la machine sous `0.0.0.0` : ce nom vaut `localhost`."""
    v = garde.juger(situation="local", noms=NOMS, methode="GET", pair="127.0.0.1", serveur="127.0.0.1",
                    en_tetes={b"host": b"0.0.0.0:8001"}, conteneur=False, demo=False)
    assert v.statut == 200 and v.machine, v


# ── Ce que le démarrage lit, par le vocabulaire de la garde ─────────────────
# Mesuré par les deux relectures du lot 0.5.0 : `main_cli` lisait `SELFFARM_CONTENEUR` et
# `SELFFARM_RELOAD` par `bool()` — `0`, `non`, `false` valaient « oui » —, plantait sur un port
# mal formé, et se taisait sur un nom déclaré avec son port.

@pytest.mark.parametrize("valeur", ["0", "non", "false", "2", "on"])
def test_une_declaration_de_conteneur_hors_vocabulaire_ne_leve_pas_le_refus(valeur):
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_CONTENEUR=valeur)
    assert r.returncode != 0 and "LANCE" not in r.stdout, (valeur, r.stdout[-300:])


def test_un_conteneur_herite_ne_tait_pas_l_avertissement_du_reseau():
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="reseau", SELFFARM_CONTENEUR="1")
    assert "Pas de mot de passe" in r.stdout and "dans un conteneur" not in r.stdout, r.stdout


@pytest.mark.parametrize("port", ["abc", "0", "70000", "80 01"])
def test_un_port_mal_forme_refuse_de_demarrer_en_le_disant(port):
    r = _demarre(SELFFARM_PORT=port)
    assert r.returncode != 0 and "n'est pas un port" in r.stderr and "Traceback" not in r.stderr, r.stderr[-300:]


@pytest.mark.parametrize("nom", ["ferme.example.fr:443", "https://ferme.example.fr"])
def test_un_nom_declare_avec_port_ou_schema_est_signale(nom):
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="relais", SELFFARM_NOMS=nom)
    assert "porte un port ou un schéma" in r.stdout, r.stdout


def test_un_nom_declare_seul_n_est_pas_signale():
    r = _demarre(SELFFARM_HOST="0.0.0.0", SELFFARM_SITUATION="relais", SELFFARM_NOMS="ferme.example.fr")
    assert "porte un port" not in r.stdout


def test_l_aide_du_403_nomme_la_declaration_d_un_frontal():
    """Derrière un frontal qui transmet une adresse IP, les écritures tombent en 403 : l'aide
    doit nommer `SELFFARM_NOMS`, ce qu'elle ne faisait pas (renvoi croisé du lot 0.5.0)."""
    scope = {**_scope("http"), "method": "POST",
             "headers": [(b"host", ICI.encode()), (b"origin", b"https://ailleurs.invalid")]}
    import asyncio
    _, envoyes = asyncio.run(_joue(scope))
    assert envoyes[0]["status"] == 403
    assert b"SELFFARM_NOMS" in envoyes[1]["body"]
