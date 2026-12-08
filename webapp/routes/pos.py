"""Route SelfPOS — Caisse marché PWA.

Endpoints :
- GET  /pos                          → liste sessions + bouton "Nouveau marché"
- GET  /pos/produits                 → CRUD catalogue
- POST /pos/produits/new
- POST /pos/produits/{id}/toggle
- POST /pos/produits/{id}/delete
- POST /pos/sessions/new
- GET  /pos/sessions/{id}            → page caisse
- POST /pos/sessions/{id}/vente      → enregistre une vente (form)
- POST /pos/sessions/{id}/cloturer   → clôt + écriture compta
- GET  /pos/sessions/{id}/recap      → récap post-clôture
- POST /api/pos/sessions/{id}/sync   → endpoint JSON pour service worker (batch ventes offline)
"""

from __future__ import annotations

import base64
import json
import logging
from datetime import UTC, date, datetime
from pathlib import Path
from typing import Any

import selffarm_env
from fastapi import APIRouter, Form, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from self_agri_book.storage import PlafondDemonstration, transaction
from self_pos.chargement import list_chargement, replace_chargement
from self_pos.collectifs import (
    create_depot,
    deactivate_collectif,
    list_collectifs,
    list_sessions_collectif,
    save_collectif,
)
from self_pos.residus import (
    confirm_stock_revue,
    list_residus,
    list_stock_a_reviewer,
    replace_residus,
    update_residu_status,
)
from self_pos.seed import seed_demo_if_needed, seed_if_empty
from self_pos.services import cloture_session
from self_pos.storage import (
    create_session,
    delete_produit,
    get_session,
    get_session_ouverte,
    identifiants_des_ventes,
    list_produits,
    list_sessions,
    list_ventes,
    recalculer_totaux_session,
    save_produit,
    save_vente,
    session_par_origine,
    toggle_produit,
)

from webapp import __version__
from webapp.journal import pour_le_journal

log = logging.getLogger(__name__)

# Un export de marché tient en quelques dizaines de kilo-octets.
IMPORT_MARCHE_MAX = 8 * 1024 * 1024

# L'envoi de la file hors-ligne de la caisse. La borne du nombre de ventes tient le coût de
# l'écriture, celle du corps tient ce qui est lu : les deux sont nécessaires, un corps court
# pouvant porter des milliers de ventes minimales (9 Kio pour 3 000).
SYNC_CAISSE_MAX = 1024 * 1024
SYNC_VENTES_MAX = 2000

router = APIRouter(tags=["pos"])
# Les routes du TÉLÉPHONE. Elles seules composent l'application que le réseau reçoit
# (`webapp/main.py`, `app_telephone`) : une route inscrite sur `router` n'existe pas pour
# un appareil du réseau, et l'ouvrir demande de l'écrire ici, où le diff la montre.
router_telephone = APIRouter(tags=["pos-telephone"])

TEMPLATES_DIR = Path(__file__).parent.parent / "templates"
templates = Jinja2Templates(directory=str(TEMPLATES_DIR))


def _heure_locale(iso) -> str:
    """Une date enregistrée en UTC, dite à l'heure de la machine : « 03/12 06:17 ». Le registre
    des appareils l'écrivait telle quelle : un téléphone présenté à 06:17 s'affichait à 05:17."""
    try:
        return datetime.fromisoformat(str(iso)).astimezone().strftime("%d/%m %H:%M")
    except (TypeError, ValueError):
        return ""


def _code_appareil(appareil) -> str:
    from self_pos.devices import code_de_verification
    return code_de_verification(appareil)


templates.env.filters["heure_locale"] = _heure_locale
templates.env.filters["code_appareil"] = _code_appareil


# ============================================================
# Page d'accueil POS
# ============================================================

@router.get("/pos", response_class=HTMLResponse)
async def pos_index(request: Request):
    """Liste sessions historiques + mini-stats + accès rapide session ouverte."""
    # En démo publique, toute arrivée sur SelfPOS montre la vitrine split PC+mobile.
    # Le mode "embed" (iframe de la vitrine) est rendu STICKY via cookie : une fois
    # dans l'iframe, la navigation interne reste en mode caisse et ne reboucle plus
    # vers /pos/demo (sinon le split se ré-affiche dans l'iframe → récursion).
    embed = (
        request.query_params.get("embed") == "1"
        or request.cookies.get("pos_embed") == "1"
    )
    if selffarm_env.est_demo() and not embed:
        return RedirectResponse("/pos/demo", status_code=302)
    seed_if_empty()  # idempotent — première visite seed le catalogue
    from self_agri_book.exploitation import get_exploitation
    from self_pos.stats import stats_globales_pos
    exp = get_exploitation()
    seuil_jours = int(exp.get("stock_revue_jours", 7)) if exp else 7
    response = templates.TemplateResponse(
        request, "pos/index.html",
        {
            "version": __version__,
            "sessions": list_sessions(),
            "session_ouverte": get_session_ouverte(),
            "nb_produits": len(list_produits(actifs_only=True)),
            "today": date.today().isoformat(),
            "kpis": stats_globales_pos(),
            "nb_stock_a_reviewer": len(list_stock_a_reviewer(seuil_jours)),
        },
    )
    if request.query_params.get("embed") == "1":
        # Pose le cookie sticky uniquement à l'entrée de l'iframe (caisse PC).
        response.set_cookie("pos_embed", "1", max_age=3600, samesite="lax")
    return response


# ============================================================
# Vitrine split-screen : caisse PC + app mobile côte à côte
# ============================================================

@router.get("/pos/demo", response_class=HTMLResponse)
async def pos_demo_split(request: Request):
    """Vitrine : la caisse PC (/pos) et l'app mobile (/pos/mobile) affichées
    côte à côte en iframes live (même origine). Montre que SelfPOS = les deux."""
    seed_demo_if_needed()
    return templates.TemplateResponse(
        request, "pos/demo_split.html",
        {"version": __version__},
    )


@router.post("/pos/demo/reset")
async def pos_demo_reset():
    """Bac à sable : remet la démo à zéro (mode démo strict, no-op sinon)."""
    from self_pos.seed import reset_demo_activity
    reset_demo_activity()
    return RedirectResponse("/pos/demo", status_code=303)


# ============================================================
# Catalogue produits
# ============================================================

@router.get("/pos/produits", response_class=HTMLResponse)
async def pos_produits(request: Request):
    return templates.TemplateResponse(
        request, "pos/produits.html",
        {
            "version": __version__,
            "produits": list_produits(actifs_only=False),
        },
    )


def _emoji(saisi: str) -> str | None:
    """Le pictogramme d'un produit : quelques caractères, sans rien qu'une page puisse lire
    comme du balisage. La caisse et le téléphone l'insèrent dans leur HTML."""
    propre = saisi.strip()
    if not propre or len(propre) > 16 or any(c in "<>&\"'`" or ord(c) < 32 for c in propre):
        return None
    return propre


@router.post("/pos/produits/new")
async def pos_produit_new(
    nom: str = Form(...),
    prix_unitaire: float = Form(..., ge=0, le=1_000_000, allow_inf_nan=False),
    unite: str = Form("pièce"),
    categorie: str = Form(""),
    emoji: str = Form(""),
):
    try:
        save_produit({
            "nom": nom.strip(),
            "prix_unitaire": float(prix_unitaire),
            "unite": unite.strip() or "pièce",
            "categorie": categorie.strip() or None,
            "emoji": _emoji(emoji),
            "actif": 1,
        })
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url="/pos/produits", status_code=303)


@router.post("/pos/produits/{produit_id}/toggle")
async def pos_produit_toggle(produit_id: int):
    toggle_produit(produit_id)
    return RedirectResponse(url="/pos/produits", status_code=303)


@router.post("/pos/produits/{produit_id}/delete")
async def pos_produit_delete(produit_id: int):
    delete_produit(produit_id)
    return RedirectResponse(url="/pos/produits", status_code=303)


# ============================================================
# Sessions de marché
# ============================================================

@router.post("/pos/sessions/new")
async def pos_session_new(
    date_marche: str = Form(...),
    lieu: str = Form(...),
    notes: str = Form(""),
):
    """Crée une session puis redirige vers la caisse."""
    # Empêche multi-session ouverte simultanée
    en_cours = get_session_ouverte()
    if en_cours:
        return RedirectResponse(url=f"/pos/sessions/{en_cours['id']}", status_code=303)
    try:
        session = create_session(date_marche.strip(), lieu.strip(), notes.strip() or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=f"/pos/sessions/{session['id']}", status_code=303)


@router.get("/pos/sessions/{session_id}", response_class=HTMLResponse)
async def pos_session_caisse(request: Request, session_id: int):
    """Page caisse en cours OU récap si cloturée."""
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session introuvable")
    if session["statut"] == "cloturee":
        return RedirectResponse(url=f"/pos/sessions/{session_id}/recap", status_code=303)
    return templates.TemplateResponse(
        request, "pos/caisse.html",
        {
            "version": __version__,
            "session": session,
            "produits": list_produits(actifs_only=True),
            "ventes": list_ventes(session_id),
        },
    )


@router.get("/pos/sessions/{session_id}/recap", response_class=HTMLResponse)
async def pos_session_recap(request: Request, session_id: int):
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session introuvable")
    return templates.TemplateResponse(
        request, "pos/recap.html",
        {
            "version": __version__,
            "session": session,
            "ventes": list_ventes(session_id),
            "chargement": list_chargement(session_id),
            "residus": list_residus(session_id=session_id, active_only=False),
            "deja": request.query_params.get("deja") == "1",
            "absentes": _entier_ou_zero(request.query_params.get("absentes")),
        },
    )


@router.post("/pos/sessions/{session_id}/vente")
async def pos_session_vente(
    request: Request,
    session_id: int,
    lignes_json: str = Form(...),
    total_ttc: float = Form(..., ge=0, le=1_000_000, allow_inf_nan=False),
    mode_paiement: str = Form(...),
    details_paiement_json: str = Form(""),
    client_libelle: str = Form(""),
    offline_uuid: str = Form(""),
):
    """Enregistre 1 vente. Appelé depuis la page caisse (form POST + redirect 303)."""
    try:
        lignes = json.loads(lignes_json)
        details = json.loads(details_paiement_json) if details_paiement_json else None
    except json.JSONDecodeError as e:
        raise HTTPException(status_code=400, detail=f"JSON invalide : {e}")
    try:
        save_vente(
            session_id=session_id,
            lignes=lignes,
            total_ttc=float(total_ttc),
            mode_paiement=mode_paiement.strip(),
            details_paiement=details,
            client_libelle=client_libelle.strip() or None,
            offline_uuid=offline_uuid.strip() or None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=f"/pos/sessions/{session_id}", status_code=303)


@router.post("/pos/sessions/{session_id}/cloturer")
async def pos_session_cloturer(session_id: int):
    try:
        result = cloture_session(session_id)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    log.info("Clôture POS session #%s → écriture compta #%s", session_id, result.get("ecriture_id"))
    return RedirectResponse(url=f"/pos/sessions/{session_id}/recap", status_code=303)


# ============================================================
# API JSON — sync offline service worker
# ============================================================

@router.post("/api/pos/sessions/{session_id}/sync")
async def api_pos_sync(session_id: int, request: Request):
    """Reçoit un lot de ventes hors-ligne de la caisse, en JSON. Idempotent par `offline_uuid`.

    Le corps est borné et lu par `_corps_json`, et les ventes s'écrivent dans un fil. La route
    lisait tout un corps sans plafond et appelait `save_vente` depuis la boucle du serveur ;
    mesuré par la relecture croisée du lot 0.5.0, sur la démonstration publique où elle est
    servie à l'anonyme : le gel est linéaire dès la première vente, environ 9 ms chacune —
    1 000 ventes (3 Kio de corps) tenaient le serveur 8,66 s et 3 000 (9 Kio) 27,1 s, le
    `/healthz` d'un autre visiteur attendant autant ; un corps de 64 Mio était lu en entier
    (pic mémoire de 90 à 350 Mio). Le nombre de ventes par envoi est borné, et le plafond de
    démonstration porte désormais aussi sur les ventes (`self_pos.storage`) : il ne couvrait
    que les écritures comptables, et 2 500 ventes s'écrivaient après son refus."""
    donnees = await _corps_json(request, SYNC_CAISSE_MAX)
    ventes_payload = donnees.get("ventes", [])
    if not isinstance(ventes_payload, list):
        raise HTTPException(status_code=400, detail="Champ 'ventes' attendu en liste")
    if len(ventes_payload) > SYNC_VENTES_MAX:
        raise HTTPException(
            status_code=413,
            detail=f"Au plus {SYNC_VENTES_MAX} ventes par envoi : découpe la file.",
            headers=_FERMER,
        )
    return await run_in_threadpool(_ecrire_les_ventes_hors_ligne, session_id, ventes_payload)


def _ecrire_les_ventes_hors_ligne(session_id: int, ventes_payload: list) -> JSONResponse:
    """Les ventes d'un envoi, écrites hors de la boucle du serveur.

    Chaque erreur dit si elle est `definitif`. Une vente que sa forme condamne ne sera jamais
    écrite : la caisse doit la retirer de sa file. Une base occupée ou un plafond atteint sont
    transitoires : la file doit alors être gardée. Sans cette distinction, garder la file sur
    tout refus aurait remplacé la perte des ventes par une caisse qui réessaie sans fin une
    vente illisible."""
    results: list[dict[str, Any]] = []
    errors: list[dict[str, Any]] = []
    for v in ventes_payload:
        if not isinstance(v, dict):
            errors.append({"offline_uuid": None, "error": "vente illisible : objet attendu",
                           "definitif": True})
            continue
        try:
            saved = save_vente(
                session_id=session_id,
                lignes=v.get("lignes", []),
                total_ttc=v.get("total_ttc", 0),
                mode_paiement=v.get("mode_paiement", "especes"),
                details_paiement=v.get("details_paiement"),
                client_libelle=v.get("client_libelle"),
                offline_uuid=v.get("offline_uuid"),
            )
            results.append({"offline_uuid": v.get("offline_uuid"), "id": saved.get("id"), "ok": True})
        except ValueError as e:
            # Validation : la forme de la vente la condamne, la réessayer ne changera rien.
            errors.append({"offline_uuid": v.get("offline_uuid"), "error": str(e),
                           "definitif": True})
        except Exception as e:
            errors.append({"offline_uuid": v.get("offline_uuid"), "error": str(e),
                           "definitif": False})
    if not results and any(not e.get("definitif") for e in errors):
        # Rien n'a été écrit, et au moins un refus peut encore réussir : la réponse doit le
        # dire par son statut. La caisse ne garde sa file que sur une réponse refusée — sous
        # un 200 elle la jetait, et les ventes qu'une base occupée venait de refuser étaient
        # perdues.
        return JSONResponse(
            {"results": results, "errors": errors, "count": 0}, status_code=409,
        )
    return JSONResponse({"results": results, "errors": errors, "count": len(results)})


@router.get("/api/pos/sessions/{session_id}/ventes")
async def api_pos_ventes(session_id: int):
    """Liste des ventes (utile pour réconcilier l'UI offline → online)."""
    if not get_session(session_id):
        raise HTTPException(status_code=404, detail="Session introuvable")
    return JSONResponse({"ventes": list_ventes(session_id)})


# ============================================================
# V0.3 — Export catalogue pour PWA mobile
# ============================================================

@router.get("/api/pos/catalogue-export")
async def api_pos_catalogue_export():
    """Export du catalogue produits actifs au format JSON compatible PWA mobile."""
    from datetime import datetime
    produits = list_produits(actifs_only=True)
    return JSONResponse({
        "format": "selffarm-pos-catalogue",
        "version": "0.3.0",
        "exported_at": datetime.now().isoformat(timespec="seconds"),
        "produits": [
            {
                "id": p["id"],
                "nom": p["nom"],
                "prix_unitaire": p["prix_unitaire"],
                "unite": p["unite"],
                "categorie": p.get("categorie"),
                "emoji": p.get("emoji"),
                "actif": bool(p.get("actif", 1)),
                "ordre": p.get("ordre", 0),
            }
            for p in produits
        ],
    })


@router.get("/pos/catalogue-export", response_class=HTMLResponse)
async def pos_catalogue_export_page(request: Request):
    """Page de téléchargement du catalogue pour la PWA mobile."""
    produits = list_produits(actifs_only=True)
    return templates.TemplateResponse(
        request, "pos/catalogue_export.html",
        {"version": __version__, "produits": produits},
    )


# ============================================================
# V0.3 — Import retour marché depuis PWA mobile
# ============================================================

@router.get("/pos/import-marche", response_class=HTMLResponse)
async def pos_import_marche_page(request: Request):
    """Page d'upload du fichier marché exporté depuis la PWA mobile."""
    return templates.TemplateResponse(
        request, "pos/import_marche.html",
        {"version": __version__},
    )


def _origine_du_marche(data: dict) -> str | None:
    """Ce qui identifie un marché venu d'un téléphone : l'appareil, et l'heure à laquelle la
    session y a été ouverte. Un fichier qui ne les porte pas n'a pas d'origine, et chacun de
    ses imports crée sa session, comme avant."""
    appareil = data.get("device_uuid")
    ouvert = (data.get("session") or {}).get("started_at")
    if not (isinstance(appareil, str) and isinstance(ouvert, str)):
        return None
    appareil, ouvert = appareil.strip(), ouvert.strip()
    if not appareil or not ouvert or len(appareil) > 100 or len(ouvert) > 40:
        return None
    return f"{appareil}|{ouvert}"


def _entier_ou_zero(texte) -> int:
    return int(texte) if isinstance(texte, str) and texte.isdigit() and len(texte) < 7 else 0


def _date_du_marche(session_data: dict) -> str:

    """La date du marché, qui sera celle de son écriture comptable. Elle vient du fichier :
    une relecture indépendante du lot 0.5.0 a fait inscrire un marché au 01/06/2019, dans un
    exercice clos. Admise du 1er janvier de l'an passé jusqu'à demain : un jour de marge pour
    un téléphone dont l'horloge ou le fuseau devance le PC."""
    from datetime import timedelta
    brute = session_data.get("date_marche") or date.today().isoformat()
    try:
        jour = date.fromisoformat(str(brute))
    except ValueError:
        raise HTTPException(status_code=400, detail=f"Date de marché invalide : {brute!r}") from None
    aujourd_hui = date.today()
    plus_ancienne, plus_recente = date(aujourd_hui.year - 1, 1, 1), aujourd_hui + timedelta(days=1)
    if not plus_ancienne <= jour <= plus_recente:
        raise HTTPException(status_code=400, detail=(
            f"Date de marché hors des bornes : {jour.isoformat()}. Un marché se date entre le "
            f"{plus_ancienne.strftime('%d/%m/%Y')} et le {plus_recente.strftime('%d/%m/%Y')} — "
            "vérifie la date du téléphone."))
    return jour.isoformat()


def _importer_marche(data) -> tuple[int, bool, int]:
    """Importe un marché exporté par le téléphone. Rend l'identifiant de sa session, si ce
    marché était déjà enregistré — auquel cas rien n'est ajouté —, et combien de ventes du
    fichier n'y figurent pas.

    Tout l'import est une seule transaction : une coupure en plein import n'en laisse rien,
    et le fichier, rejoué, s'importe en entier. Une relecture du lot 0.5.0 a mesuré l'état
    d'avant : une session close sur 2 ventes sur 10, puis « déjà enregistré » à chaque rejeu.
    Deux dépôts simultanés du même marché se succèdent : le second trouve le premier clos."""
    # Toute la forme se contrôle AVANT la création de la session : un fichier refusé à
    # mi-chemin laissait une session ouverte, qui captait ensuite les nouvelles ventes.
    if not isinstance(data, dict) or data.get("format") != "selffarm-pos-marche":
        raise HTTPException(status_code=400, detail="Format de fichier invalide (selffarm-pos-marche attendu)")
    session_data = data.get("session", {})
    if not isinstance(session_data, dict):
        raise HTTPException(status_code=400, detail="Champ 'session' attendu en objet")
    for champ in ("chargement", "ventes", "residus"):
        lignes = data.get(champ, [])
        if not isinstance(lignes, list) or not all(isinstance(x, dict) for x in lignes):
            raise HTTPException(status_code=400, detail=f"Champ '{champ}' attendu en liste d'objets")
    date_marche = _date_du_marche(session_data)
    lieu = session_data.get("lieu") or "Marché mobile"
    notes_extra = session_data.get("notes") or ""
    origine = _origine_du_marche(data)

    with transaction():
        deja = session_par_origine(origine) if origine else None
        if deja is not None and deja.get("statut") == "cloturee":
            connues = identifiants_des_ventes(deja["id"])
            absentes = sum(1 for v in data.get("ventes", [])
                           if v.get("offline_uuid") and v.get("offline_uuid") not in connues)
            log.info("Marché déjà enregistré (session #%s) : rien n'est recréé, %d vente(s) du "
                     "fichier absente(s)", deja["id"], absentes)
            return deja["id"], True, absentes
        if deja is not None:
            # Une session d'origine encore ouverte vient d'un import d'avant cette transaction,
            # interrompu : il reprend, et les ventes déjà là sont reconnues à leur identifiant.
            session_id = deja["id"]
        else:
            try:
                session_id = create_session(date_marche, lieu, notes_extra or None, origine=origine)["id"]
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e)) from None
        summary = {"session_id": session_id, "ventes_creees": 0, "ventes_dedup": 0,
                   "chargement_lignes": 0, "residus_lignes": 0,
                   "ecriture_compta_id": None, "total_ttc": 0.0}
        try:
            _importer_contenu(session_id, data, summary)
        except HTTPException:
            raise
        except Exception as e:
            log.warning("Import de marché refusé, rien n'est enregistré : %s",
                        pour_le_journal(str(e)))
            raise HTTPException(status_code=400, detail="Fichier de marché illisible : une valeur "
                                "n'a pas la forme attendue") from None
        try:
            cloture_result = cloture_session(session_id)
        except PlafondDemonstration:
            raise
        except Exception:
            log.exception("Clôture après import-marche échouée : rien n'est enregistré")
            raise HTTPException(status_code=500, detail="La clôture du marché a échoué : rien n'a "
                                "été enregistré, le fichier peut être importé à nouveau.") from None
        summary["ecriture_compta_id"] = cloture_result.get("ecriture_id")
        summary["total_ttc"] = cloture_result.get("total_ttc", summary["total_ttc"])

    log.info("Import marché session #%s : %d ventes, %d chargement, %d résidus, écriture #%s",
             session_id, summary["ventes_creees"], summary["chargement_lignes"],
             summary["residus_lignes"], summary["ecriture_compta_id"])
    return session_id, False, 0


@router.post("/pos/import-marche")
async def pos_import_marche(request: Request):
    """Importe un fichier marché JSON depuis la PWA mobile.

    Crée :
    - 1 session pos_session (cloturee)
    - N pos_chargement
    - N pos_vente (avec dédup offline_uuid)
    - N pos_residu_marche
    - 1 écriture compta agrégée (411/701) via cloture_session
    """
    form = await request.form()
    upload = form.get("file")
    if not upload or not hasattr(upload, "read"):
        raise HTTPException(status_code=400, detail="Fichier manquant")
    raw = await upload.read(IMPORT_MARCHE_MAX + 1)
    if len(raw) > IMPORT_MARCHE_MAX:
        raise HTTPException(status_code=413, detail="Fichier trop gros pour un export de marché")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError) as e:
        raise HTTPException(status_code=400, detail=f"JSON invalide : {type(e).__name__}")

    session_id, deja, absentes = await run_in_threadpool(_importer_marche, data)
    suite = f"?deja=1&absentes={absentes}" if deja and absentes else ("?deja=1" if deja else "")
    return RedirectResponse(url=f"/pos/sessions/{session_id}/recap{suite}", status_code=303)


def _importer_contenu(session_id: int, data: dict, summary: dict) -> None:
    # Chargement
    chargement = data.get("chargement", [])
    if chargement and isinstance(chargement, list):
        summary["chargement_lignes"] = replace_chargement(session_id, chargement)

    # Ventes (dédup via offline_uuid)
    ventes = data.get("ventes", [])
    if ventes and isinstance(ventes, list):
        for v in ventes:
            try:
                saved = save_vente(
                    session_id=session_id,
                    lignes=v.get("lignes", []),
                    total_ttc=v.get("total_ttc", 0),
                    mode_paiement=v.get("mode_paiement", "especes"),
                    details_paiement=v.get("details_paiement"),
                    client_libelle=v.get("client_libelle"),
                    offline_uuid=v.get("offline_uuid"),
                    recalculer_totaux=False,
                )
                # save_vente retourne dict ; pas de flag explicit dédup mais pas grave pour le récap
                summary["ventes_creees"] += 1
                summary["total_ttc"] += float(saved.get("total_ttc", 0))
            except ValueError as e:
                log.warning("Vente ignorée import-marche : %s", pour_le_journal(str(e)))
                continue
        recalculer_totaux_session(session_id)

    # Résidus
    residus = data.get("residus", [])
    if residus and isinstance(residus, list):
        summary["residus_lignes"] = replace_residus(session_id, residus)



# ============================================================
# V0.3 — Stock résiduel : revue hebdo
# ============================================================

@router.get("/pos/stock-revue", response_class=HTMLResponse)
async def pos_stock_revue(request: Request):
    """Page de revue du stock résiduel des marchés précédents."""
    seed_demo_if_needed()
    from self_agri_book.exploitation import get_exploitation
    exp = get_exploitation()
    seuil_jours = int(exp.get("stock_revue_jours", 7)) if exp else 7
    all_stock = list_residus(status="stock", active_only=True)
    a_reviewer = list_stock_a_reviewer(seuil_jours)
    return templates.TemplateResponse(
        request, "pos/stock_revue.html",
        {
            "version": __version__,
            "all_stock": all_stock,
            "a_reviewer": a_reviewer,
            "seuil_jours": seuil_jours,
        },
    )


@router.post("/pos/residus/{residu_id}/confirm-stock")
async def pos_residu_confirm_stock(residu_id: int):
    confirm_stock_revue(residu_id)
    return RedirectResponse(url="/pos/stock-revue", status_code=303)


@router.post("/pos/residus/{residu_id}/reclasser")
async def pos_residu_reclasser(
    residu_id: int,
    new_status: str = Form(...),
    destination: str = Form(""),
    notes: str = Form(""),
):
    try:
        update_residu_status(
            residu_id,
            new_status.strip(),
            destination.strip() or None,
            notes.strip() or None,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url="/pos/stock-revue", status_code=303)


# ============================================================
# V0.3 — Points de vente collectifs (magasins producteurs)
# ============================================================

@router.get("/pos/collectifs", response_class=HTMLResponse)
async def pos_collectifs_index(request: Request):
    """Liste des magasins points de vente collectifs."""
    collectifs = list_collectifs(active_only=False)
    sessions = list_sessions_collectif(limit=20)
    return templates.TemplateResponse(
        request, "pos/collectifs/index.html",
        {
            "version": __version__,
            "collectifs": collectifs,
            "sessions": sessions,
        },
    )


@router.post("/pos/collectifs/new")
async def pos_collectif_new(
    nom: str = Form(...),
    adresse: str = Form(""),
    convention: str = Form("depot_vente"),
    commission_pct: str = Form(""),
    jour_recap: str = Form(""),
    contact: str = Form(""),
    notes: str = Form(""),
):
    try:
        save_collectif({
            "nom": nom.strip(),
            "adresse": adresse.strip() or None,
            "convention": convention,
            "commission_pct": float(commission_pct) if commission_pct.strip() else None,
            "jour_recap": int(jour_recap) if jour_recap.strip() else None,
            "contact": contact.strip() or None,
            "notes": notes.strip() or None,
            "active": True,
        })
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url="/pos/collectifs", status_code=303)


@router.post("/pos/collectifs/{collectif_id}/deactivate")
async def pos_collectif_deactivate(collectif_id: int):
    deactivate_collectif(collectif_id)
    return RedirectResponse(url="/pos/collectifs", status_code=303)


@router.post("/pos/collectifs/{collectif_id}/depot")
async def pos_collectif_depot_new(
    collectif_id: int,
    date_depot: str = Form(...),
    notes: str = Form(""),
):
    try:
        session = create_depot(collectif_id, date_depot, notes.strip() or None)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    return RedirectResponse(url=f"/pos/sessions/{session['id']}/chargement", status_code=303)


@router.get("/pos/sessions/{session_id}/chargement", response_class=HTMLResponse)
async def pos_session_chargement(request: Request, session_id: int):
    """Page saisie du chargement (dépôt collectif ou prepa marché)."""
    session = get_session(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session introuvable")
    chargement = list_chargement(session_id)
    produits = list_produits(actifs_only=True)
    return templates.TemplateResponse(
        request, "pos/chargement.html",
        {
            "version": __version__,
            "session": session,
            "chargement": chargement,
            "produits": produits,
        },
    )


@router_telephone.get("/pos/mobile", response_class=HTMLResponse)
async def pos_mobile(request: Request):
    """PWA mobile autonome — single-page, IndexedDB, offline-first. La page ne porte pas la
    version : servie à tout visiteur du réseau, elle lui disait quelle version attaquer."""
    return templates.TemplateResponse(request, "pos/mobile.html", {})


@router_telephone.get("/api/pos/version")
async def api_pos_version(request: Request):
    """La version du PC, pour un téléphone appairé et confirmé seulement."""
    _appareil_ou_refus(request)
    return JSONResponse({"version": __version__})


@router.get("/pos/stats", response_class=HTMLResponse)
async def pos_stats(request: Request):
    """Statistiques produits : top vendus, CA, évolution, taux invendu."""
    seed_demo_if_needed()
    from self_pos.stats import get_all_stats
    return templates.TemplateResponse(
        request, "pos/stats.html",
        {"version": __version__, "stats": get_all_stats()},
    )


def _classify_interface(iface: str) -> dict:
    """Classe une interface réseau par type + stabilité.

    Stabilité décroissante : Ethernet câblé > USB tethering > WiFi.
    """
    if iface.startswith(("eno", "enp", "ens", "eth")):
        return {"type": "ethernet", "label": "🔌 Filaire (Ethernet)", "stable": True, "priority": 0}
    if iface.startswith(("enx", "usb")):
        return {"type": "usb", "label": "🔌 Filaire (USB / tél)", "stable": True, "priority": 1}
    if iface.startswith(("wl", "wlan", "wlo", "wlp", "wifi")):
        return {"type": "wifi", "label": "📶 WiFi (peut décrocher)", "stable": False, "priority": 2}
    return {"type": "autre", "label": "🔗 Réseau", "stable": False, "priority": 3}


def _detect_lan_ips() -> list[dict]:
    """Détecte les IPs LAN du PC + classe par type/stabilité.

    Priorise Ethernet > USB tethering > WiFi. Skip libvirt/docker/loopback.
    Couvre tous les cas : box maison, PC hotspot, tel hotspot WiFi, USB tethering.
    """
    import socket

    import psutil

    SKIP_PREFIX = ("lo", "virbr", "docker", "br-", "veth", "tun", "tap")
    out: list[dict] = []
    try:
        addrs = psutil.net_if_addrs()
        for iface, snics in addrs.items():
            if iface.startswith(SKIP_PREFIX):
                continue
            for snic in snics:
                if snic.family != socket.AF_INET:
                    continue
                ip = snic.address
                if ip.startswith("127."):
                    continue
                cls = _classify_interface(iface)
                out.append({
                    "interface": iface,
                    "ip": ip,
                    "type": cls["type"],
                    "label": cls["label"],
                    "stable": cls["stable"],
                    "priority": cls["priority"],
                })
    except Exception:
        log.exception("Détection IPs LAN échouée")
    out.sort(key=lambda x: (x["priority"], x["interface"]))
    return out


@router.get("/pos/mode-marche", response_class=HTMLResponse)
async def pos_mode_marche(request: Request):
    """Page d'aide hotspot : détecte IP PC, génère QR pour scan tel."""
    return templates.TemplateResponse(
        request, "pos/mode_marche.html",
        {"version": __version__},
    )


@router_telephone.get("/api/pos/health")
async def api_pos_health(request: Request):
    """Le point vert ou rouge de la caisse du téléphone. Hors de la machine, la réponse ne
    dit que « ok » : ni l'application, ni sa version."""
    if not request.scope.get("state", {}).get("machine"):
        return JSONResponse({"ok": True})
    return JSONResponse({"ok": True, "app": "selffarm-lite", "version": __version__, "pos_ready": True})


def _hors_demonstration() -> None:
    """Ferme en démonstration ce qui décrit le serveur ou touche au coffre : l'instance
    publique délivrait à tout visiteur un jeton d'appairage — donc la clé du coffre, puis la
    base — et l'adresse de ses interfaces réseau."""
    if selffarm_env.est_demo():
        raise HTTPException(status_code=404, detail="Indisponible sur la démonstration publique.")


@router.get("/api/pos/hotspot-status")
async def api_pos_hotspot_status():
    """Détecte les IPs LAN du PC, classées par stabilité. Recommande la plus stable."""
    _hors_demonstration()
    ips = _detect_lan_ips()
    # ips déjà trié : ethernet > usb > wifi. La 1ʳᵉ stable = recommandée.
    recommended = next((i for i in ips if i["stable"]), ips[0] if ips else None)
    return JSONResponse({
        "ips": [
            {**i, "pwa_url": f"http://{i['ip']}:8003/pos/mobile"}
            for i in ips
        ],
        "recommended_ip": recommended["ip"] if recommended else None,
        "any_lan": len(ips) > 0,
    })


@router.get("/api/pos/qr-code")
async def api_pos_qr_code(url: str | None = None):
    """Génère un QR SVG de l'URL fournie (ou IP courante par défaut)."""
    _hors_demonstration()
    from io import BytesIO

    import segno
    if not url:
        ips = _detect_lan_ips()
        if not ips:
            raise HTTPException(status_code=404, detail="Aucune IP LAN détectée")
        url = f"http://{ips[0]['ip']}:8003/pos/mobile"
    qr = segno.make(url, error="m")
    buf = BytesIO()
    qr.save(buf, kind="svg", scale=8, dark="#0a0f0d", light="#ffffff", border=2)
    return HTMLResponse(buf.getvalue().decode("utf-8"), media_type="image/svg+xml")


# ── Coffre de sauvegarde mobile : appairage (Lot C, Partie D) ────────────────
EN_TETE_APPAREIL = "x-selffarm-appareil"
CORPS_APPAIRAGE_MAX = 4096
DEPOT_MARCHE_MAX = IMPORT_MARCHE_MAX


_FERMER = {"Connection": "close"}      # un refus ne laisse pas le serveur vider le reste du corps


async def _corps_json(request: Request, plafond: int):
    """Le corps JSON d'une requête du téléphone, de longueur annoncée et bornée : hors de
    la machine, rien n'est lu sans plafond.

    La borne ne dépend plus du lecteur HTTP qui sert l'application. Mesuré le 04/12/2026 en
    voisin du réseau, avec `Content-Length: 2` et un corps envoyé par morceaux : `httptools`
    refuse d'entrée, mais `h11` laissait passer, et la route lisait 64 Mio en 11 s avant de
    répondre 400 (la relecture indépendante du lot 0.5.0 a mesuré un pic de 290 Mo). La caisse
    n'envoie jamais de corps par morceaux : il est refusé ; et le corps est lu morceau par
    morceau, jamais au-delà de ce qui a été annoncé."""
    if request.headers.get("transfer-encoding"):
        raise HTTPException(status_code=411, detail="Longueur du corps requise", headers=_FERMER)
    annonce = request.headers.get("content-length", "")
    if not annonce.isdigit():
        raise HTTPException(status_code=411, detail="Longueur du corps requise", headers=_FERMER)
    attendu = int(annonce)
    if attendu > plafond:
        raise HTTPException(status_code=413, detail="Corps trop gros", headers=_FERMER)
    recu = bytearray()
    async for morceau in request.stream():
        recu += morceau
        if len(recu) > attendu:
            raise HTTPException(status_code=413, detail="Corps plus long qu'annoncé", headers=_FERMER)
    try:
        donnees = json.loads(bytes(recu))
    except (ValueError, RecursionError):
        raise HTTPException(status_code=400, detail="JSON invalide") from None
    if not isinstance(donnees, dict):
        raise HTTPException(status_code=400, detail="Objet JSON attendu")
    return donnees


def _appareil_ou_refus(request: Request) -> str:
    """L'appareil appairé ET confirmé qui présente son secret, sinon 401."""
    from self_pos.devices import appareil_confirme
    appareil = appareil_confirme(request.headers.get(EN_TETE_APPAREIL))
    if appareil is None:
        raise HTTPException(status_code=401, detail="Appareil non appairé, ou pas encore confirmé sur le PC")
    return appareil


@router_telephone.post("/api/pos/pair")
async def api_pos_pair(request: Request):
    """Le téléphone présente le jeton du QR et le secret qu'il vient de tirer. Rien ne lui
    est rendu d'autre que son identifiant : la clé attend la confirmation sur la machine."""
    _hors_demonstration()
    from self_pos.devices import consommer_jeton, inscrire_appareil
    corps = await _corps_json(request, CORPS_APPAIRAGE_MAX)
    masque = consommer_jeton(corps.get("jeton"))
    if masque is None:
        raise HTTPException(status_code=403, detail="Jeton d'appairage invalide ou expiré")
    try:
        appareil = inscrire_appareil(corps.get("secret"), corps.get("nom"), masque)
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e)) from None
    return JSONResponse({"appareil": appareil, "en_attente": True})


@router_telephone.get("/api/pos/pair/cle")
async def api_pos_pair_cle(request: Request):
    """La clé du coffre, masquée par le masque du QR, une fois l'appareil confirmé sur la machine."""
    _hors_demonstration()
    from self_backup.vault import get_or_create_vault_key, vault_key_id
    from self_pos.devices import appareil_presente, cle_masquee
    lu = appareil_presente(request.headers.get(EN_TETE_APPAREIL))
    if lu is None:
        raise HTTPException(status_code=401, detail="Appareil inconnu")
    appareil, fiche = lu
    if not fiche.get("confirme"):
        return JSONResponse({"en_attente": True}, status_code=202)
    cle = base64.urlsafe_b64decode(get_or_create_vault_key())
    masquee = cle_masquee(appareil, cle)
    if masquee is None:
        raise HTTPException(status_code=410, detail="Clé déjà remise : ré-appaire ce téléphone pour la recevoir de nouveau")
    return JSONResponse({"coffre_masque": masquee, "coffre_id": vault_key_id()})


@router_telephone.post("/api/pos/pair/recue")
async def api_pos_pair_recue(request: Request):
    """Le téléphone dit avoir rangé la clé : la machine oublie le masque."""
    _hors_demonstration()
    from self_pos.devices import oublier_masque
    oublier_masque(_appareil_ou_refus(request))
    return JSONResponse({"ok": True})


@router.get("/pos/coffre/appairer", response_class=HTMLResponse)
async def pos_coffre_appairer(request: Request):
    """Page de la machine : les appareils, et le bouton qui frappe un jeton. Le GET n'en frappe pas."""
    _hors_demonstration()
    return _page_appairage(request)


def _page_appairage(request: Request, qr_svg: str | None = None, adresse: str | None = None):
    from self_pos.devices import PAIR_TTL_S, a_reappairer, load_devices
    return templates.TemplateResponse(request, "pos/coffre_appairer.html", {
        "version": __version__, "devices": load_devices(), "qr_svg": qr_svg, "adresse": adresse,
        "a_reappairer": a_reappairer(), "duree_s": int(PAIR_TTL_S),
        "reseau": selffarm_env.situation() == "reseau"})


def fragment_d_appairage(jeton: str, masque: str) -> str:
    """Ce que le QR ajoute à l'adresse de la caisse, et que `tryPairing` de mobile.js lit.
    Les deux bouts sont confrontés par `test_appairage.py`, à travers la vraie caisse."""
    return f"#a={jeton}.{masque}"


@router.post("/pos/coffre/appairer", response_class=HTMLResponse)
async def pos_coffre_frapper(request: Request):
    """Frappe LE jeton et dessine son QR dans la page : aucune adresse de QR, donc rien au journal."""
    _hors_demonstration()
    from io import BytesIO

    import segno
    from self_pos.devices import frapper_jeton
    ips = _detect_lan_ips()
    if not ips:
        raise HTTPException(status_code=409, detail="Aucune adresse de réseau local : le téléphone ne pourrait pas joindre ce PC")
    jeton, masque = frapper_jeton()
    port = request.url.port or 80
    # Le jeton et le masque sont dans le FRAGMENT : le navigateur ne l'envoie jamais.
    adresse = f"http://{ips[0]['ip']}:{port}/pos/mobile"
    tampon = BytesIO()
    segno.make(adresse + fragment_d_appairage(jeton, masque), error="m").save(
        tampon, kind="svg", scale=6, dark="#0a0f0d", light="#ffffff", border=2, xmldecl=False)
    return _page_appairage(request, tampon.getvalue().decode("utf-8"), adresse)


@router.get("/pos/coffre/appareils", response_class=HTMLResponse)
async def pos_coffre_appareils(request: Request):
    """La liste des appareils seule, que la page d'appairage redemande toutes les 3 secondes."""
    _hors_demonstration()
    from self_pos.devices import load_devices
    return templates.TemplateResponse(request, "pos/_appareils.html", {"devices": load_devices()})


@router.post("/pos/coffre/appareils/{appareil}/confirmer")
async def pos_coffre_confirmer(appareil: str):
    _hors_demonstration()
    from self_pos.devices import confirmer_appareil
    if not confirmer_appareil(appareil):
        raise HTTPException(status_code=404, detail="Appareil inconnu")
    return RedirectResponse(url="/pos/coffre/appairer", status_code=303)


@router.post("/pos/coffre/appareils/{appareil}/revoquer")
async def pos_coffre_revoquer(appareil: str):
    _hors_demonstration()
    from self_pos.devices import revoquer_appareil
    if not revoquer_appareil(appareil):
        raise HTTPException(status_code=404, detail="Appareil inconnu")
    return RedirectResponse(url="/pos/coffre/appairer", status_code=303)


# ── Coffre du téléphone : dépôt de la sauvegarde chiffrée ─────────────────────
@router_telephone.get("/api/pos/backup/manifest")
async def api_pos_backup_manifest(request: Request):
    """Empreinte de la sauvegarde courante, et de la clé qui la chiffrera."""
    _hors_demonstration()
    _appareil_ou_refus(request)
    from self_backup import _db_path, _file_sha256
    from self_backup.vault import vault_key_id
    db = _db_path()
    if not db.exists():
        return JSONResponse({"available": False})
    return JSONResponse({
        "available": True,
        "sha256": _file_sha256(db),
        "vault_key_id": vault_key_id(),
        "db_size": db.stat().st_size,
        "generated_at": datetime.now(UTC).isoformat(),
    })


@router_telephone.get("/api/pos/backup/download")
async def api_pos_backup_download(request: Request):
    """Sert la sauvegarde courante CHIFFRÉE (clé du coffre) à déposer sur le téléphone."""
    _hors_demonstration()
    _appareil_ou_refus(request)
    from self_backup import _db_path, _file_sha256, make_backup
    from self_backup.vault import encrypt
    db = _db_path()
    if not db.exists():
        raise HTTPException(status_code=404, detail="Aucune base à sauvegarder")
    sha = _file_sha256(db)
    zip_bytes, fn = make_backup(version=__version__)
    blob = encrypt(zip_bytes)
    name = fn + ".vault"
    return Response(content=blob, media_type="application/octet-stream", headers={
        "X-Backup-Name": name, "X-Backup-Sha": sha,
        "Content-Disposition": f'attachment; filename="{name}"',
    })


@router_telephone.post("/api/pos/marche")
async def api_pos_depot_marche(request: Request):
    """Le téléphone appairé dépose son marché de la journée : la page d'import, elle, est
    réservée à la machine."""
    _hors_demonstration()
    _appareil_ou_refus(request)
    donnees = await _corps_json(request, DEPOT_MARCHE_MAX)
    session_id, deja, absentes = await run_in_threadpool(_importer_marche, donnees)
    return JSONResponse({"ok": True, "session_id": session_id, "deja_enregistre": deja,
                         "ventes_absentes": absentes})



@router.post("/pos/sessions/{session_id}/chargement")
async def pos_session_chargement_save(request: Request, session_id: int):
    """Sauvegarde le chargement d'une session (replace complet)."""
    form = await request.form()
    # form contient des lignes formattées produit_X_charged, produit_X_qte
    lignes: list[dict[str, Any]] = []
    for key in form:
        if not key.startswith("produit_") or not key.endswith("_charged"):
            continue
        produit_id = key.replace("produit_", "").replace("_charged", "")
        try:
            produit_id_int = int(produit_id)
        except ValueError:
            continue
        produit = next((p for p in list_produits(actifs_only=True) if p["id"] == produit_id_int), None)
        if not produit:
            continue
        qte_raw = form.get(f"produit_{produit_id}_qte", "").strip()
        try:
            qte = float(qte_raw) if qte_raw else None
        except ValueError:
            qte = None
        lignes.append({
            "produit_id": produit_id_int,
            "produit_nom": produit["nom"],
            "unite": produit.get("unite", "pièce"),
            "quantite_chargee": qte,
        })
    replace_chargement(session_id, lignes)
    return RedirectResponse(url=f"/pos/sessions/{session_id}", status_code=303)
