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


# ── Qui peut joindre l'application ────────────────────────────────────────────
# L'application n'a pas de compte : qui la joint a tous les droits. La situation
# dit d'où elle accepte d'être jointe, et c'est une déclaration de celui qui la lance.
#   local   elle ne sert que la machine où elle tourne (défaut)
#   reseau  la machine a tout ; le réseau local n'a que la caisse du téléphone
#   relais  elle est derrière un frontal ou dans un conteneur : personne n'est « la machine »
SITUATIONS = ("local", "reseau", "relais")
SITUATION_DEFAUT = "local"


def situation() -> str:
    """La situation déclarée, parmi SITUATIONS. Une valeur inconnue vaut `local` : une
    faute de frappe ferme. La démonstration impose `relais`, sans seconde variable à oublier."""
    if est_demo():
        return "relais"
    brut = os.environ.get("SELFFARM_SITUATION", SITUATION_DEFAUT)
    valeur = brut.strip().strip("\"'").strip().lower()
    if valeur in SITUATIONS:
        return valeur
    cle = f"situation:{brut}"
    if cle not in _deja_signale:
        _deja_signale.add(cle)
        log.warning("SELFFARM_SITUATION=%r n'est pas une situation connue %s : traitée comme %r",
                    brut, SITUATIONS, SITUATION_DEFAUT)
    return SITUATION_DEFAUT


def noms() -> frozenset[str]:
    """Les noms d'hôte sous lesquels l'application accepte d'être appelée, en plus d'une
    adresse et de `localhost` (`SELFFARM_NOMS`, séparés par des virgules ou des blancs)."""
    brut = os.environ.get("SELFFARM_NOMS", "")
    return frozenset(n.strip().strip("\"'").lower().rstrip(".") for n in brut.replace(",", " ").split() if n.strip())



def conteneur() -> bool:
    """Vrai si l'application se déclare dans un conteneur (`SELFFARM_CONTENEUR=1`).

    Dans un conteneur, l'écoute est large par construction et le pair est la passerelle,
    jamais la boucle locale : l'application ne PEUT pas voir d'où vient une connexion.
    Cette déclaration lui fait tenir pour « la machine » tout pair qui l'appelle sous un nom
    local. C'est exact tant que le port n'est publié que sur la machine (`127.0.0.1:…`), ce
    que fait le fichier de composition livré ; publié plus large, c'est faux, et
    l'application ne peut pas le détecter.
    """
    return os.environ.get("SELFFARM_CONTENEUR", "").strip().strip("\"'").lower() in ("1", "oui", "true", "yes")
