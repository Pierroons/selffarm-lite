"""Tests du contrôle arithmétique et de la proposition d'écriture."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from self_pa.imputation import Gravite, controler, proposer
from self_pa.models import (
    FactureRecue,
    LigneFacture,
    PartieFacture,
    VentilationTva,
)


def facture(
    *,
    ht="1000.00",
    tva="200.00",
    ttc="1200.00",
    numero="FA-2026-0142",
    siren="552100554",
    date_facture=date(2026, 9, 3),
    ventilation=True,
    lignes=None,
    type_code="",
    facture_initiale="",
) -> FactureRecue:
    """Facture d'outillage cohérente par défaut ; chaque test casse un point."""
    return FactureRecue(
        numero=numero,
        date_facture=date_facture,
        type_code=type_code,
        facture_initiale=facture_initiale,
        emetteur=PartieFacture(nom="Outillage Pro Distribution", siren=siren),
        total_ht=Decimal(ht) if ht is not None else None,
        total_tva=Decimal(tva) if tva is not None else None,
        total_ttc=Decimal(ttc) if ttc is not None else None,
        ventilation_tva=[
            VentilationTva(
                base_ht=Decimal("1000.00"),
                montant_tva=Decimal("200.00"),
                taux=Decimal("20.00"),
                categorie="S",
            )
        ]
        if ventilation
        else [],
        lignes=lignes or [],
    )


def codes(anomalies) -> set[str]:
    return {a.code for a in anomalies}


# ---------------- le cas nominal ----------------

def test_facture_coherente_ne_produit_aucune_anomalie():
    assert controler(facture()) == []


def test_facture_coherente_produit_une_ecriture_dachat():
    imp = proposer(facture(), compte_charge="6063")

    assert imp.proposable
    assert imp.journal == "ACH"
    assert len(imp.lignes) == 1
    ligne = imp.lignes[0]
    assert ligne.compte_debit == "6063"
    assert ligne.compte_credit == "401"
    assert ligne.montant_ht == Decimal("1000.00")
    assert ligne.montant_tva == Decimal("200.00")
    assert ligne.montant_ttc == Decimal("1200.00")


def test_source_id_porte_la_cle_metier_et_le_compte():
    """Le suffixe par compte reprend le précédent de webapp/routes/invoice.py :
    une facture ventilée sur plusieurs charges donne plusieurs écritures, et
    chacune doit être dédupliquée séparément."""
    imp = proposer(facture(), compte_charge="6063")

    assert imp.lignes[0].source_id == "552100554:FA-2026-0142#6063"


def test_tva_nulle_reste_valide():
    """Franchise en base ou autoliquidation : pas de TVA, facture parfaitement
    régulière."""
    imp = proposer(
        facture(ht="1000.00", tva="0.00", ttc="1000.00", ventilation=False),
        compte_charge="6063",
    )

    assert imp.proposable
    assert imp.lignes[0].montant_tva == Decimal("0.00")


# ---------------- ce que le contrôle doit ATTRAPER ----------------

def test_totaux_incoherents_bloquent():
    """Le garde-fou central : HT + TVA ≠ TTC. Une facture qui ne tombe pas juste
    ne devient jamais une écriture, quelle que soit sa provenance."""
    anomalies = controler(facture(ht="1000.00", tva="200.00", ttc="1500.00"))

    assert "totaux_incoherents" in codes(anomalies)
    assert all(a.gravite is Gravite.BLOQUANT for a in anomalies)


def test_totaux_incoherents_empechent_toute_proposition():
    imp = proposer(facture(ttc="1500.00"), compte_charge="6063")

    assert not imp.proposable
    assert imp.lignes == []


def test_un_centime_decart_est_deja_une_anomalie():
    """Pas de tolérance sur BR-CO-15 : l'égalité est stricte. Un centime toléré
    ici, ce sont des centimes qui s'accumulent sans que rien ne le dise."""
    anomalies = controler(facture(ht="1000.00", tva="200.00", ttc="1200.01"))

    assert "totaux_incoherents" in codes(anomalies)


def test_ventilation_tva_qui_ne_somme_pas_au_total():
    f = facture(tva="250.00", ttc="1250.00")  # ventilation à 200, total à 250
    anomalies = controler(f)

    assert "ventilation_tva_incoherente" in codes(anomalies)


def test_taux_incoherent_avec_sa_base():
    f = facture()
    f.ventilation_tva[0].taux = Decimal("5.50")  # 5,5 % de 1000 ≠ 200
    anomalies = controler(f)

    assert "taux_incoherent" in codes(anomalies)


def test_arrondi_legal_dun_centime_est_tolere():
    """L'inverse du test précédent : un écart d'un centime sur un montant
    recalculé depuis un taux est un arrondi légitime, pas une anomalie. Un
    contrôle qui crierait ici serait ignoré au bout de trois factures."""
    f = facture(ht="333.33", tva="66.67", ttc="400.00", ventilation=False)
    f.ventilation_tva = [
        VentilationTva(
            base_ht=Decimal("333.33"),
            montant_tva=Decimal("66.67"),  # 20 % font 66.666 → 66.67
            taux=Decimal("20.00"),
            categorie="S",
        )
    ]

    assert controler(f) == []


# ---------------- identité manquante ----------------

def test_siren_absent_bloque():
    anomalies = controler(facture(siren=""))

    assert "siren_absent" in codes(anomalies)
    assert not proposer(facture(siren=""), compte_charge="6063").proposable


def test_numero_absent_bloque():
    assert "numero_absent" in codes(controler(facture(numero="")))


def test_date_absente_bloque():
    assert "date_absente" in codes(controler(facture(date_facture=None)))


def test_ttc_illisible_bloque():
    assert "ttc_absent" in codes(controler(facture(ttc=None)))


# ---------------- ce qui doit rester un simple avertissement ----------------

def test_remise_globale_navertit_sans_bloquer():
    """Somme des lignes ≠ total HT est normal dès qu'il y a une remise ou des
    frais de port. Bloquer là-dessus rendrait l'outil inutilisable."""
    f = facture(
        lignes=[
            LigneFacture(designation="Perceuse", montant_ht=Decimal("1100.00")),
        ]
    )
    anomalies = controler(f)

    assert "ecart_lignes_total" in codes(anomalies)
    ecart = next(a for a in anomalies if a.code == "ecart_lignes_total")
    assert ecart.gravite is Gravite.AVERTISSEMENT
    assert proposer(f, compte_charge="6063").proposable


def test_lignes_coherentes_navertissent_pas():
    f = facture(
        lignes=[
            LigneFacture(designation="Perceuse", montant_ht=Decimal("600.00")),
            LigneFacture(designation="Meuleuse", montant_ht=Decimal("400.00")),
        ]
    )

    assert controler(f) == []


# ---------------- l'avoir reçu ----------------

def avoir(**kw) -> FactureRecue:
    """Un avoir de la forme que la norme attend : code 381, montants POSITIFS."""
    kw.setdefault("type_code", "381")
    kw.setdefault("facture_initiale", "FA-2026-0101")
    kw.setdefault("numero", "AV-2026-0007")
    kw.setdefault("ht", "100.00")
    kw.setdefault("tva", "20.00")
    kw.setdefault("ttc", "120.00")
    kw.setdefault("ventilation", False)
    return facture(**kw)


def test_le_code_381_fait_lavoir_meme_avec_des_totaux_positifs():
    """La forme de la norme : le sens est porté par le code de type, et par lui seul.
    Le lire sur le signe du total comptabiliserait cet avoir comme un achat."""
    f = avoir()

    assert f.total_ttc > 0
    assert f.est_avoir


def test_un_total_negatif_fait_lavoir_sans_code_de_type():
    """L'autre forme rencontrée : un document de type 380 aux montants négatifs."""
    f = facture(ht="-100.00", tva="-20.00", ttc="-120.00", ventilation=False)

    assert f.est_avoir


def test_un_total_nul_ou_positif_sans_code_nest_pas_un_avoir():
    for ttc in ("0.00", "0.01"):
        assert not facture(ht=ttc, tva="0.00", ttc=ttc, ventilation=False).est_avoir


def test_un_avoir_sans_reference_ne_se_propose_pas():
    """CGI art. 289, I-5 : un document qui modifie une facture n'est assimilé à une
    facture que s'il y fait référence de façon spécifique et non équivoque. Sans ce
    numéro, l'écriture solderait un compte fournisseur sans dire quelle facture elle
    annule."""
    imp = proposer(avoir(facture_initiale=""), compte_charge="6063")

    assert not imp.proposable
    assert "avoir_sans_reference" in codes(imp.anomalies)
    assert imp.lignes == []


def test_un_avoir_reference_produit_lecriture_dachat_retournee():
    imp = proposer(avoir(), compte_charge="6063")

    assert imp.proposable
    assert imp.journal == "ACH"
    assert len(imp.lignes) == 1
    ligne = imp.lignes[0]
    assert ligne.compte_debit == "401"
    assert ligne.compte_credit == "6063"
    assert ligne.montant_ht == Decimal("100.00")
    assert ligne.montant_tva == Decimal("20.00")
    assert ligne.montant_ttc == Decimal("120.00")


def test_lecriture_dun_avoir_negatif_porte_des_montants_positifs():
    """Les deux formes d'avoir donnent la même écriture : un montant d'écriture est
    positif, le sens vient du couple débit/crédit."""
    imp = proposer(
        facture(ht="-100.00", tva="-20.00", ttc="-120.00", ventilation=False,
                facture_initiale="FA-2026-0101"),
        compte_charge="6063",
    )

    assert imp.proposable
    ligne = imp.lignes[0]
    assert ligne.compte_debit == "401"
    assert ligne.compte_credit == "6063"
    assert ligne.montant_ht == Decimal("100.00")
    assert ligne.montant_ttc == Decimal("120.00")


def test_une_facture_dachat_garde_son_sens():
    """Régression : l'avoir ne doit pas retourner l'écriture d'un achat ordinaire."""
    ligne = proposer(facture(), compte_charge="6063").lignes[0]

    assert (ligne.compte_debit, ligne.compte_credit) == ("6063", "401")


def test_le_libelle_dun_avoir_nomme_la_facture_rectifiee():
    ligne = proposer(avoir(), compte_charge="6063").lignes[0]

    assert "Avoir" in ligne.libelle
    assert "AV-2026-0007" in ligne.libelle
    assert "FA-2026-0101" in ligne.libelle


def test_le_controle_arithmetique_vaut_aussi_sur_un_avoir():
    """BR-CO-15 ne regarde pas le signe : HT + TVA = TTC se vérifie sur un avoir
    comme sur une facture, dans les deux formes."""
    assert "totaux_incoherents" in codes(controler(avoir(ttc="130.00")))
    assert "totaux_incoherents" in codes(
        controler(facture(ht="-100.00", tva="-20.00", ttc="-130.00", ventilation=False))
    )


def test_un_avoir_ventile_garde_le_controle_par_taux():
    f = avoir(ventilation=True)   # ventilation de la fabrique : 1000 HT, 200 de TVA

    assert "ventilation_tva_incoherente" in codes(controler(f))


# ---------------- ce que l'imputation refuse de deviner ----------------
# Mesuré par les deux relectures du lot 0.5.0 : des avoirs de type 261, 262, 396 et 503, aux
# montants positifs et référencés, étaient proposés comme des achats ; un avoir aux signes mêlés
# s'écrivait avec HT + TVA ≠ TTC ; un avoir sur une facture jamais reçue, sur un autre avoir, ou
# cent fois plus grand que sa facture était proposé.

def _codes(anomalies) -> set[str]:
    return {a.code for a in anomalies}


@pytest.mark.parametrize("code", ["261", "262", "396", "503", "386", "389"])
def test_un_type_de_document_non_lu_bloque_au_lieu_de_devenir_un_achat(code):
    f = avoir(type_code=code)
    assert "type_non_lu" in _codes(controler(f))
    assert proposer(f, "6012").lignes == []


@pytest.mark.parametrize("code", ["", "380", "381"])
def test_les_types_lus_ne_sont_pas_signales(code):
    assert "type_non_lu" not in _codes(controler(avoir(type_code=code)))


def test_un_document_aux_signes_meles_bloque():
    meles = avoir(ht="100.00", tva="-20.00", ttc="80.00")
    assert "signes_meles" in _codes(controler(meles))
    assert proposer(meles, "6012").lignes == []
    assert "signes_meles" not in _codes(controler(avoir()))


def _recue(ttc="1200.00", type_code="380") -> dict:
    """Une facture d'origine telle que la réception l'a enregistrée."""
    origine = facture(numero="FA-2026-0101", ttc=ttc, ht=None, tva=None, type_code=type_code)
    return {"montant_ttc": ttc, "facture_json": origine.model_dump_json()}


@pytest.mark.parametrize("trouvee, code", [
    (None, "avoir_initiale_inconnue"),
    (_recue(type_code="381"), "avoir_sur_un_avoir"),
    (_recue(ttc="100.00"), "avoir_superieur_a_l_initiale"),
])
def test_un_avoir_est_confronte_a_la_facture_qu_il_cite(trouvee, code):
    demandes = []

    def retrouver(siren, numero):
        demandes.append((siren, numero))
        return trouvee

    f = avoir()
    assert code in _codes(controler(f, retrouver))
    assert demandes == [("552100554", "FA-2026-0101")]
    assert proposer(f, "6012", retrouver).lignes == []


def test_un_avoir_sur_une_facture_recue_qui_le_couvre_est_propose():
    """Le témoin : sans lui, refuser tout avoir passerait les bancs précédents."""
    f = avoir()
    assert controler(f, lambda *_: _recue()) == []
    assert proposer(f, "6012", lambda *_: _recue()).lignes


def test_un_avoir_aux_montants_negatifs_s_ecrit_en_montants_positifs():
    """Le sens d'une écriture est porté par le couple débit/crédit, jamais par un signe : un
    380 négatif s'écrit comme un 381 positif."""
    f = facture(type_code="380", ht="-100.00", tva="-20.00", ttc="-120.00",
                facture_initiale="FA-2026-0101", ventilation=False)
    lignes = proposer(f, "6012").lignes
    assert lignes, "rien de proposé"
    ligne = lignes[0]
    assert (ligne.montant_ht, ligne.montant_tva, ligne.montant_ttc) == \
        (Decimal("100.00"), Decimal("20.00"), Decimal("120.00"))
