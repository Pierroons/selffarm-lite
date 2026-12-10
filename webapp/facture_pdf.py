"""Le PDF d'une facture, depuis `invoice/facture.html.j2` : un seul rendu pour la création,
la démonstration et la facture tirée du journal.

Le gabarit finit en `.j2` : l'échappement par défaut de starlette (`select_autoescape`)
n'y échapperait rien. Il a donc son environnement, échappé, et son rendu ne charge
aucune ressource (`rendu_pdf`).
"""

from __future__ import annotations

from pathlib import Path

import anyio
import anyio.to_thread
from jinja2 import Environment, FileSystemLoader
from rendu_pdf import html_vers_pdf

GABARITS = Path(__file__).parent / "templates"
_environnement = Environment(loader=FileSystemLoader(str(GABARITS)), autoescape=True)


def facture_html(data: dict) -> str:
    return _environnement.get_template("invoice/facture.html.j2").render(**data)


def facture_pdf(data: dict) -> bytes:
    return html_vers_pdf(facture_html(data))


# Deux rendus à la fois au plus, chacun hors de la boucle du serveur, et l'attente se fait
# DANS la boucle, sur une réserve de fils à part.
#
# Rendu dans la boucle, un PDF la tenait le temps de sa fabrication : 30 requêtes anonymes à
# la démonstration tenaient chaque autre visiteur à 2,8 s par requête. Un sémaphore pris à
# l'intérieur du fil n'a fait que déplacer la panne : chaque rendu en attente occupait un des
# 40 fils de la réserve commune d'anyio, que prennent aussi les routes synchrones (`/healthz`)
# et les fichiers statiques. La bascule est à 40 exactement, prouvée en réglant la réserve à
# 10 : 39 connexions ne coûtent rien, 40 font attendre `/healthz` 0,3 s, 120 le font attendre
# 14 à 18 s (relecture croisée du lot 0.5.0, qui a aussi mesuré ce correctif-ci à 0,07 s pour
# les mêmes 120 connexions).
#
# `CapacityLimiter` est la forme qu'emploie déjà la route du dossier DNJA, qui n'a jamais eu
# ce défaut : l'attente est un `await`, et aucun fil n'est pris avant d'être utile.
RENDUS_SIMULTANES = 2
RENDUS_PDF = anyio.CapacityLimiter(RENDUS_SIMULTANES)


async def facture_pdf_hors_boucle(data: dict) -> bytes:
    return await anyio.to_thread.run_sync(lambda: facture_pdf(data), limiter=RENDUS_PDF)
