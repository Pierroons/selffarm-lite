"""Une migration et son inscription au registre vont ensemble, ou pas du tout.

Mesuré par une relecture indépendante du lot 0.5.0 : huit processus démarrant ensemble sur une
base à 16 migrations, quatre levaient `duplicate column name: origine` ; et un arrêt entre
l'`ALTER` et l'inscription laissait une colonne que chaque démarrage suivant tentait de recréer."""

from __future__ import annotations

import sqlite3
import subprocess
import sys
import time
from pathlib import Path

import pytest

from self_agri_book import storage

MODULES = Path(storage.__file__).resolve().parents[1]

ENFANT = r"""
import os, sys, time
sys.path.insert(0, sys.argv[1])
from self_agri_book import storage          # chargé AVANT le départ : sinon ils partent en file
while not os.path.exists(sys.argv[2]):
    time.sleep(0.001)
storage.init_db()

"""


def test_huit_demarrages_simultanes_sur_une_base_neuve_passent_tous(tmp_path):
    depart = tmp_path / "depart"
    env = {"PATH": "/usr/bin:/bin", "HOME": str(tmp_path),
           "SELFFARM_DATA_DIR": str(tmp_path), "SELFFARM_COMPTA_DB": str(tmp_path / "compta.db")}
    enfants = [subprocess.Popen([sys.executable, "-c", ENFANT, str(MODULES), str(depart)], env=env,
                                stderr=subprocess.PIPE, text=True) for _ in range(8)]
    time.sleep(0.5)
    depart.touch()
    erreurs = [e.communicate(timeout=60)[1] for e in enfants]
    assert [e.returncode for e in enfants] == [0] * 8, [x[-600:] for x in erreurs if x]
    with sqlite3.connect(tmp_path / "compta.db") as c:
        inscrites = c.execute("SELECT version FROM _schema_migrations WHERE module = 'self_agri_book' "
                              "ORDER BY version").fetchall()
    assert [v for (v,) in inscrites] == sorted(v for v, _, _ in storage.MIGRATIONS)


def test_une_migration_qui_echoue_a_mi_chemin_ne_laisse_ni_colonne_ni_inscription(tmp_path):
    conn = sqlite3.connect(tmp_path / "base.db", isolation_level=None)
    conn.executescript(storage.SCHEMA_SQL + "CREATE TABLE essai (id INTEGER);")
    cassee = [(1, "ajoute_puis_casse", ("ALTER TABLE essai ADD COLUMN neuve TEXT;\n"
                                        "INSERT INTO table_absente VALUES (1);"))]


    with pytest.raises(sqlite3.OperationalError):
        storage._apply_migrations("essai", cassee, conn)

    colonnes = [r[1] for r in conn.execute("PRAGMA table_info(essai)")]
    assert colonnes == ["id"], "la moitié de la migration est restée"
    assert conn.execute("SELECT COUNT(*) FROM _schema_migrations WHERE module = 'essai'").fetchone()[0] == 0
    reparee = [(1, "ajoute", "ALTER TABLE essai ADD COLUMN neuve TEXT;")]
    storage._apply_migrations("essai", reparee, conn)
    assert [r[1] for r in conn.execute("PRAGMA table_info(essai)")] == ["id", "neuve"]
    conn.close()


class _RegistreEnRetard:
    """Une connexion dont la première lecture du registre ne voit pas encore ce qu'un autre
    processus vient d'y inscrire : la course, jouée à coup sûr."""

    def __init__(self, conn):
        self._conn = conn

    def execute(self, sql, *args):
        if sql.lstrip().startswith("SELECT version FROM _schema_migrations"):
            return self._conn.execute("SELECT version FROM _schema_migrations WHERE 0")
        return self._conn.execute(sql, *args)

    def __getattr__(self, nom):
        return getattr(self._conn, nom)


def test_une_migration_appliquee_entre_la_lecture_et_le_verrou_ne_fait_pas_lever(tmp_path):
    conn = sqlite3.connect(tmp_path / "base.db", isolation_level=None)
    conn.executescript(storage.SCHEMA_SQL + "CREATE TABLE essai (id INTEGER);")
    migration = [(1, "ajoute", "ALTER TABLE essai ADD COLUMN neuve TEXT;")]
    storage._apply_migrations("essai", migration, conn)        # l'autre processus

    storage._apply_migrations("essai", migration, _RegistreEnRetard(conn))

    assert [r[1] for r in conn.execute("PRAGMA table_info(essai)")] == ["id", "neuve"]
    conn.close()
