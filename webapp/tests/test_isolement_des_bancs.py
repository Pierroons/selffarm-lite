"""Une variable `SELFFARM_` exportée dans le shell ne fait pas écrire les bancs hors de chez eux."""

from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path

RACINE = Path(__file__).resolve().parents[2]


def test_une_base_exportee_dans_le_shell_n_est_pas_touchee_par_la_suite(tmp_path):
    piege = tmp_path / "vraie-compta.db"
    env = {**os.environ, "SELFFARM_COMPTA_DB": str(piege), "SELFFARM_DATA_DIR": str(tmp_path / "vraies-donnees"),
           "SELFFARM_ENV": "demo"}
    r = subprocess.run([sys.executable, "-m", "pytest", "-q", "-p", "no:cacheprovider",
                        "webapp/tests/test_avoir.py", "modules/self_elevage/tests/test_elevage.py"],
                       cwd=RACINE, env=env, capture_output=True, text=True, timeout=300, check=False)
    assert r.returncode == 0, r.stdout[-1500:]
    assert not piege.exists(), "la suite a écrit dans la base exportée"
    assert not (tmp_path / "vraies-donnees").exists(), "la suite a écrit dans le dossier exporté"
