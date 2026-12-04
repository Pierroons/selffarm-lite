"""Un avoir retranche ce qu'il annule, partout où la comptabilité se résume.

Mesuré par les deux relectures du lot 0.5.0 : une facture de 1 200 € et son avoir total donnaient
un compte de résultat à 0 € mais un tableau de bord à 1 200 € de recettes, « 2 factures », et
l'avoir affiché « + ». La page du compte de résultat, elle, affirmait « Aucune opération
comptable » sur un journal qui en portait deux."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from self_agri_book.storage import save_ecriture

from webapp.services import dashboard_stats

LIGNE = {"client_nom": "Coopérative du Plateau", "regime": "reel", "ligne_0_nom": "Tisane",
         "ligne_0_qte": "10", "ligne_0_pu_ht": "4.00", "ligne_0_tva_pct": "5.5", "ligne_0_nature": "vegetal"}


def _numero(r) -> str:
    return r.headers["content-disposition"].split('filename="')[1].split("_")[0]


@pytest.fixture(autouse=True)
def _saison_du_jour(monkeypatch):
    """Les écritures de ces bancs sont datées du jour : la saison suivie doit être l'année en
    cours, pas celle que la base de test a reçue un jour."""
    monkeypatch.setattr(dashboard_stats, "_saison_courante", lambda: date.today().year)


def _kpis():
    s = dashboard_stats.get_dashboard_stats()
    return s["kpis"]["resultat"]["recettes"], s["kpis"]["resultat"]["charges"], s["kpis"]["factures"]["count"]


def test_un_avoir_emis_annule_sa_facture_au_tableau_de_bord(client):
    recettes0, _, factures0 = _kpis()
    facture = client.post("/invoice/creer", data=LIGNE)
    recettes1, _, factures1 = _kpis()
    assert round(recettes1 - recettes0, 2) == 42.2, "témoin : la facture seule ne compte pas, ce banc ne prouverait rien"

    avoir = client.post("/invoice/creer", data={**LIGNE, "avoir": "1", "facture_initiale": _numero(facture)})
    assert avoir.status_code == 200, avoir.text[:200]
    recettes2, _, factures2 = _kpis()

    assert round(recettes2 - recettes0, 2) == 0
    assert (factures1 - factures0, factures2 - factures1) == (1, 0), "un avoir compte comme une facture"
    derniere = dashboard_stats._dernieres_ecritures(1)[0]
    assert derniere["signe"] == "−", derniere


def test_un_avoir_recu_retranche_sa_charge_au_tableau_de_bord():
    _, charges0, _ = _kpis()
    commun = {"date_operation": date.today(), "journal": "ACH", "source_module": "self_pa"}
    save_ecriture(**commun, numero_piece="FR-300", libelle="Achat Coop", compte_debit="6012",
                  compte_credit="401", montant_ttc=Decimal("300.00"), source_id="essai-achat-300")
    _, charges1, _ = _kpis()
    assert round(charges1 - charges0, 2) == 300, "témoin : l'achat seul ne compte pas"

    save_ecriture(**commun, numero_piece="AV-300", libelle="Avoir Coop", compte_debit="401",
                  compte_credit="6012", montant_ttc=Decimal("300.00"), source_id="essai-avoir-300")
    _, charges2, _ = _kpis()

    assert round(charges2 - charges0, 2) == 0
    assert dashboard_stats._dernieres_ecritures(1)[0]["signe"] == "+"


def test_le_compte_de_resultat_ne_dit_pas_le_journal_vide_quand_tout_se_solde(client, tmp_path, monkeypatch):
    from self_agri_book.exploitation import mark_onboarding_done, save_exploitation
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "solde.db"))
    # Une base neuve ouvre sur l'accueil d'installation.
    save_exploitation({"nom": "Ferme de test", "statut": "JA", "commune": "Sainte-Foy"})
    mark_onboarding_done()
    assert "Aucune opération comptable" in client.get("/compta/resultat").text, "témoin : base vide"


    facture = client.post("/invoice/creer", data=LIGNE)
    client.post("/invoice/creer", data={**LIGNE, "avoir": "1", "facture_initiale": _numero(facture)})

    assert "Aucune opération comptable" not in client.get("/compta/resultat").text
