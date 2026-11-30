"""L'avoir émis : un document qui dit ce qu'il annule, et une écriture retournée.

Un avoir n'est « assimilé à une facture » (CGI art. 289, I-5) que s'il fait référence
à la facture initiale de façon spécifique et non équivoque. Ces bancs tiennent les deux
bouts : le document le porte, et l'application refuse de l'émettre sans.
"""

from __future__ import annotations

from decimal import Decimal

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
    r = creer(client, avoir="1", facture_initiale="F-2026-0042")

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


def _numero(reponse) -> str:
    return reponse.headers["content-disposition"].split('filename="')[1].split("_")[0]


def test_lecriture_dun_avoir_est_celle_de_la_vente_retournee(client):
    r = creer(client, avoir="1", facture_initiale="F-2026-0042")
    e = _ecriture(_numero(r), "7011")

    assert e is not None
    assert e["compte_debit"] == "7011"
    assert e["compte_credit"] == "411"
    assert Decimal(str(e["montant_ht"])) == Decimal("40.00")
    assert Decimal(str(e["montant_ttc"])) > 0
    assert "Avoir" in e["libelle"]
    assert "F-2026-0042" in e["libelle"]


def test_lecriture_dune_vente_garde_son_sens(client):
    r = creer(client)
    e = _ecriture(_numero(r), "7011")

    assert e is not None
    assert e["compte_debit"] == "411"
    assert e["compte_credit"] == "7011"
    assert "Vente" in e["libelle"]
