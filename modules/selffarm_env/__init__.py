"""Le mode d'exécution de SelfFarm, lu à UN seul endroit.

`SELFFARM_ENV` avait huit lecteurs, dont un seul normalisait la casse. Une
faute de casse dans l'unité du service ne dégradait donc pas tous les lecteurs
dans le même sens, et c'est ce qui la rendait dangereuse :

- avec `DEMO`, la sauvegarde ne se savait plus en démonstration et levait sa
  lecture seule, pendant que la compta et la facture, elles, se fermaient ;
- avec `PERSO`, les scénarios nominatifs s'affichaient, sans le bandeau qui
  dit « données réelles ».

La valeur est maintenant normalisée une fois (blancs, casse) et confrontée à un
vocabulaire fermé. Une valeur inconnue vaut `prod` — le mode sans fonction de
démonstration ni scénario nominatif — et le dit au journal : une faute de
frappe ne doit ni ouvrir un mode, ni passer inaperçue.
"""

from __future__ import annotations

import logging
import os

log = logging.getLogger(__name__)

MODES = ("prod", "dev", "demo", "perso")
DEFAUT = "prod"
_deja_signale: set[str] = set()


def mode() -> str:
    """Le mode courant, parmi MODES. Relu à chaque appel : les tests le changent."""
    brut = os.environ.get("SELFFARM_ENV", DEFAUT)
    # Les guillemets : `docker run --env-file` les transmet tels quels, là où un shell les retire.
    valeur = brut.strip().strip("\"'").strip().lower()
    if valeur in MODES:
        return valeur
    if brut not in _deja_signale:
        _deja_signale.add(brut)
        log.warning("SELFFARM_ENV=%r n'est pas un mode connu %s : traité comme %r",
                    brut, MODES, DEFAUT)
    return DEFAUT


def est_demo() -> bool:
    return mode() == "demo"


def est_perso() -> bool:
    return mode() == "perso"
