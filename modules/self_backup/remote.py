"""self_backup.remote — sauvegarde distante chiffrée vers un serveur SSH (SFTP).

Principe (souverain / zero-knowledge) :
  make_backup() → ZIP → chiffrement GPG vers la clé publique de l'utilisateur →
  envoi SFTP sur SA cible (NAS, serveur, Pi...). Le serveur distant ne stocke
  QUE du `.zip.gpg` illisible ; seule la clé privée (hors app) peut déchiffrer.

Auth SSH par clé uniquement (jamais de mot de passe en config).
Calqué sur le connecteur disque externe (backup_to_external) — même rétention,
même mémoire de config JSON (backup_sftp.json à côté de la DB).

Option à installer : paramiko vient avec l'extra `sftp`, absent du verrou de prod
et de l'image Docker. Limite : la clé du serveur est acceptée sans vérification à
la première connexion (`AutoAddPolicy`).
"""
from __future__ import annotations

import importlib.util
import json
import logging
import os
import subprocess
from datetime import UTC, datetime
from pathlib import Path

from self_backup import _db_path, make_backup

log = logging.getLogger("self_backup.remote")

REMOTE_SUFFIX = ".gpg"

OPTION_ABSENTE = ("La sauvegarde SFTP est une option à installer : dans le dossier de "
                  "SelfFarm, .venv/bin/pip install -e '.[sftp]'. "
                  "Elle n'est pas incluse dans l'image Docker.")


def sftp_disponible() -> bool:
    """paramiko n'est installé qu'avec l'option `sftp`."""
    return importlib.util.find_spec("paramiko") is not None


# ── Config ───────────────────────────────────────────────────────────────────
def _sftp_config_path() -> Path:
    return _db_path().parent / "backup_sftp.json"


def load_sftp_config() -> dict:
    p = _sftp_config_path()
    if p.exists():
        try:
            return json.loads(p.read_text())
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_sftp_config(cfg: dict) -> None:
    """Écrit à côté puis remplace : un lecteur voit l'ancienne config ou la nouvelle,
    jamais un fichier à moitié écrit, qu'il prendrait pour une config vide."""
    cible = _sftp_config_path()
    provisoire = cible.with_name(f".{cible.name}.{os.getpid()}.tmp")
    provisoire.write_text(json.dumps(cfg, indent=2, ensure_ascii=False))
    os.replace(provisoire, cible)


# ── Chiffrement GPG (clé publique → la machine chiffre mais ne déchiffre pas) ──
def _encrypt_gpg(data: bytes, recipient: str) -> bytes:
    """Chiffre `data` vers la clé publique `recipient` (key-id, fingerprint ou email).
    Non interactif (--batch). --trust-model always : on assume la clé du user.
    """
    if not recipient:
        raise ValueError("Destinataire GPG manquant (clé publique de chiffrement).")
    if recipient.startswith("-"):
        raise ValueError("Destinataire GPG invalide : il ne peut pas commencer par un tiret.")
    proc = subprocess.run(
        ["gpg", "--batch", "--yes", "--trust-model", "always",
         "--encrypt", "--recipient", recipient, "--output", "-"],
        input=data, capture_output=True, check=False,
    )
    if proc.returncode != 0 or not proc.stdout:
        err = proc.stderr.decode("utf-8", "replace").strip()
        raise RuntimeError(f"Chiffrement GPG échoué (recipient={recipient}) : {err}")
    return proc.stdout


def gpg_recipient_ok(recipient: str) -> bool:
    """Vérifie qu'une clé publique correspond au destinataire (sinon chiffrement impossible)."""
    if not recipient or recipient.startswith("-"):     # sinon gpg le lirait comme une option
        return False
    r = subprocess.run(["gpg", "--list-keys", "--", recipient],
                       capture_output=True, text=True, check=False)
    return r.returncode == 0


# ── Transport SFTP (paramiko) ─────────────────────────────────────────────────
def _connect(cfg: dict):
    """Ouvre (ssh, sftp) vers la cible. Auth par clé SSH uniquement.
    Seul lieu qui importe paramiko : chaque appelant reçoit le même message sans l'option."""
    if not sftp_disponible():
        raise RuntimeError(OPTION_ABSENTE)
    import paramiko

    host = (cfg.get("host") or "").strip()
    if not host:
        raise ValueError("Hôte SSH manquant.")
    port = int(cfg.get("port") or 22)
    username = (cfg.get("username") or "").strip()
    if not username:
        raise ValueError("Utilisateur SSH manquant.")
    key_path = os.path.expanduser((cfg.get("key_path") or "").strip())
    # Clé explicite si fournie ET présente ; sinon on s'appuie sur l'agent SSH.
    key_filename = key_path if (key_path and Path(key_path).exists()) else None

    ssh = paramiko.SSHClient()
    ssh.load_system_host_keys()
    ssh.set_missing_host_key_policy(paramiko.AutoAddPolicy())
    ssh.connect(
        hostname=host, port=port, username=username,
        key_filename=key_filename, look_for_keys=True, allow_agent=True,
        timeout=15,
    )
    sftp = ssh.open_sftp()
    return ssh, sftp


def _sftp_makedirs(sftp, remote_dir: str) -> None:
    """mkdir -p distant (paramiko ne le fait pas nativement)."""
    absolute = remote_dir.startswith("/")
    cur = ""
    for part in (p for p in remote_dir.split("/") if p):
        cur = (cur + "/" + part) if cur else (("/" + part) if absolute else part)
        try:
            sftp.stat(cur)
        except OSError:
            sftp.mkdir(cur)


def test_sftp(cfg: dict) -> dict:
    """Teste connexion + droit d'écriture dans le dossier distant.
    Retourne {ok: bool, message: str}."""
    if not sftp_disponible():
        return {"ok": False, "message": OPTION_ABSENTE}
    remote_dir = (cfg.get("remote_dir") or "").strip()
    if not remote_dir:
        return {"ok": False, "message": "Dossier distant manquant."}
    if not gpg_recipient_ok(cfg.get("gpg_recipient", "")):
        return {"ok": False,
                "message": f"Clé GPG '{cfg.get('gpg_recipient')}' introuvable dans ton trousseau."}
    ssh = sftp = None
    try:
        ssh, sftp = _connect(cfg)
        _sftp_makedirs(sftp, remote_dir)
        probe = f"{remote_dir.rstrip('/')}/.selffarm_wtest"
        with sftp.open(probe, "w") as fh:
            fh.write("ok")
        sftp.remove(probe)
        return {"ok": True,
                "message": f"Connexion OK — écriture validée dans {remote_dir}"}
    except Exception as e:  # noqa: BLE001
        return {"ok": False, "message": f"{type(e).__name__} : {e}"}
    finally:
        if sftp:
            sftp.close()
        if ssh:
            ssh.close()


def _prune_remote(sftp, remote_dir: str, keep: int) -> int:
    """Ne garde que les `keep` archives les plus récentes (tri par nom = tri chrono)."""
    try:
        names = [n for n in sftp.listdir(remote_dir)
                 if n.startswith("selffarm-backup-") and n.endswith(".zip" + REMOTE_SUFFIX)]
    except OSError:
        return 0
    removed = 0
    keep = max(1, int(keep))      # à zéro, la tranche prenait tout, l'archive tout juste envoyée comprise
    for n in sorted(names, reverse=True)[keep:]:
        try:
            sftp.remove(f"{remote_dir.rstrip('/')}/{n}")
            removed += 1
        except OSError:
            pass
    return removed


def backup_to_sftp(version: str = "0.1.0-dev", keep: int | None = None) -> dict:
    """Crée le backup, le chiffre (GPG), l'envoie en SFTP, applique la rétention,
    et mémorise la date/destination. Lève une exception en cas d'échec."""
    if not sftp_disponible():
        raise RuntimeError(OPTION_ABSENTE)
    cfg = load_sftp_config()
    remote_dir = (cfg.get("remote_dir") or "").strip()
    if not remote_dir:
        raise ValueError("Dossier distant non configuré.")
    keep = int(cfg.get("retention", 30)) if keep is None else keep
    recipient = cfg.get("gpg_recipient", "")

    zip_bytes, filename = make_backup(version=version)
    enc = _encrypt_gpg(zip_bytes, recipient)
    remote_name = filename + REMOTE_SUFFIX
    remote_path = f"{remote_dir.rstrip('/')}/{remote_name}"

    ssh = sftp = None
    try:
        ssh, sftp = _connect(cfg)
        _sftp_makedirs(sftp, remote_dir)
        with sftp.open(remote_path, "wb") as fh:
            fh.write(enc)
        pruned = _prune_remote(sftp, remote_dir, keep)
    finally:
        if sftp:
            sftp.close()
        if ssh:
            ssh.close()

    cfg.update({
        "last_sftp_backup_utc": datetime.now(UTC).isoformat(),
        "last_sftp_path": remote_path,
        "last_sftp_size": len(enc),
        "last_sftp_error": None,
    })
    save_sftp_config(cfg)
    log.info("Backup SFTP chiffré envoyé : %s (%d octets, %d purgés)",
             remote_path, len(enc), pruned)
    return {"path": remote_path, "size_bytes": len(enc),
            "host": cfg.get("host"), "pruned": pruned}
