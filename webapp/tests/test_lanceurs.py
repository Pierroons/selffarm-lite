"""Tout ce qui démarre SelfFarm passe par `python -m webapp.main`.

Ce point d'entrée porte deux contrôles qu'un `uvicorn webapp.main:app` ne porte pas : le refus
de servir une écoute large dont la situation n'est pas déclarée, et `proxy_headers=False`.
Le second compte parce qu'uvicorn active `proxy_headers` par défaut. Un lanceur qui revient à
un `uvicorn` nu rend ces contrôles décoratifs — ils ont déjà été écrits sans qu'aucun chemin
réel les traverse."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]

# Ce qui lance l'application, dans ce dépôt. Le point d'entrée lui-même n'y figure pas :
# c'est lui qui a le droit d'appeler uvicorn.
LANCEURS = [
    RACINE / "Dockerfile",
    RACINE / "serve-lan.sh",
    RACINE / "README.md",
    RACINE / ".github" / "workflows" / "ci.yml",
    RACINE / "install.sh",
    RACINE / "scripts" / "run-demo-public.sh",
    RACINE / "scripts" / "run-demo-client.sh",
    RACINE / "webapp" / "README.md",
]

# Le point d'entrée a seul le droit d'appeler uvicorn ; ce banc porte les formes qu'il cherche.
HORS_BALAYAGE = {"webapp/main.py", "webapp/tests/test_lanceurs.py"}

# Les séparateurs tolérés entre deux mots d'une commande : l'espace du shell, mais aussi la
# virgule et les guillemets de la forme JSON d'un CMD Docker, et le guillemet fermant d'un
# chemin comme `"$RUNNER_TEMP/venv/bin/python"`. Mes premières expressions les ignoraient, et
# deux lanceurs pourtant corrects étaient déclarés fautifs.
ENTRE = r"[\"\']?[\s,]+[\"\']?"
POINT_D_ENTREE = re.compile(rf"python3?{ENTRE}-m{ENTRE}webapp\.main")
# `uvicorn` invoqué comme COMMANDE, avec une cible ASGI. Un chemin devant est permis ; ce qui
# ne doit pas correspondre, c'est la dépendance `uvicorn[standard]` de pyproject, le
# `import uvicorn` du point d'entrée et son `uvicorn.run(`.
UVICORN_NU = re.compile(rf"(?<![\w-])uvicorn{ENTRE}[\w.]*:\s*app")


def _lit(p: Path) -> str:
    assert p.is_file(), f"{p.name} a disparu : ce banc ne contrôle plus ce lanceur"
    return p.read_text(encoding="utf-8")


@pytest.mark.parametrize("lanceur", LANCEURS, ids=lambda p: p.name)
def test_aucun_lanceur_n_appelle_uvicorn_directement(lanceur):
    trouves = UVICORN_NU.findall(_lit(lanceur))
    assert not trouves, f"{lanceur.name} lance uvicorn sans passer par le point d'entrée : {trouves}"


@pytest.mark.parametrize("lanceur", LANCEURS, ids=lambda p: p.name)
def test_chaque_lanceur_passe_par_le_point_d_entree(lanceur):
    """Le témoin de l'assertion précédente : sans lui, un lanceur qui ne démarre plus rien
    du tout la passerait."""
    assert POINT_D_ENTREE.search(_lit(lanceur)), \
        f"{lanceur.name} ne lance plus `python -m webapp.main`"


def test_le_balayage_reconnait_bien_un_uvicorn_nu():
    """Sans ce témoin, une expression qui ne correspond à rien rendrait tout vert."""
    for forme in ("uvicorn webapp.main:app --host 0.0.0.0",
                  '.venv/bin/uvicorn webapp.main:app \\',
                  '"$RUNNER_TEMP/venv/bin/uvicorn" webapp.main:app --port 8001',
                  'CMD ["sh", "-c", "uvicorn webapp.main:app --no-proxy-headers"]'):
        assert UVICORN_NU.search(forme), f"forme non reconnue : {forme!r}"
    for innocent in ('    "uvicorn[standard]>=0.27",', "    import uvicorn", "    uvicorn.run("):
        assert not UVICORN_NU.search(innocent), f"faux positif sur : {innocent!r}"


def test_le_balayage_reconnait_le_point_d_entree_sous_ses_trois_formes():
    """Shell, forme JSON d'un CMD Docker, et chemin entre guillemets."""
    for forme in ("SELFFARM_RELOAD=1 python -m webapp.main",
                  'CMD ["python", "-m", "webapp.main"]',
                  '"$RUNNER_TEMP/venv/bin/python" -m webapp.main &',
                  ".venv/bin/python -m webapp.main"):
        assert POINT_D_ENTREE.search(forme), f"forme non reconnue : {forme!r}"


def test_aucun_fichier_du_depot_n_appelle_uvicorn_directement():
    """Les deux relectures du lot 0.5.0 ont trouvé cinq lanceurs que la liste ci-dessus ne
    portait pas (`install.sh`, deux scripts de démonstration, `webapp/README.md`, la docstring
    du point d'entrée) : le balayage porte sur tout le dépôt, la liste ne sert plus qu'au témoin."""
    r = subprocess.run(["git", "ls-files", "-z"], cwd=RACINE, capture_output=True, check=False)
    assert r.returncode == 0, "git ls-files a échoué : le balayage n'a pas eu lieu"
    fichiers = [f for f in r.stdout.decode().split("\0") if f and f not in HORS_BALAYAGE]
    assert len(fichiers) > 100, f"{len(fichiers)} fichiers balayés : ce n'est pas le dépôt"
    fautifs = []
    for rel in fichiers:
        try:
            texte = (RACINE / rel).read_text(encoding="utf-8")
        except (UnicodeDecodeError, IsADirectoryError, FileNotFoundError):
            continue
        fautifs += [f"{rel} : {m}" for m in UVICORN_NU.findall(texte)]
    assert not fautifs, "uvicorn lancé sans le point d'entrée :\n" + "\n".join(fautifs)
