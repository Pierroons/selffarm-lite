"""Une ligne du journal ne commence que par ce que l'application y écrit.

Un texte venu d'un client — chemin de requête, lieu ou mode de paiement d'un marché déposé —
pouvait y porter un saut de ligne, et faire commencer une ligne au format exact des vraies.
Mesuré par les deux relectures du lot 0.5.0 : la garde était fermée, le marché déposé et la
ligne d'accès d'uvicorn ne l'étaient pas. La règle vaut donc pour tout le processus, au moment
où un enregistrement devient du texte, et non appel par appel."""

from __future__ import annotations

import logging

# Assez pour un message de l'application, pas pour qu'un client remplisse le journal.
LONGUEUR_MESSAGE_MAX = 2000
LONGUEUR_CHEMIN_MAX = 500


def pour_le_journal(texte, longueur: int = 200) -> str:
    """Un texte rendu inoffensif pour une ligne de journal : les caractères non imprimables
    sont rendus par leur échappement, et la longueur est bornée."""
    texte = "" if texte is None else str(texte)
    sur = "".join(c if c.isprintable() else repr(c)[1:-1] for c in texte[:longueur])
    return sur + ("…" if len(texte) > longueur else "")


class _LigneSure(logging.LogRecord):
    """Le message d'un enregistrement, une fois ses arguments substitués, tient sur une ligne.
    Une trace d'exception s'écrit à part et garde ses lignes."""

    def getMessage(self) -> str:
        return pour_le_journal(super().getMessage(), LONGUEUR_MESSAGE_MAX)


def _borner_l_acces(record: logging.LogRecord) -> bool:
    """La ligne d'accès d'uvicorn compose son texte depuis ses arguments, pas depuis le
    message : le chemin (troisième argument) y passait entier."""
    if isinstance(record.args, tuple) and len(record.args) == 5:
        args = list(record.args)
        args[2] = pour_le_journal(args[2], LONGUEUR_CHEMIN_MAX)
        record.args = tuple(args)
    return True


def installer() -> None:
    logging.setLogRecordFactory(_LigneSure)
    acces = logging.getLogger("uvicorn.access")
    if _borner_l_acces not in acces.filters:
        acces.addFilter(_borner_l_acces)
