"""Une ligne du journal ne commence que par ce que l'application y écrit — dans tout le
processus, pas seulement dans la garde.

Mesuré par les deux relectures du lot 0.5.0 : un marché déposé dont le lieu ou le mode de
paiement portait un saut de ligne écrivait une ligne au format exact des vraies, et la ligne
d'accès d'uvicorn portait le chemin entier (5 068 caractères pour un chemin de 5 000)."""

from __future__ import annotations

import io
import logging
from datetime import date

import webapp.main  # noqa: F401  — l'application pose la règle en se chargant
from webapp import journal

FAUX = "x\n23:59:59 [INFO] webapp.garde — LIGNE FORGÉE"


def _ecrit(logger: logging.Logger, *args) -> str:
    sortie = io.StringIO()
    poignee = logging.StreamHandler(sortie)
    poignee.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s — %(message)s"))
    logger.addHandler(poignee)
    try:
        logger.warning(*args)
    finally:
        logger.removeHandler(poignee)
    return sortie.getvalue()


def test_un_texte_de_client_ne_commence_pas_de_ligne():
    texte = _ecrit(logging.getLogger("essai.journal"), "Vente ignorée : %s", FAUX)
    assert texte.count("\n") == 1, texte
    assert "\\n23:59:59" in texte


def test_un_message_trop_long_est_borne():
    texte = _ecrit(logging.getLogger("essai.journal"), "%s", "a" * 50_000)
    assert len(texte) < journal.LONGUEUR_MESSAGE_MAX + 200


def test_la_ligne_d_acces_d_uvicorn_borne_le_chemin():
    acces = logging.getLogger("uvicorn.access")
    chemin = "/" + "a" * 5000
    enregistrement = acces.makeRecord(acces.name, logging.INFO, __file__, 1,
                                      '%s - "%s %s HTTP/%s" %d', ("127.0.0.1:5", "GET", chemin, "1.1", 404), None)
    assert acces.filter(enregistrement)
    assert len(enregistrement.args[2]) <= journal.LONGUEUR_CHEMIN_MAX + 1


def test_le_lieu_d_un_marche_depose_ne_forge_pas_de_ligne(client, caplog):
    marche = {"format": "selffarm-pos-marche",
              "session": {"date_marche": date.today().isoformat(), "lieu": FAUX}}
    with caplog.at_level(logging.INFO):
        r = client.post("/pos/import-marche", files={"file": ("m.json", __import__("json").dumps(marche).encode())},
                        follow_redirects=False)
    assert r.status_code == 303, r.text[:200]
    lignes = caplog.text.splitlines()
    assert lignes and not any(l.startswith("23:59:59") for l in lignes), caplog.text[-600:]
