"""La caisse : rien de saisi n'est inséré sans échappement, l'import d'un marché valide
toute sa forme avant d'écrire, et une redirection ne quitte pas l'application."""

from __future__ import annotations

import json
import re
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


BON = {"format": "selffarm-pos-marche", "session": {"date_marche": "2026-11-02", "lieu": "Marché"}}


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
