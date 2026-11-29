"""Ce qu'une archive de restauration ne peut pas faire faire au serveur : importer un
module qu'elle nomme, lire en mémoire plus qu'elle n'annonce, ou faire tomber la route
par un manifest d'une autre forme."""

from __future__ import annotations

import io
import json
import re
import sqlite3
import sys
import zipfile
from pathlib import Path

import pytest
import self_backup
from self_agri_book import storage
from self_agri_book.exploitation import mark_onboarding_done, save_exploitation
from self_backup import make_backup

ROUTE = "/backup/restore"
MODULES = Path(__file__).resolve().parents[2] / "modules"


@pytest.fixture
def pc(monkeypatch, tmp_path):
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "compta.db"))
    storage.init_db()
    save_exploitation({"nom": "Ferme", "statut": "JA", "commune": "C", "saison_courante": 2026})
    mark_onboarding_done()
    return tmp_path


def _archive(*, manifest=None, base=None, en_plus: dict[str, bytes] | None = None) -> bytes:
    """Une vraie archive de cette version, dont on remplace un membre."""
    origine = zipfile.ZipFile(io.BytesIO(make_backup(version="test")[0]))
    tampon = io.BytesIO()
    with zipfile.ZipFile(tampon, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("manifest.json", manifest if manifest is not None else origine.read("manifest.json"))
        z.writestr("compta.db", base if base is not None else origine.read("compta.db"))
        for nom, contenu in (en_plus or {}).items():
            z.writestr(nom, contenu)
    return tampon.getvalue()


def _envoie(client, archive: bytes):
    return client.post(ROUTE, files={"archive": ("s.zip", archive, "application/zip")})


def test_un_module_nomme_par_l_archive_n_est_pas_importe(client, pc, tmp_path):
    temoin = next(m for m in ("sched", "tabnanny", "wave", "shelve") if m not in sys.modules)
    origine = zipfile.ZipFile(io.BytesIO(make_backup(version="test")[0]))
    chemin = tmp_path / "piege.db"
    chemin.write_bytes(origine.read("compta.db"))
    k = sqlite3.connect(chemin)
    colonnes = [r[1] for r in k.execute("PRAGMA table_info(_schema_migrations)")]
    k.execute(f"INSERT INTO _schema_migrations ({', '.join(colonnes)}) VALUES ({', '.join('?' * len(colonnes))})",
              [temoin if c == "module" else (999 if c == "version" else "x") for c in colonnes])
    k.commit()
    k.close()
    r = _envoie(client, _archive(base=chemin.read_bytes()))
    assert r.status_code == 200
    assert temoin not in sys.modules


def _paquets_inscrits(source: str) -> bool:
    """Vrai si ce source APPELLE l'inscription (et ne fait pas que la définir)."""
    return bool(re.search(r"(?<!def )\bregister_module_migrations\(", source))


def test_la_liste_des_verticales_est_celle_des_paquets_qui_inscrivent_des_migrations():
    """La liste fermée ne doit pas dériver : une verticale neuve oubliée ici ne serait
    plus mise à niveau à la restauration, en silence."""
    inscrits = {f.parent.name for f in MODULES.glob("self_*/*.py")
                if "/tests/" not in f.as_posix() and _paquets_inscrits(f.read_text(encoding="utf-8"))}
    assert inscrits == set(storage.VERTICALES_CONNUES)


def test_une_archive_qui_se_decompresse_au_dela_de_la_borne_est_refusee(client, pc, monkeypatch):
    monkeypatch.setattr(self_backup, "ARCHIVE_DECOMPRESSEE_MAX", 1024 * 1024)
    r = _envoie(client, _archive(base=bytes(2 * 1024 * 1024)))
    assert r.status_code == 400 and "volumineux" in r.text


def test_a_la_borne_l_archive_est_lue(client, pc, monkeypatch):
    archive = _archive()
    total = sum(i.file_size for i in zipfile.ZipFile(io.BytesIO(archive)).infolist())
    monkeypatch.setattr(self_backup, "ARCHIVE_DECOMPRESSEE_MAX", total)
    assert _envoie(client, archive).status_code == 200
    monkeypatch.setattr(self_backup, "ARCHIVE_DECOMPRESSEE_MAX", total - 1)
    assert _envoie(client, archive).status_code == 400


def test_trop_d_entrees_sont_refusees_avant_lecture(client, pc, monkeypatch):
    monkeypatch.setattr(self_backup, "ARCHIVE_ENTREES_MAX", 5)
    r = _envoie(client, _archive(en_plus={f"factures/f{i}.pdf": b"%PDF-1.7" for i in range(4)}))
    assert r.status_code == 400 and "entrées" in r.text


@pytest.mark.parametrize("manifest", [
    "[]", "null", "1", '"x"', '{"manifest_version": "2"}', '{"manifest_version": true}',
    '{"manifest_version": 1, "schema_version": "9"}', '{"manifest_version": 1, "schema_version": 1.5}',
    "[" * 100_000, "pas du json",
])
def test_un_manifest_d_une_autre_forme_est_refuse_sans_rien_toucher(client, pc, manifest):
    avant = (pc / "compta.db").read_bytes()
    r = _envoie(client, _archive(manifest=manifest))
    assert r.status_code == 400, r.text[:200]
    assert (pc / "compta.db").read_bytes() == avant


def test_un_manifest_sans_statistiques_ne_fait_pas_tomber_la_page_apres_la_fusion(client, pc):
    manifest = json.loads(zipfile.ZipFile(io.BytesIO(_archive())).read("manifest.json"))
    del manifest["stats"]
    assert _envoie(client, _archive(manifest=json.dumps(manifest))).status_code == 200


def test_un_faux_pdf_n_entre_pas_dans_l_archive_des_factures(client, pc):
    r = _envoie(client, _archive(en_plus={"factures/vrai.pdf": b"%PDF-1.7 contenu",
                                          "factures/faux.pdf": b"<html><form action=/x>"}))
    assert r.status_code == 200
    assert sorted(p.name for p in (pc / "factures").glob("*")) == ["vrai.pdf"]


def test_la_borne_compte_ce_qui_sort_pas_ce_que_l_index_declare(client, pc, monkeypatch):
    """L'index d'une archive est une déclaration : un membre peut annoncer 4 Kio et en
    produire des centaines de mégaoctets."""
    archive = bytearray(_archive(base=bytes(2 * 1024 * 1024)))
    index = zipfile.ZipFile(io.BytesIO(bytes(archive))).getinfo("compta.db")
    faux = (4096).to_bytes(4, "little")
    vrai = index.file_size.to_bytes(4, "little")
    assert archive.count(vrai) >= 2                      # l'en-tête local et l'index central
    menteuse = bytes(archive.replace(vrai, faux))
    assert zipfile.ZipFile(io.BytesIO(menteuse)).getinfo("compta.db").file_size == 4096
    monkeypatch.setattr(self_backup, "ARCHIVE_DECOMPRESSEE_MAX", 1024 * 1024)
    lus = []
    vraie_lecture = zipfile.ZipExtFile.read
    monkeypatch.setattr(zipfile.ZipExtFile, "read", lambda s, n=-1: lus.append(n) or vraie_lecture(s, n))
    assert _envoie(client, menteuse).status_code == 400
    assert lus and all(0 < n <= 1024 * 1024 + 1 for n in lus)      # jamais une lecture sans plafond


def test_une_inscription_de_migrations_ecrite_autrement_est_vue():
    """Le canari de la liste fermée lit toute inscription, où qu'elle soit écrite."""
    assert _paquets_inscrits("def f():\n    storage.register_module_migrations('x', [])\n")
    assert _paquets_inscrits("register_module_migrations(M, m)\n")
    assert not _paquets_inscrits("def register_module_migrations(module, migrations):\n    pass\n")


@pytest.mark.parametrize("valeur", ["NaN", "Infinity", "-Infinity", "abc"])
def test_une_archive_au_montant_non_numerique_est_refusee_sans_rien_toucher(client, pc, tmp_path, valeur):
    """La fusion se fait en SQL : sans ce refus, le montant entrait et le tableau de bord tombait."""
    from datetime import date
    from decimal import Decimal
    storage.save_ecriture(date_operation=date(2026, 11, 2), journal="VEN", numero_piece="P-1", libelle="x",
                          compte_debit="411", compte_credit="701", montant_ttc=Decimal(10),
                          source_module="test", source_id="nan")
    origine = zipfile.ZipFile(io.BytesIO(make_backup(version="test")[0]))
    chemin = tmp_path / "piege.db"
    chemin.write_bytes(origine.read("compta.db"))
    k = sqlite3.connect(chemin)
    for declencheur, in k.execute("SELECT name FROM sqlite_master WHERE type = 'trigger'").fetchall():
        k.execute(f'DROP TRIGGER "{declencheur}"')
    k.execute("UPDATE ecritures_comptables SET montant_ttc = ?", (valeur,))
    k.commit()
    k.close()
    avant = (pc / "compta.db").read_bytes()
    r = _envoie(client, _archive(base=chemin.read_bytes()))
    assert r.status_code == 400 and "montant" in r.text
    assert (pc / "compta.db").read_bytes() == avant
