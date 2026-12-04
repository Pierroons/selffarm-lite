"""self_pos.devices — appairage des téléphones (coffre de sauvegarde).

Le téléphone devient un « support de confiance » : il reçoit des sauvegardes chiffrées
et, pour les rendre à un PC, les exporte en un fichier que le PC importe.

Ce que l'appairage garantit, et à qui il résiste :
- **le jeton** n'est frappé que par un geste sur la machine, il est seul vivant et meurt
  en deux minutes ; il voyage dans le fragment de l'adresse du QR, que le navigateur
  n'envoie jamais ;
- **la clé du coffre ne traverse plus le réseau en clair** : le QR porte un masque
  aléatoire, et la machine ne rend que la clé masquée. Il faut avoir vu le QR ET lu le
  réseau pour l'obtenir ;
- **l'appareil prouve qu'il est lui** par un secret qu'il a tiré lui-même ; la machine
  n'en garde que l'empreinte ;
- **rien n'est rendu avant une confirmation sur la machine** : qui photographie le QR et
  le joue avant le téléphone attendu apparaît à l'écran, et se refuse d'un clic.

Ce que cela ne protège pas, et qu'il faut savoir : **le secret d'appareil voyage en clair
à chaque requête**, dans l'en-tête `X-SelfFarm-Appareil`. Sans HTTPS, qui ÉCOUTE le réseau du
téléphone le lit, et peut alors agir à sa place — déposer un marché, forcer un réappairage.
Il n'obtient pas la clé du coffre : elle ne voyage que masquée, et le masque est dans le
fragment du QR, qu'aucune requête ne porte. Celui qui AGIT sur le réseau (il réécrit la page
en transit) n'est pas écarté non plus.

Ces deux limites tiennent au seul fait que le réseau local est servi en clair. `crypto.subtle`,
qui permettrait au téléphone de prouver sa possession sans montrer son secret, n'est exposé
qu'en contexte sécurisé — donc jamais sur une adresse du réseau local en `http://`. La réponse
est un certificat signé par une autorité approuvée sur le téléphone, pas un palliatif ici.

⚠️ Avant d'écrire ici un palliatif cryptographique — un HMAC ou une signature codés à la main
pour se passer de `crypto.subtle` —, sache deux choses. D'abord `crypto.subtle` revient de
lui-même dès que le réseau local est servi en HTTPS, et ce palliatif devient alors du code mort.
Ensuite l'authentification de SelfFarm n'a pas vocation à naître dans ce module : elle est prévue
du côté de SelfRecover, qui n'est pas encore branché ici. Ce qui vit dans ce fichier est un
appairage de coffre de sauvegarde, pas une porte d'entrée.
"""
from __future__ import annotations

import base64
import contextlib
import fcntl
import hashlib
import hmac
import json
import os
import secrets
import tempfile
import time
import unicodedata
import uuid
from datetime import UTC, datetime
from pathlib import Path

PAIR_TTL_S = 120.0
APPAREILS_MAX = 10
# Confirmer est un geste humain sur le PC : il peut demander d'aller le chercher, pas une heure.
DELAI_CONFIRMATION_S = 3600.0
SECRET_MIN = 32          # caractères du secret d'appareil, en base64 pour URL
TAILLE_CLE = 32          # octets de la clé du coffre, donc du masque

# Un seul jeton vivant : {"jeton", "masque", "exp"} ou None.
_JETON: dict | None = None


def _data_dir() -> Path:
    from self_backup import _db_path
    return _db_path().parent


def _devices_path() -> Path:
    return _data_dir() / "pos_devices.json"


def _b64(octets: bytes) -> str:
    return base64.urlsafe_b64encode(octets).decode("ascii").rstrip("=")


# ── Le jeton d'appairage ──────────────────────────────────────────────────────
def frapper_jeton(ttl_s: float = PAIR_TTL_S) -> tuple[str, str]:
    """Frappe LE jeton d'appairage et son masque ; le précédent meurt. Rend (jeton, masque),
    tous deux à écrire dans le fragment de l'adresse du QR."""
    global _JETON
    _JETON = {"jeton": secrets.token_urlsafe(24), "masque": secrets.token_bytes(TAILLE_CLE),
              "exp": time.time() + ttl_s}
    return _JETON["jeton"], _b64(_JETON["masque"])


def consommer_jeton(jeton) -> bytes | None:
    """Consomme le jeton s'il est le vivant : rend son masque, une seule fois."""
    global _JETON
    courant = _JETON
    if not courant or not isinstance(jeton, str) or not jeton:
        return None
    if not hmac.compare_digest(jeton.encode(), courant["jeton"].encode()):
        return None
    _JETON = None
    return courant["masque"] if courant["exp"] >= time.time() else None


def masquer(cle: bytes, masque: bytes) -> str:
    """La clé du coffre telle qu'elle voyage : OU exclusif avec le masque du QR."""
    if len(cle) != TAILLE_CLE or len(masque) != TAILLE_CLE:
        raise ValueError("clé et masque doivent faire la même taille")
    return _b64(bytes(a ^ b for a, b in zip(cle, masque, strict=True)))


# ── Le registre des appareils ─────────────────────────────────────────────────
def load_devices() -> dict:
    p = _devices_path()
    if p.exists():
        try:
            d = json.loads(p.read_text())
            return d if isinstance(d, dict) else {}
        except (json.JSONDecodeError, OSError):
            return {}
    return {}


def save_devices(d: dict) -> None:
    """Écrit le registre d'un seul geste, lisible de son seul propriétaire.

    Le nom du fichier temporaire est TIRÉ AU SORT : il était fixe, et deux écritures
    simultanées se le prenaient l'une à l'autre — l'une renommait le fichier que l'autre
    tenait encore ouvert, qui échouait alors sur un fichier disparu (mesuré à 8 processus
    par une relecture indépendante : trois erreurs non rattrapées, deux écritures perdues
    sur cinq). Deux processus n'arrivent qu'avec plusieurs ouvriers ou deux instances,
    mais rien n'empêche cela et le prix d'un nom unique est nul.

    ⚠️ Cette fonction écrit le registre ENTIER. Toute modification faite entre la lecture
    de `d` et cet appel est donc écrasée. Pour modifier, passer par `registre_modifie()`,
    qui tient le verrou du début de la lecture à la fin de l'écriture."""
    p = _devices_path()
    fd, nom = tempfile.mkstemp(dir=str(p.parent), prefix=".pos_devices-", suffix=".tmp")
    try:
        os.fchmod(fd, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(d, f, indent=2, ensure_ascii=False)
        os.replace(nom, p)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(nom)
        raise


@contextlib.contextmanager
def registre_modifie():
    """Le registre, lu et réécrit sous un verrou exclusif.

    `save_devices` réécrit tout : sans verrou, une révocation faite pendant qu'une autre
    requête tenait le registre en mémoire était simplement annulée — l'appareil revenait,
    confirmé, et son masque oublié ressuscitait (mesuré par une relecture indépendante du
    lot 0.5.0, de façon déterministe). Le verrou porte sur un fichier à côté du registre,
    jamais sur le registre lui-même, pour que le renommage atomique reste possible.

        with registre_modifie() as d:
            d[appareil]["confirme"] = True

    Rien n'est écrit si le corps lève."""
    p = _devices_path()
    verrou = p.parent / ".pos_devices.lock"
    fd = os.open(verrou, os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        d = load_devices()
        yield d
        save_devices(d)
    finally:
        os.close(fd)


def code_de_verification(appareil) -> str:
    """Le code que le téléphone affiche, et que la page du PC montre à côté de lui.

    L'exploitant confirme l'appareil dont le code est celui de son écran. Le code vient de
    l'identifiant que la machine a tiré pour l'appareil : qui se présente avec un QR
    photographié reçoit un autre identifiant, donc un autre code. Sans lui, deux
    présentations s'affichaient toutes deux « Android » — indiscernables (relevé par une
    relecture indépendante du lot 0.5.0). Le téléphone le calcule de la même façon, dans
    `codeDeVerification` de mobile.js."""
    s = str(appareil or "")[:6].upper()
    return f"{s[:3]} {s[3:]}" if len(s) == 6 else s


def _empreinte(secret: str) -> str:
    return hashlib.sha256(secret.encode()).hexdigest()


def purger_avortes(d: dict) -> list[str]:
    """Retire les appairages jamais confirmés et abandonnés depuis plus d'une heure.

    Chaque QR scanné sans suite occupait une place pour toujours : dix tentatives manquées,
    ou dix forcées par qui écoute le réseau, et le plafond refusait le vrai téléphone jusqu'à
    une révocation à la main. Rien de confirmé n'est touché, et une fiche dont la date est
    illisible est gardée : on ne supprime pas ce qu'on ne sait pas lire."""
    limite = datetime.now(UTC).timestamp() - DELAI_CONFIRMATION_S
    morts = []
    for appareil, fiche in d.items():
        # Une fiche sans le champ `confirme` vient de la 0.4.17 : elle attend d'être révoquée à
        # la main (« à ré-appairer »), pas d'être purgée sans qu'on l'ait vue.
        if not isinstance(fiche, dict) or fiche.get("confirme", True):
            continue
        try:
            pose = datetime.fromisoformat(fiche["paired_at"]).timestamp()
        except (KeyError, TypeError, ValueError):
            continue
        if pose < limite:
            morts.append(appareil)
    for appareil in morts:
        del d[appareil]
    return morts


def _nom_lisible(nom) -> str:
    """Le nom qu'un appareil se donne, sans caractère de contrôle ni de mise en forme : un U+202E
    (inversion bidi) renversait l'affichage de ce qui le suit sur la page du PC."""
    if not isinstance(nom, str):
        return "Téléphone"
    propre = "".join(c for c in nom if unicodedata.category(c) not in ("Cc", "Cf")).strip()[:60]
    return propre or "Téléphone"


def inscrire_appareil(secret, nom="", masque: bytes = b"") -> str:
    """Inscrit un appareil EN ATTENTE de confirmation. Lève ValueError si le secret est
    trop court ou si le registre est plein."""
    if not isinstance(secret, str) or len(secret) < SECRET_MIN or len(secret) > 200:
        raise ValueError("secret d'appareil invalide")
    appareil = uuid.uuid4().hex
    with registre_modifie() as d:
        purger_avortes(d)
        if len(d) >= APPAREILS_MAX:
            raise ValueError(f"déjà {APPAREILS_MAX} appareils : révoques-en un sur le PC")
        d[appareil] = {
            "paired_at": datetime.now(UTC).isoformat(),
            "label": _nom_lisible(nom),
            "last_seen": None,
            "empreinte": _empreinte(secret),
            "confirme": False,
            # Gardé le temps de la confirmation seulement, pour masquer la clé alors.
            "masque": _b64(masque),
        }
    return appareil


def confirmer_appareil(appareil: str) -> bool:
    with registre_modifie() as d:
        if appareil not in d or not d[appareil].get("empreinte"):
            return False
        d[appareil]["confirme"] = True
    return True


def revoquer_appareil(appareil: str) -> bool:
    with registre_modifie() as d:
        if d.pop(appareil, None) is None:
            return False
    return True


def _lire_en_tete(en_tete) -> tuple[str, dict] | None:
    """`<appareil>.<secret>` → (appareil, fiche) si le secret est le sien, confirmé ou non."""
    if not isinstance(en_tete, str) or "." not in en_tete or len(en_tete) > 300:
        return None
    appareil, _, secret = en_tete.partition(".")
    fiche = load_devices().get(appareil)
    if not isinstance(fiche, dict) or not fiche.get("empreinte"):
        return None      # inconnu, ou appairé avant que l'appareil ait un secret
    if not hmac.compare_digest(_empreinte(secret), fiche["empreinte"]):
        return None
    return appareil, fiche


def appareil_presente(en_tete) -> tuple[str, dict] | None:
    return _lire_en_tete(en_tete)


def appareil_confirme(en_tete) -> str | None:
    """L'identifiant d'un appareil qui présente son secret ET que la machine a confirmé."""
    lu = _lire_en_tete(en_tete)
    if lu is None or not lu[1].get("confirme"):
        return None
    appareil, fiche = lu
    # `last_seen` au plus une fois par minute : chaque requête n'écrit pas le registre.
    vu = fiche.get("last_seen")
    maintenant = datetime.now(UTC)
    if not vu or (maintenant - datetime.fromisoformat(vu)).total_seconds() >= 60:
        # Sous le verrou, et l'appareil relu : une révocation survenue entre-temps doit
        # tenir. Sans cela, cette simple marque de passage la défaisait.
        with registre_modifie() as d:
            if appareil in d:
                d[appareil]["last_seen"] = maintenant.isoformat()
    return appareil


def cle_masquee(appareil: str, cle: bytes) -> str | None:
    """La clé du coffre masquée pour cet appareil confirmé, tant que son masque est gardé."""
    fiche = load_devices().get(appareil) or {}
    if not fiche.get("confirme") or not fiche.get("masque"):
        return None
    masque = base64.urlsafe_b64decode(fiche["masque"] + "=" * (-len(fiche["masque"]) % 4))
    return masquer(cle, masque)


def oublier_masque(appareil: str) -> None:
    with registre_modifie() as d:
        if appareil in d:
            d[appareil].pop("masque", None)


def a_reappairer() -> int:
    """Les appareils appairés avant qu'un secret existe : ils ne sont plus reconnus."""
    return sum(1 for f in load_devices().values() if isinstance(f, dict) and not f.get("empreinte"))
