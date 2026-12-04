"""L'avoir émis : un document qui dit ce qu'il annule, et une écriture retournée.

Un avoir n'est « assimilé à une facture » (CGI art. 289, I-5) que s'il fait référence
à la facture initiale de façon spécifique et non équivoque. Ces bancs tiennent les deux
bouts : le document le porte, et l'application refuse de l'émettre sans.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from decimal import Decimal

import pytest
from self_agri_book.storage import find_ecriture_by_source

from webapp.facture_pdf import facture_html
from webapp.routes.invoice import _generer_facture_data

LIGNE = {
    "client_nom": "Coopérative du Plateau",
    "regime": "reel",
    "ligne_0_nom": "Tisane de mélisse",
    "ligne_0_qte": "10",
    "ligne_0_pu_ht": "4.00",
    "ligne_0_tva_pct": "5.5",
    "ligne_0_nature": "vegetal",
}


def creer(client, **extra):
    return client.post("/invoice/creer", data={**LIGNE, **extra})


def _numero(reponse) -> str:
    return reponse.headers["content-disposition"].split('filename="')[1].split("_")[0]


def avoir_sur_une_facture(client, **extra):
    """Une facture émise ici, puis un avoir sur elle : (réponse de l'avoir, numéro de la facture)."""
    facture = _numero(creer(client))
    return creer(client, avoir="1", facture_initiale=facture, **extra), facture


# ---------------- la référence, condition de l'émission ----------------

def test_un_avoir_sans_la_facture_rectifiee_est_refuse(client):
    """Le refus est à l'émission : un avoir sans référence ne doit pas exister,
    pas même en brouillon — il consommerait un numéro de la série."""
    r = creer(client, avoir="1")

    assert r.status_code == 422
    assert "289" in r.text


def test_un_avoir_sans_la_facture_rectifiee_ne_consomme_pas_de_numero(client):
    avant = client.get("/invoice/nouvelle?avoir=1").text
    creer(client, avoir="1")
    apres = client.get("/invoice/nouvelle?avoir=1").text

    numero = lambda page: page.split('name="numero" value="')[1].split('"')[0]
    assert numero(avant) == numero(apres)


def test_une_reference_faite_de_blancs_ne_compte_pas(client):
    assert creer(client, avoir="1", facture_initiale="   ").status_code == 422


# ---------------- le document ----------------

def test_lavoir_est_emis_dans_sa_propre_serie(client):
    r = avoir_sur_une_facture(client)[0]

    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert r.headers["X-Selfinvoice-Type"] == "381"
    assert r.headers["content-disposition"].split('filename="')[1].startswith("AV-")


def test_une_facture_reste_une_facture(client):
    r = creer(client)

    assert r.headers["X-Selfinvoice-Type"] == "380"
    assert r.headers["content-disposition"].split('filename="')[1].startswith("F-")


def test_le_document_porte_le_mot_avoir_et_la_facture_rectifiee():
    donnees = _generer_facture_data("reel")
    donnees["facture"] |= {
        "est_avoir": True,
        "facture_initiale": "F-2026-0042",
        "date_initiale_fr": "03/09/2026",
    }
    html = facture_html(donnees)

    assert ">AVOIR<" in html
    assert "Avoir sur la facture F-2026-0042" in html
    assert "du 03/09/2026" in html
    assert "n'est pas à payer" in html


def test_une_facture_ne_porte_rien_de_lavoir():
    html = facture_html(_generer_facture_data("reel"))

    assert ">FACTURE<" in html
    assert "AVOIR" not in html
    assert "Mode de paiement" in html
    assert "Pénalités de retard" in html


def test_le_formulaire_davoir_exige_la_reference(client):
    page = client.get("/invoice/nouvelle?avoir=1").text

    assert 'name="facture_initiale"' in page
    assert "required" in page.split('name="facture_initiale"')[1].split(">")[0]
    assert 'name="avoir" value="1"' in page


def test_le_formulaire_de_facture_ne_demande_pas_de_reference(client):
    page = client.get("/invoice/nouvelle").text

    assert 'name="facture_initiale"' not in page
    assert 'name="avoir" value="1"' not in page


# ---------------- l'écriture ----------------

def _ecriture(numero: str, compte: str) -> dict | None:
    return find_ecriture_by_source("self_invoice", f"{numero}#{compte}")


def test_lecriture_dun_avoir_est_celle_de_la_vente_retournee(client):
    r = avoir_sur_une_facture(client)[0]
    e = _ecriture(_numero(r), "7011")

    assert e is not None
    assert e["compte_debit"] == "7011"
    assert e["compte_credit"] == "411"
    assert Decimal(str(e["montant_ht"])) == Decimal("40.00")
    assert Decimal(str(e["montant_ttc"])) > 0
    assert "Avoir" in e["libelle"]
    assert "sur facture F-" in e["libelle"]


def test_lecriture_dune_vente_garde_son_sens(client):
    r = creer(client)
    e = _ecriture(_numero(r), "7011")

    assert e is not None
    assert e["compte_debit"] == "411"
    assert e["compte_credit"] == "7011"
    assert "Vente" in e["libelle"]


# ---------------- la facture rectifiée, confrontée à la comptabilité ----------------
# Mesuré par les deux relectures du lot 0.5.0 : un avoir de 4 220 € sur une facture de 42,20 €,
# un avoir sur une facture inconnue ou sur un autre avoir partaient, numérotés et verrouillés.

def _numero_suivant(client) -> str:
    page = client.get("/invoice/nouvelle?avoir=1").text
    return page.split('name="numero" value="')[1].split('"')[0]


def test_un_avoir_sur_une_facture_inconnue_est_refuse_sans_consommer_de_numero(client):
    avant = _numero_suivant(client)
    r = creer(client, avoir="1", facture_initiale="F-2099-9999")
    assert r.status_code == 422 and "n'est pas une facture émise" in r.text
    assert _numero_suivant(client) == avant


def test_un_avoir_sur_un_avoir_est_refuse(client):
    premier, _ = avoir_sur_une_facture(client)
    r = creer(client, avoir="1", facture_initiale=_numero(premier))
    assert r.status_code == 422 and "n'est pas une facture émise" in r.text


def test_un_avoir_ne_depasse_pas_ce_qui_reste_de_la_facture(client):
    """La facture fait 42,20 € TTC (10 × 4 € HT, TVA 5,5 %). Deux avoirs de 21,10 € la soldent ;
    un troisième, même d'un centime, la dépasse."""
    facture = _numero(creer(client))
    moitie = {"ligne_0_qte": "5"}
    assert creer(client, avoir="1", facture_initiale=facture, **moitie).status_code == 200
    assert creer(client, avoir="1", facture_initiale=facture, **moitie).status_code == 200
    r = creer(client, avoir="1", facture_initiale=facture, ligne_0_qte="1", ligne_0_pu_ht="0.01")
    assert r.status_code == 422 and "dépasse ce qui reste" in r.text


def test_un_avoir_plus_grand_que_sa_facture_est_refuse(client):
    facture = _numero(creer(client))
    r = creer(client, avoir="1", facture_initiale=facture, ligne_0_qte="1000")
    assert r.status_code == 422 and "dépasse ce qui reste" in r.text


@pytest.mark.parametrize("valeur", ["2", "vrai", "yes", "y"])
def test_une_valeur_d_avoir_inconnue_est_refusee_au_lieu_d_emettre_une_facture(client, valeur):
    r = creer(client, avoir=valeur, facture_initiale="F-2026-0001")
    assert r.status_code == 422 and "inconnue" in r.text


# ---------------- ce que le PDF imprime ----------------

def _texte(reponse) -> str:
    import io

    import pdfplumber
    with pdfplumber.open(io.BytesIO(reponse.content)) as pdf:
        return "\n".join(page.extract_text() or "" for page in pdf.pages)


def test_l_avoir_reprend_la_date_de_sa_facture_et_n_a_ni_echeance_ni_iban(client):
    r, facture = avoir_sur_une_facture(client)
    texte = _texte(r)
    assert f"Avoir sur la facture {facture} du {date.today().strftime('%d/%m/%Y')}" in texte
    assert "Échéance" not in texte and "IBAN" not in texte
    # Mutant survivant des deux relectures du lot 0.5.0 : rien ne tenait ce que l'avoir ne porte plus.
    assert "Pénalités de retard" not in texte and "Mode de paiement" not in texte


def test_une_vraie_facture_n_imprime_ni_iban_fictif_ni_promesse_factur_x(client):
    texte = _texte(creer(client))
    assert "IBAN" not in texte and "fictif" not in texte
    assert "Factur-X" not in texte and "EN 16931" not in texte


def test_un_compteur_indisponible_n_emet_rien_au_lieu_de_tirer_un_numero(client, monkeypatch):
    from self_agri_book import storage

    def indisponible(*_a, **_k):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(storage, "next_numero_facture", indisponible)
    r = creer(client)
    assert r.status_code == 503 and "aucun numéro n'est consommé" in r.text


def test_l_ecriture_porte_le_code_de_type_du_document(client):
    import json
    r, _ = avoir_sur_une_facture(client)
    facture = creer(client)
    assert json.loads(_ecriture(_numero(r), "7011")["metadata_json"])["type_code"] == "381"
    assert json.loads(_ecriture(_numero(facture), "7011")["metadata_json"])["type_code"] == "380"
