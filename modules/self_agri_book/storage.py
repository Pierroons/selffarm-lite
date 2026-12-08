"""
Storage SQLite pour le hub compta self_agri_book.

Table unique `ecritures_comptables` — hub central qui reçoit les auto-écritures
depuis tous les modules métier (self_invoice, self_banking, self_achats, ...).

Principe de simplicité : pas d'ORM (SQLAlchemy est dans le venv mais pas nécessaire
pour un schéma aussi plat). sqlite3 stdlib suffit.
"""

from __future__ import annotations

import hashlib
import importlib
import json as _json
import logging
import os
import re
import sqlite3
import threading
from contextlib import contextmanager
from datetime import date, datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path

import selffarm_env

log = logging.getLogger("self_agri_book.storage")

# Localisation base SQLite : var XDG ou défaut /opt/selffarm-lite/data/compta.db
DEFAULT_DB_DIR = Path(os.environ.get("SELFFARM_DATA_DIR", str(Path.home() / ".selffarm")))
DEFAULT_DB_PATH = DEFAULT_DB_DIR / "compta.db"


SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS ecritures_comptables (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    created_at TEXT NOT NULL DEFAULT (datetime('now')),
    date_operation TEXT NOT NULL,
    journal TEXT NOT NULL,
    numero_piece TEXT NOT NULL,
    libelle TEXT NOT NULL,
    compte_debit TEXT NOT NULL,
    compte_credit TEXT NOT NULL,
    montant_ht TEXT,
    montant_tva TEXT,
    montant_ttc TEXT NOT NULL,
    source_module TEXT,
    source_id TEXT,
    metadata_json TEXT
);

CREATE INDEX IF NOT EXISTS idx_ecritures_date ON ecritures_comptables(date_operation);
CREATE INDEX IF NOT EXISTS idx_ecritures_source ON ecritures_comptables(source_module, source_id);
CREATE INDEX IF NOT EXISTS idx_ecritures_compte_debit ON ecritures_comptables(compte_debit);
CREATE INDEX IF NOT EXISTS idx_ecritures_compte_credit ON ecritures_comptables(compte_credit);

-- Tracking namespacé par module : le noyau et chaque verticale portent leur
-- propre suite de migrations (versionnée à partir de 1 chez chacun). La clé
-- composite (module, version) permet à parcelle/plan_culture de vivre dans la
-- verticale self_culture sans collision avec la numérotation du noyau.
CREATE TABLE IF NOT EXISTS _schema_migrations (
    module TEXT NOT NULL DEFAULT 'self_agri_book',
    version INTEGER NOT NULL,
    name TEXT NOT NULL,
    applied_at TEXT NOT NULL DEFAULT (datetime('now')),
    PRIMARY KEY (module, version)
);
"""

# Migrations versionnées — chaque entrée = (version, nom_descriptif, sql_a_executer)
# Schéma initial = version 0 (créée par SCHEMA_SQL ci-dessus). Toute évolution
# de schéma suivante DOIT être ajoutée ici en fin de liste, jamais modifiée.
MIGRATIONS: list[tuple[int, str, str]] = [
    (1, "create_compteurs_factures", """
        CREATE TABLE IF NOT EXISTS compteurs_factures (
            annee INTEGER NOT NULL,
            prefix TEXT NOT NULL DEFAULT 'F',
            dernier_numero INTEGER NOT NULL DEFAULT 0,
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            PRIMARY KEY (annee, prefix)
        );
        -- Initialise les compteurs depuis l'historique self_invoice existant
        -- (factures déjà émises en démo aléatoire) pour éviter les doublons
        INSERT OR REPLACE INTO compteurs_factures (annee, prefix, dernier_numero)
        SELECT
            CAST(SUBSTR(numero_piece, 3, 4) AS INTEGER) AS annee,
            'F' AS prefix,
            MAX(CAST(SUBSTR(numero_piece, 8) AS INTEGER)) AS dernier_numero
        FROM ecritures_comptables
        WHERE source_module = 'self_invoice'
          AND numero_piece LIKE 'F-%'
          AND LENGTH(numero_piece) >= 8
        GROUP BY annee
        HAVING annee IS NOT NULL AND annee >= 2020 AND annee <= 2100;
    """),
    (2, "add_hash_chain_and_lock", """
        ALTER TABLE ecritures_comptables ADD COLUMN hash_data TEXT;
        ALTER TABLE ecritures_comptables ADD COLUMN hash_previous TEXT;
        ALTER TABLE ecritures_comptables ADD COLUMN hash_pdf TEXT;
        ALTER TABLE ecritures_comptables ADD COLUMN locked INTEGER NOT NULL DEFAULT 0;
        ALTER TABLE ecritures_comptables ADD COLUMN locked_at TEXT;
        CREATE INDEX IF NOT EXISTS idx_ecritures_locked ON ecritures_comptables(locked);
    """),
    (3, "create_audit_log", """
        CREATE TABLE IF NOT EXISTS audit_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            timestamp TEXT NOT NULL DEFAULT (datetime('now')),
            actor TEXT NOT NULL DEFAULT 'system',
            action TEXT NOT NULL,
            target_type TEXT,
            target_id TEXT,
            details_json TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_audit_target ON audit_log(target_type, target_id);
        -- Triggers append-only : refuse UPDATE et DELETE
        CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_update
            BEFORE UPDATE ON audit_log
            BEGIN SELECT RAISE(ABORT, 'audit_log is append-only — UPDATE forbidden'); END;
        CREATE TRIGGER IF NOT EXISTS trg_audit_log_no_delete
            BEFORE DELETE ON audit_log
            BEGIN SELECT RAISE(ABORT, 'audit_log is append-only — DELETE forbidden'); END;
    """),
    (4, "create_exploitation", """
        -- Profil exploitation — single-row (id=1 toujours en V1 mono-exploitation)
        -- Saisi via le wizard d'onboarding au premier lancement.
        -- En V1.1+ : multi-exploitation possible via duplication ou switch profile.
        CREATE TABLE IF NOT EXISTS exploitation (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            initials TEXT,
            statut TEXT NOT NULL CHECK(statut IN ('JA','NA','AGRI','PME')),
            date_installation TEXT,            -- ISO YYYY-MM-DD (date de début JA pour compteur 5 ans)
            saison_courante INTEGER,           -- année en cours (ex: 2026)
            regime_fiscal TEXT CHECK(regime_fiscal IN ('franchise','micro_ba','reel_simplifie','reel_normal')),
            tva_assujetti INTEGER NOT NULL DEFAULT 0,
            siret TEXT,                        -- 14 chiffres, optionnel à l'install
            commune TEXT,
            code_postal TEXT,
            departement TEXT,                  -- code INSEE du département, 2 chiffres (ex: '01')
            productions TEXT,                  -- JSON array, ex: '["chanvre","maraichage","fruits"]'
            onboarding_done INTEGER NOT NULL DEFAULT 0,  -- 1 quand wizard validé
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        -- Trigger : maj automatique updated_at sur UPDATE
        CREATE TRIGGER IF NOT EXISTS trg_exploitation_updated_at
            AFTER UPDATE ON exploitation
            FOR EACH ROW
            BEGIN
                UPDATE exploitation SET updated_at = datetime('now') WHERE id = NEW.id;
            END;
    """),
    # Migrations 5 (create_parcelle) et 6 (create_plan_culture) DÉPLACÉES vers la
    # verticale self_culture (cf. cultures.CULTURE_MIGRATIONS). Le noyau compta reste
    # agnostique du métier : il ne crée plus parcelle/plan_culture. Trous 5/6 laissés
    # volontairement (les versions sont des ids de tracking opaques, pas une séquence).
    (7, "create_pos_produit", """
        -- SelfPOS — Catalogue produits (vente directe marché)
        CREATE TABLE IF NOT EXISTS pos_produit (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            prix_unitaire REAL NOT NULL CHECK (prix_unitaire >= 0),
            unite TEXT NOT NULL DEFAULT 'pièce',
            categorie TEXT,
            emoji TEXT,
            actif INTEGER NOT NULL DEFAULT 1,
            ordre INTEGER DEFAULT 0,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_pos_produit_actif ON pos_produit(actif);
    """),
    (8, "create_pos_session", """
        -- SelfPOS — Session de marché (1 session = 1 journée typique)
        CREATE TABLE IF NOT EXISTS pos_session (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            date_marche TEXT NOT NULL,
            lieu TEXT NOT NULL,
            statut TEXT NOT NULL DEFAULT 'ouverte' CHECK (statut IN ('ouverte','cloturee')),
            total_ttc REAL NOT NULL DEFAULT 0,
            total_especes REAL NOT NULL DEFAULT 0,
            total_cb REAL NOT NULL DEFAULT 0,
            total_cheque REAL NOT NULL DEFAULT 0,
            nb_ventes INTEGER NOT NULL DEFAULT 0,
            ecriture_id INTEGER,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            cloture_at TEXT
        );
        CREATE INDEX IF NOT EXISTS idx_pos_session_statut ON pos_session(statut);
        CREATE INDEX IF NOT EXISTS idx_pos_session_date ON pos_session(date_marche);
    """),
    (9, "create_pos_vente", """
        -- SelfPOS — Vente individuelle attachée à une session
        CREATE TABLE IF NOT EXISTS pos_vente (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            lignes_json TEXT NOT NULL,
            total_ttc REAL NOT NULL CHECK (total_ttc >= 0),
            mode_paiement TEXT NOT NULL CHECK (mode_paiement IN ('especes','cb','cheque','mixte')),
            details_paiement_json TEXT,
            client_libelle TEXT,
            offline_uuid TEXT UNIQUE,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (session_id) REFERENCES pos_session(id) ON DELETE CASCADE
        );
        CREATE INDEX IF NOT EXISTS idx_pos_vente_session ON pos_vente(session_id);
        CREATE INDEX IF NOT EXISTS idx_pos_vente_offline ON pos_vente(offline_uuid);
    """),
    (10, "create_pos_chargement", """
        -- SelfPOS V0.3 — Chargement camion préparé avant un marché
        CREATE TABLE IF NOT EXISTS pos_chargement (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            produit_id INTEGER,
            produit_nom TEXT NOT NULL,
            unite TEXT NOT NULL DEFAULT 'pièce',
            quantite_chargee REAL,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (session_id) REFERENCES pos_session(id) ON DELETE CASCADE,
            FOREIGN KEY (produit_id) REFERENCES pos_produit(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pos_chargement_session ON pos_chargement(session_id);
    """),
    (11, "create_pos_residu_marche", """
        -- SelfPOS V0.3 — Résidu de marché : stock / invendu / transferé / hors-marché
        CREATE TABLE IF NOT EXISTS pos_residu_marche (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            session_id INTEGER NOT NULL,
            produit_id INTEGER,
            produit_nom TEXT NOT NULL,
            unite TEXT NOT NULL DEFAULT 'pièce',
            quantite REAL NOT NULL CHECK (quantite >= 0),
            status TEXT NOT NULL CHECK (status IN ('stock','invendu','transfere','consomme_hors_marche')),
            destination TEXT,
            derniere_revue_at TEXT NOT NULL DEFAULT (datetime('now')),
            next_session_id INTEGER,
            archive INTEGER NOT NULL DEFAULT 0,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now')),
            FOREIGN KEY (session_id) REFERENCES pos_session(id) ON DELETE CASCADE,
            FOREIGN KEY (produit_id) REFERENCES pos_produit(id) ON DELETE SET NULL,
            FOREIGN KEY (next_session_id) REFERENCES pos_session(id) ON DELETE SET NULL
        );
        CREATE INDEX IF NOT EXISTS idx_pos_residu_session ON pos_residu_marche(session_id);
        CREATE INDEX IF NOT EXISTS idx_pos_residu_status ON pos_residu_marche(status, archive);
    """),
    (12, "create_pos_planning_marche", """
        -- SelfPOS V0.3 — Marchés récurrents planifiés + config rappels
        CREATE TABLE IF NOT EXISTS pos_planning_marche (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            lieu TEXT NOT NULL,
            recurrence TEXT NOT NULL DEFAULT 'hebdo' CHECK (recurrence IN ('hebdo','bihebdo','mensuel','ponctuel')),
            jour_semaine INTEGER,
            heure_debut TEXT,
            heure_fin TEXT,
            rappel_chargement_jours INTEGER NOT NULL DEFAULT 1,
            rappel_jour_marche INTEGER NOT NULL DEFAULT 1,
            active INTEGER NOT NULL DEFAULT 1,
            notes TEXT,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_pos_planning_active ON pos_planning_marche(active);
    """),
    (13, "create_pos_point_vente_collectif", """
        -- SelfPOS V0.3 — Point de vente collectif (magasin producteurs, Coccinelle Bio etc.)
        CREATE TABLE IF NOT EXISTS pos_point_vente_collectif (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            nom TEXT NOT NULL,
            adresse TEXT,
            convention TEXT NOT NULL DEFAULT 'depot_vente' CHECK (convention IN ('depot_vente','achat_direct')),
            commission_pct REAL,
            jour_recap INTEGER,
            contact TEXT,
            notes TEXT,
            active INTEGER NOT NULL DEFAULT 1,
            created_at TEXT NOT NULL DEFAULT (datetime('now')),
            updated_at TEXT NOT NULL DEFAULT (datetime('now'))
        );
        CREATE INDEX IF NOT EXISTS idx_pos_collectif_active ON pos_point_vente_collectif(active);
    """),
    (14, "extend_pos_session_type", """
        -- SelfPOS V0.3 — Distinction type de session (marché ponctuel vs point vente collectif)
        ALTER TABLE pos_session ADD COLUMN type_vente TEXT NOT NULL DEFAULT 'marche_ponctuel';
        ALTER TABLE pos_session ADD COLUMN point_vente_id INTEGER REFERENCES pos_point_vente_collectif(id) ON DELETE SET NULL;
        CREATE INDEX IF NOT EXISTS idx_pos_session_type ON pos_session(type_vente);
    """),
    (15, "add_modules_state", """
        -- Système de modes/modules (lite/full/perso) — cf project_selffarm_modes_modulaires.
        -- modules_actifs : JSON array d'ids de modules actifs. NULL = pas encore configuré
        --   (fallback côté code : tous les modules 'live' actifs).
        -- view_mode : 'mine' (mes modules) | 'full' (vue complète, modules à venir grisés).
        ALTER TABLE exploitation ADD COLUMN modules_actifs TEXT;
        ALTER TABLE exploitation ADD COLUMN view_mode TEXT;
    """),
    (16, "create_ledger_outbox", """
        -- Journal append-only des événements immuables du ledger (compta + facturation).
        -- Réplication continue vers les supports (DD/NAS/mobile) = sauvegarde temps réel
        -- du ledger (RPO≈0). seq = compteur de génération monotone (cf anti-rétrogradage).
        -- Append-only : jamais de UPDATE/DELETE d'un événement ; seul replicated_to évolue.
        CREATE TABLE IF NOT EXISTS ledger_outbox (
            seq           INTEGER PRIMARY KEY AUTOINCREMENT,
            created_utc   TEXT NOT NULL,
            event_type    TEXT NOT NULL,                 -- 'ecriture' | 'facture'
            ecriture_id   INTEGER,                       -- lien vers ecritures_comptables.id
            numero_piece  TEXT,
            hash_data     TEXT,                          -- empreinte stable de l'écriture
            payload_json  TEXT NOT NULL,                 -- contenu canonical de l'événement
            replicated_to TEXT NOT NULL DEFAULT '[]'     -- JSON array d'ids de supports
        );
    """),
    (17, "add_pos_session_origine", """
        -- L'origine d'un marché déposé par un téléphone : l'appareil, et l'heure d'ouverture de
        -- la session sur ce téléphone. Un même marché déposé deux fois — le dépôt direct puis
        -- l'import de sa copie, ou un dépôt rejoué — retrouve sa session au lieu d'en créer une
        -- seconde, qui doublait chargement et résidus. NULL pour les sessions ouvertes sur le PC
        -- et les fichiers qui ne portent pas ces champs.
        ALTER TABLE pos_session ADD COLUMN origine TEXT;
        CREATE UNIQUE INDEX IF NOT EXISTS idx_pos_session_origine
            ON pos_session(origine) WHERE origine IS NOT NULL;
    """),
]


def _apply_migrations(
    module: str, migrations: list[tuple[int, str, str]], conn: sqlite3.Connection | None = None
) -> None:
    """Applique les migrations manquantes d'un module. Idempotent.

    Le suivi est namespacé par `module` : le noyau (self_agri_book) et chaque
    verticale portent leur propre suite de versions, appliquée une seule fois.
    Sans `conn`, la base de l'app.
    """
    with _sur(conn) as c:
        applied = {
            int(r[0])
            for r in c.execute(
                "SELECT version FROM _schema_migrations WHERE module = ?", (module,)
            ).fetchall()
        }
        for version, name, sql in migrations:
            if version in applied:
                continue
            # INFO pour la base de l'app seulement : une copie de sauvegarde ou une
            # base en mémoire migrent aussi, sans que la base de l'app change.
            log.log(logging.INFO if conn is None else logging.DEBUG,
                    "Application migration %s#%d : %s", module, version, name)
            # La migration et son inscription au registre : une seule transaction, sous le
            # verrou d'écriture, l'inscription en premier. Deux démarrages simultanés
            # appliquaient la même migration (4 sur 8 levaient « duplicate column »), et un
            # arrêt entre les deux laissait une colonne sans inscription, que chaque démarrage
            # suivant tentait de recréer — mesuré par une relecture du lot 0.5.0.
            # `executescript` ne prend pas de paramètres : les trois valeurs viennent du code.
            script = (
                "BEGIN IMMEDIATE;\n"
                "INSERT INTO _schema_migrations (module, version, name) VALUES "
                f"({_texte_sql(module)}, {int(version)}, {_texte_sql(name)});\n"
                f"{sql.rstrip().rstrip(';')};\nCOMMIT;"
            )
            try:
                c.executescript(script)
            except sqlite3.Error:
                if c.in_transaction:
                    c.execute("ROLLBACK")
                appliquee = c.execute(
                    "SELECT 1 FROM _schema_migrations WHERE module = ? AND version = ?",
                    (module, version),
                ).fetchone()
                if appliquee:
                    # Un autre processus l'a appliquée entre notre lecture et le verrou.
                    continue
                raise


def _texte_sql(texte: str) -> str:
    return "'" + str(texte).replace("'", "''") + "'"


def _db_path() -> Path:
    return Path(os.environ.get("SELFFARM_COMPTA_DB", str(DEFAULT_DB_PATH)))


# La connexion de la transaction ouverte dans ce fil par `transaction()`, s'il y en a une.
_fil = threading.local()


@contextmanager
def _conn():
    partagee = getattr(_fil, "conn", None)
    if partagee is not None:
        yield partagee
        return
    path = _db_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), isolation_level=None)  # autocommit
    conn.row_factory = sqlite3.Row
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction():
    """Tout ce que ce fil écrit par `_conn()` jusqu'à la sortie du bloc : tout ou rien.

    Une exception, ou un arrêt du processus, n'en laisse rien dans la base. Le verrou
    d'écriture est pris dès l'entrée (`BEGIN IMMEDIATE`) : deux transactions qui lisent
    avant d'écrire se succèdent au lieu de lire le même état. Une seconde transaction
    dans le même fil lève, comme `next_numero_facture` qui ouvre la sienne."""
    if getattr(_fil, "conn", None) is not None:
        raise RuntimeError("une transaction est déjà ouverte dans ce fil")
    init_db()
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        _fil.conn = c
        try:
            yield c
        except BaseException:
            _fil.conn = None
            c.execute("ROLLBACK")
            raise
        _fil.conn = None
        c.execute("COMMIT")


@contextmanager
def _verrou_ecriture():
    """Le verrou d'écriture de la base, pris ici si ce fil ne le tient pas déjà.

    Une séquence qui lit la base puis écrit d'après ce qu'elle a lu doit tenir sous un
    seul verrou. Sans cela, une transaction voisine valide entre la lecture et
    l'écriture, et ce qui s'écrit répond à un état qui n'existe plus : une écriture
    insérée pendant l'import d'un marché portait le `hash_previous` de l'avant-dernière
    écriture, et la chaîne de l'article 289-VII était rompue sans retour.
    """
    if getattr(_fil, "conn", None) is not None:
        yield
        return
    with transaction():
        yield


@contextmanager
def _sur(conn: sqlite3.Connection | None):
    """La connexion fournie, ou à défaut une connexion à la base de l'app."""
    if conn is not None:
        yield conn
        return
    with _conn() as c:
        yield c


# Les deux migrations qui ont changé de maison en 0.2.0 : parcelle et plan_culture
# étaient 5 et 6 de la suite globale, elles sont 1 et 2 de self_culture. Le noyau
# a gardé ses numéros, d'où le trou 5-6 dans MIGRATIONS ci-dessus.
_MIGRATIONS_DEMENAGEES: dict[int, tuple[str, int]] = {
    5: ("self_culture", 1),
    6: ("self_culture", 2),
}


def _convertir_registre_migrations(conn: sqlite3.Connection | None = None) -> None:
    """Passe `_schema_migrations` du format d'avant 0.2.0 au format namespacé.

    Jusqu'en 0.1.x le registre portait (version, name, applied_at), numérotés
    d'une seule suite pour toute la base. Depuis, chaque module tient la sienne
    et `_apply_migrations` interroge `WHERE module = ?` : sur une base ancienne
    la requête lève `no such column: module`, plus aucune migration ne
    s'applique, et toute page qui lit les données rend 500. Constaté en
    production le 08/09/2026 — la sonde /healthz répondait 200 pendant ce temps,
    elle ne touche pas aux données.

    Idempotent : ne fait rien sur une base neuve ni sur une base déjà convertie.
    L'ancien registre est conservé sous `_schema_migrations_avant_0_2_0` — une
    conversion de registre ne se relit pas, autant garder de quoi la vérifier.
    """
    with _sur(conn) as c:
        colonnes = {r[1] for r in c.execute("PRAGMA table_info(_schema_migrations)")}
        if not colonnes or "module" in colonnes:
            return
        anciennes = list(c.execute("SELECT version, name, applied_at FROM _schema_migrations"))
        c.execute("ALTER TABLE _schema_migrations RENAME TO _schema_migrations_avant_0_2_0")
        c.executescript(SCHEMA_SQL)
        for version, name, applied_at in anciennes:
            module, nouvelle = _MIGRATIONS_DEMENAGEES.get(version, ("self_agri_book", version))
            c.execute(
                "INSERT INTO _schema_migrations (module, version, name, applied_at) VALUES (?, ?, ?, ?)",
                (module, nouvelle, name, applied_at),
            )
        log.log(logging.INFO if conn is None else logging.DEBUG,
                "Registre de migrations converti : %d entrée(s) reprises", len(anciennes))


def init_db() -> None:
    """Crée la DB + schéma noyau si absents puis applique les migrations du noyau.

    Idempotent. Le noyau (self_agri_book) reste agnostique du métier : ses
    migrations ne créent aucune table agricole — parcelle/plan_culture sont portées
    par la verticale self_culture via apply_module_migrations().
    """
    # Dans une transaction, le schéma est prêt : `transaction()` l'a vérifié avant de
    # l'ouvrir. `executescript` validerait la transaction en cours.
    if getattr(_fil, "conn", None) is not None:
        return
    with _conn() as c:
        c.executescript(SCHEMA_SQL)
    # Avant les migrations, pas après : c'est _apply_migrations qui casse sur

    # l'ancien registre.
    _convertir_registre_migrations()
    _apply_migrations("self_agri_book", MIGRATIONS)
    # DEBUG : chaque accès aux données passe par ici, une trentaine de fois par
    # page. Ce qui change vraiment la base a sa propre ligne INFO.
    log.debug("Compta DB initialisée : %s", _db_path())


def apply_module_migrations(module: str, migrations: list[tuple[int, str, str]]) -> None:
    """Applique les migrations propres à une verticale sur la base partagée.

    Garantit d'abord le schéma noyau (init_db), puis applique la suite du module
    sous son propre namespace. Appelé paresseusement par la verticale au premier
    accès → une verticale jamais sollicitée ne crée jamais ses tables.
    """
    init_db()
    _apply_migrations(module, migrations)


# Migrations des verticales, que chacune inscrit à l'import de son paquet. La
# restauration s'en sert pour mettre une sauvegarde à la version de l'app avant
# de la fusionner.
MIGRATIONS_DES_MODULES: dict[str, list[tuple[int, str, str]]] = {}

# Les verticales que cette version de l'app sait importer. Le registre des migrations
# d'une base RESTAURÉE vient de l'archive : un nom qui n'est pas ici n'est jamais importé.
VERTICALES_CONNUES = frozenset({"self_culture", "self_elevage", "self_pa"})


def register_module_migrations(module: str, migrations: list[tuple[int, str, str]]) -> None:
    MIGRATIONS_DES_MODULES[module] = migrations


def migrations_du_module(module: str) -> list[tuple[int, str, str]] | None:
    """Les migrations d'une verticale, None si cette version de l'app ne la connaît pas.

    Le paquet d'une verticale porte le nom de son espace dans `_schema_migrations`
    et inscrit ses migrations quand on l'importe.
    """
    if module not in VERTICALES_CONNUES:
        return None
    if module not in MIGRATIONS_DES_MODULES:
        try:
            importlib.import_module(module)
        except ImportError:
            return None
    return MIGRATIONS_DES_MODULES.get(module)


def mettre_a_niveau(conn: sqlite3.Connection) -> set[str]:
    """Porte la base de `conn` à la version de l'app : schéma et migrations du noyau,
    puis celles de chaque verticale que son registre mentionne.

    Rend les modules de son registre que cette version de l'app ne connaît pas.
    """
    conn.executescript(SCHEMA_SQL)
    _convertir_registre_migrations(conn)
    _apply_migrations("self_agri_book", MIGRATIONS, conn)
    inconnus: set[str] = set()
    modules = conn.execute(
        "SELECT DISTINCT module FROM _schema_migrations WHERE module != 'self_agri_book'"
    ).fetchall()
    for (module,) in modules:
        migrations = migrations_du_module(module)
        if migrations is None:
            inconnus.add(module)
        else:
            _apply_migrations(module, migrations, conn)
    return inconnus


def tables_du_module(module: str) -> set[str]:
    """Tables que crée une verticale connue, mesurées sur une base vide en mémoire."""
    migrations = migrations_du_module(module)
    if migrations is None:
        return set()
    conn = sqlite3.connect(":memory:", isolation_level=None)
    try:
        mettre_a_niveau(conn)
        avant = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        _apply_migrations(module, migrations, conn)
        apres = {r[0] for r in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")}
    finally:
        conn.close()
    return apres - avant


def next_numero_facture(annee: int, prefix: str = "F") -> str:
    """Retourne le prochain numéro de facture séquentiel pour (annee, prefix).

    Atomique : SELECT + UPDATE en transaction SQLite (row-level lock).
    Ex: next_numero_facture(2026) → "F-2026-0001", puis "F-2026-0002", etc.

    Le numéro est « unique, basé sur une séquence chronologique et continue », et la
    numérotation « peut être établie dans ces conditions par séries distinctes lorsque
    les conditions d'exercice de l'activité de l'assujetti le justifient » — CGI,
    annexe II, art. 242 nonies A, I, 7° (en vigueur depuis le 01/01/2025 ; base LEGI au
    14/11/2026). C'est ce texte, pris par renvoi du II de l'article 289 du CGI, qui
    fixe les mentions : le II lui-même ne dit que « un décret en Conseil d'État fixe
    les mentions obligatoires ».

    Le compteur ne décrémente jamais, et chaque préfixe tient sa propre série : `F`
    pour les factures, `AV` pour les avoirs. La série distincte est justifiée par la
    nature du document, et l'usage en reste conforme à cette justification.
    """
    init_db()
    with _conn() as c:
        c.execute("BEGIN IMMEDIATE")
        try:
            row = c.execute(
                "SELECT dernier_numero FROM compteurs_factures WHERE annee=? AND prefix=?",
                (annee, prefix),
            ).fetchone()
            current = row["dernier_numero"] if row else 0
            new_num = current + 1
            if row:
                c.execute(
                    "UPDATE compteurs_factures SET dernier_numero=?, updated_at=datetime('now') "
                    "WHERE annee=? AND prefix=?",
                    (new_num, annee, prefix),
                )
            else:
                c.execute(
                    "INSERT INTO compteurs_factures (annee, prefix, dernier_numero) VALUES (?, ?, ?)",
                    (annee, prefix, new_num),
                )
            c.execute("COMMIT")
        except Exception:
            c.execute("ROLLBACK")
            raise
    # Format 4 chiffres mini, extensible auto si > 9999/an
    width = max(4, len(str(new_num)))
    return f"{prefix}-{annee}-{new_num:0{width}d}"


def peek_numero_facture(annee: int, prefix: str = "F") -> str:
    """Retourne le prochain numéro SANS l'incrémenter (preview pour le form)."""
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT dernier_numero FROM compteurs_factures WHERE annee=? AND prefix=?",
            (annee, prefix),
        ).fetchone()
    current = row["dernier_numero"] if row else 0
    new_num = current + 1
    width = max(4, len(str(new_num)))
    return f"{prefix}-{annee}-{new_num:0{width}d}"


def facture_emise(numero: str) -> dict | None:
    """Une facture émise par SelfInvoice, retrouvée à son numéro : sa date, son total TTC et le
    total TTC des avoirs déjà émis sur elle. None si ce numéro n'est pas celui d'une facture
    émise ici — celui d'un avoir non plus. Une facture ventilée sur plusieurs comptes de vente
    porte une écriture par compte, sous un même numéro de pièce."""
    init_db()
    with _conn() as c:
        lignes = c.execute(
            "SELECT date_operation, montant_ttc FROM ecritures_comptables "
            "WHERE source_module = 'self_invoice' AND numero_piece = ? AND compte_debit = '411'",
            (numero,),
        ).fetchall()
        if not lignes:
            return None
        avoirs = c.execute(
            "SELECT montant_ttc FROM ecritures_comptables WHERE source_module = 'self_invoice' "
            "AND compte_credit = '411' AND json_extract(metadata_json, '$.facture_initiale') = ?",
            (numero,),
        ).fetchall()
    return {
        "date": date.fromisoformat(min(l["date_operation"] for l in lignes)[:10]),
        "ttc": sum((Decimal(str(l["montant_ttc"])) for l in lignes), Decimal(0)),
        "avoirs_ttc": sum((Decimal(str(a["montant_ttc"])) for a in avoirs), Decimal(0)),
    }


def find_ecriture_by_source(source_module: str, source_id: str) -> dict | None:
    """Retourne l'écriture existante si source_module+source_id déjà saisie, None sinon.

    Sert à garantir l'idempotence : une même facture F-2026-0042 ne génère
    qu'UNE seule écriture 411/701, même si la facture est re-ouverte/re-générée.
    """
    if not source_module or not source_id:
        return None
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT * FROM ecritures_comptables WHERE source_module=? AND source_id=? LIMIT 1",
            (source_module, source_id),
        ).fetchone()
    return dict(row) if row else None


def _compute_hash_data(payload: dict) -> str:
    """Hash SHA256 d'un payload canonical JSON (clés triées, encodage déterministe)."""
    canonical = _json.dumps(payload, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _last_hash_chain() -> str:
    """Récupère le hash_data de la dernière écriture insérée (chaîne)."""
    with _conn() as c:
        row = c.execute(
            "SELECT hash_data FROM ecritures_comptables ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return row["hash_data"] if row and row["hash_data"] else ""


MONTANT_MAX = Decimal(1_000_000_000)

# Un compte et un journal sont des codes ; une tabulation ou un saut de ligne dans l'un
# d'eux écrivait une ligne entière de plus dans le fichier des écritures comptables.
_CODE = re.compile(r"[0-9A-Za-z]{1,20}")
_CONTROLE = re.compile(r"[\x00-\x1f\x7f\x85\u2028\u2029]")


def code_valide(valeur, nom: str) -> str:
    if not isinstance(valeur, str) or not _CODE.fullmatch(valeur):
        raise ValueError(f"{nom} : 1 à 20 lettres ou chiffres attendus")
    return valeur


def montant_valide(valeur, nom: str = "montant") -> Decimal:
    """Un montant fini, positif ou nul, au plus `MONTANT_MAX`. `NaN`, l'infini et un
    signe négatif sont refusés : un avoir est un document à part, pas un montant négatif."""
    try:
        d = valeur if isinstance(valeur, Decimal) else Decimal(str(valeur))
    except (InvalidOperation, ValueError, TypeError):
        raise ValueError(f"{nom} : nombre attendu") from None
    if not d.is_finite() or d < 0 or d > MONTANT_MAX:
        raise ValueError(f"{nom} : montant attendu entre 0 et {MONTANT_MAX}")
    return d


# En démonstration, toute route est ouverte à l'anonyme — c'est ce que la démonstration est.
# Au-delà de ce plafond, plus rien ne s'écrit en comptabilité : la démonstration montre encore
# ses factures et ses pages, elle n'ajoute plus d'écriture. Le contrôle est ici, où toute
# écriture passe : posé une première fois sur le seul chemin de la facture, il laissait écrire
# six autres routes (vente rapide, achat, relevé importé, saisie libre, clôture d'une session de
# caisse, import d'un marché), mesuré par les deux relectures du lot 0.5.0 et leur renvoi croisé.
# `POST /compta/reset-demo` purge tout.
ECRITURES_DEMO_MAX = 300


class PlafondDemonstration(RuntimeError):
    """La démonstration a atteint son plafond d'écritures : rien n'est écrit."""


def _nb_ecritures() -> int:
    with _conn() as c:
        return c.execute("SELECT COUNT(*) FROM ecritures_comptables").fetchone()[0]


def _refuser_au_dela_du_plafond() -> None:
    """En démonstration, lève si le plafond est atteint — ou si le compte n'est pas mesurable :
    un contrôle qui n'a pas eu lieu ne vaut pas une autorisation."""
    if not selffarm_env.est_demo():
        return
    try:
        nb = _nb_ecritures()
    except Exception:
        log.warning("Démonstration : plafond d'écritures non mesurable, aucune écriture", exc_info=True)
        raise PlafondDemonstration("La démonstration n'a pas pu compter ses écritures : rien "
                                   "n'a été écrit.") from None
    if nb >= ECRITURES_DEMO_MAX:
        log.info("Démonstration : %d écritures, plafond de %d atteint, aucune écriture",
                 nb, ECRITURES_DEMO_MAX)
        raise PlafondDemonstration(f"La démonstration a atteint son plafond de {ECRITURES_DEMO_MAX} "
                                   "écritures : rien n'a été écrit.")


def save_ecriture(
    *,
    date_operation: date,
    journal: str,
    numero_piece: str,
    libelle: str,
    compte_debit: str,
    compte_credit: str,
    montant_ttc: Decimal,
    montant_ht: Decimal | None = None,
    montant_tva: Decimal | None = None,
    source_module: str | None = None,
    source_id: str | None = None,
    metadata_json: str | None = None,
    hash_pdf: str | None = None,
    locked: bool = False,
    allow_duplicate: bool = False,
) -> tuple[int, bool]:
    """Insère une écriture avec chaînage cryptographique + verrouillage optionnel.

    Par défaut, si (source_module, source_id) existe déjà, l'écriture existante
    est renvoyée telle quelle (idempotence). Passer `allow_duplicate=True` force
    une nouvelle insertion même si doublon.

    Conformité PAF (CGI art. 289-VII) :
    - hash_data = SHA256 canonical JSON (clés triées) du contenu écriture
    - hash_previous = hash_data de la PRÉCÉDENTE écriture → chaîne immuable
    - locked = 1 → l'écriture est verrouillée, modifications futures interdites
    - audit_log = trace de l'action (hook write_audit)

    Retourne (ecriture_id, created_bool) :
        - created_bool = True → nouvelle écriture insérée
        - created_bool = False → écriture pré-existante retournée (dedup)
    """
    code_valide(journal, "journal")
    code_valide(compte_debit, "compte de débit")
    code_valide(compte_credit, "compte de crédit")
    if _CONTROLE.search(str(numero_piece)):
        raise ValueError("numéro de pièce : caractère de contrôle refusé")
    montant_valide(montant_ttc, "montant TTC")
    for nom, valeur in (("montant HT", montant_ht), ("montant de TVA", montant_tva)):
        if valeur is not None:
            montant_valide(valeur, nom)
    init_db()
    # Lire puis écrire sous le même verrou : le dédoublonnage par source, le plafond
    # et le hash de la dernière écriture sont tous lus avant d'insérer d'après eux.
    with _verrou_ecriture():
        # Dédup : si source_module+source_id déjà présent, retourne l'existant
        if not allow_duplicate and source_module and source_id:
            existing = find_ecriture_by_source(source_module, source_id)
            if existing:
                log.info(
                    "Écriture déjà présente pour source %s/%s (id=#%d) — dédup appliquée",
                    source_module, source_id, existing["id"],
                )
                return existing["id"], False
        _refuser_au_dela_du_plafond()

        # Calcul du hash chaîne — payload canonical = données fonctionnelles, pas l'id
        hash_previous = _last_hash_chain()
        payload = {
            "date_operation": date_operation.isoformat(),
            "journal": journal,
            "numero_piece": numero_piece,
            "libelle": libelle,
            "compte_debit": compte_debit,
            "compte_credit": compte_credit,
            "montant_ht": str(montant_ht) if montant_ht is not None else None,
            "montant_tva": str(montant_tva) if montant_tva is not None else None,
            "montant_ttc": str(montant_ttc),
            "source_module": source_module,
            "source_id": source_id,
            "metadata_json": metadata_json,
            "hash_previous": hash_previous,
        }
        hash_data = _compute_hash_data(payload)
        locked_at = datetime.now().isoformat() if locked else None

        with _conn() as c:
            cur = c.execute(
                """
                INSERT INTO ecritures_comptables
                    (date_operation, journal, numero_piece, libelle,
                     compte_debit, compte_credit,
                     montant_ht, montant_tva, montant_ttc,
                     source_module, source_id, metadata_json,
                     hash_data, hash_previous, hash_pdf, locked, locked_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    date_operation.isoformat(),
                    journal,
                    numero_piece,
                    libelle,
                    compte_debit,
                    compte_credit,
                    str(montant_ht) if montant_ht is not None else None,
                    str(montant_tva) if montant_tva is not None else None,
                    str(montant_ttc),
                    source_module,
                    source_id,
                    metadata_json,
                    hash_data,
                    hash_previous,
                    hash_pdf,
                    1 if locked else 0,
                    locked_at,
                ),
            )
            ecriture_id = cur.lastrowid

    write_audit(
        action="ecriture.create",
        target_type="ecriture",
        target_id=str(ecriture_id),
        details={
            "numero_piece": numero_piece,
            "compte_debit": compte_debit,
            "compte_credit": compte_credit,
            "montant_ttc": str(montant_ttc),
            "source_module": source_module,
            "locked": locked,
            "hash_data": hash_data,
        },
    )
    log.info(
        "Écriture #%d saisie : %s %s %s → %s / %s [hash %s]",
        ecriture_id, numero_piece, compte_debit, montant_ttc, compte_credit,
        libelle[:40], hash_data[:12],
    )
    # Journal append-only du ledger (outbox) — réplication continue (Partie E).
    # Best-effort : NE DOIT JAMAIS bloquer une écriture comptable (la DB fait foi).
    try:
        from self_agri_book.outbox import append_event
        append_event(
            event_type="facture" if (numero_piece or "").startswith("F-") else "ecriture",
            payload=payload,
            hash_data=hash_data,
            ecriture_id=ecriture_id,
            numero_piece=numero_piece,
        )
    except Exception as e:  # noqa: BLE001
        log.warning("Outbox append échoué (non bloquant) : %s", e)
    return ecriture_id, True


def lock_ecriture(ecriture_id: int) -> bool:
    """Verrouille une écriture (locked=1). Retourne True si modifié, False sinon.

    Une écriture verrouillée est immutable :
    - lock_ecriture sur une écriture déjà locked → no-op (False)
    - Toute tentative de modif/suppression doit être rejetée par les routes
    - Pour annuler : émettre un avoir (compte 709), ne PAS unlock
    """
    init_db()
    with _conn() as c:
        row = c.execute(
            "SELECT locked FROM ecritures_comptables WHERE id=?", (ecriture_id,)
        ).fetchone()
        if not row:
            raise ValueError(f"Écriture #{ecriture_id} introuvable")
        if row["locked"]:
            return False
        c.execute(
            "UPDATE ecritures_comptables SET locked=1, locked_at=datetime('now') WHERE id=?",
            (ecriture_id,),
        )
    write_audit(
        action="ecriture.lock",
        target_type="ecriture",
        target_id=str(ecriture_id),
        details={"locked_at": datetime.now().isoformat()},
    )
    return True


def write_audit(
    *,
    action: str,
    target_type: str | None = None,
    target_id: str | None = None,
    actor: str = "system",
    details: dict | None = None,
) -> int:
    """Enregistre une entrée dans l'audit log (append-only, triggers SQLite).

    Tentative de UPDATE/DELETE sur audit_log → erreur SQLite (trigger ABORT).
    Permet de prouver à un contrôleur DGFIP qu'aucune action n'a été effacée.
    """
    init_db()
    details_json = _json.dumps(details, sort_keys=True, default=str) if details else None
    with _conn() as c:
        cur = c.execute(
            "INSERT INTO audit_log (actor, action, target_type, target_id, details_json) "
            "VALUES (?, ?, ?, ?, ?)",
            (actor, action, target_type, target_id, details_json),
        )
        return cur.lastrowid


def verify_chain() -> dict:
    """Vérifie l'intégrité de la chaîne cryptographique des écritures.

    Recalcule chaque hash_data et vérifie le lien hash_previous → hash_data
    de la précédente. Retourne :
    {
        valid: bool,
        nb_ecritures: int,
        nb_locked: int,
        broken_at: int | None,  (id de la première écriture cassée)
        reason: str | None,
    }
    """
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM ecritures_comptables ORDER BY id ASC"
        ).fetchall()
    if not rows:
        return {"valid": True, "nb_ecritures": 0, "nb_locked": 0, "broken_at": None, "reason": None}

    nb_locked = 0
    expected_previous = ""
    for r in rows:
        if r["locked"]:
            nb_locked += 1
        # Recalcule le hash attendu
        payload = {
            "date_operation": r["date_operation"],
            "journal": r["journal"],
            "numero_piece": r["numero_piece"],
            "libelle": r["libelle"],
            "compte_debit": r["compte_debit"],
            "compte_credit": r["compte_credit"],
            "montant_ht": r["montant_ht"],
            "montant_tva": r["montant_tva"],
            "montant_ttc": r["montant_ttc"],
            "source_module": r["source_module"],
            "source_id": r["source_id"],
            "metadata_json": r["metadata_json"],
            "hash_previous": r["hash_previous"] or "",
        }
        expected_hash = _compute_hash_data(payload)

        if r["hash_data"] is None:
            # Écriture pré-migration #2 : skip vérif chaîne, OK rétrocompat
            expected_previous = r["hash_data"] or ""
            continue
        if r["hash_data"] != expected_hash:
            return {
                "valid": False,
                "nb_ecritures": len(rows),
                "nb_locked": nb_locked,
                "broken_at": r["id"],
                "reason": f"hash_data ne correspond pas — écriture #{r['id']} a été modifiée",
            }
        if r["hash_previous"] != expected_previous:
            return {
                "valid": False,
                "nb_ecritures": len(rows),
                "nb_locked": nb_locked,
                "broken_at": r["id"],
                "reason": f"chaîne brisée — écriture #{r['id']} pointe vers un hash_previous incorrect",
            }
        expected_previous = r["hash_data"]

    return {
        "valid": True,
        "nb_ecritures": len(rows),
        "nb_locked": nb_locked,
        "broken_at": None,
        "reason": None,
    }


def list_audit_log(limit: int = 100) -> list[dict]:
    """Retourne les dernières entrées de l'audit log (desc)."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            "SELECT * FROM audit_log ORDER BY id DESC LIMIT ?", (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def list_ecritures(
    *,
    limit: int = 200,
    source_module: str | None = None,
    compte: str | None = None,
) -> list[dict]:
    """Retourne les écritures récentes (triées desc), éventuellement filtrées."""
    init_db()
    sql = "SELECT * FROM ecritures_comptables WHERE 1=1"
    params: list = []
    if source_module:
        sql += " AND source_module = ?"
        params.append(source_module)
    if compte:
        sql += " AND (compte_debit = ? OR compte_credit = ?)"
        params.extend([compte, compte])
    sql += " ORDER BY id DESC LIMIT ?"
    params.append(limit)
    with _conn() as c:
        rows = c.execute(sql, params).fetchall()
    return [dict(r) for r in rows]


def balance_par_compte(limit: int = 50) -> list[dict]:
    """Somme débit/crédit par compte sur toute la période."""
    init_db()
    with _conn() as c:
        rows = c.execute(
            """
            SELECT compte, SUM(debit) AS total_debit, SUM(credit) AS total_credit
            FROM (
                SELECT compte_debit AS compte, CAST(montant_ttc AS REAL) AS debit, 0 AS credit
                FROM ecritures_comptables
                UNION ALL
                SELECT compte_credit AS compte, 0 AS debit, CAST(montant_ttc AS REAL) AS credit
                FROM ecritures_comptables
            )
            GROUP BY compte
            ORDER BY compte
            LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


def stats_globales() -> dict:
    """Retourne quelques stats pour le dashboard /compta."""
    init_db()
    with _conn() as c:
        nb = c.execute("SELECT COUNT(*) AS n FROM ecritures_comptables").fetchone()["n"]
        total = c.execute(
            "SELECT COALESCE(SUM(CAST(montant_ttc AS REAL)), 0) AS t FROM ecritures_comptables"
        ).fetchone()["t"]
        by_src = c.execute(
            """
            SELECT source_module, COUNT(*) AS n
            FROM ecritures_comptables
            GROUP BY source_module
            """
        ).fetchall()
    return {
        "nb_ecritures": nb,
        "total_volume": total,
        "par_source": {r["source_module"] or "manuel": r["n"] for r in by_src},
    }


def reset_demo() -> None:
    """Purge la table — utile pour reset la démo publique."""
    init_db()
    with _conn() as c:
        c.execute("DELETE FROM ecritures_comptables")
    log.warning("Compta DB purgée (reset démo)")


# ---------------- Bilan / Compte de résultat ----------------

def _soldes_par_compte() -> dict[str, dict]:
    """Retourne un dict {code_compte: {debit, credit, solde}}.

    Solde = débit − crédit (positif = solde débiteur = actif ; négatif = créditeur = passif).
    """
    rows = balance_par_compte(limit=500)
    out = {}
    for r in rows:
        d = float(r["total_debit"] or 0)
        c = float(r["total_credit"] or 0)
        out[r["compte"]] = {
            "debit": d,
            "credit": c,
            "solde": d - c,
        }
    return out


def resultat_data() -> dict:
    """Compte de résultat simplifié.

    Classe 7 (crédit − débit) = produits.
    Classe 6 (débit − crédit) = charges.
    Résultat = produits − charges.
    """
    soldes = _soldes_par_compte()

    produits: list[dict] = []
    charges: list[dict] = []
    total_produits = 0.0
    total_charges = 0.0

    for code, data in sorted(soldes.items()):
        if not code:
            continue
        classe = code[0]
        if classe == "7":
            # Produits : solde normal = créditeur → on prend (credit - debit)
            montant = data["credit"] - data["debit"]
            if abs(montant) > 0.001:
                produits.append({"compte": code, "montant": montant})
                total_produits += montant
        elif classe == "6":
            # Charges : solde normal = débiteur → (debit - credit)
            montant = data["debit"] - data["credit"]
            if abs(montant) > 0.001:
                charges.append({"compte": code, "montant": montant})
                total_charges += montant

    resultat = total_produits - total_charges

    return {
        "produits": produits,
        "charges": charges,
        "total_produits": total_produits,
        "total_charges": total_charges,
        "resultat_net": resultat,
        "is_benefice": resultat >= 0,
    }


def export_fec(siren: str = "000000000") -> tuple[str, str]:
    """Export FEC DGFIP conforme BOI-CF-IOR-60-40-10 (art. L47 A-I LPF).

    Retourne (filename, contenu_tsv).
    18 colonnes tab-separated, encodage UTF-8, une ligne par ligne d'écriture.

    Source : https://bofip.impots.gouv.fr/bofip/9028-PGP.html/identifiant%3DBOI-CF-IOR-60-40-10-20181003

    Colonnes FEC obligatoires :
      1  JournalCode   code alpha journal (VEN, ACH, BQ, OD, AN)
      2  JournalLib    libellé journal
      3  EcritureNum   numéro séquentiel chrono
      4  EcritureDate  date comptabilisation YYYYMMDD
      5  CompteNum     n° compte PCG
      6  CompteLib     libellé compte
      7  CompAuxNum    n° compte auxiliaire (tiers) — optionnel
      8  CompAuxLib    libellé compte auxiliaire
      9  PieceRef      référence pièce (n° facture...)
     10  PieceDate     date pièce YYYYMMDD
     11  EcritureLib   libellé écriture
     12  Debit         montant débit (ou 0,00) format 0,00
     13  Credit        montant crédit (ou 0,00)
     14  EcritureLet   lettrage
     15  DateLet       date lettrage
     16  ValidDate     date validation écriture (YYYYMMDD)
     17  Montantdevise montant devise étrangère
     18  Idevise       code ISO devise
    """
    init_db()

    # Libellés comptes (enrichissement — doit être passé depuis l'appelant normalement)
    # Ici on re-déclare les libellés principaux pour auto-suffisance.
    LIBELLES = {
        "411": "Clients",
        "401": "Fournisseurs",
        "512": "Banque",
        "530": "Caisse",
        "701": "Ventes de produits finis",
        "707": "Ventes de marchandises",
        "6011": "Achats de matières premières - Semences",
        "6012": "Achats de matières premières - Engrais",
        "6013": "Achats de matières premières - Phyto",
        "6014": "Achats de matières premières - Aliments bétail",
        "6061": "Achats fournitures non stockables (emballages)",
        "6062": "Achats carburant et lubrifiants",
        "6132": "Locations immobilières (fermage)",
        "613": "Locations",
        "615": "Entretien et réparations",
        "616": "Primes d'assurance",
        "622": "Rémunérations d'intermédiaires et honoraires",
        "6262": "Frais de télécommunication",
        "6271": "Services bancaires",
        "6281": "Cotisations syndicales et professionnelles",
        "6451": "Cotisations MSA",
        "74": "Subventions d'exploitation",
        "164": "Emprunts auprès des établissements de crédit",
        "44571": "TVA collectée",
        "44566": "TVA déductible sur autres biens et services",
        "2154": "Matériel agricole",
        "2184": "Mobilier",
    }
    JOURNAUX = {
        "VEN": "Ventes",
        "ACH": "Achats",
        "BQ": "Banque",
        "CA": "Caisse",
        "OD": "Opérations diverses",
        "AN": "À nouveaux",
    }

    with _conn() as c:
        rows = c.execute(
            """
            SELECT id, date_operation, journal, numero_piece, libelle,
                   compte_debit, compte_credit,
                   montant_ht, montant_tva, montant_ttc,
                   source_module, source_id, created_at
            FROM ecritures_comptables
            ORDER BY date_operation ASC, id ASC
            """
        ).fetchall()

    # Header 18 colonnes
    header = [
        "JournalCode", "JournalLib", "EcritureNum", "EcritureDate",
        "CompteNum", "CompteLib", "CompAuxNum", "CompAuxLib",
        "PieceRef", "PieceDate", "EcritureLib",
        "Debit", "Credit", "EcritureLet", "DateLet", "ValidDate",
        "Montantdevise", "Idevise",
    ]
    lines = ["\t".join(header)]

    def _ligne(champs: list) -> str:
        # Dernier lecteur : aucun champ ne peut ouvrir une colonne ni une ligne, y compris
        # dans une écriture enregistrée avant que l'entrée ne soit contrôlée.
        return "\t".join(_CONTROLE.sub(" ", str(c)) for c in champs)

    def _fmt_date(iso_str: str) -> str:
        # YYYY-MM-DD[THH:MM:SS] → YYYYMMDD
        return (iso_str or "")[:10].replace("-", "")

    def _fmt_montant(val) -> str:
        # 12.34 → "12,34" (format FEC : virgule décimale)
        if val is None or val == "":
            return "0,00"
        try:
            return f"{Decimal(str(val)).quantize(Decimal('0.01'))}".replace(".", ",")
        except Exception:  # noqa: BLE001 — formatage d'affichage : ne doit jamais lever
            return "0,00"

    for r in rows:
        date_op_fec = _fmt_date(r["date_operation"])
        valid_date_fec = _fmt_date(r["created_at"])
        journal_code = r["journal"] or "OD"
        journal_lib = JOURNAUX.get(journal_code, journal_code)

        # 1 écriture compta = 2 lignes FEC : la ligne débit + la ligne crédit
        # Ligne débit : compte au débit, montant en colonne Debit
        lines.append(_ligne([
            journal_code,
            journal_lib,
            f"E{r['id']:06d}",             # EcritureNum zero-padded
            date_op_fec,
            r["compte_debit"] or "",
            LIBELLES.get(r["compte_debit"], r["compte_debit"] or ""),
            "",                             # CompAuxNum (non géré)
            "",                             # CompAuxLib
            r["numero_piece"] or "",
            date_op_fec,                    # PieceDate = date op
            r["libelle"] or "",
            _fmt_montant(r["montant_ttc"]),
            "0,00",
            "",                             # EcritureLet (lettrage manuel)
            "",                             # DateLet
            valid_date_fec,
            "",                             # Montantdevise
            "",                             # Idevise (vide = EUR par défaut)
        ]))
        # Ligne crédit
        lines.append(_ligne([
            journal_code,
            journal_lib,
            f"E{r['id']:06d}",
            date_op_fec,
            r["compte_credit"] or "",
            LIBELLES.get(r["compte_credit"], r["compte_credit"] or ""),
            "",
            "",
            r["numero_piece"] or "",
            date_op_fec,
            r["libelle"] or "",
            "0,00",
            _fmt_montant(r["montant_ttc"]),
            "",
            "",
            valid_date_fec,
            "",
            "",
        ]))

    contenu = "\n".join(lines) + "\n"

    # Nom fichier : <siren>FEC<AAAAMMJJ>.txt (convention DGFIP)
    # Si pas de date fin d'exercice fournie, on prend today
    from datetime import date as _dt
    end_date = _dt.today().strftime("%Y%m%d")
    if not re.fullmatch(r"[0-9]{9}", siren or ""):      # il part dans un en-tête de réponse
        siren = "000000000"
    filename = f"{siren}FEC{end_date}.txt"

    log.info("Export FEC : %d lignes (%d écritures) → %s", len(lines) - 1, len(rows), filename)
    return filename, contenu


def bilan_data() -> dict:
    """Bilan simplifié : actif / passif groupés par grande rubrique PCG.

    Règle de classement :
    - Classe 2 (Immobilisations) → ACTIF
    - Classe 3 (Stocks) → ACTIF
    - Classe 4 : 411 créances → ACTIF ; 401 + 43x + 44571 dettes → PASSIF
      (affectation par solde : débiteur = actif, créditeur = passif)
    - Classe 5 (Financiers) → ACTIF (512 banque, 53 caisse)
    - Classe 1 (Capitaux, Emprunts) → PASSIF
    - Le résultat de l'exercice (produits − charges) va en PASSIF (capitaux propres)
    """
    soldes = _soldes_par_compte()
    res = resultat_data()

    actif_groupes: dict[str, list[dict]] = {
        "Immobilisations (classe 2)": [],
        "Stocks (classe 3)": [],
        "Créances clients (411/43 déductible)": [],
        "Disponibilités (classe 5)": [],
    }
    passif_groupes: dict[str, list[dict]] = {
        "Capitaux propres (classe 1 + résultat)": [],
        "Emprunts (164)": [],
        "Dettes fournisseurs (401)": [],
        "Dettes fiscales et sociales (43/44)": [],
    }

    total_actif = 0.0
    total_passif = 0.0

    for code, data in sorted(soldes.items()):
        if not code:
            continue
        classe = code[0]
        solde = data["solde"]
        if abs(solde) < 0.001:
            continue

        if classe == "2":
            actif_groupes["Immobilisations (classe 2)"].append({"compte": code, "montant": solde})
            total_actif += solde
        elif classe == "3":
            actif_groupes["Stocks (classe 3)"].append({"compte": code, "montant": solde})
            total_actif += solde
        elif classe == "5":
            actif_groupes["Disponibilités (classe 5)"].append({"compte": code, "montant": solde})
            total_actif += solde
        elif classe == "4":
            if code.startswith("411") or code.startswith("43") and solde > 0:
                actif_groupes["Créances clients (411/43 déductible)"].append({"compte": code, "montant": abs(solde)})
                total_actif += abs(solde)
            elif code.startswith("401"):
                passif_groupes["Dettes fournisseurs (401)"].append({"compte": code, "montant": abs(solde)})
                total_passif += abs(solde)
            else:
                # Autres 43/44 en dettes fiscales/sociales
                passif_groupes["Dettes fiscales et sociales (43/44)"].append({"compte": code, "montant": abs(solde)})
                total_passif += abs(solde)
        elif classe == "1":
            if code.startswith("164"):
                passif_groupes["Emprunts (164)"].append({"compte": code, "montant": abs(solde)})
                total_passif += abs(solde)
            else:
                passif_groupes["Capitaux propres (classe 1 + résultat)"].append({"compte": code, "montant": abs(solde)})
                total_passif += abs(solde)

    # Résultat de l'exercice (calculé) → ajouté en capitaux propres passif
    if abs(res["resultat_net"]) > 0.001:
        passif_groupes["Capitaux propres (classe 1 + résultat)"].append({
            "compte": "120 (résultat de l'exercice)",
            "montant": res["resultat_net"],
        })
        total_passif += res["resultat_net"]

    # Nettoyer les groupes vides
    actif = {k: v for k, v in actif_groupes.items() if v}
    passif = {k: v for k, v in passif_groupes.items() if v}

    return {
        "actif": actif,
        "passif": passif,
        "total_actif": total_actif,
        "total_passif": total_passif,
        "equilibre": abs(total_actif - total_passif) < 0.01,
        "ecart": total_actif - total_passif,
        "resultat_net": res["resultat_net"],
    }
