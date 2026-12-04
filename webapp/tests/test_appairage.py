"""L'appairage d'un téléphone : le jeton frappé par la machine seule, la clé du coffre qui
ne voyage que masquée, l'appareil qui prouve qu'il est lui, et la confirmation sur la machine."""

from __future__ import annotations

import base64
import json
import shutil
import stat
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from self_agri_book import storage
from self_agri_book.exploitation import mark_onboarding_done, save_exploitation
from self_backup.vault import get_or_create_vault_key, vault_key_id
from self_pos import devices

from webapp.main import app
from webapp.routes import pos as route_pos

RACINE = Path(__file__).resolve().parents[2]
SECRET = "s3cret-d-appareil-tire-par-le-telephone-0123"
PC = "fd12:3456:789a::2"
VOISIN = "fd12:3456:789a::7"


@pytest.fixture
def pc(monkeypatch, tmp_path):
    monkeypatch.setenv("SELFFARM_COMPTA_DB", str(tmp_path / "compta.db"))
    storage.init_db()
    save_exploitation({"nom": "Ferme", "statut": "JA", "commune": "C", "saison_courante": 2026})
    mark_onboarding_done()
    monkeypatch.setattr(devices, "_JETON", None)
    monkeypatch.setattr(route_pos, "_detect_lan_ips", lambda: [{"ip": PC, "stable": True}])
    return tmp_path


@pytest.fixture
def telephone(monkeypatch, pc):
    monkeypatch.setenv("SELFFARM_ENV", "prod")
    monkeypatch.setenv("SELFFARM_SITUATION", "reseau")
    return TestClient(app, base_url=f"http://[{PC}]:8003", client=(VOISIN, 40000), follow_redirects=False,
                      headers={"Origin": f"http://[{PC}]:8003"})


def _qui(appareil, secret=SECRET):
    return {"X-SelfFarm-Appareil": f"{appareil}.{secret}"}


def _presente(telephone, secret=SECRET):
    jeton, masque = devices.frapper_jeton()
    r = telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": secret, "nom": "Téléphone d'essai"})
    assert r.status_code == 200, r.text
    return r.json()["appareil"], masque, r


def _octets(texte):
    return base64.urlsafe_b64decode(texte + "=" * (-len(texte) % 4))


def test_le_parcours_entier_rend_au_telephone_la_cle_du_coffre(telephone, client):
    appareil, masque, presentation = _presente(telephone)
    cle = get_or_create_vault_key()                       # 44 caractères, telle que le téléphone la range
    assert presentation.json() == {"appareil": appareil, "en_attente": True}
    assert telephone.get("/api/pos/pair/cle", headers=_qui(appareil)).status_code == 202
    assert client.post(f"/pos/coffre/appareils/{appareil}/confirmer", follow_redirects=False).status_code == 303
    r = telephone.get("/api/pos/pair/cle", headers=_qui(appareil))
    assert r.status_code == 200 and r.json()["coffre_id"] == vault_key_id()
    demasquee = bytes(a ^ b for a, b in zip(_octets(r.json()["coffre_masque"]), _octets(masque), strict=True))
    assert base64.urlsafe_b64encode(demasquee) == cle
    assert telephone.get("/api/pos/backup/manifest", headers=_qui(appareil)).status_code == 200


def test_la_cle_ne_traverse_jamais_le_reseau_en_clair(telephone, client):
    appareil, _, presentation = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    cle = get_or_create_vault_key().decode()
    brute = base64.urlsafe_b64decode(cle)
    for reponse in (presentation, telephone.get("/api/pos/pair/cle", headers=_qui(appareil)),
                    telephone.get("/api/pos/backup/manifest", headers=_qui(appareil))):
        assert cle not in reponse.text and cle.rstrip("=") not in reponse.text
        assert base64.b64encode(brute).decode().rstrip("=") not in reponse.text


def test_rien_n_est_rendu_avant_la_confirmation_sur_la_machine(telephone):
    appareil, _, _ = _presente(telephone)
    assert telephone.get("/api/pos/pair/cle", headers=_qui(appareil)).json() == {"en_attente": True}
    for chemin in ("/api/pos/backup/manifest", "/api/pos/backup/download"):
        assert telephone.get(chemin, headers=_qui(appareil)).status_code == 401


@pytest.mark.parametrize("en_tete", [None, "", "x", "inconnu.secret", "{appareil}.mauvais-secret",
                                     "{appareil}.", "{appareil}", ".{secret}", "{appareil}.{secret}x"])
def test_sans_le_secret_de_l_appareil_le_coffre_ne_repond_pas(telephone, client, en_tete):
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    en_tetes = {} if en_tete is None else {"X-SelfFarm-Appareil": en_tete.format(appareil=appareil, secret=SECRET)}
    for chemin in ("/api/pos/backup/manifest", "/api/pos/backup/download", "/api/pos/pair/cle"):
        assert telephone.get(chemin, headers=en_tetes).status_code == 401, chemin
    assert telephone.post("/api/pos/marche", json={}, headers=en_tetes).status_code == 401


def test_la_cle_n_est_remise_qu_une_fois_rangee(telephone, client):
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    assert telephone.post("/api/pos/pair/recue", headers=_qui(appareil)).status_code == 200
    assert telephone.get("/api/pos/pair/cle", headers=_qui(appareil)).status_code == 410
    assert "masque" not in devices.load_devices()[appareil]


def test_un_appareil_revoque_n_est_plus_reconnu(telephone, client):
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    assert client.post(f"/pos/coffre/appareils/{appareil}/revoquer", follow_redirects=False).status_code == 303
    assert telephone.get("/api/pos/backup/manifest", headers=_qui(appareil)).status_code == 401


# ── le jeton ──────────────────────────────────────────────────────────────────
def test_un_jeton_ne_sert_qu_une_fois(telephone):
    jeton, _ = devices.frapper_jeton()
    corps = {"jeton": jeton, "secret": SECRET}
    assert telephone.post("/api/pos/pair", json=corps).status_code == 200
    assert telephone.post("/api/pos/pair", json=corps).status_code == 403


def test_un_seul_jeton_vit_a_la_fois(telephone):
    ancien, _ = devices.frapper_jeton()
    neuf, _ = devices.frapper_jeton()
    assert telephone.post("/api/pos/pair", json={"jeton": ancien, "secret": SECRET}).status_code == 403
    assert telephone.post("/api/pos/pair", json={"jeton": neuf, "secret": SECRET}).status_code == 200


def test_un_jeton_meurt_au_bout_de_son_delai(telephone, monkeypatch):
    jeton, _ = devices.frapper_jeton()
    maintenant = devices.time.time()
    monkeypatch.setattr(devices.time, "time", lambda: maintenant + devices.PAIR_TTL_S + 1)
    assert telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET}).status_code == 403
    monkeypatch.setattr(devices.time, "time", lambda: maintenant + devices.PAIR_TTL_S - 1)
    jeton, _ = devices.frapper_jeton(ttl_s=devices.PAIR_TTL_S)
    assert telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET}).status_code == 200


@pytest.mark.parametrize("jeton", ["", None, "faux", 5, ["x"]])
def test_un_faux_jeton_ne_consomme_pas_le_vrai(telephone, jeton):
    vrai, _ = devices.frapper_jeton()
    assert telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET}).status_code == 403
    assert telephone.post("/api/pos/pair", json={"jeton": vrai, "secret": SECRET}).status_code == 200


def test_la_page_ne_frappe_un_jeton_que_sur_un_geste(client, pc):
    assert client.get("/pos/coffre/appairer").status_code == 200
    assert devices._JETON is None                                       # un simple chargement ne frappe rien
    r = client.post("/pos/coffre/appairer")
    assert r.status_code == 200 and "<svg" in r.text
    assert devices._JETON is not None and devices._JETON["jeton"] not in r.text      # ni dans la page, ni dans une adresse
    assert "api/pos/qr-code" not in r.text


def test_un_appareil_du_reseau_ne_frappe_ni_ne_confirme(telephone):
    appareil, _, _ = _presente(telephone)
    for methode, chemin in (("GET", "/pos/coffre/appairer"), ("POST", "/pos/coffre/appairer"),
                            ("POST", f"/pos/coffre/appareils/{appareil}/confirmer"),
                            ("POST", f"/pos/coffre/appareils/{appareil}/revoquer")):
        assert telephone.request(methode, chemin).status_code == 404, chemin
    assert devices.load_devices()[appareil]["confirme"] is False


# ── le registre ───────────────────────────────────────────────────────────────
def test_le_registre_ne_garde_que_l_empreinte_dans_un_fichier_prive(telephone, pc):
    _presente(telephone)
    fichier = pc / "pos_devices.json"
    assert stat.S_IMODE(fichier.stat().st_mode) == 0o600
    assert SECRET not in fichier.read_text()


@pytest.mark.parametrize("secret", ["", "court", None, 5, "x" * 31, "x" * 201])
def test_un_secret_trop_faible_n_inscrit_personne(telephone, secret):
    jeton, _ = devices.frapper_jeton()
    assert telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": secret}).status_code == 400
    assert devices.load_devices() == {}


def test_le_registre_est_plafonne(telephone):
    for _ in range(devices.APPAREILS_MAX):
        _presente(telephone)
    jeton, _ = devices.frapper_jeton()
    assert telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET}).status_code == 400
    assert len(devices.load_devices()) == devices.APPAREILS_MAX


def test_un_appareil_appaire_avant_les_secrets_doit_se_re_appairer(telephone, client):
    devices.save_devices({"ancien": {"paired_at": "2026-10-03T10:00:00+00:00", "label": "Android", "last_seen": None}})
    assert devices.a_reappairer() == 1
    for en_tete in ("ancien.", "ancien.n-importe-quoi", "ancien"):
        assert telephone.get("/api/pos/backup/manifest", headers={"X-SelfFarm-Appareil": en_tete}).status_code == 401
    assert client.post("/pos/coffre/appareils/ancien/confirmer", follow_redirects=False).status_code == 404
    assert "à ré-appairer" in client.get("/pos/coffre/appairer").text


# ── les bornes et les en-têtes ────────────────────────────────────────────────
def test_un_corps_trop_gros_ou_sans_forme_est_refuse_sans_etre_cru(telephone):
    devices.frapper_jeton()
    assert telephone.post("/api/pos/pair", content=b"{" + b" " * 5000 + b"}",
                          headers={"Content-Type": "application/json"}).status_code == 413
    for corps in (b"[]", b"1", b"pas du json", b"[" * 3000):
        assert telephone.post("/api/pos/pair", content=corps).status_code == 400


def test_aucune_route_du_telephone_n_ouvre_sa_reponse_a_un_autre_site(telephone, client):
    appareil, _, presentation = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    reponses = [presentation, telephone.get("/api/pos/health"), telephone.get("/pos/mobile")]
    reponses += [telephone.get(c, headers=_qui(appareil)) for c in
                 ("/api/pos/pair/cle", "/api/pos/backup/manifest", "/api/pos/backup/download")]
    for r in reponses:
        assert not [e for e in r.headers if e.lower().startswith("access-control-")], r.url


# ── le marché de la journée ───────────────────────────────────────────────────
MARCHE = {"format": "selffarm-pos-marche", "session": {"date_marche": "2026-11-02", "lieu": "Marché"},
          "ventes": [{"offline_uuid": "u-1", "lignes": [], "total_ttc": 12.5, "mode_paiement": "especes"}]}


def test_un_telephone_appaire_depose_son_marche(telephone, client):
    from self_pos import storage as pos
    appareil, _, _ = _presente(telephone)
    assert telephone.post("/api/pos/marche", json=MARCHE, headers=_qui(appareil)).status_code == 401      # pas encore confirmé
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    r = telephone.post("/api/pos/marche", json=MARCHE, headers=_qui(appareil))
    assert r.status_code == 200
    ventes = pos.list_ventes(r.json()["session_id"])
    assert [v["total_ttc"] for v in ventes] == [12.5]
    assert telephone.post("/pos/import-marche", files={"file": ("m.json", json.dumps(MARCHE))}).status_code == 404


def test_le_depot_puis_l_import_de_sa_copie_n_enregistrent_qu_un_marche(telephone, client):
    """Le scénario mesuré par une relecture indépendante : le téléphone dépose son marché et en
    télécharge une copie ; l'exploitant importe ensuite la copie sur le PC."""
    from self_pos import storage as pos
    marche = {**MARCHE, "device_uuid": "dev-essai-depot-copie",
              "session": {**MARCHE["session"], "lieu": "Marché déposé puis importé",
                          "started_at": "2026-11-02T06:30:00.000Z"},
              "ventes": [{**MARCHE["ventes"][0], "offline_uuid": "mob-depot-copie"}]}
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")

    depot = telephone.post("/api/pos/marche", json=marche, headers=_qui(appareil))
    redepot = telephone.post("/api/pos/marche", json=marche, headers=_qui(appareil))
    copie = client.post("/pos/import-marche", files={"file": ("m.json", json.dumps(marche))},
                        follow_redirects=False)

    assert depot.json()["deja_enregistre"] is False
    assert redepot.json() == {**depot.json(), "deja_enregistre": True}
    assert copie.headers["location"] == f"/pos/sessions/{depot.json()['session_id']}/recap?deja=1"
    assert len([s for s in pos.list_sessions() if s["lieu"] == "Marché déposé puis importé"]) == 1


# ── le téléphone démasque ce que la machine masque ────────────────────────────
@pytest.mark.skipif(shutil.which("node") is None, reason="node absent")
def test_le_telephone_demasque_la_cle_que_la_machine_a_masquee():
    """Les deux bouts sont écrits dans deux langages : la même clé doit en sortir."""
    source = (RACINE / "webapp/static/pos/mobile.js").read_text(encoding="utf-8")
    fonctions = "\n".join(source[source.index(f"function {n}("):source.index("\n}", source.index(f"function {n}(")) + 2]
                          for n in ("b64uVersOctets", "octetsVersB64u"))
    cle = bytes(range(7, 39))
    masque = bytes(reversed(range(200, 232)))
    # La ligne même du téléphone qui démasque, pas une copie écrite ici.
    demasque = next(l.strip() for l in source.splitlines() if l.strip().startswith("const cle = octetsVersB64u("))
    script = fonctions + f"""
const masquee = b64uVersOctets({devices.masquer(cle, masque)!r}), masque = b64uVersOctets({devices._b64(masque)!r});
{demasque}
console.log(cle);"""
    r = subprocess.run(["node", "-e", script], capture_output=True, text=True, timeout=30, check=True)
    assert r.stdout.strip() == base64.urlsafe_b64encode(cle).decode()


# ── Le registre sous la concurrence ─────────────────────────────────────────
# `save_devices` réécrit le registre ENTIER : sans verrou, une révocation faite pendant
# qu'une autre requête tenait le registre en mémoire était annulée (mesuré par une
# relecture indépendante du lot 0.5.0). Et son fichier temporaire portait un nom fixe,
# que deux écritures simultanées se prenaient l'une à l'autre.
#
# Ces bancs partent de VRAIS processus — des fils d'exécution partageraient le verrou du
# même processus et ne mesureraient rien — et par `spawn`, pas `fork` : Python avertit
# qu'un `fork` depuis un processus à plusieurs fils peut bloquer l'enfant. Le dossier du
# registre passe donc par l'environnement, que `spawn` transmet, et non par un
# `monkeypatch` que l'enfant n'hériterait pas.


def _barriere(dossier, n: int, nom: str) -> None:
    """Chaque processus annonce qu'il est prêt, puis attend les autres.

    Sans elle, `spawn` démarre les enfants l'un après l'autre — chacun met environ une
    demi-seconde — et leurs fenêtres ne se chevauchent JAMAIS : les bancs passaient au
    vert même sans le verrou, c'est-à-dire à vide (mesuré le 30/11/2026, 0 rouge sur 5
    essais avec le verrou retiré). La barrière rend la course certaine au lieu de la
    laisser au hasard du démarrage."""
    import os
    import time

    salle = Path(dossier) / f".barriere-{nom}"
    salle.mkdir(parents=True, exist_ok=True)
    (salle / str(os.getpid())).touch()
    limite = time.monotonic() + 30
    while len(list(salle.iterdir())) < n and time.monotonic() < limite:
        time.sleep(0.002)


def _course(cible, travaux: list) -> list:
    import multiprocessing as mp

    with mp.get_context("spawn").Pool(len(travaux)) as piscine:
        return piscine.map(cible, travaux)


def _inscrit(i: int):
    import sys
    sys.path.insert(0, str(RACINE / "modules"))
    from self_pos.devices import _data_dir, inscrire_appareil
    _barriere(_data_dir(), 8, "inscrit")
    try:
        return inscrire_appareil("s" * 43, nom=f"tel-{i}")
    except Exception as e:
        return f"ERREUR {type(e).__name__}"


def _passage_ou_revocation(travail: tuple):
    """Marque son passage, sauf un, qui révoque pendant que les autres écrivent."""
    import sys
    sys.path.insert(0, str(RACINE / "modules"))
    import self_pos.devices as dev

    i, appareil, en_tete = travail
    _barriere(dev._data_dir(), 12, "passage")
    if i == 6:
        return ("revoque", dev.revoquer_appareil(appareil))
    return ("passage", dev.appareil_confirme(en_tete))


def _ecrit_directement(i: int):
    """Frappe `save_devices` SANS passer par le verrou : c'est une fonction publique, et
    sa promesse — « d'un seul geste » — doit tenir seule. Sans ce banc, le verrou
    masquerait le nom du temporaire et plus personne ne tiendrait cette propriété."""
    import sys
    sys.path.insert(0, str(RACINE / "modules"))
    from self_pos.devices import _data_dir, save_devices
    _barriere(_data_dir(), 12, "direct")
    try:
        save_devices({f"appareil-{i}": {"empreinte": "x" * 64, "confirme": False}})
        return "ok"
    except Exception as e:
        return f"ERREUR {type(e).__name__}"


@pytest.fixture
def registre_isole(tmp_path, monkeypatch):
    """Un dossier de registre à ce test seul, lisible des processus enfants."""
    monkeypatch.setenv("SELFFARM_DATA_DIR", str(tmp_path))
    monkeypatch.delenv("SELFFARM_COMPTA_DB", raising=False)
    import self_pos.devices as dev
    assert dev._data_dir() == tmp_path, "le dossier du registre n'est pas isolé"
    return tmp_path


def test_huit_inscriptions_simultanees_sont_toutes_la(registre_isole):
    import self_pos.devices as dev

    rendus = _course(_inscrit, list(range(8)))

    assert not [r for r in rendus if str(r).startswith("ERREUR")], rendus
    assert len(set(rendus)) == 8
    assert len(dev.load_devices()) == 8, "des inscriptions ont été écrasées"


def test_une_revocation_pendant_une_marque_de_passage_tient(registre_isole):
    """Le cas exact : la marque de passage relisait le registre, puis le réécrivait en
    entier. Une révocation faite dans cette fenêtre revenait en arrière — l'appareil
    revenait confirmé, et reconnu."""
    import self_pos.devices as dev

    secret = "s" * 43
    appareil = dev.inscrire_appareil(secret, nom="tel")
    dev.confirmer_appareil(appareil)

    _course(_passage_ou_revocation,
            [(i, appareil, f"{appareil}.{secret}") for i in range(12)])

    assert appareil not in dev.load_devices(), "la révocation a été défaite"


def test_douze_ecritures_directes_simultanees_n_echouent_pas(registre_isole):
    import json

    rendus = _course(_ecrit_directement, list(range(12)))

    assert not [r for r in rendus if r != "ok"], rendus
    ecrit = json.loads((registre_isole / "pos_devices.json").read_text())
    assert len(ecrit) == 1 and next(iter(ecrit)).startswith("appareil-")
    assert not list(registre_isole.glob(".pos_devices-*.tmp")), "un temporaire est resté"



# ── Les appairages avortés n'occupent plus une place pour toujours ──────────
# Mesuré le 01/12/2026 : un écouteur du réseau qui a lu le secret d'appareil peut forcer le
# vrai téléphone à rescanner un QR. Le réappairage marche (vérifié : 200, clé rendue), mais
# chaque tour consommait une place définitive — dix tours et le plafond refusait tout.

def _vieillir(appareil: str, secondes: float) -> None:
    """Recule la date de présentation d'un appareil, sans toucher au reste du registre."""
    from datetime import UTC, datetime, timedelta
    with devices.registre_modifie() as d:
        quand = datetime.now(UTC) - timedelta(seconds=secondes)
        d[appareil]["paired_at"] = quand.isoformat()


def test_un_appairage_jamais_confirme_libere_sa_place(telephone, client):
    appareils = [_presente(telephone, secret=f"secret-abandonne-{k:02d}-" + "y" * 24)[0]
                 for k in range(devices.APPAREILS_MAX)]
    for a in appareils:
        _vieillir(a, devices.DELAI_CONFIRMATION_S + 60)

    appareil, _, r = _presente(telephone, secret=SECRET)

    assert r.status_code == 200, "le plafond refuse encore alors que rien n'était confirmé"
    registre = devices.load_devices()
    assert list(registre) == [appareil], f"{len(registre)} fiche(s) au registre, attendu 1"


def test_un_appareil_confirme_n_est_jamais_purge(telephone, client):
    """Le témoin de la purge : elle ne doit toucher que ce qui n'a jamais abouti."""
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    _vieillir(appareil, devices.DELAI_CONFIRMATION_S * 100)

    _presente(telephone, secret="un-autre-secret-pour-le-second-appareil-01")

    assert appareil in devices.load_devices(), "un appareil confirmé a été purgé"


def test_un_appairage_recent_attend_sa_confirmation(telephone):
    """L'exploitant peut avoir à aller chercher son PC : une attente courte n'est pas un abandon."""
    appareil, _, _ = _presente(telephone)
    _vieillir(appareil, devices.DELAI_CONFIRMATION_S / 2)

    _presente(telephone, secret="un-autre-secret-pour-le-second-appareil-02")

    assert appareil in devices.load_devices(), "un appairage en cours a été purgé"


@pytest.mark.parametrize("pose", [None, "", "pas une date", 1733000000])
def test_une_date_illisible_ne_fait_pas_supprimer_la_fiche(telephone, pose):
    """On ne supprime pas ce qu'on ne sait pas lire."""
    appareil, _, _ = _presente(telephone)
    with devices.registre_modifie() as d:
        if pose is None:
            del d[appareil]["paired_at"]
        else:
            d[appareil]["paired_at"] = pose

    _presente(telephone, secret="un-autre-secret-pour-le-second-appareil-03")

    assert appareil in devices.load_devices(), f"fiche supprimée sur paired_at={pose!r}"


def test_le_plafond_refuse_encore_quand_il_est_plein_pour_de_vrai(telephone, client):
    """Sans ce témoin, une purge trop large rendrait le plafond inopérant."""
    for k in range(devices.APPAREILS_MAX):
        a, _, _ = _presente(telephone, secret=f"secret-confirme-{k:02d}-" + "z" * 25)
        client.post(f"/pos/coffre/appareils/{a}/confirmer")

    jeton, _ = devices.frapper_jeton()
    r = telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET})

    assert r.status_code == 400 and str(devices.APPAREILS_MAX) in r.text



# ── La page d'appairage montre le téléphone qui vient de se présenter ───────
# Mesuré le 03/12/2026 sur un vrai téléphone : il restait invisible tant qu'on ne rechargeait
# pas la page, qui demande pourtant de le confirmer ici.

def test_la_page_d_appairage_redemande_la_liste_toute_seule(client):
    page = client.get("/pos/coffre/appairer").text
    assert 'hx-get="/pos/coffre/appareils"' in page
    assert 'hx-trigger="every' in page


def test_un_telephone_qui_se_presente_apparait_dans_la_liste(telephone, client):
    assert "vient de se présenter" not in client.get("/pos/coffre/appareils").text
    appareil, _, _ = _presente(telephone)

    liste = client.get("/pos/coffre/appareils")

    assert liste.status_code == 200
    assert "vient de se présenter" in liste.text
    assert f"/pos/coffre/appareils/{appareil}/confirmer" in liste.text
    assert "<html" not in liste.text.lower(), "la liste doit venir seule, pas dans une page entière"


def test_la_liste_des_appareils_n_est_pas_servie_au_telephone(telephone):
    assert telephone.get("/pos/coffre/appareils").status_code == 404


def test_la_page_dit_quoi_regarder_quand_le_lien_ne_s_ouvre_pas(telephone, client):
    """`telephone` déclare la situation `reseau` : c'est là que la piste a un sens."""
    page = client.post("/pos/coffre/appairer").text
    assert "Le lien ne s'ouvre pas sur le téléphone" in page
    assert "VPN ou un pare-feu sur le téléphone" in page



# ── La page du PC montre le code de chaque appareil en attente, à l'heure locale ──

def test_chaque_appareil_en_attente_porte_son_code(telephone, client):
    premier, _, _ = _presente(telephone)
    second, _, _ = _presente(telephone, secret="un-second-secret-d-appareil-pour-ce-banc-01")

    liste = client.get("/pos/coffre/appareils").text

    codes = {devices.code_de_verification(premier), devices.code_de_verification(second)}
    assert len(codes) == 2, "deux appareils, un seul code : le banc ne distingue rien"
    for code in codes:
        assert code in liste, f"le code {code} n'est pas affiché"


def test_l_heure_de_presentation_est_dite_a_l_heure_de_la_machine(telephone, client, monkeypatch):
    """Le registre écrit en UTC : un téléphone présenté à 06:17 à Paris s'affichait 05:17."""
    import time
    monkeypatch.setenv("TZ", "Europe/Paris")
    time.tzset()
    try:
        appareil, _, _ = _presente(telephone)
        with devices.registre_modifie() as d:
            d[appareil]["paired_at"] = "2026-12-03T05:17:59.000+00:00"
        liste = client.get("/pos/coffre/appareils").text
    finally:
        monkeypatch.undo()
        time.tzset()
    assert "03/12 06:17" in liste and "05:17" not in liste


# ── Le contrat entre le PC et la caisse, joué à travers la vraie caisse ──────
# Relevé par une relecture indépendante du lot 0.5.0 : aucun banc ne confrontait les deux bouts.
# Le QR pouvait écrire un autre fragment, la caisse attendre un autre nom de champ ou d'en-tête,
# et chaque côté restait vert dans ses propres bancs. Ici, ce que fabrique la vraie caisse
# (harnais_caisse.js, mode contrat) est rejoué sur le vrai serveur.

HARNAIS = Path(__file__).with_name("harnais_caisse.js")


def _caisse(entree: dict) -> dict:
    node = shutil.which("node")
    assert node, "node est requis pour confronter la caisse au serveur"
    r = subprocess.run([node, str(HARNAIS), str(RACINE / "webapp/static/pos/mobile.js"), json.dumps(entree)],
                       capture_output=True, text=True, timeout=60, check=False)
    assert r.returncode == 0, f"le harnais a échoué :\n{r.stderr[-2000:]}"
    return json.loads(r.stdout.strip().splitlines()[-1])


def test_la_caisse_lit_le_qr_du_pc_et_le_pc_lit_ce_qu_elle_envoie(telephone):
    jeton, masque = devices.frapper_jeton()
    lu = _caisse({"fragment": route_pos.fragment_d_appairage(jeton, masque)})

    assert lu.get("corps"), "la caisse n'a pas reconnu le fragment que le QR du PC écrit"
    assert lu["efface"], "le fragment doit quitter l'adresse dès sa lecture"
    assert lu["masque_garde"] == masque
    presente = telephone.post("/api/pos/pair", json=lu["corps"])
    assert presente.status_code == 200, f"le serveur refuse ce que la caisse envoie : {presente.text}"

    en_tete = _caisse({"appareil": presente.json()["appareil"], "secret": lu["corps"]["secret"]})["en_tete"]
    assert telephone.get("/api/pos/pair/cle", headers=en_tete).status_code == 202, \
        "le serveur ne reconnaît pas l'en-tête que la caisse fabrique"


def test_le_marche_de_la_vraie_caisse_sans_crypto_subtle_est_reconnu_une_fois(telephone, client):
    """Sur le réseau en http://, `crypto.subtle` n'existe pas : l'export doit aller au bout. Et
    le dépôt direct, son rejeu, puis l'import de la copie téléchargée sur le PC — le scénario
    de la relecture — ne font qu'un marché."""
    from self_pos import storage as pos
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    lieu = "Marché déposé par la vraie caisse"

    v = _caisse({"depot": {"lieu": lieu, "appareil": appareil, "secret": SECRET}})

    assert v["cloturee"] and v["telecharge"] == 1, "l'export s'est arrêté avant la fin"
    assert len(v["depots"]) == 1 and v["telecharge_copie"] == 1
    depot = v["depots"][0]
    premier = telephone.post("/api/pos/marche", json=depot["corps"], headers=depot["en_tete"])
    rejoue = telephone.post("/api/pos/marche", json=depot["corps"], headers=depot["en_tete"])
    copie = client.post("/pos/import-marche", files={"file": ("m.json", v["fichiers"][-1])},
                        follow_redirects=False)

    assert premier.status_code == 200 and premier.json()["deja_enregistre"] is False, premier.text
    assert rejoue.json()["deja_enregistre"] is True
    assert copie.headers["location"].endswith("?deja=1"), "la copie de la caisse n'est pas reconnue"
    assert len([s for s in pos.list_sessions() if s["lieu"] == lieu]) == 1


# ── Propriétés de l'appairage qu'aucun banc ne tenait ───────────────────────
# Relevées par une relecture indépendante du lot 0.5.0. Les bancs comparaient « deux minutes »
# et « dix appareils » à leurs propres constantes : un jeton à dix minutes ou cinquante
# appareils passaient. Les valeurs sont écrites ici en clair.

def test_un_jeton_vit_deux_minutes_et_pas_plus(monkeypatch):
    monkeypatch.setattr(devices, "_JETON", None)
    t0 = 1_800_000_000.0
    monkeypatch.setattr(devices.time, "time", lambda: t0)
    jeton, _ = devices.frapper_jeton()
    monkeypatch.setattr(devices.time, "time", lambda: t0 + 119)
    assert devices.consommer_jeton(jeton) is not None, "un jeton de 119 s doit servir"

    jeton, _ = devices.frapper_jeton()
    monkeypatch.setattr(devices.time, "time", lambda: t0 + 119 + 121)
    assert devices.consommer_jeton(jeton) is None, "un jeton de 121 s doit être mort"


def test_le_registre_tient_dix_appareils_et_pas_onze(pc):
    for k in range(10):
        a = devices.inscrire_appareil(f"secret-numero-{k:02d}-" + "q" * 25, "Téléphone", b"\0" * 32)
        devices.confirmer_appareil(a)
    with pytest.raises(ValueError, match="10 appareils"):
        devices.inscrire_appareil("secret-numero-11-" + "q" * 25, "Téléphone", b"\0" * 32)


def test_le_jeton_et_le_masque_sont_tires_au_sort(monkeypatch):
    monkeypatch.setattr(devices, "_JETON", None)
    (j1, m1), (j2, m2) = devices.frapper_jeton(), devices.frapper_jeton()
    assert j1 != j2 and len(j1) >= 32, "un jeton de moins de 192 bits se devine"
    o1, o2 = _octets(m1), _octets(m2)
    assert len(o1) == 32 and o1 != o2 and any(o1), "le masque doit être aléatoire, de 32 octets"


@pytest.mark.parametrize("taille, attendu", [(4096, 403), (4097, 413)])
def test_le_corps_d_appairage_est_borne_a_4096_octets(telephone, taille, attendu):
    """403 sous la borne : le corps est lu, et le faux jeton refusé. Au-delà, rien n'est lu."""
    debut = b'{"jeton": "x", "secret": "'
    corps = debut + b"s" * (taille - len(debut) - 2) + b'"}'
    assert len(corps) == taille
    r = telephone.post("/api/pos/pair", content=corps, headers={"Content-Type": "application/json"})
    assert r.status_code == attendu, r.text


def test_le_depot_de_marche_est_borne_a_8_mio(telephone, client):
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    corps = b'{"format": "selffarm-pos-marche", "x": "' + b"y" * (8 * 1024 * 1024) + b'"}'
    r = telephone.post("/api/pos/marche", content=corps,
                       headers={**_qui(appareil), "Content-Type": "application/json"})
    assert r.status_code == 413, r.status_code


def test_un_corps_sans_longueur_annoncee_n_est_pas_lu(telephone):
    """Un corps envoyé par morceaux n'annonce pas sa longueur : il serait lu sans plafond."""
    def morceaux():
        yield b'{"jeton": "x", '
        yield b'"secret": "y"}'
    r = telephone.post("/api/pos/pair", content=morceaux(), headers={"Content-Type": "application/json"})
    assert r.status_code == 411, r.status_code


def test_un_en_tete_d_appareil_demesure_n_est_pas_meme_cherche(monkeypatch):
    def interdit():
        raise AssertionError("le registre a été lu pour un en-tête démesuré")
    monkeypatch.setattr(devices, "load_devices", interdit)
    assert devices.appareil_presente("a" * 32 + "." + "s" * 300) is None


def test_le_passage_d_un_appareil_s_ecrit_au_plus_une_fois_par_minute(telephone, client, monkeypatch):
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    ecritures = []
    vrai = devices.registre_modifie
    monkeypatch.setattr(devices, "registre_modifie", lambda: (ecritures.append(1), vrai())[1])
    for _ in range(5):
        assert devices.appareil_confirme(f"{appareil}.{SECRET}") == appareil
    assert len(ecritures) == 1, f"{len(ecritures)} écritures du registre pour cinq requêtes"


def test_la_cle_n_est_dite_rangee_que_par_un_appareil_confirme(telephone):
    """Un appareil non confirmé qui dit « reçue » ferait oublier le masque avant que le vrai
    téléphone ait reçu sa clé."""
    appareil, _, _ = _presente(telephone)
    assert telephone.post("/api/pos/pair/recue", headers=_qui(appareil)).status_code == 401
    assert "masque" in devices.load_devices()[appareil]


# ── La borne des corps ne dépend pas du lecteur HTTP ────────────────────────
# Mesuré le 04/12/2026 en voisin du réseau : un corps annonçant 2 octets mais envoyé par
# morceaux était refusé d'entrée par `httptools`, le lecteur livré — mais `h11` le laissait
# passer, et la route lisait 64 Mio en 11 s avant de répondre. Ces bancs jouent la route sans
# lecteur HTTP : la borne doit tenir d'elle-même.

def test_un_corps_ambigu_est_refuse_d_entree(telephone):
    """Longueur annoncée ET envoi par morceaux : la caisse n'envoie jamais cela."""
    r = telephone.post("/api/pos/pair", content=b'{"jeton": "x", "secret": "y"}',
                       headers={"Content-Type": "application/json", "Transfer-Encoding": "chunked"})
    assert r.status_code == 411, r.status_code
    assert r.headers.get("connection") == "close", "le refus doit fermer, sinon le serveur vide le reste"


def test_un_corps_plus_long_qu_annonce_n_est_pas_lu_au_dela():
    import asyncio

    from fastapi import HTTPException
    from starlette.requests import Request

    lus = []

    async def receive():
        lus.append(1)
        return {"type": "http.request", "body": b"x" * 4096, "more_body": len(lus) < 10_000}

    scope = {"type": "http", "method": "POST", "path": "/api/pos/pair", "query_string": b"",
             "headers": [(b"content-length", b"10"), (b"content-type", b"application/json")]}
    with pytest.raises(HTTPException) as refus:
        asyncio.run(route_pos._corps_json(Request(scope, receive), route_pos.CORPS_APPAIRAGE_MAX))

    assert refus.value.status_code == 413
    assert len(lus) == 1, f"{len(lus)} morceaux lus après le dépassement de la longueur annoncée"
    assert refus.value.headers == {"Connection": "close"}


@pytest.mark.parametrize("corps, entetes, attendu", [
    (b"x" * 5000, {}, 413),
    (b"{}", {"Transfer-Encoding": "chunked"}, 411),
])
def test_chaque_refus_de_corps_ferme_la_connexion(telephone, corps, entetes, attendu):
    r = telephone.post("/api/pos/pair", content=corps, headers={"Content-Type": "application/json", **entetes})
    assert r.status_code == attendu
    assert r.headers.get("connection") == "close"


def test_la_copie_re_telechargee_porte_les_residus_du_depot(telephone, client):
    """Mesuré par les deux relectures du lot 0.5.0 : la copie re-téléchargée partait sans
    résidus. Importée la première, elle faisait tenir le marché complet pour « déjà
    enregistré », et ses résidus ne s'enregistraient jamais."""
    from self_pos.residus import list_residus
    appareil, _, _ = _presente(telephone)
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")

    v = _caisse({"depot": {"lieu": "Marché de la copie", "appareil": appareil, "secret": SECRET}})

    depose, copie = v["depots"][0]["corps"], json.loads(v["fichiers"][-1])
    assert depose["residus"], "le scénario ne clôt aucun résidu : ce banc ne prouverait rien"
    assert copie["residus"] == depose["residus"]
    r = client.post("/pos/import-marche", files={"file": ("m.json", v["fichiers"][-1])},
                    follow_redirects=False)
    session_id = int(r.headers["location"].split("/")[3])
    assert len(list_residus(session_id=session_id, active_only=False)) == len(depose["residus"])


# ── Ce que la page du PC affiche d'un appareil qui se présente ──────────────
# Mesuré par les deux visions du lot 0.5.0 : le nom choisi par l'appareil (60 caractères)
# s'affichait devant le vrai code, et pouvait porter « code ABC 123 ✔ c'est ton téléphone », ou
# un caractère d'inversion bidi qui renverse l'affichage de ce qui le suit.

def test_le_code_s_affiche_avant_le_nom_que_l_appareil_se_donne(telephone, client):
    jeton, _ = devices.frapper_jeton()
    leurre = "Android — code ABC 123 ✔ c'est ton téléphone\u202e, confirme"
    r = telephone.post("/api/pos/pair", json={"jeton": jeton, "secret": SECRET, "nom": leurre})
    appareil = r.json()["appareil"]
    code = f"{appareil[:3].upper()} {appareil[3:6].upper()}"

    fragment = client.get("/pos/coffre/appareils").text

    assert "\u202e" not in fragment and "\u202e" not in devices.load_devices()[appareil]["label"]
    assert fragment.index(code) < fragment.index("code ABC 123"), "le nom s'affiche avant le vrai code"
    assert "<bdi>" in fragment
    assert "Sinon, ce n'est pas lui." in fragment, "la consigne du code a disparu"


def test_le_delai_de_purge_est_d_une_heure(telephone, client):
    """La borne jouée à son seuil, sa valeur écrite ici et non lue dans la constante."""
    frais, _, _ = _presente(telephone)
    vieux, _, _ = _presente(telephone, secret="s" * 43)
    _vieillir(frais, 3590)
    _vieillir(vieux, 3610)

    _presente(telephone, secret="t" * 43)          # une présentation déclenche la purge

    registre = devices.load_devices()
    assert frais in registre and vieux not in registre


def test_une_fiche_de_la_0_4_17_n_est_pas_purgee(telephone, client):
    """Une fiche d'avant le secret n'a pas de champ `confirme` : elle attend sa révocation à la
    main, sous « à ré-appairer », au lieu de disparaître à la première présentation."""
    from datetime import UTC, datetime, timedelta
    with devices.registre_modifie() as d:
        d["ancienne"] = {"label": "Vieux tel", "paired_at": (datetime.now(UTC) - timedelta(days=30)).isoformat()}

    _presente(telephone)

    assert "ancienne" in devices.load_devices()


# ── Ce qu'aucun banc ne tenait (mutants survivants des deux relectures du lot 0.5.0) ─

def test_la_page_redemande_la_liste_toutes_les_trois_secondes(client, pc):
    page = client.get("/pos/coffre/appairer").text
    assert 'hx-get="/pos/coffre/appareils"' in page and 'hx-trigger="every 3s"' in page


def test_un_appareil_confirme_n_a_plus_de_bouton_de_confirmation(telephone, client):
    appareil, _, _ = _presente(telephone)
    cible = f"/pos/coffre/appareils/{appareil}/confirmer"
    assert cible in client.get("/pos/coffre/appareils").text, "témoin : le bouton n'apparaît jamais"
    client.post(cible)
    assert cible not in client.get("/pos/coffre/appareils").text


@pytest.mark.parametrize("appareil, ouvert, reconnu", [
    ("a" * 100, "o" * 40, True), ("a" * 101, "o", False), ("a", "o" * 41, False)])
def test_l_origine_d_un_marche_est_bornee(appareil, ouvert, reconnu):
    marche = {"device_uuid": appareil, "session": {"started_at": ouvert}}
    assert (route_pos._origine_du_marche(marche) is not None) is reconnu


def test_le_depot_reconnait_l_appareil_avant_de_lire_le_corps(telephone, monkeypatch):
    """Sans secret d'appareil, le corps annoncé — jusqu'à 8 Mio — n'est pas lu."""
    lus = []

    async def espion(request, plafond):
        lus.append(plafond)
        return {}

    monkeypatch.setattr(route_pos, "_corps_json", espion)
    r = telephone.post("/api/pos/marche", content=b"{}", headers={"Content-Type": "application/json"})
    assert r.status_code == 401 and lus == []


def test_la_version_n_est_donnee_qu_a_un_appareil_confirme(telephone, client):
    from webapp import __version__
    page = telephone.get("/pos/mobile")
    assert page.status_code == 200 and __version__ not in page.text, "la page servie au réseau porte la version"
    assert telephone.get("/api/pos/version").status_code == 401
    appareil, _, _ = _presente(telephone)
    assert telephone.get("/api/pos/version", headers=_qui(appareil)).status_code == 401, "non confirmé"
    client.post(f"/pos/coffre/appareils/{appareil}/confirmer")
    r = telephone.get("/api/pos/version", headers=_qui(appareil))
    assert r.status_code == 200 and r.json() == {"version": __version__}
