"""Deux avoirs envoyés ensemble ne dépassent plus ce qui reste de la facture, et un document
dont l'écriture échoue n'est pas remis.

Mesuré par les deux relectures du lot 0.5.0 et leur renvoi croisé : le contrôle du reste était
lu avant le rendu du PDF, qui rend la main. Deux avoirs envoyés ensemble passaient tous deux —
2 400 € d'avoirs verrouillés sur une facture de 1 200 €, 9 600 € à huit envois —, et le renvoi
croisé a mesuré que deux avoirs passaient **même l'un après l'autre** sur l'état d'avant : le
contrôle de ce lot ne fermait donc rien. Le même `await` laissait un import prendre le verrou,
et l'écriture de la facture échouait en silence : le document sortait numéroté, en PDF,
archivé, absent des livres — 4 sur 5 mesuré.
"""

from __future__ import annotations

import sqlite3
import threading

from fastapi.testclient import TestClient
from self_agri_book import storage

from webapp.main import app
from webapp.routes import invoice
from webapp.tests.conftest import NAVIGATEUR_DE_LA_MACHINE

LIGNE = {
    "client_nom": "Coopérative du Plateau",
    "regime": "reel",
    "ligne_0_nom": "Tisane de mélisse",
    "ligne_0_qte": "10",
    "ligne_0_pu_ht": "4.00",
    "ligne_0_tva_pct": "5.5",
    "ligne_0_nature": "vegetal",
}


def _numero(reponse) -> str:
    return reponse.headers["content-disposition"].split('filename="')[1].split("_")[0]


def test_deux_avoirs_envoyes_ensemble_ne_passent_pas_tous_les_deux(client):
    """Exactement un des deux doit être émis : l'autre dépasse ce qui reste."""
    facture = _numero(client.post("/invoice/creer", data=LIGNE))
    avant = storage.facture_emise(facture)["avoirs_ttc"]

    reponses: list[int] = []
    verrou = threading.Lock()
    depart = threading.Barrier(2)

    def envoyer():
        c = TestClient(app, **NAVIGATEUR_DE_LA_MACHINE)
        depart.wait(timeout=20)
        r = c.post("/invoice/creer",
                   data={**LIGNE, "avoir": "1", "facture_initiale": facture})
        with verrou:
            reponses.append(r.status_code)

    fils = [threading.Thread(target=envoyer) for _ in range(2)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(timeout=60)

    assert sorted(reponses) == [200, 409] or sorted(reponses) == [200, 422], reponses
    apres = storage.facture_emise(facture)
    assert apres["avoirs_ttc"] - avant == apres["ttc"], (
        f"{apres['avoirs_ttc'] - avant} € d'avoirs écrits pour une facture de {apres['ttc']} €")


def test_un_document_dont_l_ecriture_echoue_n_est_pas_remis(client, monkeypatch):
    """Le PDF sortait numéroté et archivé, sans écriture : le hook avalait l'exception."""
    monkeypatch.setattr(invoice, "_hook_compta_vente", lambda *a, **k: (None, False))
    r = client.post("/invoice/creer", data=LIGNE)
    assert r.status_code == 503, r.status_code
    assert "pas remis" in r.text or "rien n'est émis" in r.text, r.text[:300]


def test_le_pdf_n_est_archive_qu_apres_l_ecriture(client, monkeypatch, tmp_path):
    """Archivé avant, un PDF restait sur le disque pour un document jamais écrit."""
    archive = tmp_path / "factures"
    monkeypatch.setattr("self_backup.factures_dir", lambda: archive)

    def refuse(**kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(invoice, "compta_save_ecriture", refuse)
    r = client.post("/invoice/creer", data=LIGNE)
    assert r.status_code == 503, r.status_code
    assert not archive.exists() or not list(archive.glob("*.pdf")), list(archive.glob("*.pdf"))


def test_en_demonstration_le_document_reste_rendu_sans_ecriture(client, monkeypatch):
    """Au-delà du plafond, la démonstration montre encore ses factures : propriété voulue."""
    monkeypatch.setattr(invoice.selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(invoice, "_hook_compta_vente", lambda *a, **k: (None, False))
    r = client.post("/invoice/creer", data=LIGNE)
    assert r.status_code == 200, r.status_code
    assert r.headers["content-type"] == "application/pdf"
