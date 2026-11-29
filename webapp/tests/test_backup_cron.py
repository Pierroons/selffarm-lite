"""La planification de la sauvegarde écrit une ligne de crontab : ses trois champs y
entrent, et tout ce qui suit le cinquième champ d'une telle ligne est une commande.

Le champ du jour venait d'un formulaire, sans compte, et y était collé tel quel :
quiconque joignait la route écrivait une commande que cron exécutait.
"""

from __future__ import annotations

import pytest
import self_backup


@pytest.fixture
def crontab(monkeypatch):
    ecrit: list[list[str]] = []
    monkeypatch.setattr(self_backup, "_crontab_read", lambda: ["0 3 * * * autre-tache"])
    monkeypatch.setattr(self_backup, "_crontab_write", lambda lignes: ecrit.append(list(lignes)))
    return ecrit


@pytest.mark.parametrize("dow", ["*", "0", "3", "6", " 2 "])
def test_un_jour_valide_est_pose(crontab, dow):
    ligne = self_backup.set_cron_schedule(hour=20, dow=dow)
    assert ligne.split()[:5] == ["0", "20", "*", "*", dow.strip()]
    assert len(crontab) == 1 and crontab[0][0] == "0 3 * * * autre-tache", "le reste de la crontab est gardé"


@pytest.mark.parametrize("dow", [
    "* touch /tmp/preuve #", "1 ; id", "*\n* * * * * id", "7", "1-5", "", "lun", "0 0",
])
def test_un_jour_qui_n_en_est_pas_un_n_ecrit_rien(crontab, dow):
    with pytest.raises(ValueError):
        self_backup.set_cron_schedule(hour=20, dow=dow)
    assert crontab == [], "rien ne doit être écrit quand un champ est refusé"


@pytest.mark.parametrize("hour,minute", [(24, 0), (-1, 0), (20, 60), (20, -1)])
def test_une_heure_hors_bornes_n_ecrit_rien(crontab, hour, minute):
    with pytest.raises(ValueError):
        self_backup.set_cron_schedule(hour=hour, dow="*", minute=minute)
    assert crontab == []
