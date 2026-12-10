"""Route SelfInvoice — factures et avoirs en PDF, démonstration comprise."""

from __future__ import annotations

import json
import logging
import random
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import selffarm_env
from fastapi import APIRouter, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, Response
from fastapi.templating import Jinja2Templates


def _serie(est_avoir: bool) -> str:
    """La série de numérotation du document : `AV` pour un avoir, `F` pour une facture.

    Un seul endroit la décide, pour que le numéro annoncé par le formulaire soit pris
    dans la série où l'émission l'inscrira — deux calculs séparés finiraient par
    diverger, et le compteur ne se corrige pas après coup.
    """
    return "AV" if est_avoir else "F"


def _demo_only():
    if not selffarm_env.est_demo():
        raise HTTPException(
            status_code=404,
            detail="Génération de facture aléatoire désactivée hors démo publique. "
                   "Utilise le formulaire de saisie facture (V1 sprint).",
        )

from webapp import __version__
from webapp.facture_pdf import facture_pdf_hors_boucle

# Hub compta self_agri_book — auto-écritures depuis factures
try:
    from self_agri_book.storage import save_ecriture as compta_save_ecriture
except ImportError:
    compta_save_ecriture = None

# Barème TVA agricole — source de vérité unique : self_factur_x_agri.models
# (dé-doublonnage : plus de taux codés en dur dans le formulaire).
try:
    from self_factur_x_agri.models import (
        LIBELLES_UOM_AGRI,
        NATURES_VENTE_AGRI,
        TVA_BRUTS_55,
        TVA_STANDARD_20,
        TVA_TRANSFORMES_10,
    )
    TAUX_TVA = [
        {"pct": str(t.taux_pct), "libelle": t.libelle, "article_cgi": t.article_cgi}
        for t in (TVA_BRUTS_55, TVA_TRANSFORMES_10, TVA_STANDARD_20)
    ]
    # Unités UN/ECE Rec. 20 sourcées du module agri (code, libellé long dropdown, symbole court PDF).
    UNITES_AGRI = [
        {"code": str(uom), "libelle": long, "symbole": court}
        for uom, (long, court) in LIBELLES_UOM_AGRI.items()
    ]
    # Natures de vente → ventilation comptable PCG (7011 végétal / 7012 animal / 7013 service).
    NATURES_VENTE = [
        {"code": str(n), "libelle": lib, "compte_pcg": cpt}
        for n, (lib, cpt) in NATURES_VENTE_AGRI.items()
    ]
except ImportError:  # fallback si le module agri n'est pas disponible
    TAUX_TVA = [
        {"pct": "5.5", "libelle": "Produits agricoles bruts et denrées alimentaires", "article_cgi": "278-0 bis CGI"},
        {"pct": "10", "libelle": "Produits transformés / usage professionnel", "article_cgi": "278 bis CGI"},
        {"pct": "20", "libelle": "TVA normale (services, intrants hors chaîne alim.)", "article_cgi": "278 CGI"},
    ]
    UNITES_AGRI = [
        {"code": "C62", "libelle": "Unité", "symbole": "u"},
        {"code": "KGM", "libelle": "Kilogramme", "symbole": "kg"},
        {"code": "TNE", "libelle": "Tonne", "symbole": "t"},
        {"code": "LTR", "libelle": "Litre", "symbole": "L"},
        {"code": "HAR", "libelle": "Hectare", "symbole": "ha"},
        {"code": "MTK", "libelle": "Mètre carré", "symbole": "m²"},
        {"code": "BX", "libelle": "Botte / box", "symbole": "botte"},
        {"code": "HEA", "libelle": "Tête (animal)", "symbole": "tête"},
        {"code": "NAR", "libelle": "Nombre d'animaux", "symbole": "u"},
    ]
    NATURES_VENTE = [
        {"code": "vegetal", "libelle": "Produits végétaux (récoltes)", "compte_pcg": "7011"},
        {"code": "animal", "libelle": "Produits animaux / animaux", "compte_pcg": "7012"},
        {"code": "service", "libelle": "Prestations de services", "compte_pcg": "7013"},
    ]

# Maps code → valeur, réutilisés par les routes creer/démo + le hook compta.
SYMBOLE_UOM = {u["code"]: u["symbole"] for u in UNITES_AGRI}
COMPTE_PCG_PAR_NATURE = {n["code"]: n["compte_pcg"] for n in NATURES_VENTE}

log = logging.getLogger(__name__)

# Borne d'un prix unitaire : la même que celle d'une écriture (`storage.MONTANT_MAX`),
# redite ici parce que le hub de comptabilité est optionnel pour ce module.
PRIX_MAX = Decimal(1_000_000_000)
# Dix lignes à ce plafond, TVA comprise, restent sous la borne d'une écriture : sinon la
# facture était numérotée et archivée pendant que son écriture était refusée, sans un mot.
LIGNE_MAX = Decimal(10_000_000)

router = APIRouter(prefix="/invoice", tags=["invoice"])

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))

# ---------- Pool fixtures démo (PPAM / maraîchage) ----------

VENDEURS = [
    {
        "nom": "Marie DUPONT",
        "nom_commercial": "Herbaria Démo",
        "forme": "Entreprise individuelle",
        "activite": "PPAM bio — Maraîchage & tisanes artisanales",
        "adresse": "12 Chemin des Mésanges",
        "cp": "24000",
        "ville": "Bourg-de-Démonstration",
        "siret": "000 000 000 00000",
        "tva": "FR 00 000000000",
        "ape": "0128Z — Culture plantes à parfum",
    },
    {
        "nom": "Julien LEROY",
        "nom_commercial": "La Ferme des Tilleuls",
        "forme": "Entreprise individuelle",
        "activite": "Maraîchage bio — Vente directe & AMAP",
        "adresse": "1 rue de la Mairie",
        "cp": "33220",
        "ville": "Sainte-Foy",
        "siret": "000 000 000 00000",
        "tva": "FR 00 000000000",
        "ape": "0113Z — Culture de légumes",
    },
]

CLIENTS = [
    {
        "nom": "SARL Herboristerie des Tilleuls",
        "adresse": "8 rue des Lilas",
        "cp": "75011",
        "ville": "Paris",
        "siret": "000 000 000 00000",
        "tva": "FR 00 000000000",
        "email": "commandes@exemple.test",
    },
    {
        "nom": "AMAP du Verger Démo",
        "adresse": "12 place du Marché",
        "cp": "33000",
        "ville": "Bordeaux-Test",
        "siret": "000 000 000 00000",
        "tva": "FR 00 000000000",
        "email": "contact@amap-exemple.test",
    },
    {
        "nom": "Biocoop Les Quatre Saisons",
        "adresse": "3 avenue de la République",
        "cp": "69007",
        "ville": "Lyon-Démo",
        "siret": "000 000 000 00000",
        "tva": "FR 00 000000000",
        "email": "achats@biocoop-exemple.test",
    },
]

PRODUITS = [
    {"nom": "Tisane lavande-mélisse bio", "detail": "Sachet 50 g, séchage naturel",
     "pu_ht": Decimal("38.00"), "tva_pct": Decimal("5.5"), "unite": "sachet"},
    {"nom": "Huile essentielle lavande fine bio", "detail": "Distillation vapeur, 10 ml flacon verre ambré",
     "pu_ht": Decimal("42.50"), "tva_pct": Decimal("20.0"), "unite": "flacon"},
    {"nom": "Eau florale de mélisse bio", "detail": "Hydrolat artisanal, spray 100 ml",
     "pu_ht": Decimal("18.00"), "tva_pct": Decimal("20.0"), "unite": "flacon"},
    {"nom": "Tomates anciennes bio (mélange)", "detail": "Cagette 3 kg — 6-8 variétés",
     "pu_ht": Decimal("14.50"), "tva_pct": Decimal("5.5"), "unite": "cagette"},
    {"nom": "Pommes de terre bio Charlotte", "detail": "Sac 5 kg — récolte automne 2026",
     "pu_ht": Decimal("12.00"), "tva_pct": Decimal("5.5"), "unite": "sac"},
    {"nom": "Panier maraîchage bio de saison", "detail": "Panier 5 kg — AMAP hebdomadaire",
     "pu_ht": Decimal("18.00"), "tva_pct": Decimal("5.5"), "unite": "panier"},
    {"nom": "Bouquet d'herbes aromatiques bio", "detail": "Mélange thym, romarin, laurier — 100 g",
     "pu_ht": Decimal("6.50"), "tva_pct": Decimal("5.5"), "unite": "bouquet"},
    {"nom": "Miel bio de tilleul", "detail": "Pot 500 g — récolte été 2026",
     "pu_ht": Decimal("14.00"), "tva_pct": Decimal("5.5"), "unite": "pot"},
]

REGIMES = {
    "franchise": {
        "slug": "franchise",
        "label": "Franchise en base de TVA (Art. 293 B CGI)",
        "badge": "Franchise TVA · CA < 85 800 €",
        "abattement_73b": False,
        "force_tva_pct": Decimal(0),
    },
    "micro-ba": {
        "slug": "micro-ba",
        "label": "Régime micro-BA",
        "badge": "Micro-BA · CA ≤ 120 000 €",
        "abattement_73b": False,
        "force_tva_pct": None,  # TVA normale gardée
    },
    "298-bis-agri": {
        "slug": "298-bis-agri",
        "label": "Régime forfaitaire agricole (Art. 298 bis CGI)",
        "badge": "Forfaitaire agricole · non-assujetti TVA",
        "abattement_73b": False,
        "force_tva_pct": Decimal(0),  # non-assujetti → TVA non applicable
        "mention_tva": "TVA non applicable — régime forfaitaire agricole, art. 298 bis du CGI",
    },
    "reel": {
        "slug": "reel",
        "label": "Régime réel (simplifié ou normal)",
        "badge": "Réel · TVA standard",
        "abattement_73b": False,  # Informatif, pas obligatoire sur la facture
        "force_tva_pct": None,
    },
}


def _generer_facture_data(regime_key: str | None = None) -> dict:
    """Construit un dict complet pour la facture démo."""
    regime_key = regime_key if regime_key in REGIMES else random.choice(list(REGIMES.keys()))
    regime = REGIMES[regime_key]

    vendeur = random.choice(VENDEURS)
    client = random.choice(CLIENTS)

    nb_lignes = random.randint(2, 4)
    produits_choisis = random.sample(PRODUITS, nb_lignes)

    lignes = []
    for p in produits_choisis:
        qte = random.randint(3, 15)
        tva_pct = regime["force_tva_pct"] if regime["force_tva_pct"] is not None else p["tva_pct"]
        total_ht = (p["pu_ht"] * qte).quantize(Decimal("0.01"))
        lignes.append({
            "nom": p["nom"],
            "detail": p["detail"],
            "qte": qte,
            "unite_symbole": p.get("unite", ""),
            "nature": p.get("nature", "vegetal"),
            "compte_pcg": COMPTE_PCG_PAR_NATURE.get(p.get("nature", "vegetal"), "701"),
            "pu_ht": p["pu_ht"],
            "tva_pct": tva_pct,
            "total_ht": total_ht,
        })

    total_ht = sum(l["total_ht"] for l in lignes)
    tva_par_taux = {}
    for l in lignes:
        taux = f'{l["tva_pct"]:.1f}'
        tva_par_taux.setdefault(taux, Decimal(0))
        tva_par_taux[taux] += (l["total_ht"] * l["tva_pct"] / Decimal(100)).quantize(Decimal("0.01"))
    total_tva = sum(tva_par_taux.values()) if regime["slug"] != "franchise" else Decimal(0)
    total_ttc = (total_ht + total_tva).quantize(Decimal("0.01"))

    today = date.today()
    echeance = today + timedelta(days=30)
    num_facture = f"F-{today.year}-{random.randint(1, 9999):04d}"

    # Profil Factur-X selon régime : BASIC (franchise minimaliste), EN16931 (norme UE standard B2B)
    profile = "BASIC" if regime_key == "franchise" else "EN16931"

    return {
        "facture": {
            "numero": num_facture,
            "date_emission_fr": today.strftime("%d %B %Y").replace("January", "janvier").replace("February", "février").replace("March", "mars").replace("April", "avril").replace("May", "mai").replace("June", "juin").replace("July", "juillet").replace("August", "août").replace("September", "septembre").replace("October", "octobre").replace("November", "novembre").replace("December", "décembre"),
            "date_prestation_fr": (today - timedelta(days=3)).strftime("%d/%m/%Y"),
            "date_echeance_fr": echeance.strftime("%d/%m/%Y"),
            "facturx_profile": profile,
        },
        "regime": regime,
        "demo": True,
        "vendeur": vendeur,
        "client": client,
        "lignes": lignes,
        "totaux": {
            "total_ht": total_ht,
            "tva_par_taux": tva_par_taux,
            "total_tva": total_tva,
            "total_ttc": total_ttc,
        },
    }


# ---------- Routes ----------

@router.get("", response_class=HTMLResponse)
async def invoice_index(request: Request):
    # Récupère les factures émises depuis le hub compta (source_module='self_invoice')
    factures: list[dict] = []
    try:
        from self_agri_book.storage import list_ecritures
        rows = list_ecritures(source_module="self_invoice", limit=50)
        for r in rows:
            meta = {}
            if r.get("metadata_json"):
                try:
                    meta = json.loads(r["metadata_json"])
                except Exception:
                    meta = {}
            factures.append({
                "numero": r["numero_piece"],
                "client": meta.get("client", "—"),
                "date": r["date_operation"],
                "montant_ttc": r["montant_ttc"],
                "regime": meta.get("regime", ""),
                "facturx_profile": meta.get("facturx_profile", ""),
            })
    except Exception:
        factures = []

    return templates.TemplateResponse(
        request, "invoice/index.html",
        {"version": __version__, "factures": factures},
    )


def _hook_compta_vente(data: dict, pdf_bytes: bytes | None = None) -> tuple[int | None, bool]:
    """Enregistre l'auto-écriture de vente dans le hub compta self_agri_book.

    Pour une facture émise :
        Débit 411 Clients
        Crédit 701 Ventes produits finis (+ 44571 TVA collectée si applicable)

    Pour un avoir émis, le même schéma retourné : la vente au débit, le client au
    crédit. Les montants restent positifs — le sens d'une écriture est porté par le
    couple débit/crédit, jamais par un signe.

    L'écriture est verrouillée immédiatement (locked=1) et signée par
    hash_pdf (SHA256 du PDF émis). Conformité PAF CGI art. 289-VII.

    Retourne (ecriture_id, created) :
        - created=True  → nouvelle écriture
        - created=False → écriture déjà existante (dédup)
        - (None, False) si hub indisponible
    """
    if compta_save_ecriture is None:
        return None, False
    try:
        import hashlib
        regime_slug = data["regime"]["slug"]
        numero = data["facture"]["numero"]
        client_nom = data["client"]["nom"]
        nom_commercial = data["vendeur"]["nom_commercial"]
        hash_pdf = hashlib.sha256(pdf_bytes).hexdigest() if pdf_bytes else None

        # Ventilation par nature de vente : un compte PCG produit par groupe
        # (7011 végétal / 7012 animal / 7013 service). self_agri_book stocke une
        # écriture mono-compte → une écriture par compte crédit, source_id suffixé
        # du compte pour préserver la dédup (CGI art. 289-VII).
        groupes: dict[str, dict] = {}
        for l in data["lignes"]:
            compte = l.get("compte_pcg", "701")
            g = groupes.setdefault(compte, {"ht": Decimal(0), "tva": Decimal(0)})
            g["ht"] += l["total_ht"]
            g["tva"] += (l["total_ht"] * l["tva_pct"] / Decimal(100)).quantize(Decimal("0.01"))

        first_eid: int | None = None
        created_any = False
        for compte, g in groupes.items():
            ht = g["ht"]
            tva = g["tva"] if regime_slug != "franchise" else Decimal(0)
            ttc = (ht + tva).quantize(Decimal("0.01"))
            est_avoir = bool(data["facture"].get("est_avoir"))
            initiale = data["facture"].get("facture_initiale", "")
            if est_avoir:
                libelle = f"Avoir {compte} — {client_nom} (sur facture {initiale})"
                debit, credit = compte, "411"
            else:
                libelle = f"Vente {compte} — {client_nom} ({nom_commercial})"
                debit, credit = "411", compte
            eid, created = compta_save_ecriture(
                date_operation=date.today(),
                journal="VEN",
                numero_piece=numero,
                libelle=libelle,
                compte_debit=debit,
                compte_credit=credit,
                montant_ttc=ttc,
                montant_ht=ht,
                montant_tva=tva,
                source_module="self_invoice",
                source_id=f"{numero}#{compte}",
                hash_pdf=hash_pdf,
                locked=True,  # Conformité PAF : facture émise = immédiatement verrouillée
                metadata_json=json.dumps({
                    "regime": regime_slug,
                    "facturx_profile": data["facture"]["facturx_profile"],
                    "compte_pcg": compte,
                    "client": client_nom,
                    "type_code": data["facture"].get("type_code", "380"),
                    "facture_initiale": initiale,
                }),
            )
            if first_eid is None:
                first_eid = eid
            created_any = created_any or created

        # Archivage du PDF émis (conformité conservation 10 ans + inclus au backup), APRÈS les
        # écritures : archivé avant, un PDF restait sur le disque pour un document dont
        # l'écriture venait d'échouer ou d'être refusée.
        # Ne JAMAIS écraser un PDF déjà archivé → préserve le document original signé.
        # Pas en démonstration : n'importe quel visiteur y émet une facture, et chaque PDF
        # resterait sur le disque de l'instance publique.
        if pdf_bytes and numero and not selffarm_env.est_demo():
            try:
                # Le dossier que la sauvegarde lit : avec une base placée ailleurs que le
                # dossier de données, les PDF s'archivaient hors de toute sauvegarde.
                from self_backup import factures_dir
                fdir = factures_dir()
                fdir.mkdir(parents=True, exist_ok=True)
                safe = "".join(c if c.isalnum() or c in "-_." else "_" for c in str(numero))
                fpath = fdir / f"{safe}.pdf"
                if not fpath.exists():
                    fpath.write_bytes(pdf_bytes)
            except Exception:
                import logging
                logging.getLogger("selffarm.invoice").warning(
                    "Archivage PDF facture %s échoué — non bloquant", numero, exc_info=True
                )

        return first_eid, created_any
    except Exception as e:  # pragma: no cover
        import logging
        logging.getLogger("selffarm-webapp").warning("Hook compta vente KO : %s", e)
        return None, False


def _ecrire_le_document_emis(
    data: dict, pdf_bytes: bytes, est_avoir: bool, facture_initiale: str | None,
    total_ttc: Decimal,
) -> tuple[int | None, bool]:
    """Le reste de la facture rectifiée, revérifié, et l'écriture — sous un seul verrou.

    Le contrôle du reste était lu avant le rendu du PDF, qui rend la main : deux avoirs
    envoyés ensemble passaient tous deux, et 2 400 € d'avoirs s'écrivaient sur une facture de
    1 200 € (9 600 € à huit envois, mesuré par les deux relectures du lot 0.5.0 ; le renvoi
    croisé a montré que deux avoirs passaient même l'un après l'autre avant ce lot, donc que
    le contrôle d'alors ne fermait rien). Le même `await` laissait aussi un import prendre le
    verrou : l'écriture de la facture échouait, `_hook_compta_vente` avalait l'exception, et
    le document sortait numéroté, en PDF, archivé, absent des livres — 4 sur 5 mesuré.

    Le contrôle d'avant le numéro est gardé : il refuse sans consommer la série. Celui-ci est
    le filet de la course, et il consomme un numéro — un trou dans la séquence vaut mieux
    qu'un avoir en trop, verrouillé.

    En démonstration, un document rendu sans écriture est la propriété voulue au-delà du
    plafond (`ECRITURES_DEMO_MAX`) : le refus ne vaut donc qu'ailleurs."""
    from self_agri_book.storage import facture_emise, transaction

    with transaction():
        if est_avoir and facture_initiale:
            initiale = facture_emise(facture_initiale)
            if initiale is None:
                raise HTTPException(status_code=409, detail=(
                    f"« {facture_initiale} » n'est plus une facture émise par cette "
                    "installation : rien n'a été émis."))
            reste = initiale["ttc"] - initiale["avoirs_ttc"]
            if total_ttc > reste:
                raise HTTPException(status_code=409, detail=(
                    f"Cet avoir ({total_ttc} € TTC) dépasse ce qui reste de la facture "
                    f"{facture_initiale} : {reste} € — un autre avoir vient d'être émis "
                    "dessus. Rien n'a été écrit, recommence avec le montant restant."))
        ecriture_id, created = _hook_compta_vente(data, pdf_bytes=pdf_bytes)
        if ecriture_id is None and not selffarm_env.est_demo():
            raise HTTPException(status_code=503, detail=(
                "L'écriture comptable de ce document n'a pas pu être enregistrée (la base est "
                "peut-être occupée) : rien n'est émis, et le document n'est pas remis. "
                "Réessaie dans un instant."))
        return ecriture_id, created


@router.get("/nouvelle", response_class=HTMLResponse)
async def invoice_nouvelle_form(request: Request, avoir: int = 0):
    """Formulaire de saisie d'une nouvelle facture (V1), ou d'un avoir (`?avoir=1`).

    Le numéro est calculé via le compteur séquentiel DB (peek seul, pas
    d'incrément à l'affichage — l'incrément se fait au POST /creer).
    """
    today = date.today()
    est_avoir = bool(avoir)
    prefixe = _serie(est_avoir)
    try:
        from self_agri_book.storage import peek_numero_facture
        next_numero = peek_numero_facture(today.year, prefixe)
    except Exception:
        next_numero = f"{prefixe}-{today.year}-0001"
    return templates.TemplateResponse(
        request, "invoice/form.html",
        {
            "avoir": est_avoir,
            "today": today.isoformat(),
            "echeance_default": (today + timedelta(days=30)).isoformat(),
            "regimes": REGIMES,
            "taux_tva": TAUX_TVA,
            "unites_agri": UNITES_AGRI,
            "natures_vente": NATURES_VENTE,
            "next_numero": next_numero,
        },
    )


@router.post("/creer")
async def invoice_creer(request: Request):
    """Crée une facture depuis le formulaire utilisateur."""

    form = await request.form()

    # --- AVOIR ? ---
    # Un avoir emprunte TOUT le chemin de la facture : mêmes mentions, même gabarit,
    # mêmes totaux. Seuls changent sa série de numérotation, le titre du document, le
    # sens de son écriture — et l'exigence ci-dessous.
    # Vocabulaire fermé : `avoir=2` ou `avoir=yes` émettaient une FACTURE, référence ignorée.
    valeur_avoir = str(form.get("avoir", "") or "").strip().lower()
    if valeur_avoir not in ("", "0", "1", "on", "oui", "true"):
        raise HTTPException(status_code=422, detail=(
            f"Valeur du champ « avoir » inconnue : {valeur_avoir[:20]!r}. Attendu : 1 pour un "
            "avoir, rien pour une facture."))
    est_avoir = valeur_avoir in ("1", "on", "oui", "true")
    facture_initiale = str(form.get("facture_initiale", "") or "").strip()[:60]
    if est_avoir and not facture_initiale:
        raise HTTPException(status_code=422, detail=(
            "Un avoir doit porter le numéro de la facture qu'il rectifie. Sans cette "
            "référence, le document n'est pas assimilé à une facture (CGI art. 289, I-5) "
            "et son écriture ne dirait pas ce qu'elle annule."))
    date_initiale = None

    # --- VENDEUR (V1 : hardcodé, à terme stocké en config exploitation) ---
    vendeur = {
        "nom": form.get("vendeur_nom", "Mon exploitation"),
        "nom_commercial": form.get("vendeur_nom", "Mon exploitation"),
        "forme": "Entreprise individuelle",
        "activite": form.get("vendeur_activite", "Exploitation agricole"),
        "adresse": form.get("vendeur_adresse", ""),
        "cp": form.get("vendeur_cp", ""),
        "ville": form.get("vendeur_ville", ""),
        "siret": form.get("vendeur_siret", ""),
        "tva": form.get("vendeur_tva", ""),
        "ape": form.get("vendeur_ape", ""),
    }

    # --- CLIENT ---
    client = {
        "nom": form.get("client_nom", "Client"),
        "adresse": form.get("client_adresse", ""),
        "cp": form.get("client_cp", ""),
        "ville": form.get("client_ville", ""),
        "siret": form.get("client_siret", ""),
        "tva": form.get("client_tva", ""),
        "email": form.get("client_email", ""),
    }

    # --- LIGNES (jusqu'à 10) ---
    regime_key = form.get("regime", "reel")
    if regime_key not in REGIMES:      # la clé repart dans les en-têtes de la réponse
        regime_key = "reel"
    regime = REGIMES.get(regime_key, REGIMES["reel"])

    lignes: list[dict] = []
    for i in range(10):
        nom = (form.get(f"ligne_{i}_nom", "") or "").strip()
        if not nom:
            continue
        try:
            qte = int(form.get(f"ligne_{i}_qte", "1") or "1")
            pu_ht = Decimal(str(form.get(f"ligne_{i}_pu_ht", "0") or "0"))
            tva_pct_raw = form.get(f"ligne_{i}_tva_pct", "20")
            tva_pct = Decimal(str(tva_pct_raw or "20"))
        except Exception:  # ligne illisible : on l'ignore, en le disant
            log.warning("Ligne de facture %s ignorée (saisie invalide)", i, exc_info=True)
            continue
        if (not pu_ht.is_finite() or not tva_pct.is_finite() or not 0 <= pu_ht <= PRIX_MAX
                or not 0 <= tva_pct <= 100 or not 1 <= qte <= 1_000_000 or pu_ht * qte > LIGNE_MAX):
            raise HTTPException(status_code=422, detail=(
                f"Ligne {i + 1} : quantité de 1 à 1 000 000, prix positif ou nul, total de ligne d'au plus 10 millions, TVA de 0 à 100 %. "
                "Pour annuler une facture, on émet un avoir : un montant négatif n'en est pas un."))
        if regime["force_tva_pct"] is not None:
            tva_pct = regime["force_tva_pct"]
        total_ht = (pu_ht * qte).quantize(Decimal("0.01"))
        unite_code = (form.get(f"ligne_{i}_unite", "C62") or "C62").strip()
        nature = (form.get(f"ligne_{i}_nature", "vegetal") or "vegetal").strip()
        lignes.append({
            "nom": nom,
            "detail": form.get(f"ligne_{i}_detail", "") or "",
            "qte": qte,
            "unite_code": unite_code,
            "unite_symbole": SYMBOLE_UOM.get(unite_code, ""),
            "nature": nature,
            "compte_pcg": COMPTE_PCG_PAR_NATURE.get(nature, "701"),
            "pu_ht": pu_ht,
            "tva_pct": tva_pct,
            "total_ht": total_ht,
        })

    if not lignes:
        from fastapi.responses import HTMLResponse as _H
        return _H("<p style='color:red;padding:20px'>Aucune ligne saisie. <a href='/invoice/nouvelle'>retour</a></p>", status_code=400)

    # --- TOTAUX ---
    total_ht = sum(l["total_ht"] for l in lignes)
    tva_par_taux: dict[str, Decimal] = {}
    for l in lignes:
        taux = f'{l["tva_pct"]:.1f}'
        tva_par_taux.setdefault(taux, Decimal(0))
        tva_par_taux[taux] += (l["total_ht"] * l["tva_pct"] / Decimal(100)).quantize(Decimal("0.01"))
    total_tva = sum(tva_par_taux.values()) if regime["slug"] != "franchise" else Decimal(0)
    total_ttc = (total_ht + total_tva).quantize(Decimal("0.01"))

    # --- LA FACTURE RECTIFIÉE ---
    # Avant le numéro : un avoir refusé ne consomme rien de la série. Mesuré par les deux
    # relectures du lot 0.5.0 : un avoir de 4 220 € sur une facture de 42,20 €, un avoir sur une
    # facture inconnue ou sur un autre avoir partaient, numérotés et verrouillés.
    if est_avoir:
        from self_agri_book.storage import facture_emise
        initiale = facture_emise(facture_initiale)
        if initiale is None:
            raise HTTPException(status_code=422, detail=(
                f"« {facture_initiale} » n'est pas une facture émise par cette installation : un "
                "avoir ne s'émet ici que sur une facture émise ici. Vérifie le numéro, tel qu'il "
                "figure sur la facture."))
        reste = initiale["ttc"] - initiale["avoirs_ttc"]
        if total_ttc > reste:
            raise HTTPException(status_code=422, detail=(
                f"Cet avoir ({total_ttc} € TTC) dépasse ce qui reste de la facture "
                f"{facture_initiale} : {reste} € sur {initiale['ttc']} €, avoirs déjà émis "
                "déduits."))
        date_initiale = initiale["date"]

    # --- DATES & NUMÉRO ---
    today = date.today()
    try:
        date_echeance = date.fromisoformat(form.get("date_echeance", "") or (today + timedelta(days=30)).isoformat())
    except Exception:
        date_echeance = today + timedelta(days=30)

    # Numéro séquentiel DB-driven : on IGNORE la valeur du form (confiance zéro
    # côté client). Le compteur garantit la non-corruption + la non-duplication.
    # Les avoirs tiennent leur propre série (`AV`), ce que la numérotation autorise
    # quand l'activité le justifie : CGI, annexe II, art. 242 nonies A, I, 7°.
    # Pas de numéro de repli : un numéro tiré au sort sortait de la séquence, et le compteur, en
    # l'atteignant, produisait un second document du même numéro sans écriture (mesuré par une
    # relecture du lot 0.5.0, sous un lecteur qui tenait la base plus de 5 s).
    prefixe = _serie(est_avoir)
    try:
        from self_agri_book.storage import next_numero_facture
        numero = next_numero_facture(today.year, prefixe)
    except Exception:
        log.exception("Compteur de factures indisponible : rien n'est émis")
        raise HTTPException(status_code=503, detail=(
            "Le compteur des factures n'a pas répondu (la base est peut-être occupée) : rien "
            "n'a été émis, aucun numéro n'est consommé. Réessaie dans un instant.")) from None

    profile = "BASIC" if regime_key == "franchise" else "EN16931"

    mois_fr = ["janvier","février","mars","avril","mai","juin","juillet","août","septembre","octobre","novembre","décembre"]
    data = {
        "facture": {
            "numero": numero,
            "date_emission_fr": f"{today.day} {mois_fr[today.month - 1]} {today.year}",
            "date_prestation_fr": today.strftime("%d/%m/%Y"),
            "date_echeance_fr": date_echeance.strftime("%d/%m/%Y"),
            "facturx_profile": profile,
            # 381 = avoir, 380 = facture (UNTDID 1001), comme le lit `self_pa`.
            "type_code": "381" if est_avoir else "380",
            "est_avoir": est_avoir,
            "facture_initiale": facture_initiale,
            "date_initiale_fr": date_initiale.strftime("%d/%m/%Y") if date_initiale else "",
        },
        "regime": regime,
        "demo": selffarm_env.est_demo(),
        "vendeur": vendeur,
        "client": client,
        "lignes": lignes,
        "totaux": {
            "total_ht": total_ht,
            "tva_par_taux": tva_par_taux,
            "total_tva": total_tva,
            "total_ttc": total_ttc,
        },
    }

    pdf_bytes = await facture_pdf_hors_boucle(data)

    ecriture_id, ecriture_created = await run_in_threadpool(
        _ecrire_le_document_emis, data, pdf_bytes, est_avoir, facture_initiale, total_ttc,
    )

    filename = f"{numero}_{regime_key}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-Selfinvoice-Profile": profile,
            "X-Selfinvoice-Regime": regime_key,
            "X-Selfinvoice-Type": "381" if est_avoir else "380",
            "X-Selfagribook-Ecriture-Id": str(ecriture_id) if ecriture_id else "",
            "X-Selfagribook-Ecriture-Created": "true" if ecriture_created else "false",
        },
    )


@router.get("/generer-demo")
async def invoice_generer_demo(regime: str | None = None):
    _demo_only()
    """Génère une facture fictive + PDF + auto-écriture compta.

    ?regime=franchise|micro-ba|reel (sinon aléatoire)
    """

    data = _generer_facture_data(regime)

    pdf_bytes = await facture_pdf_hors_boucle(data)

    # Hook compta : auto-écriture 411/701 dans le hub self_agri_book
    ecriture_id, ecriture_created = _hook_compta_vente(data, pdf_bytes=pdf_bytes)

    filename = f"{data['facture']['numero']}_{data['regime']['slug']}.pdf"
    return Response(
        content=pdf_bytes,
        media_type="application/pdf",
        headers={
            "Content-Disposition": f'inline; filename="{filename}"',
            "X-Selfinvoice-Profile": data["facture"]["facturx_profile"],
            "X-Selfinvoice-Regime": data["regime"]["slug"],
            "X-Selfagribook-Ecriture-Id": str(ecriture_id) if ecriture_id else "",
            "X-Selfagribook-Ecriture-Created": "true" if ecriture_created else "false",
        },
    )
