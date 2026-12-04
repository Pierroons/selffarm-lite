"""Le PDF d'une facture, depuis `invoice/facture.html.j2` : un seul rendu pour la création,
la démonstration et la facture tirée du journal.

Le gabarit finit en `.j2` : l'échappement par défaut de starlette (`select_autoescape`)
n'y échapperait rien. Il a donc son environnement, échappé, et son rendu ne charge
aucune ressource (`rendu_pdf`).
"""

from __future__ import annotations

import threading
from pathlib import Path

from fastapi.concurrency import run_in_threadpool
from jinja2 import Environment, FileSystemLoader
from rendu_pdf import html_vers_pdf

GABARITS = Path(__file__).parent / "templates"
_environnement = Environment(loader=FileSystemLoader(str(GABARITS)), autoescape=True)


def facture_html(data: dict) -> str:
    return _environnement.get_template("invoice/facture.html.j2").render(**data)


def facture_pdf(data: dict) -> bytes:
    return html_vers_pdf(facture_html(data))


# Deux rendus à la fois au plus, chacun hors de la boucle du serveur. Rendu dans la boucle, un
# PDF la tenait le temps de sa fabrication : 30 requêtes anonymes à la démonstration tenaient
# chaque autre visiteur à 2,8 s par requête (mesuré par une relecture du lot 0.5.0). Les rendus
# en attente attendent dans leur fil, pas dans la boucle.
RENDUS_SIMULTANES = 2
_rendus = threading.BoundedSemaphore(RENDUS_SIMULTANES)


def _rendre(data: dict) -> bytes:
    with _rendus:
        return facture_pdf(data)


async def facture_pdf_hors_boucle(data: dict) -> bytes:
    return await run_in_threadpool(_rendre, data)
