"""`scripts/audit-opsec.sh` ne rend pas un vert sur une mesure qu'il n'a pas faite.

Deux faux verts y vivaient, relevés par l'audit de la 0.4.14 :

- **un motif que grep refuse** (une classe de caractères mal fermée) : la fonction
  de recherche sait sortir en 2, mais elle est appelée en bout de tube, où son
  `exit` ne quitte que le sous-shell. Le motif passait pour « non trouvé », et le
  script concluait « Rien à signaler » — au commit, avec la fuite dans l'index ;
- **une plage de commits vide** : sept coches vertes pour zéro commit lu.

Le script est joué dans un dépôt jetable, avec son propre fichier de motifs.
"""

from __future__ import annotations

import os
import shutil
import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
MOTIF_CASSE = "SARL Truc [machin"          # crochet non fermé : grep sort en 2


@pytest.fixture
def depot(tmp_path):
    d = tmp_path / "depot"
    (d / "scripts").mkdir(parents=True)
    for f in ("scripts/audit-opsec.sh", "scripts/opsec-allowlist.txt", ".gitleaks.toml"):
        shutil.copy(RACINE / f, d / f)
    def git(*a):
        subprocess.run(["git", "-C", str(d), "-c", "user.email=t@t.t", "-c", "user.name=T", *a],
                       check=True, capture_output=True, timeout=60)
    git("init", "-q")
    (d / "note.txt").write_text("un texte sans rien de particulier\n")
    git("add", "-A")
    git("commit", "-qm", "un")
    motifs = tmp_path / "motifs.txt"
    motifs.write_text("motif-temoin-zeta\n")
    return d, motifs, git


def _audit(d: Path, motifs: Path, *args: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "SELFOPSEC_PATTERNS": str(motifs)}
    return subprocess.run(["bash", "scripts/audit-opsec.sh", *args], cwd=d, env=env,
                          capture_output=True, text=True, timeout=120, check=False)


def test_temoin_le_controle_trouve_un_motif_present(depot, tmp_path):
    """Sans ce témoin, les tests qui suivent ne prouveraient rien : un audit
    aveugle rendrait les mêmes codes."""
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text("ce message porte motif-temoin-zeta en clair\n")
    assert _audit(d, motifs, "--message", str(message)).returncode == 1
    message.write_text("ce message ne porte rien\n")
    assert _audit(d, motifs, "--message", str(message)).returncode == 0


@pytest.mark.parametrize("mode", ["--message", "--staged", "--worktree"])
def test_un_motif_que_grep_refuse_arrete_l_audit(depot, tmp_path, mode):
    d, motifs, git = depot
    motifs.write_text(f"motif-temoin-zeta\n{MOTIF_CASSE}\n")
    (d / "fuite.txt").write_text(f"ce fichier porte {MOTIF_CASSE} et motif-temoin-zeta\n")
    git("add", "-A")
    args = [mode]
    if mode == "--message":
        message = tmp_path / "msg.txt"
        message.write_text(f"ce message porte {MOTIF_CASSE}\n")
        args.append(str(message))
    r = _audit(d, motifs, *args)
    assert r.returncode == 2, f"{mode} : rc={r.returncode}\n{r.stdout[-400:]}"
    assert "Motif inutilisable" in r.stdout + r.stderr
    assert "Rien à signaler" not in r.stdout


def test_une_plage_vide_ne_rend_pas_le_verdict_d_une_plage_lue(depot):
    d, motifs, _ = depot
    r = _audit(d, motifs, "--range", "HEAD..HEAD")
    assert "aucun commit dans le périmètre" in r.stdout
    assert "Rien à signaler" not in r.stdout, "zéro commit lu, et le verdict d'un audit complet"
    assert "Audit sans objet" in r.stdout or r.returncode != 0
