"""La caisse du PC ne retire de sa file que les ventes dont le PC confirme l'écriture.

`flushOfflineQueue` jetait la file entière sur toute réponse acceptée. Deux pannes en
découlaient, mesurées en relecture du lot 0.5.0 : la route de synchro rendait 200 même
lorsqu'aucune vente n'était écrite, et les ventes qu'une base occupée refusait — rendues dans
`errors` — disparaissaient avec la file. Ce qui est éprouvé ici est donc ce qui RESTE en file,
pas le texte du script : une `removeItem` déplacée passerait un contrôle statique.
"""

from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
CAISSE = RACINE / "webapp" / "static" / "pos" / "caisse.js"
HARNAIS = Path(__file__).with_name("harnais_flush_caisse.js")


@pytest.fixture(scope="module")
def verdict() -> dict:
    node = shutil.which("node")
    if node is None:
        pytest.skip("node absent")
    r = subprocess.run([node, str(HARNAIS), str(CAISSE)], capture_output=True, text=True,
                       timeout=60, check=False)
    assert r.returncode == 0, r.stderr
    return json.loads(r.stdout)


def test_quand_le_pc_ecrit_tout_la_file_est_videe(verdict):
    assert verdict["tout_ecrit"] is None, verdict


def test_la_vente_que_le_pc_n_a_pas_ecrite_reste_en_file(verdict):
    assert verdict["une_seule_ecrite"] == ["u-2"], verdict


def test_une_vente_refusee_definitivement_quitte_la_file(verdict):
    """La garder ferait réessayer la caisse sans fin ; celle qui peut encore réussir reste."""
    assert verdict["un_refus_definitif"] == ["u-2"], verdict


def test_un_refus_laisse_la_file_intacte(verdict):
    assert verdict["refus_409"] == ["u-1", "u-2"], verdict
