"""La chaîne de l'article 289-VII ne se rompt pas quand une écriture tombe pendant un import.

Mesuré par la relecture croisée du lot 0.5.0 : la transaction d'un marché honnête de 300 à
400 ventes tient 13 à 25 ms, et une saisie tombant dans cette fenêtre rompait la chaîne
4 fois sur 4. `save_ecriture` lisait le hash de la dernière écriture hors de tout verrou,
attendait le verrou de l'import, puis insérait derrière l'écriture du marché avec un
`hash_previous` périmé. Deux conséquences mesurées : `/compta/integrite` rendait « Chaîne
brisée » sans qu'aucune écriture ait été modifiée, et la vérification s'arrêtant à la première
rupture, une altération réelle postérieure ne s'en distinguait plus.

Les épreuves tournent dans des fils du processus du banc : `_fil` étant thread-local, chaque
fil ouvre sa propre connexion, ce qui suffit à jouer la course sur le verrou d'écriture.
"""

from __future__ import annotations

import threading
import time
from datetime import date
from decimal import Decimal


def _base_neuve(tmp_path, monkeypatch):
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "compta.db"))
    monkeypatch.delenv("SELFFARM_ENV", raising=False)
    from self_agri_book import storage

    storage.init_db()
    return storage


def _ecrire(storage, n: int):
    return storage.save_ecriture(
        date_operation=date(2026, 12, 8),
        journal="VEN",
        numero_piece=f"P-{n}",
        libelle=f"épreuve {n}",
        compte_debit="411",
        compte_credit="701",
        montant_ttc=Decimal("10.00"),
        source_module="banc_chaine",
        source_id=f"chaine-{n}",
    )


def test_ecritures_successives_laissent_la_chaine_valide(tmp_path, monkeypatch):
    """Témoin : sans course, la chaîne est valide — ce cas doit rester vert en toute version."""
    storage = _base_neuve(tmp_path, monkeypatch)
    for n in range(5):
        _ecrire(storage, n)
    verdict = storage.verify_chain()
    assert verdict["valid"] is True, verdict
    assert verdict["nb_ecritures"] == 5


def test_une_ecriture_pendant_une_transaction_ne_rompt_pas_la_chaine(tmp_path, monkeypatch):
    """Le cas d'O1 : une saisie tombe dans la fenêtre où l'import tient le verrou."""
    storage = _base_neuve(tmp_path, monkeypatch)
    _ecrire(storage, 0)

    erreurs: list[BaseException] = []

    def import_qui_tient_le_verrou():
        try:
            with storage.transaction():
                _ecrire(storage, 1)
                time.sleep(0.4)
        except BaseException as exc:  # pragma: no cover - remonté par le banc
            erreurs.append(exc)

    def saisie_pendant_l_import():
        try:
            time.sleep(0.05)
            _ecrire(storage, 2)
        except BaseException as exc:  # pragma: no cover - remonté par le banc
            erreurs.append(exc)

    fils = [threading.Thread(target=import_qui_tient_le_verrou),
            threading.Thread(target=saisie_pendant_l_import)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(timeout=30)

    assert not erreurs, erreurs
    verdict = storage.verify_chain()
    assert verdict["valid"] is True, verdict
    assert verdict["nb_ecritures"] == 3, verdict


def test_huit_ecritures_simultanees_laissent_la_chaine_valide(tmp_path, monkeypatch):
    """Huit écrivains sans transaction : aucun ne doit insérer derrière un hash périmé."""
    storage = _base_neuve(tmp_path, monkeypatch)
    erreurs: list[BaseException] = []
    depart = threading.Barrier(8)

    def ecrivain(n: int):
        try:
            depart.wait(timeout=10)
            _ecrire(storage, n)
        except BaseException as exc:  # pragma: no cover - remonté par le banc
            erreurs.append(exc)

    fils = [threading.Thread(target=ecrivain, args=(n,)) for n in range(8)]
    for f in fils:
        f.start()
    for f in fils:
        f.join(timeout=60)

    assert not erreurs, erreurs
    verdict = storage.verify_chain()
    assert verdict["valid"] is True, verdict
    assert verdict["nb_ecritures"] == 8, verdict
