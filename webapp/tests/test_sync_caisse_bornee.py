"""L'envoi de la file hors-ligne de la caisse est borné, écrit hors de la boucle, et dit ce
qu'il n'a pas écrit.

Mesuré par la relecture croisée du lot 0.5.0, sur la démonstration publique où la route est
servie à l'anonyme : `save_vente` était appelé depuis la boucle du serveur, et le gel est
linéaire dès la première vente — environ 9 ms chacune, soit 8,66 s pour 1 000 ventes (3 Kio de
corps) et 27,1 s pour 3 000 (9 Kio), le `/healthz` d'un autre visiteur attendant autant. Un
corps de 64 Mio était lu en entier. Le plafond de démonstration ne portant que sur les écritures
comptables, 2 500 ventes s'écrivaient dans `pos_vente` après son refus. Enfin la route rendait
200 même quand aucune vente n'était écrite, et la caisse jetait alors sa file.
"""

from __future__ import annotations

import asyncio
import sqlite3

from self_pos import storage as pos_storage

from webapp.routes import pos

AUJOURD_HUI = "2026-12-08"


def _session(lieu: str) -> int:
    return pos.create_session(AUJOURD_HUI, lieu)["id"]


def _vente(uuid: str) -> dict:
    return {"lignes": [], "total_ttc": 3, "mode_paiement": "especes", "offline_uuid": uuid}


def test_une_vente_s_ecrit_et_son_uuid_est_rendu(client):
    sid = _session("Marché témoin")
    r = client.post(f"/api/pos/sessions/{sid}/sync", json={"ventes": [_vente("u-1")]})
    assert r.status_code == 200, r.text
    corps = r.json()
    assert corps["count"] == 1
    assert corps["results"][0]["offline_uuid"] == "u-1"


def test_un_envoi_sans_longueur_annoncee_est_refuse(client):
    sid = _session("Marché sans longueur")
    r = client.post(f"/api/pos/sessions/{sid}/sync", content=b'{"ventes": []}',
                    headers={"transfer-encoding": "chunked", "content-type": "application/json"})
    assert r.status_code == 411, r.status_code


def test_un_corps_au_dela_du_plafond_est_refuse_sans_etre_lu(client):
    sid = _session("Marché gros corps")
    gros = b'{"ventes": []' + b" " * (pos.SYNC_CAISSE_MAX + 10) + b"}"
    r = client.post(f"/api/pos/sessions/{sid}/sync", content=gros,
                    headers={"content-type": "application/json"})
    assert r.status_code == 413, r.status_code


def test_trop_de_ventes_dans_un_envoi_est_refuse(client):
    sid = _session("Marché trop de ventes")
    avant = len(pos.list_ventes(sid)) if hasattr(pos, "list_ventes") else None
    ventes = [{"lignes": [], "total_ttc": 0, "mode_paiement": "especes"}
              for _ in range(pos.SYNC_VENTES_MAX + 1)]
    r = client.post(f"/api/pos/sessions/{sid}/sync", json={"ventes": ventes})
    assert r.status_code == 413, r.status_code
    if avant is not None:
        assert len(pos.list_ventes(sid)) == avant


def test_un_refus_transitoire_sans_aucune_ecriture_ne_rend_pas_200(client, monkeypatch):
    """La caisse ne garde sa file que sur une réponse refusée : un 200 lui faisait tout jeter."""
    sid = _session("Marché base occupée")

    def occupee(**kw):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(pos, "save_vente", occupee)
    r = client.post(f"/api/pos/sessions/{sid}/sync", json={"ventes": [_vente("u-occupee")]})
    assert r.status_code == 409, r.status_code
    corps = r.json()
    assert corps["count"] == 0, corps
    assert corps["errors"][0]["definitif"] is False, corps


def test_un_refus_definitif_est_dit_comme_tel_et_rend_200(client):
    """Une vente que sa forme condamne : la garder en file ferait réessayer sans fin."""
    sid = _session("Marché vente illisible")
    r = client.post(f"/api/pos/sessions/{sid}/sync",
                    json={"ventes": [{"lignes": [], "total_ttc": -1, "mode_paiement": "especes"}]})
    assert r.status_code == 200, r.status_code
    corps = r.json()
    assert corps["count"] == 0, corps
    assert corps["errors"][0]["definitif"] is True, corps


def test_une_vente_illisible_est_un_refus_definitif(client):
    sid = _session("Marché corps mêlé")
    r = client.post(f"/api/pos/sessions/{sid}/sync", json={"ventes": [1, "x", None]})
    assert r.status_code == 200, r.status_code
    assert all(e["definitif"] for e in r.json()["errors"]), r.json()


def test_les_ventes_s_ecrivent_hors_de_la_boucle(client, monkeypatch):
    """`asyncio.get_running_loop()` réussit dans la boucle du serveur, lève dans un fil."""
    sid = _session("Marché hors boucle")
    vu: dict[str, bool] = {}
    vrai = pos.save_vente

    def save_vente(**kw):
        try:
            asyncio.get_running_loop()
            vu["dans_la_boucle"] = True
        except RuntimeError:
            vu["dans_la_boucle"] = False
        return vrai(**kw)

    monkeypatch.setattr(pos, "save_vente", save_vente)
    r = client.post(f"/api/pos/sessions/{sid}/sync", json={"ventes": [_vente("u-boucle")]})
    assert r.status_code == 200, r.text
    assert vu.get("dans_la_boucle") is False, vu


def test_le_plafond_de_demonstration_porte_aussi_sur_les_ventes(monkeypatch, tmp_path):
    """Le plafond des écritures comptables laissait écrire les ventes sans borne."""
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "compta.db"))
    monkeypatch.setattr(pos_storage.selffarm_env, "est_demo", lambda: True)
    monkeypatch.setattr(pos_storage, "VENTES_DEMO_MAX", 2)
    pos_storage.init_db()
    sid = pos_storage.create_session(AUJOURD_HUI, "Marché plafonné")["id"]
    for n in range(2):
        pos_storage.save_vente(session_id=sid, lignes=[], total_ttc=1,
                               mode_paiement="especes", offline_uuid=f"p-{n}")
    try:
        pos_storage.save_vente(session_id=sid, lignes=[], total_ttc=1,
                               mode_paiement="especes", offline_uuid="p-trop")
    except pos_storage.PlafondDemonstration:
        pass
    else:
        raise AssertionError("la vente au-delà du plafond a été écrite")
    assert pos_storage._nb_ventes() == 2
