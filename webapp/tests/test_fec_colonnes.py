"""Le fichier des écritures comptables : 18 colonnes par ligne, quoi qu'on ait saisi."""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from self_agri_book import storage

FORGE = "6011\t\t\t\t\t\t\t999999,00\nVEN\tVentes\tE999999\t20260101\t701"


def _ecrit(**champs):
    base = {"date_operation": date(2026, 11, 2), "journal": "OD", "numero_piece": "P-fec",
            "libelle": "ligne", "compte_debit": "411", "compte_credit": "701",
            "montant_ttc": Decimal(10), "source_module": "test_fec", "source_id": repr(sorted(champs.items()))}
    base.update(champs)
    return storage.save_ecriture(**base)


@pytest.mark.parametrize("champ, valeur", [
    ("compte_debit", FORGE), ("compte_credit", "701\n"), ("compte_debit", "41 1"), ("compte_debit", ""),
    ("compte_credit", "7" * 21), ("journal", "VEN\tX"), ("numero_piece", "P\r\nVEN"), ("numero_piece", "P\tX"),
])
def test_un_code_qui_n_en_est_pas_un_n_est_pas_enregistre(champ, valeur):
    with pytest.raises(ValueError):
        _ecrit(**{champ: valeur})


def test_un_compte_a_la_borne_est_enregistre():
    _ecrit(compte_debit="4" * 20, source_id="borne")


def test_la_saisie_libre_ne_forge_pas_de_ligne(client):
    avant = len(storage.list_ecritures())
    r = client.post("/compta/saisie/libre", follow_redirects=False, data={
        "date_operation": "2026-11-02", "libelle": "saisie", "montant_ht": "10", "taux_tva": "0",
        "compte_debit": FORGE, "compte_credit": "701"})
    assert r.status_code < 500
    assert len(storage.list_ecritures()) == avant


def test_une_ecriture_ancienne_ne_casse_pas_les_colonnes():
    """Une ligne entrée avant le contrôle (ou par une restauration) : l'export la nettoie."""
    _ecrit(libelle="propre", source_id="ancienne")
    with sqlite3.connect(storage._db_path()) as k:
        cible = k.execute("SELECT MAX(id) FROM ecritures_comptables WHERE locked = 0").fetchone()[0]
        k.execute("UPDATE ecritures_comptables SET libelle = ?, compte_debit = ?, numero_piece = ? WHERE id = ?",
                  ("li\rbel le", FORGE, "P\r\nX", cible))
    _, contenu = storage.export_fec()
    lignes = contenu.split("\n")
    assert {len(l.split("\t")) for l in lignes if l} == {18}
    assert "\r" not in contenu and " " not in contenu
    assert not any(l.startswith("VEN\tVentes\tE999999") for l in lignes)


@pytest.mark.parametrize("siren", ['123"; filename="autre.exe', "€", "12345678\r\nX: y", "12345678", ""])
def test_un_siren_qui_n_en_est_pas_un_ne_part_pas_dans_le_nom_du_fichier(client, siren):
    r = client.get("/compta/export-fec", params={"siren": siren})
    assert r.status_code == 200
    assert r.headers["content-disposition"].startswith('attachment; filename="000000000FEC')


def test_un_siren_de_neuf_chiffres_est_garde(client):
    r = client.get("/compta/export-fec", params={"siren": "111222333"})
    assert r.headers["content-disposition"].startswith('attachment; filename="111222333FEC')


@pytest.mark.parametrize("valeur", ["４１１", "41é", "411\x0b", "411\x85", "41_1", "41-1"])
def test_un_code_est_fait_de_lettres_et_chiffres_ascii(valeur):
    with pytest.raises(ValueError):
        _ecrit(compte_debit=valeur)


@pytest.mark.parametrize("caractere", ["\x00", "\x0b", "\x0c", "\x1c", "\x1d", "\x1e", "\x1f", "\x7f", "\x85", "\u2028", "\u2029"])
def test_l_export_retire_chaque_caractere_qui_coupe_une_ligne(caractere):
    _ecrit(libelle="propre", source_id="controle" + repr(caractere))
    with sqlite3.connect(storage._db_path()) as k:
        cible = k.execute("SELECT MAX(id) FROM ecritures_comptables WHERE locked = 0").fetchone()[0]
        k.execute("UPDATE ecritures_comptables SET libelle = ? WHERE id = ?", (f"a{caractere}b", cible))
    assert caractere not in storage.export_fec()[1]


@pytest.mark.parametrize("siren", ['123456789"; filename="autre.exe', "１２３４５６７８９", "123456789\n", "1234567890"])
def test_un_siren_est_exactement_neuf_chiffres_ascii(siren):
    assert storage.export_fec(siren=siren)[0].startswith("000000000FEC")
