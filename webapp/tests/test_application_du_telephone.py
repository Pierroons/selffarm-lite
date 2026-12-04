"""Ce que le réseau reçoit n'est pas l'application avec un filtre : c'est une seconde
application, qui ne contient que les routes du téléphone."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webapp.main import app
from webapp.routes import pos as route_pos

ROUTES = Path(__file__).resolve().parents[1] / "routes"
PC = "fd12:3456:789a::2"
VOISIN = "fd12:3456:789a::7"

# La surface ouverte au réseau, figée : l'élargir oblige à modifier cette liste, donc à le montrer.
SURFACE = {("GET", "/pos/mobile"), ("GET", "/api/pos/health"), ("POST", "/api/pos/pair"),
           ("GET", "/api/pos/pair/cle"), ("POST", "/api/pos/pair/recue"), ("POST", "/api/pos/marche"),
           ("GET", "/api/pos/backup/manifest"), ("GET", "/api/pos/backup/download"), ("GET", "/healthz"),
           # La version du PC, réservée à un appareil confirmé (relecture du lot 0.5.0).
           ("GET", "/api/pos/version")}


@pytest.fixture
def telephone(monkeypatch):
    monkeypatch.setenv("SELFFARM_ENV", "prod")
    monkeypatch.setenv("SELFFARM_SITUATION", "reseau")
    return TestClient(app, base_url=f"http://[{PC}]:8003", client=(VOISIN, 40000), follow_redirects=False,
                      headers={"Origin": f"http://[{PC}]:8003"})


def test_la_surface_du_telephone_est_exactement_celle_qui_est_figee(telephone):
    """Lue sur le routeur du téléphone lui-même : la liste des routes de l'application ne
    descend pas dans les routeurs inclus, et un test fondé sur elle serait vert à vide."""
    inscrites = {(m, r.path) for r in route_pos.router_telephone.routes for m in r.methods}
    assert inscrites == SURFACE - {("GET", "/healthz")}
    for methode, chemin in sorted(SURFACE):
        r = telephone.request(methode, chemin)
        # une route absente rend le 404 du routeur ; le coffre, lui, rend le sien quand il n'a rien
        assert r.status_code != 404 or r.json().get("detail") != "Not Found", (methode, chemin)


def _routes_declarees() -> set[tuple[str, str]]:
    """Toutes les routes ÉCRITES dans les modules, lues dans le source : ni la liste de
    l'application ni sa description n'en donnent le compte entier."""
    trouvees = set()
    for fichier in ROUTES.glob("*.py"):
        source = fichier.read_text(encoding="utf-8")
        prefixe = re.search(r"APIRouter\([^)]*prefix=\"([^\"]*)\"", source)
        for routeur, methode, chemin in re.findall(r"^@(router\w*)\.(get|post|put|delete|patch)\(\s*\"([^\"]*)\"", source, re.MULTILINE):
            if routeur == "router_telephone":
                continue
            trouvees.add((methode.upper(), (prefixe.group(1) if prefixe else "") + chemin))
    return trouvees


def test_le_compte_des_routes_lues_dans_le_source_est_plausible():
    """Le témoin de l'énumération : si elle rendait dix routes, le test suivant serait vert à vide."""
    declarees = _routes_declarees()
    assert len(declarees) > 100
    assert ("POST", "/backup/restore") in declarees and ("GET", "/compta/export-fec") in declarees


def test_aucune_autre_route_n_existe_pour_un_appareil_du_reseau(telephone):
    servies = []
    for methode, chemin in sorted(_routes_declarees()):
        concret = re.sub(r"\{[^}]*\}", "1", chemin) or "/"
        r = telephone.request(methode, concret)
        if r.status_code not in (404, 405):
            servies.append((methode, chemin, r.status_code))
    assert servies == []


@pytest.mark.parametrize("chemin", ["/", "/compta", "/backup", "/backup/download", "/pos", "/pos/coffre/appairer",
                                    "/docs", "/openapi.json", "/onboarding/1", "/parametres/vue/full"])
def test_une_page_de_la_machine_n_existe_pas_sur_le_reseau(telephone, chemin):
    r = telephone.get(chemin)
    assert r.status_code == 404 and "location" not in r.headers and "set-cookie" not in r.headers


def test_le_telephone_recoit_sa_caisse_et_ses_fichiers(telephone):
    r = telephone.get("/pos/mobile")
    assert r.status_code == 200 and "content-security-policy" in r.headers
    assert telephone.get("/static/pos/mobile.js").status_code == 200
    sw = telephone.get("/static/pos/sw-mobile.js")
    assert sw.status_code == 200 and "no-cache" in sw.headers["cache-control"] and sw.headers["service-worker-allowed"] == "/pos/"
    assert telephone.get("/static/../backup/download").status_code == 404


def test_hors_de_la_machine_la_sante_ne_dit_que_ok(telephone, client):
    assert telephone.get("/api/pos/health").json() == {"ok": True}
    assert telephone.get("/healthz").json() == {"status": "ok"}
    assert "version" in client.get("/api/pos/health").json()          # la machine, elle, lit la version


def test_une_route_ajoutee_a_l_application_n_existe_pas_pour_le_reseau(telephone, client):
    from fastapi import APIRouter
    neuf = APIRouter()

    @neuf.get("/route-ajoutee-demain")
    def _demain():
        return {"ok": True}

    app.include_router(neuf)
    try:
        assert client.get("/route-ajoutee-demain").status_code == 200
        assert telephone.get("/route-ajoutee-demain").status_code == 404
    finally:
        app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", "") != "/route-ajoutee-demain"]


def test_la_machine_garde_tout_en_situation_reseau(monkeypatch):
    monkeypatch.setenv("SELFFARM_ENV", "prod")
    monkeypatch.setenv("SELFFARM_SITUATION", "reseau")
    c = TestClient(app, base_url="http://127.0.0.1:8003", client=("127.0.0.1", 50000))
    assert c.get("/compta").status_code == 200 and c.get("/pos/mobile").status_code == 200


# ── Les fichiers de la caisse sont revalidés à chaque chargement ────────────
# Mesuré le 02/12/2026 sur un vrai téléphone : servis sans `Cache-Control`, ils laissaient
# Firefox décider seul combien de temps les garder, et la caisse a tourné sur un `mobile.js`
# antérieur à la mise à jour, sans même le redemander. `no-cache` fait garder la copie mais
# oblige à demander si elle est encore la bonne : un 304 quand rien n'a changé.

FICHIERS_DE_LA_CAISSE = ["/static/pos/mobile.js", "/static/js/actions.js",
                         "/static/pos/manifest-mobile.json", "/static/pos/icon.svg"]


@pytest.mark.parametrize("chemin", FICHIERS_DE_LA_CAISSE)
def test_le_telephone_revalide_les_fichiers_de_sa_caisse(telephone, chemin):
    r = telephone.get(chemin)
    assert r.status_code == 200, chemin
    assert "no-cache" in r.headers.get("cache-control", ""), f"{chemin} : {r.headers.get('cache-control')!r}"

    revalide = telephone.get(chemin, headers={"If-None-Match": r.headers["etag"]})

    assert revalide.status_code == 304, "la revalidation doit rester un 304 de quelques octets"
    assert "no-cache" in revalide.headers.get("cache-control", "")


def test_le_pc_revalide_aussi_les_siens(client):
    r = client.get("/static/css/app.css")
    assert r.status_code == 200 and "no-cache" in r.headers.get("cache-control", "")


def test_le_service_worker_garde_son_interdiction_de_cache(telephone):
    """Le garde-fou PWA posé plus haut est plus strict : il ne doit pas être affaibli."""
    r = telephone.get("/static/pos/sw-mobile.js")
    assert "no-store" in r.headers.get("cache-control", ""), r.headers.get("cache-control")
