"""Un montant est fini, positif ou nul, et borné — à l'entrée de chaque route et dans
l'enregistrement de l'écriture, son dernier lecteur."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from self_agri_book import storage
from self_elevage import elevage
from self_pos import storage as pos

MAUVAIS = ["NaN", "Infinity", "-Infinity", "1e400", "-1"]


def _ecrit(**montants):
    return storage.save_ecriture(
        date_operation=date(2026, 11, 2), journal="VEN", numero_piece="P-bornes",
        libelle="borne", compte_debit="411", compte_credit="701",
        source_module="test_bornes", source_id=str(montants), **montants)


@pytest.mark.parametrize("valeur", [Decimal("NaN"), Decimal("Infinity"), Decimal(-1), Decimal("1e400")])
@pytest.mark.parametrize("champ", ["montant_ttc", "montant_ht", "montant_tva"])
def test_l_ecriture_refuse_un_montant_invalide_quel_que_soit_l_appelant(valeur, champ):
    montants = {"montant_ttc": Decimal(10), champ: valeur}
    with pytest.raises(ValueError):
        _ecrit(**montants)


def test_l_ecriture_accepte_zero_et_la_borne():
    assert storage.montant_valide(0) == 0
    assert storage.montant_valide(storage.MONTANT_MAX) == storage.MONTANT_MAX
    with pytest.raises(ValueError):
        storage.montant_valide(storage.MONTANT_MAX + 1)


def _facture(client, **ligne):
    champs = {"client_nom": "Client", "ligne_0_nom": "Miel", "ligne_0_qte": "1",
              "ligne_0_pu_ht": "10", "ligne_0_tva_pct": "5.5"}
    champs.update({f"ligne_0_{k}": v for k, v in ligne.items()})
    return client.post("/invoice/creer", data=champs)


@pytest.mark.parametrize("ligne", [
    {"pu_ht": "NaN"}, {"pu_ht": "Infinity"}, {"pu_ht": "-100"}, {"pu_ht": "1e400"},
    {"qte": "-5"}, {"qte": "0"}, {"tva_pct": "-100"}, {"tva_pct": "NaN"}, {"tva_pct": "101"},
])
def test_une_facture_au_montant_invalide_n_est_pas_emise(client, ligne):
    avant = len(storage.list_ecritures())
    assert _facture(client, **ligne).status_code == 422
    assert len(storage.list_ecritures()) == avant


def test_une_facture_ordinaire_est_emise(client):
    r = _facture(client)
    assert r.status_code == 200 and r.headers["content-type"] == "application/pdf"


@pytest.mark.parametrize("champs", [
    {"montant_ht": "NaN"}, {"montant_ht": "Infinity"}, {"taux_tva": "-200"},
    {"taux_tva": "NaN"}, {"taux_tva": "101"}, {"montant_ht": "1e12"},
])
def test_une_saisie_au_montant_invalide_n_ecrit_rien(client, champs):
    avant = len(storage.list_ecritures())
    donnees = {"date_operation": "2026-11-02", "libelle": "saisie", "montant_ht": "10", "taux_tva": "20"}
    donnees.update(champs)
    r = client.post("/compta/saisie/vente", data=donnees, follow_redirects=False)
    assert r.status_code < 500
    assert len(storage.list_ecritures()) == avant


@pytest.mark.parametrize("total", [float("inf"), float("nan"), -1.0, 1e400, pos.TOTAL_VENTE_MAX + 1, True, "12"])
def test_une_vente_au_total_invalide_est_refusee_avant_la_session(total):
    with pytest.raises(ValueError, match="total_ttc"):
        pos.save_vente(session_id=-1, lignes=[], total_ttc=total, mode_paiement="especes")


@pytest.mark.parametrize("corps", ["[]", "1", '"x"', '{"ventes": [1, "x", null]}'])
def test_la_synchronisation_ne_tombe_pas_sur_un_corps_d_une_autre_forme(client, corps):
    r = client.post("/api/pos/sessions/1/sync", content=corps, headers={"Content-Type": "application/json"})
    assert r.status_code in (200, 400), r.text[:200]


def test_l_appairage_ne_tombe_pas_sur_un_corps_qui_n_est_pas_un_objet(client):
    r = client.post("/api/pos/pair", content="[]", headers={"Content-Type": "application/json"})
    assert r.status_code == 403


@pytest.mark.parametrize("valeur", ["inf", "nan", "-1", "1e400"])
def test_les_formulaires_numeriques_refusent_ce_qui_n_est_pas_un_nombre_fini(client, valeur):
    r = client.post("/pos/produits/new", data={"nom": "Produit borne", "prix_unitaire": valeur}, follow_redirects=False)
    assert r.status_code == 422
    r = client.post("/parcelles/new", data={"nom": "P", "commune": "C", "surface_ha": valeur}, follow_redirects=False)
    assert r.status_code == 422


@pytest.mark.parametrize("champ, valeur", [("quantite_kg", "inf"), ("quantite_kg", "nan"),
                                           ("prix_total_eur", "inf"), ("prix_total_eur", "nan")])
def test_une_livraison_d_aliment_refuse_l_infini(champ, valeur):
    bande = elevage.save_bande({"nom": "Bande des bornes", "effectif_initial": 10})
    donnees = {"bande_id": bande["id"], "date_livraison": "2026-11-02", "type_aliment": "ponte",
               "quantite_kg": "25", "prix_total_eur": "30"}
    donnees[champ] = valeur
    with pytest.raises(ValueError, match="(?i)quantité|prix"):
        elevage.add_aliment(donnees)


@pytest.mark.parametrize("valeur", ["-0.50", "-0.01", Decimal("-0.004")])
def test_un_petit_montant_negatif_est_refuse_lui_aussi(valeur):
    with pytest.raises(ValueError):
        storage.montant_valide(valeur)


def test_une_facture_dont_le_total_depasserait_la_borne_d_une_ecriture_n_est_pas_numerotee(client):
    """Sinon la facture est émise et archivée pendant que son écriture est refusée."""
    avant = len(storage.list_ecritures())
    r = _facture(client, pu_ht="999999999", qte="1000")
    assert r.status_code == 422
    assert len(storage.list_ecritures()) == avant
    assert _facture(client, pu_ht="10000000", qte="1").status_code == 200      # la borne d'une ligne


def test_la_synchronisation_ne_prend_pas_un_booleen_pour_un_montant(client):
    r = client.post("/api/pos/sessions/1/sync", json={"ventes": [{"total_ttc": True, "lignes": []}]})
    assert r.status_code == 200 and r.json()["count"] == 0
    assert "total_ttc" in r.json()["errors"][0]["error"]
