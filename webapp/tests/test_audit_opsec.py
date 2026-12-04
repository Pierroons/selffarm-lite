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
import re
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
    ligne = next(l for l in r.stdout.splitlines() if "aucun commit dans le périmètre" in l)
    # Jugé sur la LIGNE, pas sur le verdict final : sans gitleaks (c'est le cas du job de
    # test de la CI) le verdict devient un échec pour une autre raison, et un test qui s'en
    # contenterait passerait même avec le correctif retiré.
    assert "✓" not in ligne, "zéro commit lu, annoncé sous la coche d'une plage lue"
    assert "Rien à signaler" not in r.stdout


@pytest.mark.parametrize("mode", ["--staged", "--worktree"])
def test_un_motif_en_tete_d_un_gros_fichier_est_vu(depot, mode):
    """Le second mécanisme, sans aucun motif abîmé : la recherche s'arrête à la
    première correspondance, et au-delà de la capacité d'un tube (64 Kio) le
    producteur est interrompu — sous `pipefail`, le tube entier rendait alors un
    échec, que le script lisait « pas trouvé » pendant que grep AVAIT trouvé.
    Plus la fuite est tôt dans le fichier, plus sûrement elle passait."""
    d, motifs, git = depot
    (d / "gros.txt").write_text("ligne qui porte motif-temoin-zeta\n" + "remplissage sans rien\n" * 12000)
    assert (d / "gros.txt").stat().st_size > 200_000
    git("add", "-A")
    r = _audit(d, motifs, mode)
    assert r.returncode == 1, f"{mode} : rc={r.returncode}\n{r.stdout[-300:]}"
    assert "gros.txt" in r.stdout


def test_un_gros_message_dont_le_motif_est_en_tete_est_vu(depot, tmp_path):
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text("sujet avec motif-temoin-zeta\n\n" + "corps sans rien de particulier\n" * 9000)
    assert _audit(d, motifs, "--message", str(message)).returncode == 1


@pytest.mark.parametrize("motif", ["a*", "x\\?", "^$"])
def test_un_motif_qui_correspond_au_vide_est_refuse(depot, tmp_path, motif):
    """Il signalerait tout texte vide : un message légitime serait bloqué."""
    d, motifs, _ = depot
    motifs.write_text(f"motif-temoin-zeta\n{motif}\n")
    message = tmp_path / "msg.txt"
    message.write_text("rien\n")
    r = _audit(d, motifs, "--message", str(message))
    assert r.returncode == 2 and "ligne vide" in r.stdout + r.stderr


def test_aucune_recherche_n_est_nourrie_par_un_tube():
    """Canari de forme : un tube vers la recherche rouvre les deux mécanismes à la
    fois, et rien d'autre ne le dirait avant un fichier de plus de 64 Kio. Une chaîne
    donnée par `<<<` est refusée aussi : elle passe par un fichier temporaire."""
    source = (RACINE / "scripts" / "audit-opsec.sh").read_text(encoding="utf-8")
    fautives = [l.strip() for l in source.splitlines()
                if re.search(r"(\|\s*|<<<.*)(cherche\b|grep\s+(-[A-Za-z]*q|--quiet))|(cherche\b|grep\s+(-[A-Za-z]*q|--quiet)).*<<<", l) and not l.lstrip().startswith("#")]
    assert not fautives, f"recherche nourrie par un tube : {fautives[:3]}"


@pytest.mark.parametrize("contenu,forme", [
    (b"motif-temoin-zeta\r\n", "fins de ligne Windows"),
    (b"\xef\xbb\xbfmotif-temoin-zeta\n", "marque d'ordre d'octets en tête"),
    (b"# commentaire\r\n\r\nmotif-temoin-zeta\r\n", "commentaire et ligne vide en CRLF"),
])
def test_un_fichier_de_motifs_enregistre_sous_windows_protege_encore(depot, tmp_path, contenu, forme):
    """Le motif suivi d'un retour chariot compile et ne correspond à rien : l'audit
    concluait vert dans tous les modes, avec la fuite sous les yeux."""
    d, motifs, _ = depot
    motifs.write_bytes(contenu)
    message = tmp_path / "msg.txt"
    message.write_text("ce message porte motif-temoin-zeta en clair\n")
    assert _audit(d, motifs, "--message", str(message)).returncode == 1, forme


def test_un_fichier_de_motifs_hors_utf8_arrete_l_audit(depot, tmp_path):
    """grep tient un tel fichier pour binaire et abandonne la ligne fautive : trois motifs
    chargés sur quatre, et un audit qui se croit complet."""
    d, motifs, _ = depot
    motifs.write_bytes(b"motif-temoin-zeta\nmotif-accentu\xe9-yota\nautre-motif\n")
    message = tmp_path / "msg.txt"
    message.write_text("rien\n")
    r = _audit(d, motifs, "--message", str(message))
    assert r.returncode == 2 and "UTF-8" in r.stdout + r.stderr


@pytest.mark.parametrize("ligne", ["motif-temoin-zeta ", "motif-temoin-zeta\t", "  motif-temoin-zeta"])
def test_un_blanc_de_bord_ne_desarme_pas_un_motif(depot, tmp_path, ligne):
    d, motifs, _ = depot
    motifs.write_text(ligne + "\n")
    message = tmp_path / "msg.txt"
    message.write_text("ce message porte motif-temoin-zeta, sans espace après\n")
    assert _audit(d, motifs, "--message", str(message)).returncode == 1


def test_un_message_vide_ne_declenche_rien(depot, tmp_path):
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text("")
    assert _audit(d, motifs, "--message", str(message)).returncode == 0


def test_un_message_accepte_dit_qu_il_a_ete_examine(depot, tmp_path):
    """Un zéro muet ne se distingue pas d'un contrôle qui n'a pas eu lieu : le crochet
    `commit-msg` ne lit que le code, mais l'humain qui commite ne lit que l'écran."""
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text("fix(x): une correction sans aucun motif\n")
    r = _audit(d, motifs, "--message", str(message))
    assert r.returncode == 0
    assert (r.stdout + r.stderr).strip(), "le succès est muet : rien ne prouve qu'il a lu"


# ── Le mode `--message` : rendre 0 sans avoir lu ────────────────────────────
# Mesuré le 30/11/2026 : le fichier absent, l'argument oublié et le fichier illisible
# rendaient tous trois 0, sans une ligne de sortie. Le crochet `commit-msg` ne lit que
# ce code : n'importe quel message passait.

@pytest.mark.parametrize("cas", ["absent", "sans_argument", "illisible"])
def test_un_message_qu_on_ne_peut_pas_lire_arrete_l_audit(depot, tmp_path, cas):
    d, motifs, _ = depot
    if cas == "absent":
        args = (str(tmp_path / "pas-la.txt"),)
    elif cas == "sans_argument":
        args = ()
    else:
        f = tmp_path / "interdit.txt"
        f.write_text("motif-temoin-zeta\n")
        f.chmod(0o000)
        args = (str(f),)

    r = _audit(d, motifs, "--message", *args)

    assert r.returncode == 2, f"{cas} : contrôle non fait, annoncé comme un message sain"
    assert r.stdout.strip() or r.stderr.strip(), f"{cas} : refus muet"


def test_un_motif_dans_une_ligne_de_commentaire_bloque(depot, tmp_path):
    """`git commit -m "#42 …"` garde la ligne dans l'historique — mesuré. L'audit
    écartait toute ligne « # », donc celle-là aussi."""
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text("#42 ce message porte motif-temoin-zeta\n")

    assert _audit(d, motifs, "--message", str(message)).returncode == 1


def test_ce_qui_suit_une_ligne_de_coupure_est_examine(depot, tmp_path):
    """Git ne coupe à `>8` qu'en mode verbose ; un message passé par `-m` garde la ligne et ce
    qui la suit. Couper ici laissait le motif entrer dans l'historique — mesuré par les deux
    relectures du lot 0.5.0 (avant : rc 1 ; après la coupure : rc 0)."""
    d, motifs, _ = depot
    message = tmp_path / "msg.txt"
    message.write_text(
        "un message propre\n\n"
        "# ------------------------ >8 ------------------------\n"
        "motif-temoin-zeta sous la coupure\n"
    )

    r = _audit(d, motifs, "--message", str(message))

    assert r.returncode == 1, "un motif sous la coupure passe"
    assert "sous une ligne de coupure" in r.stdout


def test_git_garde_ce_qui_suit_la_coupure_d_un_message_passe_par_m(tmp_path):
    """Le fait sur lequel repose le banc précédent, rejoué sur un vrai git."""
    import subprocess
    jetable = tmp_path / "jetable"
    git = ["git", "-C", str(jetable), "-c", "core.hooksPath=/dev/null", "-c", "user.name=essai",
           "-c", "user.email=essai@example.invalid"]
    subprocess.run(["git", "init", "-q", str(jetable)], check=True)
    subprocess.run([*git, "commit", "-q", "--allow-empty", "-m", "titre",
                    "-m", "# ------------------------ >8 ------------------------", "-m", "suite gardée"],
                   check=True)
    corps = subprocess.run([*git, "log", "-1", "--format=%B"], capture_output=True, text=True, check=True).stdout
    assert "suite gardée" in corps
