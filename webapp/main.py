"""
SelfFarm-Lite webapp — point d'entrée FastAPI.

Lancement :
    cd selffarm-lite
    PYTHONPATH=modules:. SELFFARM_RELOAD=1 .venv/bin/python -m webapp.main

Puis http://localhost:8001
"""

from __future__ import annotations

import logging
import os
import sys
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.exception_handlers import http_exception_handler
from fastapi.responses import PlainTextResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.middleware.sessions import SessionMiddleware

# Ajoute modules/ au path pour import self_dnja, self_aid
BASE_DIR = Path(__file__).parent.parent
sys.path.insert(0, str(BASE_DIR / "modules"))
sys.path.insert(0, str(BASE_DIR))

import selffarm_env
from self_agri_book.exploitation import get_exploitation, is_onboarding_done
from self_agri_book.storage import PlafondDemonstration

from webapp import __version__, journal, modules_catalog
from webapp.garde import Garde
from webapp.icons import icon_svg
from webapp.modules_state import (
    active_module_id,
    active_tab,
    first_visible_route,
    get_active_ids,
    get_view_mode,
    is_module_active,
    is_module_visible,
    visible_tabs,
)
from webapp.routes import achats as achats_module
from webapp.routes import aides as aides_module
from webapp.routes import backup as backup_module
from webapp.routes import compta as compta_module
from webapp.routes import cultures as cultures_module
from webapp.routes import dnja as dnja_module
from webapp.routes import elevage as elevage_module
from webapp.routes import home as home_module
from webapp.routes import invoice as invoice_module
from webapp.routes import onboarding as onboarding_module
from webapp.routes import parcelles as parcelles_module
from webapp.session_key import session_secret

home_router = home_module.router
achats_router = achats_module.router
dnja_router = dnja_module.router
aides_router = aides_module.router
cultures_router = cultures_module.router
elevage_router = elevage_module.router
parcelles_router = parcelles_module.router
invoice_router = invoice_module.router
compta_router = compta_module.router
backup_router = backup_module.router
onboarding_router = onboarding_module.router

from webapp.routes import roadmap as roadmap_module

roadmap_router = roadmap_module.router

from webapp.routes import pos as pos_module

pos_router = pos_module.router

from webapp.routes import modules as modules_routes

modules_route_router = modules_routes.router

# Variable d'environnement injectée comme global Jinja2 (visible dans tous templates)
# - 'prod' (défaut) : pas de bandeau, comportement normal
# - 'dev'           : bandeau orange "ENV DEV — données purgeables"
ENV_NAME = selffarm_env.mode()


def _fmt_eur(value) -> str:
    """Formate un nombre en chaîne avec espaces fines pour milliers (ex: 1234 → '1 234')."""
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    return f"{n:,.0f}".replace(",", " ")


def _fmt_ha(value) -> str:
    try:
        return f"{float(value or 0):.2f}".replace(".", ",")
    except (TypeError, ValueError):
        return "0,00"


def _fmt_kg(value) -> str:
    """Poids à la française : « 500 » et « 12,5 », jamais « 500.0 »."""
    try:
        n = float(value or 0)
    except (TypeError, ValueError):
        return "0"
    s = f"{n:.1f}"
    s = s.removesuffix(".0")                # jamais un zéro significatif (100.0 → 100)
    return s.replace(".", ",")


from self_backup import backup_health  # santé sauvegardes (B3c) → bandeau global

for _route_module in (home_module, achats_module, dnja_module, aides_module, parcelles_module, cultures_module, elevage_module, invoice_module, compta_module, backup_module, onboarding_module, roadmap_module, pos_module, modules_routes):
    if hasattr(_route_module, "templates"):
        _route_module.templates.env.globals["env"] = ENV_NAME
        # Expose get_exploitation() comme global Jinja pour que tous les templates
        # puissent récupérer le profil actif (sidebar, pages, etc.).
        _route_module.templates.env.globals["get_exploitation"] = get_exploitation
        # Système modes/modules — sidebar dynamique + vue complète
        _route_module.templates.env.globals["modules_catalog"] = modules_catalog
        _route_module.templates.env.globals["is_module_active"] = is_module_active
        _route_module.templates.env.globals["is_module_visible"] = is_module_visible
        _route_module.templates.env.globals["get_view_mode"] = get_view_mode
        _route_module.templates.env.globals["get_active_modules"] = get_active_ids
        _route_module.templates.env.globals["active_module_id"] = active_module_id
        _route_module.templates.env.globals["active_tab"] = active_tab
        _route_module.templates.env.globals["first_visible_route"] = first_visible_route
        _route_module.templates.env.globals["visible_tabs"] = visible_tabs
        _route_module.templates.env.globals["icon"] = icon_svg
        _route_module.templates.env.globals["backup_alert"] = backup_health
        # Filters monnaie / surface — utilisés par home.html (dashboard)
        _route_module.templates.env.filters["eur"] = _fmt_eur
        _route_module.templates.env.filters["ha"] = _fmt_ha
        _route_module.templates.env.filters["kg"] = _fmt_kg

log = logging.getLogger("selffarm-webapp")
journal.installer()



def setup_logging():
    level = os.environ.get("SELFFARM_LOG_LEVEL", "INFO").upper()
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
        datefmt="%H:%M:%S",
    )


@asynccontextmanager
async def lifespan(app: FastAPI):
    setup_logging()
    log.info("SelfFarm-Lite webapp v%s démarré", __version__)
    # Snapshot local automatique (B2) — best-effort, en arrière-plan (ne ralentit pas le boot)
    try:
        import threading

        from self_backup import auto_snapshot_if_due
        threading.Thread(
            target=lambda: auto_snapshot_if_due(version=__version__),
            daemon=True, name="auto-snapshot",
        ).start()
    except Exception as e:
        log.warning("Snapshot auto au démarrage impossible (%s) — non bloquant", e)
    # Rappel d'oubli (B3c) + watcher branchement à chaud — retry initial puis surveille
    # le rebranchement du DD pour rattraper une sauvegarde manquée sans redémarrer
    # l'app. Best-effort, thread de fond.
    try:
        import threading

        from self_backup import backup_watcher
        threading.Thread(
            target=lambda: backup_watcher(version=__version__),
            daemon=True, name="backup-watcher",
        ).start()
    except Exception as e:
        log.warning("Watcher sauvegardes impossible (%s) — non bloquant", e)
    yield
    log.info("SelfFarm-Lite webapp arrêt propre")


app = FastAPI(
    title="SelfFarm-Lite",
    version=__version__,
    description="Modules agricoles JA — AGPL-3.0-or-later — partie de l'écosystème MySelf",
    lifespan=lifespan,
    # La description de toutes les routes n'a rien à faire sur l'instance publique.
    **({"docs_url": None, "redoc_url": None, "openapi_url": None} if ENV_NAME == "demo" else {}),
)

@app.exception_handler(PlafondDemonstration)
async def _plafond_de_demonstration(request: Request, exc: PlafondDemonstration):
    """Toute écriture refusée au-delà du plafond de la démonstration le dit, d'une seule voix."""
    return PlainTextResponse(
        f"{exc} « Réinitialiser la démo », sur la page de la comptabilité, la remet à zéro.",
        status_code=429)


# Session middleware (pour wizard d'onboarding multi-étapes)
app.add_middleware(
    SessionMiddleware,
    secret_key=session_secret(),
    session_cookie="selffarm_session",
    max_age=14 * 24 * 3600,  # 14 jours
    same_site="lax",
)


# Middleware redirect onboarding : si profil exploitation pas créé et user n'est pas
# dans le flow /onboarding ou les assets statiques, redirige vers le wizard.
# Désactivé en env=demo (la démo publique n'a pas besoin de profil).
@app.middleware("http")
async def require_onboarding(request: Request, call_next):
    path = request.url.path
    # Routes exemptes : onboarding lui-même, assets, swagger, healthz, et la
    # SAUVEGARDE (/backup) — un PC neuf doit pouvoir RESTAURER avant l'onboarding
    # (scénario catastrophe : DD externe, ou fichier exporté par le téléphone,
    # sur une install fraîche).
    EXEMPT_PREFIXES = ("/onboarding", "/static", "/docs", "/openapi.json", "/healthz", "/favicon", "/backup")
    if ENV_NAME == "demo" or any(path.startswith(p) for p in EXEMPT_PREFIXES):
        return await call_next(request)
    # Si onboarding pas terminé → redirect /onboarding/1
    try:
        if not is_onboarding_done():
            return RedirectResponse(url="/onboarding/1", status_code=302)
    except Exception as e:
        log.warning("Erreur check onboarding (%s) — bypass pour ne pas bloquer", e)
    return await call_next(request)


async def no_cache_service_worker(request: Request, call_next):
    """No-cache sur le service worker (et version.json) — garde-fou PWA #2 :
    le navigateur est forcé de re-fetcher le SW à chaque visite (pas de cache stale)."""
    resp = await call_next(request)
    p = request.url.path
    if p.endswith(("sw-mobile.js", "sw.js", "version.json")):
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
        resp.headers["Expires"] = "0"
    if p.endswith(("sw-mobile.js", "sw.js")):
        # Servis sous /static/pos/, ils contrôlent les pages /pos/ : sans cet en-tête,
        # le navigateur refuse de les enregistrer avec cette portée.
        resp.headers["Service-Worker-Allowed"] = "/pos/"
    return resp


# Politique de sécurité du contenu : aucun script inline, rien chargé d'un autre
# domaine. Les styles inline restent permis. Seule la carte joint l'IGN et la
# Base adresse nationale.
_CSP = {
    "default-src": "'self'",
    "script-src": "'self'",
    "style-src": "'self' 'unsafe-inline'",
    "img-src": "'self' data: blob:",
    "font-src": "'self'",
    "connect-src": "'self'",
    "frame-src": "'self'",
    "frame-ancestors": "'self'",
    "form-action": "'self'",
    "base-uri": "'self'",
    "object-src": "'none'",
    "worker-src": "'self'",
    "manifest-src": "'self'",
}
_CSP_CARTO = {
    **_CSP,
    "img-src": _CSP["img-src"] + " https://data.geopf.fr",
    "connect-src": _CSP["connect-src"] + " https://apicarto.ign.fr https://api-adresse.data.gouv.fr",
}


def _politique(directives: dict[str, str]) -> str:
    return "; ".join(f"{k} {v}" for k, v in directives.items())


CSP = _politique(_CSP)
CSP_CARTO = _politique(_CSP_CARTO)


# Pages de documentation que FastAPI génère avec un script inline et un CDN : la
# CSP les casserait, et elles n'affichent aucune donnée de l'exploitation.
_SANS_CSP = {app.docs_url, app.redoc_url, app.swagger_ui_oauth2_redirect_url}


async def security_headers(request: Request, call_next):
    resp = await call_next(request)
    path = request.url.path
    if path not in _SANS_CSP:
        resp.headers["Content-Security-Policy"] = CSP_CARTO if path == "/parcelles/carto/embed" else CSP
    resp.headers["X-Content-Type-Options"] = "nosniff"
    resp.headers["Referrer-Policy"] = "strict-origin-when-cross-origin"
    return resp


# ── L'application du téléphone ────────────────────────────────────────────────
# Ce que le réseau reçoit n'est pas l'application avec un filtre : c'est une seconde
# application, qui ne contient que les routes du téléphone. Une route ajoutée demain
# ailleurs n'y existe pas, et une erreur de la garde ne peut pas servir ce qui n'y est pas.
app_telephone = FastAPI(title="SelfFarm-Lite — caisse du téléphone", version=__version__,
                        docs_url=None, redoc_url=None, openapi_url=None)


@app_telephone.exception_handler(StarletteHTTPException)
async def _refus_qui_ferme(request: Request, exc: StarletteHTTPException):
    """Chaque refus de la caisse ferme la connexion : gardée vivante, elle obligeait le serveur à
    lire tout le corps annoncé avant de la resservir — 64 Mio pour un 401, 404 ou 405 sans
    secret d'appareil, mesuré par les deux relectures du lot 0.5.0."""
    reponse = await http_exception_handler(request, exc)
    reponse.headers["Connection"] = "close"
    return reponse


@app_telephone.get("/healthz", include_in_schema=False)
def healthz_telephone():
    return {"status": "ok"}


# Les mêmes en-têtes de sécurité pour les deux applications : posés ici, d'un seul geste.
for _application in (app, app_telephone):
    _application.middleware("http")(no_cache_service_worker)
    _application.middleware("http")(security_headers)


# La garde se pose APRÈS toutes les autres couches : la dernière ajoutée est la plus
# extérieure, et elle doit juger avant la session et avant la redirection d'installation.
app.add_middleware(Garde, telephone=app_telephone)


# Static
class StatiquesRevalides(StaticFiles):
    """Les fichiers statiques, revalidés à chaque chargement.

    Starlette les sert avec un ETag et une date, sans `Cache-Control` : le navigateur décide
    alors seul combien de temps les garder. Mesuré le 02/12/2026 sur un vrai téléphone : Firefox
    a fait tourner un `mobile.js` antérieur à la mise à jour sans même le redemander, jusqu'au
    rechargement manuel — or le protocole d'appairage avait changé entre-temps.
    `no-cache` ne veut pas dire « pas de cache » : le navigateur garde sa copie, et demande au
    serveur si elle est encore la bonne ; la réponse est un 304 de quelques octets."""

    def file_response(self, *args, **kwargs):
        reponse = super().file_response(*args, **kwargs)
        reponse.headers.setdefault("cache-control", "no-cache")
        return reponse


STATIC_DIR = Path(__file__).parent / "static"
STATIC_DIR.mkdir(exist_ok=True)
app.mount("/static", StatiquesRevalides(directory=STATIC_DIR), name="static")
app_telephone.mount("/static", StatiquesRevalides(directory=STATIC_DIR), name="static")

# Routers
app.include_router(home_router)
app.include_router(dnja_router)
app.include_router(aides_router)
app.include_router(parcelles_router)
app.include_router(cultures_router)
app.include_router(elevage_router)
app.include_router(invoice_router)
app.include_router(compta_router)
app.include_router(achats_router)
app.include_router(backup_router)
app.include_router(onboarding_router)
app.include_router(roadmap_router)
app.include_router(pos_router)
app.include_router(pos_module.router_telephone)
app_telephone.include_router(pos_module.router_telephone)
app.include_router(modules_route_router)


@app.get("/healthz", include_in_schema=False)
def healthz():
    return {"status": "ok", "version": __version__, "env": ENV_NAME}


def main_cli():
    """Le point d'entrée de SelfFarm : `python -m webapp.main`.

    Il porte deux choses qu'un `uvicorn webapp.main:app` lancé à la main ne porte pas : le refus
    de servir une écoute large dont la situation n'est pas déclarée, et le fait qu'aucun en-tête
    de relais n'est cru. `proxy_headers` vaut True par défaut dans uvicorn, et son
    `forwarded_allow_ips` vaut `127.0.0.1,::1` — la portée du défaut est donc bornée aux clients
    de la boucle locale, qui ont déjà tous les droits ici ; elle cesse de l'être dès que
    `FORWARDED_ALLOW_IPS` est élargi, ce que fait toute recette de frontal.

    Tous les lanceurs du dépôt passent par ici, et `test_lanceurs.py` rougit si l'un d'eux
    revient à un `uvicorn` nu.
    """
    import ipaddress

    import uvicorn
    hote = os.environ.get("SELFFARM_HOST", "127.0.0.1")
    port_lu = os.environ.get("SELFFARM_PORT", "8001").strip()
    if not port_lu.isdigit() or not 1 <= int(port_lu) <= 65535:
        raise SystemExit(f"Refus de démarrer : SELFFARM_PORT={port_lu!r} n'est pas un port (un nombre "
                         "de 1 à 65535).")
    port = int(port_lu)
    situation = selffarm_env.situation()
    # La déclaration de conteneur vaut déclaration de situation : dans un conteneur, écouter
    # largement est la règle, et ce qui ferme est la publication du port côté hôte. Sans cette
    # exception, l'image officielle — qui pose SELFFARM_HOST=0.0.0.0 et SELFFARM_CONTENEUR=1 —
    # refuserait de démarrer. Elle est lue comme la garde la lit — même vocabulaire fermé,
    # honorée en situation locale seulement : lue par `bool()`, `SELFFARM_CONTENEUR=0` levait le
    # refus de démarrer, et une déclaration héritée taisait l'avertissement du réseau.
    conteneur = selffarm_env.conteneur() and situation == "local"
    for nom in selffarm_env.noms():
        if ":" in nom or "/" in nom:
            print(f"  ⚠  SELFFARM_NOMS : « {nom} » porte un port ou un schéma. Déclare le nom seul "
                  "(ferme.example.fr) : sous cette forme, aucune requête ne lui correspond.", flush=True)
    try:
        large = not ipaddress.ip_address(hote).is_loopback
    except ValueError:
        large = hote != "localhost"
    if large and situation == "local" and not conteneur:
        raise SystemExit(
            f"Refus de démarrer : SELFFARM_HOST={hote} ouvre l'application au-delà de cette machine, "
            "sans dire dans quelle situation. Pour la caisse d'un téléphone sur le réseau local : "
            "SELFFARM_SITUATION=reseau (ce que pose serve-lan.sh). Derrière un frontal : "
            "SELFFARM_SITUATION=relais et SELFFARM_NOMS=<le nom public> — seule la caisse est alors "
            "servie, à tous, cette machine comprise. Dans un conteneur : SELFFARM_CONTENEUR=1, que "
            "pose l'image.")

    # Ce que l'exploitant doit pouvoir lire au démarrage, sans aller chercher la configuration.
    ou = "dans un conteneur" if conteneur else f"situation « {situation} »"
    print(f"SelfFarm {__version__} — écoute {hote}:{port}, {ou}", flush=True)
    # Ce que reçoit le réseau, dit tel qu'il est : mesuré le 02/12/2026 avec un vrai téléphone,
    # la compta lui répond 404. Le risque est l'écoute d'un réseau partagé, pas la lecture.
    if large and not conteneur and situation == "reseau":
        print("  ⚠  Pas de mot de passe. Le réseau ne reçoit que la caisse du téléphone, mais il "
              "n'est pas chiffré :", flush=True)
        print("     sur un réseau partagé, qui l'écoute peut se faire passer pour ton téléphone et lire "
              "les ventes qu'il dépose.", flush=True)
        print("     Au marché, passe par le partage 4G du tel ou le hotspot du PC, jamais par "
              "le WiFi du lieu.", flush=True)
    elif large and not conteneur and not selffarm_env.est_demo():
        print("  ⚠  Derrière un frontal, SelfFarm ne distingue plus cette machine d'un visiteur : "
              "seule la caisse est servie, à tous.", flush=True)

    uvicorn.run(
        "webapp.main:app",
        host=hote,
        port=port,
        reload=os.environ.get("SELFFARM_RELOAD", "").strip().lower() in ("1", "oui", "true", "yes"),
        # Aucun en-tête de relais n'est cru : « qui parle » se lit sur la connexion.
        proxy_headers=False,
    )


if __name__ == "__main__":
    main_cli()
