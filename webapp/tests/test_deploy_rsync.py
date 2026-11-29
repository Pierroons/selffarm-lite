"""Les règles rsync de `scripts/deploy.sh`, jouées telles que le script les écrit.

Un `--exclude` fait deux choses : il cache le chemin à l'envoi, et il le PROTÈGE
à l'arrivée — `--delete` n'y touche plus. C'est voulu pour `/data` et `.venv`,
qui vivent sur la prod. C'était faux pour les scénarios nominatifs : arrivés une
fois sur la prod, ils y survivaient à tous les déploiements, quand le commentaire
du script affirmait l'inverse.

Le test extrait les options de la vraie ligne du script et lance rsync entre deux
dossiers jetables : il juge ce que le script fera, pas ce qu'il dit.
"""

from __future__ import annotations

import re
import shlex
import shutil
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "deploy.sh"


def _options() -> list[str]:
    ligne = next(l for l in SCRIPT.read_text(encoding="utf-8").splitlines()
                 if "rsync -a --delete" in l and "$PROD/" in l)
    mots = shlex.split(ligne.strip())
    # TOUTES les options de la ligne, pas un choix : une option ajoutée demain (une
    # sauvegarde des fichiers retirés, une autre règle de suppression) doit être jouée ici.
    debut = mots.index("rsync") + 1
    fin = next(i for i, m in enumerate(mots) if "$STAGE" in m)
    return mots[debut:fin]


@pytest.fixture
def lot_et_prod(tmp_path):
    assert shutil.which("rsync"), "rsync est requis : c'est l'outil que le script emploie"
    lot, prod = tmp_path / "lot", tmp_path / "prod"
    (lot / "examples").mkdir(parents=True)
    (lot / "examples" / "hypotheses-demo-publique.yaml").write_text("publie")
    (lot / "webapp").mkdir()
    (lot / "webapp" / "main.py").write_text("code")
    # la prod, telle qu'un accident de copie l'aurait laissée
    for chemin in ["examples/hypotheses-pierroons-x.yaml", "examples/hypotheses-perso-y.yaml",
                   "examples/_perso/dossier.yaml", "webapp/ancien.py",
                   "data/compta.db", ".venv/bin/python", "modules/self_aid/data/aides.yaml"]:
        (prod / chemin).parent.mkdir(parents=True, exist_ok=True)
        (prod / chemin).write_text("x")
    return lot, prod


def _deployer(lot: Path, prod: Path) -> None:
    subprocess.run(["rsync", *_options(), f"{lot}/", f"{prod}/"], check=True, timeout=60)


def test_un_fichier_nominatif_arrive_en_prod_n_y_survit_pas(lot_et_prod):
    lot, prod = lot_et_prod
    _deployer(lot, prod)
    restes = [p.relative_to(prod).as_posix() for p in prod.rglob("*")
              if re.search(r"pierroons|perso", p.name)]
    assert restes == [], f"survivent au déploiement : {restes}"


def test_les_donnees_et_le_venv_de_la_prod_restent_proteges(lot_et_prod):
    """La contrepartie : ce correctif ne doit rien retirer de ce qui vit sur la prod."""
    lot, prod = lot_et_prod
    _deployer(lot, prod)
    assert (prod / "data" / "compta.db").exists()
    assert (prod / ".venv" / "bin" / "python").exists()


def test_le_code_retire_du_lot_est_retire_de_la_prod(lot_et_prod):
    lot, prod = lot_et_prod
    _deployer(lot, prod)
    assert not (prod / "webapp" / "ancien.py").exists()
    assert (prod / "webapp" / "main.py").read_text() == "code"


def test_un_fichier_nominatif_du_lot_n_est_jamais_envoye(lot_et_prod):
    """Le lot est un `git archive`, il n'en contient pas ; si un jour il en contenait
    un, la règle doit encore le cacher."""
    lot, prod = lot_et_prod
    (lot / "examples" / "hypotheses-perso-z.yaml").write_text("fuite")
    _deployer(lot, prod)
    assert not (prod / "examples" / "hypotheses-perso-z.yaml").exists()


def test_les_donnees_livrees_par_les_modules_arrivent(lot_et_prod):
    """Seul `/data` de la racine vit sur la prod. Les `data/` des modules sont du contenu
    LIVRÉ : la règle qui protège le premier doit rester ancrée, sinon elle fige aussi les
    seconds et une mise à jour du catalogue d'aides n'arrive jamais."""
    lot, prod = lot_et_prod
    (lot / "modules" / "self_aid" / "data").mkdir(parents=True)
    (lot / "modules" / "self_aid" / "data" / "aides.yaml").write_text("catalogue neuf")
    _deployer(lot, prod)
    assert (prod / "modules" / "self_aid" / "data" / "aides.yaml").read_text() == "catalogue neuf"
