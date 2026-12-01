"""Un client refusé ne fait plus ingérer son corps.

Sans fermeture de connexion, le serveur HTTP garde la connexion vivante après la réponse, et
doit donc lire le corps jusqu'au bout avant de pouvoir la réutiliser. Mesuré le 01/12/2026 sur
un vrai uvicorn : un client refusé en 421 qui annonçait 64 Mio les faisait tous ingérer, en
15,4 s. Ce n'est pas de la mémoire (le RSS ne bougeait pas) — c'est du temps processeur et de
la bande passante dépensés pour une requête déjà jugée.

La propriété ne se prouve pas sur un client de test : il ne parle pas HTTP sur une socket. D'où
un vrai serveur et une socket brute."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
NOM_DECLARE = "ferme.invalid"
ANNONCE = 8 * 1024 * 1024        # assez pour que le drainage se voie, assez peu pour un banc
PLAFOND_TOLERE = 1024 * 1024     # une poignée de tranches en vol, pas le corps entier


def _port_libre() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture(scope="module")
def serveur(tmp_path_factory):
    """Un vrai uvicorn, en situation `reseau` avec un nom déclaré : tout autre nom est refusé."""
    donnees = tmp_path_factory.mktemp("drainage")
    port = _port_libre()
    env = {**os.environ, "SELFFARM_ENV": "prod", "SELFFARM_SITUATION": "reseau",
           "SELFFARM_HOST": "127.0.0.1", "SELFFARM_PORT": str(port),
           "SELFFARM_NOMS": NOM_DECLARE, "SELFFARM_CONTENEUR": "",
           "SELFFARM_DATA_DIR": str(donnees), "SELFFARM_COMPTA_DB": str(donnees / "compta.db"),
           "PYTHONPATH": f"{RACINE / 'modules'}:{RACINE}"}
    p = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "webapp.main"], cwd=RACINE, env=env,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        for _ in range(300):
            if p.poll() is not None:
                pytest.fail(f"le serveur s'est arrêté seul (code {p.returncode})")
            try:
                with socket.create_connection(("127.0.0.1", port), timeout=0.2):
                    break
            except OSError:
                time.sleep(0.1)
        else:
            pytest.fail("le serveur n'a pas ouvert son port")
        yield port
    finally:
        p.terminate()
        try:
            p.wait(timeout=10)
        except subprocess.TimeoutExpired:
            p.kill()


def _pousse(port: int, hote: str) -> tuple[int, bytes]:
    """Annonce un gros corps, l'envoie par tranches, et rend (octets acceptés, réponse)."""
    tranche = b"x" * 65536
    requete = (f"POST /compta HTTP/1.1\r\nHost: {hote}:{port}\r\n"
               f"Content-Type: application/x-www-form-urlencoded\r\n"
               f"Content-Length: {ANNONCE}\r\n\r\n").encode()
    envoyes, reponse = 0, b""
    s = socket.create_connection(("127.0.0.1", port), timeout=30)
    try:
        s.sendall(requete)
        while envoyes < ANNONCE:
            try:
                s.sendall(tranche)
            except OSError:
                break
            envoyes += len(tranche)
            s.settimeout(0.01)
            try:
                bout = s.recv(65536)
                reponse += bout
                if not bout:
                    break
            except TimeoutError:
                pass
            except OSError:
                break
        s.settimeout(5)
        try:
            while bout := s.recv(65536):
                reponse += bout
        except OSError:
            pass
    finally:
        s.close()
    return envoyes, reponse


def test_un_client_refuse_ne_fait_pas_ingerer_son_corps(serveur):
    envoyes, reponse = _pousse(serveur, "pas-un-nom-declare.invalid")

    assert b"421" in reponse.split(b"\r\n", 1)[0], reponse[:200]
    assert b"connection: close" in reponse.lower(), "la connexion reste vivante, donc le corps se drainera"
    assert envoyes <= PLAFOND_TOLERE, \
        f"{envoyes / 1048576:.1f} Mio ingérés pour une requête refusée, sur {ANNONCE / 1048576:.0f} annoncés"


def test_le_temoin_un_client_accepte_est_bien_servi(serveur):
    """Sans ce témoin, un serveur qui refuserait tout — ou ne démarrerait pas — passerait le
    test précédent.

    Le client est ici SUR la machine, donc il se présente par la boucle locale : le nom déclaré
    est celui que les clients du RÉSEAU emploient, et un client sur place qui le demande est
    refusé (403, « cette installation ne sert que son réseau local »)."""
    s = socket.create_connection(("127.0.0.1", serveur), timeout=30)
    try:
        s.sendall(f"GET /healthz HTTP/1.1\r\nHost: 127.0.0.1:{serveur}\r\n"
                  f"Connection: close\r\n\r\n".encode())
        recu = b""
        while bout := s.recv(65536):
            recu += bout
    finally:
        s.close()

    assert b"200" in recu.split(b"\r\n", 1)[0], recu[:200]
    assert b'"status":"ok"' in recu.replace(b" ", b""), recu[-200:]
