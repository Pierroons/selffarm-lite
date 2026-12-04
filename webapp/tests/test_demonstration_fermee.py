"""Ce que l'instance de démonstration publique ne sert pas : l'appairage et le coffre, ce
qui décrit le réseau du serveur, et la description de ses routes."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from urllib.parse import unquote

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
    from self_agri_book import storage as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 0)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["X-Selfagribook-Ecriture-Created"] == "false"
    assert r.headers["X-Selfagribook-Ecriture-Id"] == ""


def test_hors_demonstration_le_plafond_ne_s_applique_pas(client, monkeypatch):
    """Le témoin : sur la machine de l'exploitant, aucune borne de démonstration."""
    from self_agri_book import storage as inv

    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 0)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.status_code == 200
    assert r.headers["X-Selfagribook-Ecriture-Created"] == "true"


def test_en_demonstration_sous_le_plafond_l_ecriture_est_faite(client, monkeypatch):
    """Sans ce témoin, le plafond pourrait tout refuser et les deux autres passeraient."""
    from self_agri_book import storage as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 10**9)
    r = client.post("/invoice/creer", data=FACTURE_DEMO)

    assert r.headers["X-Selfagribook-Ecriture-Created"] == "true"


def test_un_compte_non_mesurable_n_autorise_pas_l_ecriture(client, monkeypatch):
    """Un contrôle qui n'a pas eu lieu ne vaut pas une autorisation — la leçon du mode
    `--message` de l'audit OPSEC, appliquée ici."""
    from self_agri_book import storage
    from self_agri_book import storage as inv

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(inv, "ECRITURES_DEMO_MAX", 10**9)
    def tombe():
        raise RuntimeError("base illisible")
    monkeypatch.setattr(storage, "_nb_ecritures", tombe)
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


# ── Le plafond tient sur toutes les routes qui écrivent ─────────────────────
# Mesuré par les deux relectures du lot 0.5.0 : posé sur le seul chemin de la facture, il
# laissait écrire la vente rapide, l'achat, le relevé importé et la saisie libre (+10 écritures
# pour 10 requêtes au-delà du plafond). La saisie le dit sur son formulaire, les autres en 429.

AUJOURD_HUI = __import__("datetime").date.today().isoformat()
ECRIVANTES = [
    ("/compta/generer-vente", {}),
    ("/compta/generer-achat", {}),
    ("/compta/importer-releve", {}),
    ("/compta/saisie/vente", {"date_operation": AUJOURD_HUI, "libelle": "saisie", "montant_ht": "10",
                              "taux_tva": "20"}),
]


@pytest.mark.parametrize("chemin, donnees", ECRIVANTES, ids=[c for c, _ in ECRIVANTES])
def test_au_dela_du_plafond_aucune_route_n_ecrit(client, monkeypatch, chemin, donnees):
    from self_agri_book import storage
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    client.post("/compta/generer-vente")            # au moins une vente à rejouer
    monkeypatch.setattr(storage, "ECRITURES_DEMO_MAX", 0)
    avant = len(storage.list_ecritures())

    r = client.post(chemin, data=donnees, follow_redirects=False)

    assert len(storage.list_ecritures()) == avant, f"{chemin} écrit au-delà du plafond"
    dit = r.text + unquote(r.headers.get("location", ""))
    assert r.status_code in (303, 429) and "plafond de 0 écritures" in dit, (chemin, r.status_code, dit[:200])


def test_le_plafond_est_de_300_ecritures(tmp_path, monkeypatch):
    """La borne jouée à son seuil, sa valeur écrite ici : la 300e écriture passe, la 301e non."""
    from datetime import date
    from decimal import Decimal

    from self_agri_book import storage
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "plafond.db"))
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)

    def ecrire(i):
        return storage.save_ecriture(date_operation=date.today(), journal="OD", numero_piece=f"P{i}",
                                     libelle="essai", compte_debit="512", compte_credit="701",
                                     montant_ttc=Decimal("1.00"), source_module="essai", source_id=f"s{i}")

    for i in range(300):
        ecrire(i)
    assert storage._nb_ecritures() == 300
    with pytest.raises(storage.PlafondDemonstration):
        ecrire(300)
    assert storage._nb_ecritures() == 300


# ── Un rendu de PDF ne tient plus les autres visiteurs ──────────────────────
# Mesuré par la relecture du lot 0.5.0 : 30 requêtes à la démonstration, rendues dans la boucle
# du serveur, tenaient le `/healthz` d'un autre visiteur à 2,8 s en médiane.

def test_un_rendu_lent_ne_retient_pas_les_autres_requetes(monkeypatch):
    import asyncio
    import time

    import httpx

    import webapp.facture_pdf as fp
    from webapp.main import app

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(fp, "facture_pdf", lambda data: (time.sleep(1.0), b"%PDF-lent")[1])

    async def scenario():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8001") as c:
            rendu = asyncio.create_task(c.get("/invoice/generer-demo"))
            await asyncio.sleep(0.1)
            debut = time.monotonic()
            sante = await c.get("/healthz")
            attente = time.monotonic() - debut
            r = await rendu
        return sante.status_code, attente, r.status_code

    code, attente, code_rendu = asyncio.run(scenario())
    assert (code, code_rendu) == (200, 200)
    assert attente < 0.5, f"/healthz a attendu {attente:.2f} s derrière un rendu de PDF"


def test_pas_plus_de_deux_rendus_de_pdf_a_la_fois(monkeypatch):
    import asyncio
    import threading
    import time

    import httpx

    import webapp.facture_pdf as fp
    from webapp.main import app

    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    en_cours, pic, verrou = [0], [0], threading.Lock()

    def rendu(data):
        with verrou:
            en_cours[0] += 1
            pic[0] = max(pic[0], en_cours[0])
        time.sleep(0.2)
        with verrou:
            en_cours[0] -= 1
        return b"%PDF-essai"

    monkeypatch.setattr(fp, "facture_pdf", rendu)

    async def rafale():
        transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
        async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1:8001") as c:
            return await asyncio.gather(*(c.get("/invoice/generer-demo") for _ in range(6)))

    reponses = asyncio.run(rafale())
    assert [r.status_code for r in reponses] == [200] * 6
    assert pic[0] == fp.RENDUS_SIMULTANES == 2, f"{pic[0]} rendus simultanés"


def test_au_dela_du_plafond_la_caisse_n_ecrit_pas(client, monkeypatch):
    """Les deux routes que le renvoi croisé a ajoutées : la clôture d'une session de caisse et
    l'import d'un marché écrivent leur vente agrégée, et passaient le plafond."""
    import json

    from self_agri_book import storage
    from self_pos import storage as pos
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)
    session = pos.create_session(AUJOURD_HUI, "Marché plafonné")
    pos.save_vente(session_id=session["id"], lignes=[], total_ttc=5.0, mode_paiement="especes")
    monkeypatch.setattr(storage, "ECRITURES_DEMO_MAX", 0)
    avant = len(storage.list_ecritures())

    cloture = client.post(f"/pos/sessions/{session['id']}/cloturer", follow_redirects=False)
    marche = {"format": "selffarm-pos-marche",
              "session": {"date_marche": AUJOURD_HUI, "lieu": "Marché importé plafonné"},
              "ventes": [{"lignes": [], "total_ttc": 3.0, "mode_paiement": "especes"}]}
    importe = client.post("/pos/import-marche", files={"file": ("m.json", json.dumps(marche).encode())},
                          follow_redirects=False)

    assert len(storage.list_ecritures()) == avant
    assert (cloture.status_code, importe.status_code) == (429, 429), (cloture.text[:120], importe.text[:120])
    assert pos.get_session(session["id"])["statut"] == "ouverte"
    assert not [s for s in pos.list_sessions() if s["lieu"] == "Marché importé plafonné"], \
        "l'import refusé a laissé sa session"
