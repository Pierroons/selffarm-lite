"""
Contrôle arithmétique et proposition d'écriture pour une facture reçue.

Rien ici n'écrit en comptabilité. Ce module produit une **proposition**, que
`webapp` présentera à côté de la facture pour qu'un humain la valide. C'est le
seul point du dispositif où l'automatisme s'arrête volontairement : une écriture
fausse est pire qu'une écriture absente, parce qu'elle ne se voit pas.

Le contrôle arithmétique est le garde-fou réel. Il est **déterministe** : il
n'accorde aucune confiance à l'origine de la donnée, ni au fournisseur, ni au
format. Une facture dont HT + TVA ≠ TTC est refusée qu'elle vienne d'un XML
signé ou d'une lecture approximative — c'est ce qui rend le dispositif sûr même
le jour où un maillon en amont se trompe.

Deux poids, deux mesures, et c'est délibéré :

- **strict** sur les égalités que la norme EN 16931 impose au centime près
  (BR-CO-15 : BT-112 = BT-109 + BT-110 ; BR-CO-14 : total TVA = Σ des TVA par
  catégorie). Un écart y est une anomalie, pas un arrondi.
- **tolérant à 0,01 €** sur les montants recalculés à partir d'un taux, où
  l'arrondi légal produit un écart légitime.

La somme des lignes, elle, n'est jamais bloquante : une remise globale ou des
frais de port créent un écart parfaitement normal entre BT-106 et BT-109.

**Un avoir est traité, pas refusé** — mais seulement s'il dit quelle facture il
rectifie. Son écriture est celle de l'achat retournée. Le contrôle arithmétique ne
change pas : il vaut pour un document aux montants positifs portant le code 381
comme pour un document de type 380 aux montants négatifs.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from decimal import Decimal
from enum import StrEnum

from pydantic import BaseModel, ConfigDict, Field

from self_pa.models import FactureRecue

log = logging.getLogger("selffarm.self_pa.imputation")

# Écart admis sur un montant recalculé depuis un taux. La norme tolère l'arrondi
# au centime ; au-delà, ce n'est plus un arrondi.
TOLERANCE = Decimal("0.01")

COMPTE_FOURNISSEURS = "401"
JOURNAL_ACHATS = "ACH"


class Gravite(StrEnum):
    BLOQUANT = "bloquant"
    AVERTISSEMENT = "avertissement"


class Anomalie(BaseModel):
    """Un constat sur la facture. `code` sert aux tests et aux filtres, `message`
    est lu par l'humain qui validera."""

    model_config = ConfigDict(extra="allow")

    code: str
    message: str
    gravite: Gravite = Gravite.BLOQUANT


class LigneImputation(BaseModel):
    """Une écriture proposée, dans la forme que `save_ecriture()` attend.

    Une facture ventilée sur plusieurs comptes de charge produit plusieurs
    lignes — d'où `source_id` suffixé par le compte, comme le fait déjà
    `webapp/routes/invoice.py` pour les ventes multi-natures.
    """

    model_config = ConfigDict(extra="allow")

    compte_debit: str
    compte_credit: str = COMPTE_FOURNISSEURS
    montant_ht: Decimal
    montant_tva: Decimal
    montant_ttc: Decimal
    libelle: str
    source_id: str


class Imputation(BaseModel):
    """Proposition complète pour une facture."""

    model_config = ConfigDict(extra="allow")

    lignes: list[LigneImputation] = Field(default_factory=list)
    anomalies: list[Anomalie] = Field(default_factory=list)
    journal: str = JOURNAL_ACHATS

    @property
    def proposable(self) -> bool:
        """Vrai si aucune anomalie bloquante — donc si l'humain peut se voir
        présenter une écriture plutôt qu'un problème à trancher."""
        return not any(a.gravite is Gravite.BLOQUANT for a in self.anomalies)


# Les types de document que l'imputation sait lire (UNTDID 1001). Un autre code — avoir d'une
# autre forme, facture d'acompte, autofacturation — n'est pas deviné : écrit comme un achat, un
# avoir de 120 € doublait la charge au lieu de l'annuler (mesuré par les deux relectures du lot
# 0.5.0 sur 261, 262, 396 et 503). Un code absent reste lu comme avant, par le signe du total.
TYPES_LUS = {"": "type absent", "380": "facture", "381": "avoir"}

# Retrouve une facture déjà reçue d'un fournisseur : (SIREN, numéro) → sa ligne enregistrée.
Retrouver = Callable[[str, str], "dict | None"]


def controler(facture: FactureRecue, retrouver: Retrouver | None = None) -> list[Anomalie]:
    """Vérifie l'arithmétique de la facture. Liste vide = rien à signaler.

    `retrouver`, que la réception fournit, confronte un avoir à la facture qu'il cite. Sans lui
    — un contrôle hors de toute base —, seule la présence de la référence est vérifiée."""
    anomalies: list[Anomalie] = []

    type_code = facture.type_code.strip()
    if type_code not in TYPES_LUS:
        anomalies.append(
            Anomalie(
                code="type_non_lu",
                message=f"Document de type {type_code} (UNTDID 1001) : SelfFarm ne lit que les "
                        "factures (380) et les avoirs (381). À rapprocher à la main — un avoir "
                        "d'une autre forme serait sinon compté comme un achat.",
            )
        )

    montants = [m for m in (facture.total_ht, facture.total_tva, facture.total_ttc) if m]
    if any(m > 0 for m in montants) and any(m < 0 for m in montants):
        anomalies.append(
            Anomalie(
                code="signes_meles",
                message=f"Montants de signes mêlés (HT {facture.total_ht}, TVA {facture.total_tva}, "
                        f"TTC {facture.total_ttc}) : le document se contredit. À rapprocher à la main.",
            )
        )

    # --- Identité : sans ces trois champs, aucune écriture n'est possible ---
    if not facture.numero:
        anomalies.append(Anomalie(code="numero_absent", message="Facture sans numéro."))
    if not facture.emetteur.siren:
        anomalies.append(
            Anomalie(
                code="siren_absent",
                message="SIREN de l'émetteur absent — la déduplication et le "
                        "compte fournisseur en dépendent.",
            )
        )
    if facture.date_facture is None:
        anomalies.append(
            Anomalie(code="date_absente", message="Date de facture absente.")
        )

    ht, tva, ttc = facture.total_ht, facture.total_tva, facture.total_ttc
    if ttc is None:
        anomalies.append(
            Anomalie(code="ttc_absent", message="Montant TTC absent ou illisible.")
        )
    if ht is None:
        anomalies.append(
            Anomalie(code="ht_absent", message="Montant HT absent ou illisible.")
        )

    # Un avoir n'est « assimilé à une facture » (CGI, art. 289, I-5, en vigueur
    # depuis le 31/12/2023 — base LEGI au 14/11/2026) qu'à la condition de faire
    # référence à la facture initiale « de façon spécifique et non équivoque ». Sans
    # ce numéro, on ne sait pas ce que le document rectifie : l'écriture serait un
    # crédit flottant, soldant un compte fournisseur sans qu'on puisse dire quelle
    # facture elle annule. C'est l'écriture fausse qui ne se voit pas dans un bilan,
    # donc elle ne se propose pas.
    if facture.est_avoir and not facture.facture_initiale.strip():
        anomalies.append(
            Anomalie(
                code="avoir_sans_reference",
                message="Avoir sans référence à la facture qu'il rectifie : le numéro de la "
                        "facture initiale est absent du document. À rapprocher à la main — "
                        "sans lui, l'écriture ne dit pas ce qu'elle annule.",
            )
        )
    elif facture.est_avoir and retrouver is not None:
        anomalies.extend(_confronter_a_l_initiale(facture, retrouver))

    # --- BR-CO-15 : TTC = HT + TVA, au centime près ---
    if ht is not None and ttc is not None:
        tva_effective = tva if tva is not None else Decimal(0)
        attendu = ht + tva_effective
        if attendu != ttc:
            anomalies.append(
                Anomalie(
                    code="totaux_incoherents",
                    message=(
                        f"HT + TVA ≠ TTC : {ht} + {tva_effective} = {attendu}, "
                        f"or la facture annonce {ttc} "
                        f"(écart de {(ttc - attendu):+})."
                    ),
                )
            )

    # --- BR-CO-14 : total TVA = somme des TVA par catégorie ---
    if tva is not None and facture.ventilation_tva:
        montants = [v.montant_tva for v in facture.ventilation_tva if v.montant_tva is not None]
        if len(montants) == len(facture.ventilation_tva):
            somme = sum(montants, Decimal(0))
            if somme != tva:
                anomalies.append(
                    Anomalie(
                        code="ventilation_tva_incoherente",
                        message=(
                            f"Somme des TVA par taux = {somme}, "
                            f"total TVA annoncé = {tva}."
                        ),
                    )
                )

    # --- Cohérence taux × base, avec la tolérance d'arrondi ---
    for v in facture.ventilation_tva:
        if v.base_ht is None or v.taux is None or v.montant_tva is None:
            continue
        attendu = (v.base_ht * v.taux / Decimal(100)).quantize(Decimal("0.01"))
        if abs(attendu - v.montant_tva) > TOLERANCE:
            anomalies.append(
                Anomalie(
                    code="taux_incoherent",
                    message=(
                        f"TVA à {v.taux} % sur une base de {v.base_ht} devrait "
                        f"faire {attendu}, la facture annonce {v.montant_tva}."
                    ),
                )
            )

    # --- Lignes vs total : informatif, jamais bloquant ---
    montants_lignes = [ln.montant_ht for ln in facture.lignes if ln.montant_ht is not None]
    if ht is not None and montants_lignes and len(montants_lignes) == len(facture.lignes):
        somme = sum(montants_lignes, Decimal(0))
        if somme != ht:
            anomalies.append(
                Anomalie(
                    code="ecart_lignes_total",
                    message=(
                        f"Somme des lignes = {somme}, total HT = {ht} "
                        f"(écart de {(ht - somme):+}). Une remise globale ou des "
                        "frais de port l'expliquent — à vérifier."
                    ),
                    gravite=Gravite.AVERTISSEMENT,
                )
            )

    return anomalies


def _confronter_a_l_initiale(facture: FactureRecue, retrouver: Retrouver) -> list[Anomalie]:
    """La référence d'un avoir ne vaut que si elle désigne une facture reçue de ce fournisseur,
    qui n'est pas elle-même un avoir, et que l'avoir ne dépasse pas. Mesuré par les deux
    relectures du lot 0.5.0 : un avoir de 120 000 € sur une facture de 120 € était proposé."""
    numero = facture.facture_initiale.strip()
    initiale = retrouver(facture.emetteur.siren, numero)
    if initiale is None:
        return [Anomalie(code="avoir_initiale_inconnue",
                         message=f"Avoir sur la facture {numero}, qui n'a pas été reçue ici de ce "
                                 "fournisseur. À rapprocher à la main.")]
    try:
        donnees = FactureRecue.model_validate_json(initiale.get("facture_json") or "{}")
    except ValueError:
        donnees = None
    if donnees is not None and donnees.est_avoir:
        return [Anomalie(code="avoir_sur_un_avoir",
                         message=f"Le document cité, {numero}, est lui-même un avoir. À rapprocher "
                                 "à la main.")]
    try:
        plafond = abs(Decimal(str(initiale.get("montant_ttc"))))
    except (ArithmeticError, ValueError):
        return []
    if facture.total_ttc is not None and abs(facture.total_ttc) > plafond:
        return [Anomalie(code="avoir_superieur_a_l_initiale",
                         message=f"Avoir de {abs(facture.total_ttc)} sur une facture de {plafond} : "
                                 "il la dépasse. À rapprocher à la main.")]
    return []


def analyser(facture: FactureRecue, retrouver: Retrouver | None = None) -> Imputation:
    """Contrôle seul, sans écriture — l'état d'une facture à sa réception.

    Le compte de charge n'est pas connu au moment où la facture arrive : il se
    choisit à la validation, quand un humain regarde. Cette fonction produit donc
    le verdict arithmétique et rien d'autre, ce qui suffit à décider si la
    facture peut être présentée pour imputation ou doit être signalée.
    """
    return Imputation(anomalies=controler(facture, retrouver))


def proposer(facture: FactureRecue, compte_charge: str,
             retrouver: Retrouver | None = None) -> Imputation:
    """Facture reçue → écriture d'achat proposée.

    `compte_charge` n'a pas de valeur par défaut, et c'est voulu : deviner un
    compte de charge produirait une écriture plausible et fausse, exactement le
    genre d'erreur qui traverse un bilan sans être vue. Le compte vient du
    fournisseur connu ou de l'humain.

    Schéma d'achat : le compte de charge au débit, le fournisseur (401) au
    crédit, la TVA déductible portée par `montant_tva` — la forme employée par
    les écritures existantes (`webapp/routes/invoice.py`, `self_pos/services.py`).

    **Un avoir prend ce schéma à l'envers** : le fournisseur au débit, la charge au
    crédit. Le compte de charge reste celui que l'humain désigne — celui de la
    facture d'origine, sans quoi l'avoir irait diminuer une autre charge que celle
    qu'il rectifie.
    """
    anomalies = controler(facture, retrouver)
    imputation = Imputation(anomalies=anomalies)

    if not imputation.proposable:
        log.info(
            "Facture %s : %d anomalie(s) bloquante(s), aucune écriture proposée",
            facture.cle_metier,
            sum(1 for a in anomalies if a.gravite is Gravite.BLOQUANT),
        )
        return imputation

    # `proposable` garantit la présence de HT et TTC ; la TVA peut légitimement
    # être nulle (franchise en base, autoliquidation).
    assert facture.total_ht is not None and facture.total_ttc is not None
    tva = facture.total_tva if facture.total_tva is not None else Decimal(0)

    tiers = facture.emetteur.nom or facture.emetteur.siren

    if facture.est_avoir:
        # Les montants d'une écriture sont positifs : le sens est porté par le couple
        # débit/crédit, jamais par un signe. Un avoir de type 381 arrive avec des
        # totaux positifs — c'est la forme de la norme — et un 380 négatif arrive avec
        # des totaux négatifs ; `abs` ramène les deux à la même écriture.
        imputation.lignes.append(
            LigneImputation(
                compte_debit=COMPTE_FOURNISSEURS,
                compte_credit=compte_charge,
                montant_ht=abs(facture.total_ht),
                montant_tva=abs(tva),
                montant_ttc=abs(facture.total_ttc),
                libelle=f"Avoir {tiers} — {facture.numero} "
                        f"(sur facture {facture.facture_initiale})",
                source_id=f"{facture.cle_metier}#{compte_charge}",
            )
        )
        log.info(
            "Avoir %s sur la facture %s : écriture proposée %s → %s pour %s",
            facture.cle_metier, facture.facture_initiale,
            COMPTE_FOURNISSEURS, compte_charge, abs(facture.total_ttc),
        )
        return imputation

    imputation.lignes.append(
        LigneImputation(
            compte_debit=compte_charge,
            montant_ht=facture.total_ht,
            montant_tva=tva,
            montant_ttc=facture.total_ttc,
            libelle=f"Achat {tiers} — {facture.numero}",
            source_id=f"{facture.cle_metier}#{compte_charge}",
        )
    )
    log.info(
        "Facture %s : écriture proposée %s → %s pour %s",
        facture.cle_metier, compte_charge, COMPTE_FOURNISSEURS, facture.total_ttc,
    )
    return imputation
