"""Un marché s'enregistre en entier ou pas du tout, même coupé en plein import, même déposé
deux fois au même instant par deux processus.

Mesuré par les deux relectures du lot 0.5.0 sur l'état d'avant : un import coupé à la 3e vente
sur 10 laissait une session ouverte, que le dépôt suivant fermait telle quelle — 20 € écrits
pour 100 €, puis « déjà enregistré » à chaque rejeu ; et huit processus déposant le même marché
de 400 ventes en laissaient 7. Chaque épreuve tourne ici dans de vrais processus, sur une base
à elle : une doublure dans le processus du banc ne joue ni la coupure ni le recouvrement."""

from __future__ import annotations

import json
import sqlite3
import subprocess
import sys
import time
from datetime import date
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]

ENFANT = r"""
import json, os, sys, time
sys.path[:0] = [sys.argv[1] + "/modules", sys.argv[1]]
from webapp.routes import pos as route
marche = json.loads(open(sys.argv[2], encoding="utf-8").read())
coupure = int(sys.argv[3])
if coupure:
    vraie, n = route.save_vente, [0]
    def save_vente(**k):
        n[0] += 1
        if n[0] == coupure:
            os._exit(9)          # le courant qui tombe : ni rollback, ni finally
        return vraie(**k)
    route.save_vente = save_vente
depart = sys.argv[4]
while depart != "-" and not os.path.exists(depart):
    time.sleep(0.005)
print(json.dumps(route._importer_marche(marche)))
"""


def _marche(nb_ventes: int) -> dict:
    return {
        "format": "selffarm-pos-marche", "device_uuid": "dev-atomique",
        "session": {"date_marche": date.today().isoformat(), "lieu": "Marché atomique",
                    "started_at": "2026-12-04T06:30:00.000Z"},
        "chargement": [{"produit_nom": "Miel", "unite": "pot", "quantite_chargee": nb_ventes}],
        "ventes": [{"offline_uuid": f"mob-atomique-{i}", "lignes": [], "total_ttc": 10.0,
                    "mode_paiement": "especes"} for i in range(nb_ventes)],
        "residus": [{"produit_nom": "Miel", "unite": "pot", "quantite": 1, "status": "stock"}],
    }


def _lancer(tmp_path: Path, marche: dict, *, coupure: int = 0, depart: str = "-") -> subprocess.Popen:
    fichier = tmp_path / "marche.json"
    fichier.write_text(json.dumps(marche), encoding="utf-8")
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
           "SELFFARM_DATA_DIR": str(tmp_path / "donnees"),
           "SELFFARM_COMPTA_DB": str(tmp_path / "compta.db")}
    return subprocess.Popen([sys.executable, "-c", ENFANT, str(RACINE), str(fichier), str(coupure), depart],
                            env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)


def _etat(tmp_path: Path) -> tuple[int, int, float, int]:
    """(sessions, ventes, montant de l'écriture du marché, résidus) dans la base de l'épreuve."""
    with sqlite3.connect(tmp_path / "compta.db") as c:
        sessions = c.execute("SELECT id FROM pos_session WHERE origine IS NOT NULL").fetchall()
        ventes = c.execute("SELECT COUNT(*) FROM pos_vente").fetchone()[0]
        montant = c.execute("SELECT COALESCE(SUM(montant_ttc), 0) FROM ecritures_comptables "
                            "WHERE source_module = 'self_pos'").fetchone()[0]
        residus = c.execute("SELECT COUNT(*) FROM pos_residu_marche").fetchone()[0]
    return len(sessions), ventes, float(montant), residus


def test_une_coupure_en_plein_import_ne_laisse_rien_et_le_rejeu_enregistre_tout(tmp_path):
    marche = _marche(10)

    coupe = _lancer(tmp_path, marche, coupure=3)
    assert coupe.wait(timeout=60) == 9, coupe.stderr.read()[-2000:]
    assert _etat(tmp_path) == (0, 0, 0.0, 0), "la coupure a laissé un marché à moitié écrit"

    rejeu = _lancer(tmp_path, marche)
    sortie, erreurs = rejeu.communicate(timeout=60)
    assert rejeu.returncode == 0, erreurs[-2000:]
    assert json.loads(sortie)[1:] == [False, 0], "le rejeu se croit déjà enregistré"
    assert _etat(tmp_path) == (1, 10, 100.0, 1)


def test_quatre_depots_simultanes_du_meme_marche_l_enregistrent_une_fois_en_entier(tmp_path):
    marche = _marche(300)
    depart = tmp_path / "depart"
    enfants = [_lancer(tmp_path, marche, depart=str(depart)) for _ in range(4)]
    time.sleep(1.5)           # que les quatre aient chargé l'application avant le départ
    depart.touch()

    rendus = []
    for e in enfants:
        sortie, erreurs = e.communicate(timeout=120)
        assert e.returncode == 0, erreurs[-2000:]
        rendus.append(json.loads(sortie))

    assert sorted(r[1] for r in rendus) == [False, True, True, True], rendus
    assert len({r[0] for r in rendus}) == 1
    assert _etat(tmp_path) == (1, 300, 3000.0, 1)
