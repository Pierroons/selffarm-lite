"""Le support de sauvegarde est un disque que l'app a détecté, jamais un dossier venu
d'un formulaire. Le serveur distant ne reçoit que du chiffré, et garde au moins une archive."""

from __future__ import annotations

import os
import shlex
import stat

import pytest
import self_backup
from self_backup import remote, replicator


@pytest.fixture
def pc(monkeypatch, tmp_path):
    from self_agri_book import storage
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "pc" / "compta.db"))
    (tmp_path / "pc").mkdir()
    storage.init_db()
    monkeypatch.setattr(self_backup, "list_external_mounts", list)
    return tmp_path


def test_un_dossier_quelconque_n_est_pas_un_support(pc):
    cible = pc / "ailleurs"
    cible.mkdir()
    with pytest.raises(ValueError, match="Support refusé"):
        self_backup.backup_to_external(str(cible), version="test")
    assert list(cible.iterdir()) == []
    with pytest.raises(ValueError, match="Support refusé"):
        self_backup.restore_from_support(str(cible), "sauvegarde.zip")


@pytest.mark.parametrize("route, champs", [
    ("/backup/externe", {}), ("/backup/demarrage/utiliser", {}), ("/backup/restaurer", {"name": "s.zip"}),
])
def test_les_routes_refusent_un_dossier_quelconque(client, pc, monkeypatch, route, champs):
    monkeypatch.setattr(self_backup, "set_cron_schedule", lambda **k: pytest.fail("planification demandée"))
    cible = pc / "ailleurs"
    cible.mkdir()
    r = client.post(route, data={"mount_path": str(cible), **champs}, follow_redirects=False)
    assert r.status_code < 500
    assert list(cible.iterdir()) == []


def test_un_disque_detecte_recoit_la_sauvegarde_en_fichiers_prives(pc, monkeypatch):
    disque = pc / "disque"
    disque.mkdir()
    monkeypatch.setattr(self_backup, "list_external_mounts",
                        lambda: [{"path": str(disque), "label": "DD", "uuid": "UUID-1"}])
    from self_backup.vault import get_or_create_vault_key
    get_or_create_vault_key()
    ancien = os.umask(0o002)
    try:
        r = self_backup.backup_to_external(str(disque), version="test")
    finally:
        os.umask(ancien)
    depot = disque / self_backup.EXTERNAL_SUBDIR
    assert r["disk_uuid"] == "UUID-1"
    for fichier in depot.iterdir():
        assert stat.S_IMODE(fichier.stat().st_mode) == 0o600, fichier.name
    assert (depot / "vault.key").exists()


def test_un_support_sans_identifiant_ne_remplace_pas_le_disque_memorise(pc, monkeypatch):
    dossier = pc / "sans-identifiant"
    dossier.mkdir()
    monkeypatch.setattr(self_backup, "list_external_mounts", lambda: [{"path": str(dossier), "uuid": None}])
    cfg = self_backup.load_ext_config()
    cfg.update({"disk_uuid": "UUID-DD-REEL", "disk_label": "Le vrai"})
    self_backup.save_ext_config(cfg)
    self_backup.backup_to_external(str(dossier), version="test")
    assert self_backup.load_ext_config()["disk_uuid"] == "UUID-DD-REEL"


def test_la_cle_n_est_pas_ecrite_a_travers_un_lien(pc, monkeypatch):
    disque = pc / "disque"
    depot = disque / self_backup.EXTERNAL_SUBDIR
    depot.mkdir(parents=True)
    victime = pc / "victime.txt"
    victime.write_text("intact")
    (depot / "vault.key").symlink_to(victime)
    monkeypatch.setattr(self_backup, "list_external_mounts", lambda: [{"path": str(disque)}])
    from self_backup.vault import get_or_create_vault_key
    get_or_create_vault_key()
    self_backup.backup_to_external(str(disque), version="test")
    assert victime.read_text() == "intact"


def test_la_ligne_de_cron_se_joue_depuis_un_dossier_qui_porte_une_espace(pc, monkeypatch):
    ecrit = []
    monkeypatch.setattr(self_backup, "_crontab_read", list)
    monkeypatch.setattr(self_backup, "_crontab_write", ecrit.append)
    donnees = pc / "mes données"
    monkeypatch.setenv("SELFFARM_DATA_DIR", str(donnees))
    self_backup.set_cron_schedule(hour=3)
    ligne = next(l for l in ecrit[-1] if self_backup.CRON_MARKER in l)
    commande = ligne.split(None, 5)[5]
    # découpée comme le shell la découpe, la variable et son chemin tiennent en un seul mot
    assert f"SELFFARM_DATA_DIR={donnees}" in shlex.split(commande)


@pytest.mark.parametrize("destinataire", ["--log-file=/tmp/x", "-r", "--output=/tmp/x"])
def test_un_destinataire_qui_commence_par_un_tiret_n_atteint_pas_gpg(monkeypatch, destinataire):
    monkeypatch.setattr(remote.subprocess, "run", lambda *a, **k: pytest.fail(f"gpg appelé : {a}"))
    assert remote.gpg_recipient_ok(destinataire) is False
    with pytest.raises(ValueError, match="tiret"):
        remote._encrypt_gpg(b"x", destinataire)


def test_la_verification_d_une_cle_ferme_les_options(monkeypatch):
    vus = []
    monkeypatch.setattr(remote.subprocess, "run",
                        lambda a, **k: vus.append(a) or type("R", (), {"returncode": 0})())
    assert remote.gpg_recipient_ok("ABCDEF12") is True
    assert vus[0][-2:] == ["--", "ABCDEF12"]


class _Sftp:
    def __init__(self, noms):
        self.noms, self.retires, self.ecrits = list(noms), [], {}

    def listdir(self, _):
        return list(self.noms)

    def remove(self, chemin):
        self.retires.append(chemin.rsplit("/", 1)[1])

    def open(self, chemin, mode):
        sftp = self

        class F:
            def __enter__(self):
                return self

            def __exit__(self, *a):
                return False

            def write(self, octets):
                sftp.ecrits[chemin] = (mode, octets)
        return F()

    def close(self):
        pass


@pytest.mark.parametrize("garde", [0, -3, 1])
def test_la_purge_distante_garde_toujours_la_derniere_archive(garde):
    noms = [f"selffarm-backup-2026110{i}.zip.gpg" for i in (1, 2, 3)]
    sftp = _Sftp(noms)
    assert remote._prune_remote(sftp, "/d", garde) == 2
    assert noms[-1] not in sftp.retires


def test_le_journal_part_chiffre_ou_ne_part_pas(monkeypatch):
    sftp = _Sftp([])
    monkeypatch.setattr(remote, "_connect", lambda cfg: (type("S", (), {"close": lambda s: None})(), sftp))
    monkeypatch.setattr(remote, "_sftp_makedirs", lambda *a: None)
    monkeypatch.setattr(remote, "_encrypt_gpg", lambda octets, dest: b"CHIFFRE[" + dest.encode() + b"]")
    monkeypatch.setattr(replicator, "_push", lambda support, ecrire: ecrire('{"libelle": "Vente au client"}\n'))
    replicator.replicate_to_sftp({"remote_dir": "/d", "host": "h", "gpg_recipient": "CLE"})
    (chemin, (mode, octets)), = sftp.ecrits.items()
    assert chemin.endswith(".ndjson.gpg") and mode == "wb"
    assert octets == b"CHIFFRE[CLE]" and b"Vente" not in octets

    sftp.ecrits.clear()
    monkeypatch.undo()
    monkeypatch.setattr(remote, "_connect", lambda cfg: pytest.fail("connexion sans destinataire"))
    monkeypatch.setattr(replicator, "_push", lambda support, ecrire: ecrire("{}\n"))
    with pytest.raises(ValueError):
        replicator.replicate_to_sftp({"remote_dir": "/d", "host": "h", "gpg_recipient": ""})


def test_la_retention_saisie_est_ramenee_a_un_au_moins(client, monkeypatch):
    garde = {}
    monkeypatch.setattr(remote, "save_sftp_config", garde.update)
    monkeypatch.setattr(remote, "load_sftp_config", dict)
    client.post("/backup/distant/config", follow_redirects=False, data={
        "host": "h.invalid", "username": "u", "key_path": "/k", "remote_dir": "/d",
        "gpg_recipient": "CLE", "retention": "0"})
    assert garde["retention"] == 1


def test_la_facture_s_archive_la_ou_la_sauvegarde_lit(client, monkeypatch, tmp_path):
    """Base placée hors du dossier de données : le PDF doit suivre la base."""
    from self_agri_book import storage
    (tmp_path / "base").mkdir()
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "base" / "compta.db"))
    monkeypatch.setenv("SELFFARM_DATA_DIR", str(tmp_path / "donnees"))
    storage.init_db()
    from self_agri_book.exploitation import mark_onboarding_done, save_exploitation
    save_exploitation({"nom": "Ferme", "statut": "JA", "commune": "C", "saison_courante": 2026})
    mark_onboarding_done()
    r = client.post("/invoice/creer", data={"client_nom": "Client", "ligne_0_nom": "Miel", "ligne_0_qte": "1",
                                            "ligne_0_pu_ht": "10", "ligne_0_tva_pct": "5.5"})
    assert r.status_code == 200
    assert r.headers["content-type"] == "application/pdf"
    assert len(list(self_backup.factures_dir().glob("*.pdf"))) == 1
    assert self_backup.factures_dir() == tmp_path / "base" / "factures"
