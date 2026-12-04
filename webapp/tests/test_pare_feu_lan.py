"""Le diagnostic du pare-feu que `serve-lan.sh` affiche avant d'ouvrir le port.

Mesuré le 02/12/2026 sur le poste de l'exploitant : ufw était actif, sans aucune règle, et
bloquait le téléphone — mais le lanceur affichait « UFW pas actif ». Il interrogeait ufw par
`sudo -n`, qui échoue sans mot de passe, et prenait ce silence pour une réponse. Ce banc joue
chaque situation avec un faux `sudo` et un faux `ufw`, placés devant le PATH."""

from __future__ import annotations

import subprocess
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
SCRIPT = RACINE / "scripts" / "pare-feu-lan.sh"
RESEAU = "192.0.2.0/24"          # plage réservée à la documentation (RFC 5737)


def _joue(tmp_path: Path, *, ufw: bool | str, sudo: str | None, active_au_demarrage: bool | None,
          conf_texte: str | None = None) -> str:
    """`sudo` vaut None quand il échoue faute de mot de passe, sinon la sortie de `ufw status`.
    `ufw="sbin"` le pose hors du PATH, là où Debian l'installe ; `active_au_demarrage=None` ne
    crée pas de ufw.conf. Le vrai /usr/sbin n'est jamais consulté : SELFFARM_UFW_CHEMINS."""
    faux, sbin = tmp_path / "bin", tmp_path / "sbin"
    faux.mkdir()
    sbin.mkdir()
    if ufw:
        ((sbin if ufw == "sbin" else faux) / "ufw").write_text("#!/bin/sh\nexit 0\n")
        ((sbin if ufw == "sbin" else faux) / "ufw").chmod(0o755)
    corps = "exit 1" if sudo is None else f"cat <<'FIN'\n{sudo}\nFIN"
    (faux / "sudo").write_text(f"#!/bin/sh\n{corps}\n")
    for f in faux.iterdir():
        f.chmod(0o755)
    conf = tmp_path / "ufw.conf"
    if conf_texte is not None:
        conf.write_text(conf_texte)
    elif active_au_demarrage is not None:
        conf.write_text(f"ENABLED={'yes' if active_au_demarrage else 'no'}\n")
    r = subprocess.run(["bash", str(SCRIPT), "8003", RESEAU], capture_output=True, text=True, timeout=30,
                       env={"PATH": f"{faux}:/usr/bin:/bin", "SELFFARM_UFW_CONF": str(conf),
                            "SELFFARM_UFW_CHEMINS": str(sbin)}, check=False)
    assert r.returncode == 0, "le diagnostic renseigne, il ne doit jamais bloquer le lancement"
    return r.stdout


ACTIF_SANS_REGLE = "Status: active\n\nTo                         Action      From\n--                         ------      ----"
ACTIF_AVEC_REGLE = ACTIF_SANS_REGLE + f"\n8003/tcp                   ALLOW       {RESEAU}"
ACTIF_AUTRE_PORT = ACTIF_SANS_REGLE + f"\n18003/tcp                  ALLOW       {RESEAU}"


def test_illisible_mais_actif_ne_se_dit_pas_inactif(tmp_path):
    """La situation de l'épreuve : sans mot de passe, les règles sont illisibles."""
    sortie = _joue(tmp_path, ufw=True, sudo=None, active_au_demarrage=True)
    assert "pas actif" not in sortie, sortie
    assert "est actif" in sortie and "sudo ufw status" in sortie


def test_illisible_et_inactif_au_demarrage(tmp_path):
    sortie = _joue(tmp_path, ufw=True, sudo=None, active_au_demarrage=False)
    assert "pas actif" in sortie


def test_lisible_actif_sans_regle_annonce_le_blocage(tmp_path):
    sortie = _joue(tmp_path, ufw=True, sudo=ACTIF_SANS_REGLE, active_au_demarrage=True)
    assert "aucune règle n'ouvre le port 8003" in sortie
    assert f"sudo ufw allow from {RESEAU} to any port 8003 proto tcp" in sortie


def test_lisible_actif_avec_regle(tmp_path):
    sortie = _joue(tmp_path, ufw=True, sudo=ACTIF_AVEC_REGLE, active_au_demarrage=True)
    assert sortie.startswith("✓"), sortie


def test_une_regle_sur_un_autre_port_ne_compte_pas(tmp_path):
    """`18003/tcp` contient `8003/tcp` : une recherche de sous-chaîne s'y tromperait."""
    sortie = _joue(tmp_path, ufw=True, sudo=ACTIF_AUTRE_PORT, active_au_demarrage=True)
    assert "aucune règle n'ouvre le port 8003" in sortie


@pytest.mark.parametrize("sudo", [None, "Status: inactive"])
def test_sans_ufw_ou_lisible_inactif(tmp_path, sudo):
    absent = _joue(tmp_path, ufw=False, sudo=sudo, active_au_demarrage=False)
    assert "Pas de pare-feu UFW" in absent


def test_lisible_inactif(tmp_path):
    sortie = _joue(tmp_path, ufw=True, sudo="Status: inactive", active_au_demarrage=False)
    assert "pas actif" in sortie


def test_serve_lan_passe_par_ce_diagnostic():
    lan = (RACINE / "serve-lan.sh").read_text(encoding="utf-8")
    assert "scripts/pare-feu-lan.sh" in lan
    assert "sudo -n ufw" not in lan, "serve-lan.sh interroge de nouveau ufw lui-même"


# ── Ce que les deux relectures du lot 0.5.0 ont mesuré ──────────────────────
# Le diagnostic lisait le seul port : « ✓ » sur une règle DENY, une source étrangère, une règle
# IPv6 ; « aucune règle » sur une plage. Il cherchait ufw dans le PATH seul, que Debian donne
# sans /usr/sbin à un compte ordinaire, et disait « pas actif » d'un ufw.conf illisible.

def _table(*regles: str) -> str:
    return ACTIF_SANS_REGLE + "".join("\n" + r for r in regles)


@pytest.mark.parametrize("regles, attendu", [
    ((f"8003/tcp                   DENY        {RESEAU}",), "FERME"),
    (("8003                       REJECT      Anywhere",), "FERME"),
    (("8003/tcp                   ALLOW       198.51.100.0/24",), "aucune règle n'ouvre"),
    (("8003/tcp (v6)              ALLOW       Anywhere (v6)",), "aucune règle n'ouvre"),
    (("8003/udp                   ALLOW       Anywhere",), "aucune règle n'ouvre"),
    (("8000:8010/tcp              ALLOW       Anywhere",), "✓"),
    ((f"Anywhere                   ALLOW       {RESEAU}",), "✓"),
    (("8003/tcp                   ALLOW       192.0.0.0/16",), "✓"),
    (("8003/tcp                   LIMIT       Anywhere",), "✓"),
    ((f"8003/tcp                   DENY        {RESEAU}", "8003/tcp                   ALLOW       Anywhere"), "FERME"),
    (("8003/tcp                   ALLOW       Anywhere", f"8003/tcp                   DENY        {RESEAU}"), "✓"),
])
def test_la_premiere_regle_qui_porte_sur_le_port_depuis_le_reseau_decide(tmp_path, regles, attendu):
    sortie = _joue(tmp_path, ufw=True, sudo=_table(*regles), active_au_demarrage=True)
    assert attendu in sortie, (regles, sortie)


def test_ufw_hors_du_path_d_un_compte_ordinaire_est_trouve(tmp_path):
    sortie = _joue(tmp_path, ufw="sbin", sudo=None, active_au_demarrage=True)
    assert "Pas de pare-feu" not in sortie and "est actif" in sortie, sortie


@pytest.mark.parametrize("conf", ['ENABLED="yes"\n', "ENABLED=YES\n", "  ENABLED = yes  \n"])
def test_les_formes_d_ufw_conf_qu_ufw_lit_comme_actif(tmp_path, conf):
    sortie = _joue(tmp_path, ufw=True, sudo=None, active_au_demarrage=None, conf_texte=conf)
    assert "est actif" in sortie and "pas actif" not in sortie, (conf, sortie)


def test_un_ufw_conf_absent_ne_se_dit_pas_inactif(tmp_path):
    sortie = _joue(tmp_path, ufw=True, sudo=None, active_au_demarrage=None)
    assert "pas actif" not in sortie and "je ne sais pas s'il est actif" in sortie, sortie
