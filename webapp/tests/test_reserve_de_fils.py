"""Les rendus de PDF en attente ne prennent plus un fil de la réserve commune.

Le sémaphore était pris à l'intérieur de `run_in_threadpool` : chaque rendu en attente occupait
un des 40 fils de la réserve d'anyio, que prennent aussi les routes synchrones (`/healthz`) et
les fichiers statiques. Le titre du correctif d'alors — « un PDF ne tient plus le serveur » —
n'était donc vrai que sous 40 requêtes simultanées. Mesuré par les deux relectures du lot 0.5.0
et leur renvoi croisé : la bascule est à 40 exactement (prouvée en réglant la réserve à 10),
39 connexions ne coûtent rien, 40 font attendre `/healthz` 0,3 s, 120 le font attendre 14 à
18 s ; et 0,07 s avec ce correctif-ci.

La réserve est réduite ici pour que la propriété s'éprouve en une seconde : ce qui compte est
qu'une route synchrone soit encore servie quand les rendus en attente dépassent le nombre de
fils, pas la valeur du seuil.
"""

from __future__ import annotations

import asyncio
import threading
import time

import anyio.to_thread
import httpx
import selffarm_env

import webapp.facture_pdf as fp
from webapp.main import app

FILS = 3
RENDUS = 10


def test_une_route_synchrone_est_servie_pendant_une_rafale_de_rendus(monkeypatch):
    # Sans ce mode, `/invoice/generer-demo` rend 404 : la rafale ne rendrait aucun PDF et le
    # banc serait vert sans avoir rien mesuré — il l'a été une fois, en 0,26 s pour dix rendus
    # de 0,5 s. L'assertion sur le pic tient ce zéro.
    monkeypatch.setattr(selffarm_env, "est_demo", lambda: True)

    en_cours, pic, verrou = [0], [0], threading.Lock()

    def rendu_lent(data):
        with verrou:
            en_cours[0] += 1
            pic[0] = max(pic[0], en_cours[0])
        time.sleep(0.5)
        with verrou:
            en_cours[0] -= 1
        return b"%PDF-essai"

    monkeypatch.setattr(fp, "facture_pdf", rendu_lent)

    async def rafale():
        reserve = anyio.to_thread.current_default_thread_limiter()
        jetons = reserve.total_tokens
        reserve.total_tokens = FILS
        try:
            transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 50000))
            async with httpx.AsyncClient(transport=transport,
                                         base_url="http://127.0.0.1:8001") as c:
                rendus = [asyncio.create_task(c.get("/invoice/generer-demo"))
                          for _ in range(RENDUS)]
                await asyncio.sleep(0.15)  # le temps que la rafale occupe ce qu'elle peut
                debut = time.monotonic()
                sante = await c.get("/healthz")
                attente = time.monotonic() - debut
                await asyncio.gather(*rendus, return_exceptions=True)
                return sante, attente
        finally:
            reserve.total_tokens = jetons

    sante, attente = asyncio.run(rafale())

    assert pic[0] >= 1, "aucun rendu n'a eu lieu : le banc n'a rien mesuré"
    assert sante.status_code == 200, sante.status_code
    assert attente < 0.4, f"/healthz a attendu {attente:.2f} s derrière {RENDUS} rendus"
    assert pic[0] <= fp.RENDUS_SIMULTANES, f"{pic[0]} rendus simultanés"
