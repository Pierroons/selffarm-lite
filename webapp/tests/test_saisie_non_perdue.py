"""Une saisie manuelle s'écrit, ou le dit — elle ne disparaît pas sous un « saisie=ok ».

Mesuré par la relecture croisée du lot 0.5.0 : `_numero_piece` tirait son suffixe parmi
90 valeurs (`randint(10, 99)`) pour une minute et un journal donnés, et la route l'appelait
deux fois — une fois pour le numéro de pièce, une fois dans la clé de source. Deux saisies de
la même minute partageaient donc leur clé une fois sur 90 ; `save_ecriture` rendait l'écriture
existante sans rien écrire, et la route redirigeait vers « saisie=ok ». 29 saisies perdues
sur 82 dans l'épreuve. Trois propriétés tiennent ici : assez de valeurs pour que la collision
ne soit plus un évènement ordinaire, un seul tirage par saisie, et un refus dit à l'écran si
la clé est malgré tout déjà prise.
"""

from __future__ import annotations

import re

from self_agri_book import storage

from webapp.routes import compta


def test_le_suffixe_du_numero_de_piece_porte_assez_de_valeurs():
    """200 tirages dans la même minute : au plus 90 valeurs distinctes étaient possibles."""
    tires = {compta._numero_piece("VEN") for _ in range(200)}
    assert len(tires) >= 180, f"{len(tires)} valeurs distinctes sur 200 tirages"


def test_la_forme_du_numero_de_piece_reste_lisible():
    numero = compta._numero_piece("VEN")
    assert re.fullmatch(r"M-VEN-\d{8}-\d{4}-[0-9a-f]{6}", numero), numero


def test_deux_saisies_de_la_meme_minute_s_ecrivent_toutes_les_deux(client):
    avant = len(storage.list_ecritures())
    donnees = {"date_operation": "2026-11-02", "libelle": "saisie", "montant_ht": "10",
               "taux_tva": "20"}
    for _ in range(2):
        r = client.post("/compta/saisie/vente", data=donnees, follow_redirects=False)
        assert r.status_code == 303, r.status_code
        assert "saisie=ok" in r.headers["location"], r.headers["location"]
    assert len(storage.list_ecritures()) == avant + 2


def test_la_piece_ecrite_et_sa_cle_de_source_portent_le_meme_suffixe(client):
    donnees = {"date_operation": "2026-11-02", "libelle": "cohérence", "montant_ht": "11",
               "taux_tva": "20"}
    r = client.post("/compta/saisie/vente", data=donnees, follow_redirects=False)
    assert r.status_code == 303
    ecriture = storage.list_ecritures()[0]
    assert ecriture["source_id"] == f"vente-{ecriture['numero_piece']}", dict(ecriture)


def test_une_cle_deja_prise_est_dite_et_non_avalee(client, monkeypatch):
    """Le filet : si la clé est malgré tout déjà prise, la saisie est refusée, pas perdue."""
    monkeypatch.setattr(compta, "_numero_piece",
                        lambda prefix: f"M-{prefix}-20261102-1015-aaaaaa")
    donnees = {"date_operation": "2026-11-02", "libelle": "collision", "montant_ht": "12",
               "taux_tva": "20"}
    premier = client.post("/compta/saisie/vente", data=donnees, follow_redirects=False)
    assert premier.status_code == 303 and "saisie=ok" in premier.headers["location"]

    avant = len(storage.list_ecritures())
    second = client.post("/compta/saisie/vente", data=donnees, follow_redirects=False)
    assert len(storage.list_ecritures()) == avant, "la seconde saisie n'a rien écrit"
    assert second.status_code == 303, second.status_code
    cible = second.headers["location"]
    assert "saisie=ok" not in cible, cible
    assert "erreur=" in cible, cible
