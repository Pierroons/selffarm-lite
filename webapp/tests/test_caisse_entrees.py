"""La caisse : rien de saisi n'est inséré sans échappement, l'import d'un marché valide
toute sa forme avant d'écrire, et une redirection ne quitte pas l'application."""

from __future__ import annotations

import json
import re
from datetime import date, timedelta
from pathlib import Path

import pytest
from self_pos import storage as pos

from webapp.routes import pos as route_pos

STATIQUE = Path(__file__).resolve().parents[1] / "static" / "pos"


@pytest.mark.parametrize("fichier", ["caisse.js", "mobile.js"])
def test_aucun_champ_n_est_insere_sans_echappement_dans_le_html(fichier):
    """Canari de forme : dans un gabarit de chaîne qui produit du HTML, une valeur du
    catalogue passe par `escapeHtml`."""
    assert _champs_nus((STATIQUE / fichier).read_text(encoding="utf-8")) == []


CHAMPS = "emoji|nom|unite|categorie|lieu|notes|date_marche|client_libelle|label"

SANS_HTML = ("textContent", "filename", ".download")


def _champs_nus(source: str) -> list[str]:
    """Les `${objet.champ…}` d'un champ saisi qui ne passent pas par `escapeHtml`, où qu'ils
    soient sur la ligne — sauf sur une ligne qui écrit du texte ou un nom de fichier, pas du HTML."""
    return [l.strip() for l in source.splitlines()
            if not any(m in l for m in SANS_HTML) and re.search(r"\$\{\s*\(?\s*[A-Za-z_]+\.(" + CHAMPS + r")\b", l)]


def test_le_canari_de_forme_voit_un_champ_nu_seul_sur_sa_ligne():
    assert _champs_nus("  ${p.emoji}\n") and _champs_nus("<b>${(p.emoji || 'x')}</b>")
    assert not _champs_nus("<b>${escapeHtml(p.emoji)}</b>") and not _champs_nus("el.textContent = `${p.nom}`;")


@pytest.mark.parametrize("saisi, attendu", [
    ("🍯", "🍯"), (" 🌿 ", "🌿"), ("<img src=x>", None), ("a&b", None), ('"', None),
    ("x" * 16, "x" * 16), ("x" * 17, None), ("", None), ("a\tb", None),
])
def test_le_pictogramme_d_un_produit_n_est_pas_du_balisage(saisi, attendu):
    assert route_pos._emoji(saisi) == attendu


def _importe(client, contenu):
    octets = contenu if isinstance(contenu, bytes) else json.dumps(contenu).encode()
    return client.post("/pos/import-marche", files={"file": ("m.json", octets, "application/json")},
                       follow_redirects=False)


def _ouvertes() -> int:
    return len([s for s in pos.list_sessions() if s["statut"] == "ouverte"])


# Une date du jour : une date écrite en clair sortirait un jour des bornes du marché.
AUJOURD_HUI = date.today().isoformat()
BON = {"format": "selffarm-pos-marche", "session": {"date_marche": AUJOURD_HUI, "lieu": "Marché"}}


@pytest.mark.parametrize("contenu", [
    {**BON, "ventes": [1]}, {**BON, "chargement": [1]}, {**BON, "residus": "x"},
    {**BON, "session": []}, {**BON, "session": {"date_marche": "2026-02-31", "lieu": "M"}},
    [], 1, b"[" * 100_000, b"pas du json",
])
def test_un_export_de_marche_mal_forme_ne_laisse_aucune_session(client, contenu):
    avant = _ouvertes()
    r = _importe(client, contenu)
    assert r.status_code == 400, r.text[:200]
    assert _ouvertes() == avant


def test_un_export_trop_gros_est_refuse(client, monkeypatch):
    monkeypatch.setattr(route_pos, "IMPORT_MARCHE_MAX", 200)
    assert _importe(client, {**BON, "ventes": [{"lignes": [], "total_ttc": 0}] * 20}).status_code == 413


def test_un_export_bien_forme_est_importe(client):
    r = _importe(client, {**BON, "ventes": [{"lignes": [], "total_ttc": 3.5, "mode_paiement": "especes"}]})
    assert r.status_code < 400


@pytest.mark.parametrize("referer, attendu", [
    ("https://site-tiers.invalid/page", "/"), ("http://127.0.0.1:8001/parcelles?x=1", "/parcelles"),
    ("http://127.0.0.1:8001//site-tiers.invalid", "/"), ("", "/"), ("javascript:alert(1)", "/"),
])
def test_le_changement_de_vue_ne_redirige_que_dans_l_application(client, referer, attendu):
    r = client.post("/parametres/vue/full", headers={"Referer": referer}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == attendu


def test_le_changement_de_vue_ne_se_fait_plus_par_un_lien_suivi(client):
    """La bascule persiste le mode : en GET, la garde la tenait pour sans effet et
    n'exigeait aucune origine — un lien depuis un autre site changeait le réglage."""
    r = client.get("/parametres/vue/full", follow_redirects=False)

    assert r.status_code == 405, r.text[:120]


@pytest.mark.parametrize("vente", [{"total_ttc": None}, {"total_ttc": [1]}, {"lignes": 3, "total_ttc": 1},
                                   {"total_ttc": 1, "mode_paiement": 5}])
def test_un_champ_d_une_autre_forme_ne_laisse_aucune_session(client, vente):
    avant = len(pos.list_sessions())
    r = _importe(client, {**BON, "ventes": [vente], "chargement": [{"produit_nom": 5}],
                          "residus": [{"produit_nom": 5, "quantite": "x"}]})
    assert r.status_code in (303, 400), r.text[:200]
    if r.status_code == 400:
        assert len(pos.list_sessions()) == avant


def test_la_suppression_d_une_session_emporte_ses_ventes():
    session = pos.create_session("2026-11-03", "Marché à défaire")
    pos.save_vente(session_id=session["id"], lignes=[], total_ttc=2.0, mode_paiement="especes")
    pos.delete_session(session["id"])
    assert pos.get_session(session["id"]) is None and pos.list_ventes(session["id"]) == []


# ── Un même marché enregistré une seule fois ────────────────────────────────
# Mesuré par une relecture indépendante du lot 0.5.0 : le téléphone dépose le marché ET en
# télécharge une copie, que l'habitude de la 0.4.17 était d'importer. Au second import,
# (sessions, ventes, résidus, écritures) passaient de (1, 1, 1, 1) à (2, 1, 2, 1) : la revue
# de stock comptait deux fois ce qui restait.

def _marche(nom: str, ouvert: str = "2026-11-02T06:30:00.000Z") -> dict:
    return {
        "format": "selffarm-pos-marche", "device_uuid": f"dev-essai-{nom}",
        "session": {"date_marche": AUJOURD_HUI, "lieu": f"Marché {nom}", "started_at": ouvert},
        "chargement": [{"produit_nom": "Miel", "unite": "pot", "quantite_chargee": 10}],
        "ventes": [{"offline_uuid": f"mob-{nom}-{ouvert}", "lignes": [], "total_ttc": 12.5,
                    "mode_paiement": "especes"}],
        "residus": [{"produit_nom": "Miel", "unite": "pot", "quantite": 2, "status": "stock"}],
    }


def _enregistre(lieu: str) -> tuple[int, int, int, int]:
    """(sessions, ventes, lignes de chargement, résidus) enregistrés pour ce lieu."""
    from self_pos.chargement import list_chargement
    from self_pos.residus import list_residus
    ids = [s["id"] for s in pos.list_sessions() if s["lieu"] == lieu]
    return (len(ids), sum(len(pos.list_ventes(i)) for i in ids),
            sum(len(list_chargement(i)) for i in ids),
            sum(len(list_residus(session_id=i, active_only=False)) for i in ids))


def test_un_marche_importe_deux_fois_n_est_enregistre_qu_une_fois(client):
    m = _marche("double-import")

    premier, second = _importe(client, m), _importe(client, m)

    assert (premier.status_code, second.status_code) == (303, 303)
    assert premier.headers["location"].split("?")[0] == second.headers["location"].split("?")[0]
    assert _enregistre(m["session"]["lieu"]) == (1, 1, 1, 1)


def test_le_recap_dit_que_rien_n_a_ete_ajoute(client):
    m = _marche("recap")
    premier, second = _importe(client, m), _importe(client, m)

    assert "deja=1" not in premier.headers["location"]
    assert "Ce marché était déjà enregistré" in client.get(second.headers["location"]).text
    assert "déjà enregistré" not in client.get(premier.headers["location"]).text


def test_deux_marches_du_meme_telephone_restent_deux(client):
    """Le témoin : sans lui, refuser tout second marché d'un téléphone passerait."""
    matin = _marche("deux-marches", "2026-11-02T06:30:00.000Z")
    soir = {**_marche("deux-marches", "2026-11-02T16:00:00.000Z")}
    _importe(client, matin)
    _importe(client, soir)
    assert _enregistre(matin["session"]["lieu"])[0] == 2


def test_un_fichier_sans_origine_s_importe_comme_avant(client):
    """Une exportation qui ne porte ni appareil ni heure d'ouverture ne peut pas être
    reconnue : chaque import crée sa session. La limite est assumée, pas cachée."""
    m = _marche("sans-origine")
    del m["device_uuid"]
    _importe(client, m)
    _importe(client, m)
    assert _enregistre(m["session"]["lieu"])[0] == 2


# ── La date du marché, qui date son écriture ────────────────────────────────
# Mesuré par une relecture indépendante du lot 0.5.0 : un fichier daté du 01/06/2019 inscrivait
# 45 000 € dans un exercice clos. Bornes : du 1er janvier de l'an passé jusqu'à demain.

def _date_de(jour: date) -> dict:
    return {**BON, "session": {"date_marche": jour.isoformat(), "lieu": f"Marché du {jour}"}}


@pytest.mark.parametrize("jour, admis", [
    (date(date.today().year - 1, 1, 1), True),
    (date(date.today().year - 1, 1, 1) - timedelta(days=1), False),
    (date.today() + timedelta(days=1), True),
    (date.today() + timedelta(days=2), False),
    (date(2019, 6, 1), False),
])
def test_la_date_du_marche_est_bornee(client, jour, admis):
    r = _importe(client, _date_de(jour))
    assert (r.status_code == 303) is admis, (jour, r.status_code, r.text[:200])
    if not admis:
        assert "vérifie la date du téléphone" in r.text


def test_un_second_fichier_du_meme_marche_dit_ce_qu_il_porte_de_plus(client):
    """Le premier arrivé fait foi ; le second ne s'ajoute pas, mais ce qui lui manque se dit."""
    m = _marche("absentes")
    _importe(client, m)
    plus = {**m, "ventes": m["ventes"] + [{"offline_uuid": "mob-absentes-2", "lignes": [],
                                            "total_ttc": 4.0, "mode_paiement": "cb"}]}
    r = _importe(client, plus)
    assert r.status_code == 303 and r.headers["location"].endswith("?deja=1&absentes=1")
    assert "1 vente de ce fichier" in client.get(r.headers["location"]).text
    assert _enregistre(m["session"]["lieu"]) == (1, 1, 1, 1)


def test_une_session_restee_ouverte_par_une_version_d_avant_reprend_son_import(client):
    """Avant l'import en une transaction, une coupure laissait une session d'origine ouverte et
    à moitié remplie. Un dépôt du même marché la complète : ses ventes sont reconnues à leur
    identifiant, les autres s'ajoutent, et l'écriture porte le marché entier."""
    m = _marche("reprise")
    m["ventes"] = [{"offline_uuid": f"mob-reprise-{i}", "lignes": [], "total_ttc": 10.0,
                    "mode_paiement": "especes"} for i in range(5)]
    origine = route_pos._origine_du_marche(m)
    session = pos.create_session(AUJOURD_HUI, m["session"]["lieu"], origine=origine)
    for v in m["ventes"][:2]:
        pos.save_vente(session_id=session["id"], **{k: v[k] for k in ("lignes", "total_ttc", "mode_paiement", "offline_uuid")})

    r = _importe(client, m)

    assert r.status_code == 303 and "deja" not in r.headers["location"], r.headers.get("location")
    reprise = pos.get_session(session["id"])
    assert (reprise["statut"], reprise["nb_ventes"], reprise["total_ttc"]) == ("cloturee", 5, 50.0)
