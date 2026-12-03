"""Ce que l'instance de démonstration publique ne sert pas : l'appairage et le coffre, ce
qui décrit le réseau du serveur, et la description de ses routes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

import pytest
import selffarm_env

RACINE = Path(__file__).resolve().parents[2]

FERMEES = [
    ("GET", "/api/pos/hotspot-status"), ("GET", "/api/pos/qr-code"), ("GET", "/api/pos/qr-code?url=http://x.invalid"),
    ("GET", "/pos/coffre/appairer"), ("GET", "/pos/coffre/appareils"), ("POST", "/api/pos/pair"),
    ("GET", "/api/pos/backup/manifest"), ("GET", "/api/pos/backup/download"),
    ("GET", "/api/pos/pair/cle"), ("POST", "/api/pos/pair/recue"), ("POST", "/api/pos/marche"),
    ("POST", "/pos/coffre/appairer"), ("POST", "/pos/coffre/appareils/x/confirmer"), ("POST", "/pos/coffre/appareils/x/revoquer"),
]


@pytest.mark.parametrize("methode, chemin", FERMEES)
def test_en_demonstration_la_route_n_existe_pas(client, monkeypatch, methode, chemin):
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    r = client.request(methode, chemin, json={"token": "x"} if methode == "POST" else None)
    assert r.status_code == 404, r.text[:120]
    assert "192.168." not in r.text and "pair=" not in r.text


@pytest.mark.parametrize("methode, chemin", [f for f in FERMEES if f[0] == "GET" and "backup" not in f[1] and "pair/" not in f[1]])
def test_hors_demonstration_la_route_repond(client, methode, chemin):
    """Le témoin : sans lui, un 404 venu d'ailleurs ferait passer le test précédent."""
    attendu = (200, 404) if chemin.endswith("qr-code") else (200,)      # sans adresse du réseau, pas de QR par défaut
    assert client.request(methode, chemin).status_code in attendu


def test_en_demonstration_un_jeton_valide_n_ouvre_rien(client, monkeypatch):
    from self_pos.devices import frapper_jeton
    jeton, _ = frapper_jeton()
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    r = client.post("/api/pos/pair", json={"jeton": jeton, "secret": "s" * 43})
    assert r.status_code == 404 and "appareil" not in r.text


def _sonde(mode: str) -> list[str]:
    # La démonstration est derrière un frontal : on l'appelle sous son nom déclaré. Ailleurs,
    # le client est le navigateur de la machine.
    appel = ("base_url='http://demo.exemple.invalid'" if mode == "demo"
             else "base_url='http://127.0.0.1:8001', client=('127.0.0.1', 50000)")
    code = (f"import webapp.main as m; from fastapi.testclient import TestClient; c = TestClient(m.app, {appel}); "
            "print(*[c.get(p).status_code for p in ('/docs', '/redoc', '/openapi.json')])")
    env = {**os.environ, "SELFFARM_ENV": mode, "SELFFARM_NOMS": "demo.exemple.invalid",
           "PYTHONPATH": f"{RACINE / 'modules'}:{RACINE}"}
    r = subprocess.run([sys.executable, "-W", "ignore", "-c", code], capture_output=True, text=True,
                       env=env, cwd=RACINE, timeout=120, check=True)
    return r.stdout.split()[-3:]


def test_la_description_des_routes_n_est_pas_servie_en_demonstration():
    assert _sonde("demo") == ["404", "404", "404"]
    assert _sonde("prod")[0] == "200" and _sonde("prod")[2] == "200"      # le témoin


# ── Ce que la démonstration laisse écrire ───────────────────────────────────
# Mesuré par une relecture indépendante du lot 0.5.0 : `GET /invoice/generer-demo`
# créait une écriture comptable VERROUILLÉE par appel anonyme, sans déduplication
# possible — une boucle remplissait la base de pièces qu'on ne peut plus retirer.

FACTURE_DEMO = {
    "client_nom": "Client",
    "regime": "reel",
    "ligne_0_nom": "Miel",
    "ligne_0_qte": "1",
    "ligne_0_pu_ht": "10",
    "ligne_0_tva_pct": "5.5",
}


def test_en_demonstration_le_plafond_arrete_les_ecritures(client, monkeypatch):
    """Au-delà du plafond, la facture est encore servie : c'est l'écriture qui s'arrête."""
    import webapp.routes.invoice as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 0)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["X-Selfagribook-Ecriture-Created"] == "false"
    assert r.headers["X-Selfagribook-Ecriture-Id"] == ""


def test_hors_demonstration_le_plafond_ne_s_applique_pas(client, monkeypatch):
    """Le témoin : sur la machine de l'exploitant, aucune borne de démonstration."""
    import webapp.routes.invoice as inv

    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 0)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.status_code == 200
    assert r.headers["X-Selfagribook-Ecriture-Created"] == "true"


def test_en_demonstration_sous_le_plafond_l_ecriture_est_faite(client, monkeypatch):
    """Sans ce témoin, le plafond pourrait tout refuser et les deux autres passeraient."""
    import webapp.routes.invoice as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 10**9)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.headers["X-Selfagribook-Ecriture-Created"] == "true"


def test_un_compte_non_mesurable_n_autorise_pas_l_ecriture(client, monkeypatch):
    """Un contrôle qui n'a pas eu lieu ne vaut pas une autorisation — la leçon du mode
    `--message` de l'audit OPSEC, appliquée ici."""
    from self_agri_book import storage

    import webapp.routes.invoice as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 10**9)
    def tombe():
        raise RuntimeError("base illisible")
    monkeypatch.setattr(storage, "stats_globales", tombe)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.status_code == 200
    assert r.headers["X-Selfagribook-Ecriture-Created"] == "false"


# ── Confirmer et révoquer, essayés sur un appareil qui existe ───────────────
# Relevé par une relecture indépendante du lot 0.5.0 : le banc ci-dessus essaie l'appareil « x »,
# qui n'existe pas — ces deux routes rendent alors 404 « appareil inconnu » avec ou sans la
# fermeture de la démonstration. Rouvertes, elles restaient vertes.

@pytest.mark.parametrize("geste", ["confirmer", "revoquer"])
def test_en_demonstration_un_vrai_appareil_ne_se_confirme_ni_ne_se_revoque(client, monkeypatch, geste):
    from self_pos import devices
    appareil = devices.inscrire_appareil("secret-d-un-appareil-de-demonstration-0001", "Téléphone", b"\0" * 32)
    try:
        monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
        r = client.post(f"/pos/coffre/appareils/{appareil}/{geste}", follow_redirects=False)
        assert r.status_code == 404
        fiche = devices.load_devices().get(appareil)
        assert fiche is not None and not fiche.get("confirme"), "la démonstration a touché au registre"

        monkeypatch.setattr(selffarm_env, "est_demo", lambda: False)
        temoin = client.post(f"/pos/coffre/appareils/{appareil}/{geste}", follow_redirects=False)
        assert temoin.status_code == 303, "le témoin : hors démonstration, le geste aboutit"
    finally:
        devices.revoquer_appareil(appareil)
