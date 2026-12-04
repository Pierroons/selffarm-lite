"""Qui parle à l'application — la garde, posée devant tout le reste.

L'application n'a pas de compte : qui joint son port a tous les droits. La garde
décide donc, avant la session, avant la moindre redirection et avant qu'un octet du
corps soit lu, de trois choses lues sur la requête elle-même :

1. **sous quel nom** on l'appelle — une adresse, `localhost` ou un nom déclaré. Seul un
   nom peut pointer ailleurs que chez son propriétaire : c'est par là qu'une page d'un
   autre site se fait passer pour l'application ;
2. **d'où vient une écriture** — de l'application elle-même, jamais d'un autre site.
   Une « écriture » se lit ici sur la MÉTHODE : `GET`, `HEAD` et `OPTIONS` sont tenus
   pour sans effet. C'est donc une règle sur le code autant que sur la requête — une
   route qui change l'état doit être un `POST`, sinon elle sort de cette garantie sans
   que la garde puisse le savoir. Deux routes y échappaient au lot 0.5.0 ;
3. **qui parle** — la machine où elle tourne, ou quelqu'un d'autre.

La décision est une fonction pure (`juger`), éprouvable sans lancer un gestionnaire :
tout ce qu'elle lit lui est passé en argument.

**Trois choses qu'elle ne peut pas tenir, et qu'il faut savoir** (relecture indépendante
du 30/11/2026) :

- **un relais posé sur la machine même, qui n'ajoute aucun en-tête ET appelle
  l'application sous un nom local** — le `proxy_pass` nu de nginx, qui remplace `Host`
  par l'hôte de l'amont, ou un tunnel SSH vers `localhost` — rend la connexion
  indiscernable de celle du navigateur local : tout visiteur devient « la machine », et
  reçoit la comptabilité et les sauvegardes. Mesuré le 30/11/2026 : `/compta` et le ZIP
  de sauvegarde servis à un visiteur distant, l'application ne voyant jamais que
  `127.0.0.1`. Rien dans la requête ne permet de les séparer. Qui met un frontal devant
  doit déclarer `SELFFARM_SITUATION=relais` ; la garde journalise une alerte dès qu'un
  en-tête de relais arrive sans cette déclaration, mais un frontal muet ne laisse aucune
  trace. **Un service caché Tor n'est PAS dans ce cas** (mesuré) : le navigateur envoie
  le nom en `.onion`, qui n'est pas un nom de la machine, donc son visiteur est refusé
  ou réduit comme n'importe quel autre ;
- **le plafond des corps est appliqué par l'application, pas par le serveur** : le
  lecteur HTTP a déjà lu les octets en mémoire quand la garde rend 413. Borner en amont
  demande un frontal ;
- **en situation `relais`, l'origine d'une écriture est jugée sur le NOM déclaré seul** :
  le port et le schéma sont ignorés, parce que le frontal réécrit l'un et l'autre. Un
  autre service sur le même nom, à un autre port, est donc une origine valide.
"""

from __future__ import annotations

import ipaddress
import logging
from dataclasses import dataclass

import selffarm_env

from webapp.journal import pour_le_journal

log = logging.getLogger(__name__)

SANS_EFFET = frozenset({"GET", "HEAD", "OPTIONS"})
# Un frontal ou un conteneur parle à la place de quelqu'un : avec l'un de ces en-têtes,
# la requête ne vient pas de la machine elle-même, quel que soit son pair.
EN_TETES_DE_RELAIS = (b"forwarded", b"x-forwarded-for", b"x-forwarded-host", b"x-forwarded-proto",
                      b"x-real-ip", b"via")
# `0.0.0.0` est ici un nom d'appel — l'adresse qu'affiche le serveur et que l'on clique —, pas une écoute.
HOTES_DE_LA_MACHINE = frozenset({"127.0.0.1", "::1", "localhost", "0.0.0.0"})
METHODES_SANS_CORPS = frozenset({"GET", "HEAD", "DELETE", "OPTIONS"})


@dataclass(frozen=True)
class Verdict:
    statut: int          # 200 : servie ; sinon le code du refus
    motif: str = ""
    machine: bool = False     # la requête vient de la machine où tourne l'application
    reduite: bool = False     # elle ne reçoit que l'application du téléphone
    relaye: bool = False      # un en-tête de relais était posé : un frontal est devant


def _adresse(texte: str):
    try:
        ip = ipaddress.ip_address(texte)
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def decoupe_hote(valeur: str) -> tuple[str, str] | None:
    """`Host` en (hôte, port). None si la forme n'est pas `hôte[:port]`."""
    valeur = valeur.strip()
    if not valeur or any(c in valeur for c in " \t/@\\"):
        return None
    if valeur.startswith("["):
        fin = valeur.find("]")
        if fin < 0:
            return None
        hote, reste = valeur[1:fin], valeur[fin + 1:]
    elif valeur.count(":") > 1:
        return None
    else:
        hote, _, reste = valeur.partition(":")
        reste = ":" + reste if reste else ""
    if reste and not (reste.startswith(":") and reste[1:].isdigit()):
        return None
    return hote.lower(), reste[1:]


def hote_admis(hote: str, noms: frozenset[str]) -> bool:
    return bool(hote) and (hote == "localhost" or _adresse(hote) is not None or hote in noms)


def _boucle(texte) -> bool:
    ip = _adresse(str(texte)) if texte else None
    return ip is not None and ip.is_loopback


RESEAUX_LOCAUX = tuple(ipaddress.ip_network(r) for r in (
    "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "169.254.0.0/16", "fc00::/7", "fe80::/10"))


def _du_reseau_local(texte) -> bool:
    ip = _adresse(str(texte)) if texte else None
    return ip is not None and any(ip.version == r.version and ip in r for r in RESEAUX_LOCAUX)


def juger(*, situation: str, noms: frozenset[str], methode: str, pair, serveur,
          en_tetes: dict[bytes, bytes], conteneur: bool = False,
          demo: bool = False) -> Verdict:
    """Le verdict d'une requête. `pair` et `serveur` sont les adresses de la connexion,
    telles que le serveur les donne ; `en_tetes` porte les noms en minuscules."""
    # 1. le nom d'appel
    brut = en_tetes.get(b"host", b"").decode("latin-1")
    hote = decoupe_hote(brut)
    if hote is None or not hote_admis(hote[0], noms):
        return Verdict(421, "nom d'hôte inconnu de cette installation")

    # 2. qui parle
    relaye = any(e in en_tetes for e in EN_TETES_DE_RELAIS)
    # Dans un conteneur déclaré, la connexion ne dit rien : seul le nom d'appel reste (voir
    # `selffarm_env.conteneur`, et ce que cette déclaration ne peut pas vérifier).
    #
    # Cette déclaration n'est honorée QU'EN situation `local`, celle que l'image pose.
    # Ailleurs, elle composait un piège : avec `reseau`, tout voisin qui appelle sous un
    # nom local devenait « la machine » et recevait l'application entière. Aucun lanceur
    # ne pose les deux variables — mais `serve-lan.sh` HÉRITE d'un `SELFFARM_CONTENEUR`
    # exporté dans le shell qui l'appelle (mesuré au renvoi croisé du 30/11/2026), et une
    # composition à la main suffisait. La paire n'existe plus.
    sur_place = (_boucle(pair) and _boucle(serveur)) or (conteneur and situation == "local")
    machine = situation != "relais" and sur_place and not relaye and hote[0] in HOTES_DE_LA_MACHINE
    if situation == "local" and not machine:
        return Verdict(403, "cette installation ne sert que la machine où elle tourne",
                       relaye=relaye)
    if situation == "reseau" and not machine and not _du_reseau_local(pair):
        # `reseau` veut dire le réseau local : une redirection de port oubliée ou une
        # adresse publique de la machine n'ouvrent rien.
        return Verdict(403, "cette installation ne sert que son réseau local", relaye=relaye)

    # 3. d'où vient la requête
    site = en_tetes.get(b"sec-fetch-site", b"").decode("latin-1").lower()
    if methode not in SANS_EFFET:
        origine = en_tetes.get(b"origin")
        if origine is None:
            if site != "same-origin":
                return Verdict(403, "écriture sans origine", machine, relaye=relaye)
        elif not _meme_origine(origine.decode("latin-1"), brut, noms, situation):
            return Verdict(403, "écriture venue d'un autre site", machine, relaye=relaye)
    if site and site not in ("same-origin", "none"):
        navigation = (methode == "GET"
                      and en_tetes.get(b"sec-fetch-mode", b"").lower() == b"navigate"
                      and en_tetes.get(b"sec-fetch-dest", b"").lower() == b"document")
        if not navigation:
            return Verdict(403, "requête émise par un autre site", machine, relaye=relaye)
    return Verdict(200, machine=machine, relaye=relaye,
                   reduite=not machine and (situation == "reseau" or not demo))


def _meme_origine(origine: str, hote_brut: str, noms: frozenset[str], situation: str) -> bool:
    schema, sep, reste = origine.strip().partition("://")
    if not sep or schema.lower() not in ("http", "https") or "/" in reste:
        return False
    if reste.lower() == hote_brut.strip().lower():
        return True
    # Derrière un frontal, `Host` peut avoir été réécrit : l'origine vaut alors par son nom déclaré.
    cible = decoupe_hote(reste)
    return situation == "relais" and cible is not None and cible[0] in noms


class Garde:
    """Intergiciel ASGI. Il se pose EN DERNIER, donc le plus à l'extérieur."""

    def __init__(self, app, telephone=None):
        self.app = app
        self.telephone = telephone      # l'application réduite ; sans elle, qui n'est pas la machine n'a rien
        self._relais_signale = False    # l'alerte du frontal non déclaré ne se répète pas

    async def __call__(self, scope, receive, send):
        if scope["type"] == "lifespan":
            await self.app(scope, receive, send)
            return
        if scope["type"] != "http":
            # L'application n'a aucune route WebSocket (`grep` du 30/11/2026). Une
            # connexion d'un autre type traversait la garde sans jugement : si une telle
            # route apparaît un jour, elle doit passer par ici, pas la contourner.
            log.info("refus d'une connexion %s : la garde ne juge que HTTP", scope["type"])
            if scope["type"] == "websocket":
                await send({"type": "websocket.close", "code": 1008})
            return
        en_tetes: dict[bytes, bytes] = {}
        doubles = False
        for nom, valeur in scope.get("headers", ()):
            nom = nom.lower()
            doubles = doubles or (nom in (b"host", b"origin") and nom in en_tetes)
            en_tetes.setdefault(nom, valeur)
        pair = (scope.get("client") or (None,))[0]
        serveur = (scope.get("server") or (None,))[0]
        situation = selffarm_env.situation()
        verdict = Verdict(400, "en-tête répété") if doubles else juger(
            situation=situation, noms=selffarm_env.noms(), methode=scope["method"],
            pair=pair, serveur=serveur, en_tetes=en_tetes, conteneur=selffarm_env.conteneur(),
            demo=selffarm_env.est_demo())
        # Un frontal est devant, mais personne ne l'a déclaré : la garde tient alors sa
        # connexion locale pour celle de la machine, et sert tout à ses visiteurs. On ne
        # peut pas le refuser — un relais muet est indiscernable du navigateur local —,
        # mais on le dit une fois, aussi fort que possible.
        if verdict.relaye and situation != "relais" and not self._relais_signale:
            self._relais_signale = True
            log.warning(
                "ATTENTION — une requête porte un en-tête de relais alors que la situation "
                "declarée est %r. Si un frontal, un tunnel ou un service caché est devant "
                "cette application, déclare SELFFARM_SITUATION=relais : sinon ses visiteurs "
                "sont tenus pour la machine elle-même et reçoivent tout.", situation)
        if verdict.statut != 200:
            log.info("refus %s : %s (%s %s, pair %s)", verdict.statut, verdict.motif,
                     scope["method"], pour_le_journal(scope.get("path")), pour_le_journal(pair))
            await _refuser(send, verdict)
            return
        # Aucune route ne lit le corps d'une requête de lecture. Annoncé, il se faisait lire en
        # entier — 64 Mio sur `GET /api/pos/health`, mesuré par une relecture du lot 0.5.0 —,
        # alors que le refus, lui, ferme la connexion sans rien lire.
        if scope["method"] in METHODES_SANS_CORPS and (
                en_tetes.get(b"transfer-encoding") or en_tetes.get(b"content-length", b"").strip() not in (b"", b"0")):
            await _refuser(send, Verdict(400, "corps inattendu sur une requête de lecture"))
            return
        scope.setdefault("state", {})["machine"] = verdict.machine
        if not verdict.reduite:
            await self.app(scope, receive, send)
        elif self.telephone is None:
            await _refuser(send, Verdict(403, "rien n'est servi hors de la machine"))
        else:
            await self.telephone(scope, receive, send)


async def _refuser(send, verdict: Verdict) -> None:
    aide = {403: "\nSur la machine où tourne SelfFarm, ouvre l'adresse http://localhost suivie du port."
                 "\nDerrière un frontal : déclare le nom public dans SELFFARM_NOMS, et fais transmettre ce "
                 "nom par le frontal (Host).",
            421: "\nSi c'est le nom sous lequel tu sers SelfFarm, déclare-le dans SELFFARM_NOMS."
            }.get(verdict.statut, "")
    corps = f"Refusé : {verdict.motif}.{aide}\n".encode()
    await send({"type": "http.response.start", "status": verdict.statut, "headers": [
        (b"content-type", b"text/plain; charset=utf-8"), (b"content-length", str(len(corps)).encode()),
        (b"x-content-type-options", b"nosniff"), (b"cache-control", b"no-store"),
        # Sans cette fermeture, le serveur garde la connexion vivante, et doit donc lire le
        # corps jusqu'au bout avant de pouvoir la réutiliser : un client refusé faisait ingérer
        # tout ce qu'il annonçait. Ce n'est pas de la mémoire — c'est du temps et de la bande
        # passante dépensés pour une requête déjà jugée.
        (b"connection", b"close")]})
    await send({"type": "http.response.body", "body": corps})
