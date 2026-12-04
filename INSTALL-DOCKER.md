# SelfFarm-Lite — Installation Docker (paysan lambda friendly)

> Tu n'as **rien à coder**. Juste 3 commandes copiées-collées et tu as ta compta agri local-first qui tourne.

---

## TL;DR (pour les pressés)

```bash
mkdir selffarm && cd selffarm
curl -O https://raw.githubusercontent.com/Pierroons/selffarm-lite/main/docker-compose.yml
docker compose up -d
```

→ Ouvre [http://localhost:8001](http://localhost:8001).
Tes données vivent dans le volume `selffarm-data` (sauvegardable, déplaçable, AGPL).

---

## 1. Installer Docker (une seule fois)

### Linux (Debian / Ubuntu / Mint)
```bash
curl -fsSL https://get.docker.com | sh
sudo usermod -aG docker $USER
newgrp docker
```
Reconnecte-toi pour que le groupe prenne effet.

### macOS / Windows
Télécharge **Docker Desktop** : https://www.docker.com/products/docker-desktop/
(Windows → active WSL2 quand il te le demande, c'est gratuit, c'est l'OS Linux dans Windows).

### Vérifier
```bash
docker run --rm hello-world
```
Si ça affiche "Hello from Docker!" → c'est bon.

---

## 2. Lancer SelfFarm-Lite

Dans n'importe quel dossier vide :

```bash
mkdir selffarm && cd selffarm
curl -O https://raw.githubusercontent.com/Pierroons/selffarm-lite/main/docker-compose.yml
docker compose up -d
```

Au bout de ~30 secondes (le temps de télécharger l'image, ~250 Mo), l'app est prête sur :

**http://localhost:8001**

### Ce qui est dispo dès le boot
- Hub compta avec écritures de démo
- Générateur de factures PDF
- Module DNJA prévisionnel
- Catalogue des aides JA
- Cartographie parcelles IGN multi-commune
- Export FEC DGFIP

---

## 3. Mises à jour

### Manuelle (recommandée pour rester maître du timing)
```bash
cd selffarm
docker compose pull
docker compose up -d
```

### Automatique (set-and-forget — Watchtower toutes les 6 h)
```bash
docker compose --profile auto-update up -d
```
Pour désactiver :
```bash
docker compose --profile auto-update down watchtower
```

### Comment SelfFarm versionne ses images

| Tag | Quand pull |
|-----|-----------|
| `latest` | Dernière version stable (branche `main`) |
| `dev` | Branche `develop` — tester avant la prod |
| `v0.4.0` | Version exacte figée — reproductibilité totale |
| `0.4` | Dernière patch de la minor 0.4 |

Pour épingler une version stricte, modifie `docker-compose.yml` :
```yaml
image: ghcr.io/pierroons/selffarm-lite:v0.4.0
```

---

## 4. Sauvegardes

**Toutes tes données sont dans le volume `selffarm-data`** (compta SQLite, factures émises, parcelles cartographiées, cache des aides, et `session.key`, la clé qui signe tes sessions, tirée au premier démarrage).

### Backup
```bash
docker run --rm \
  -v selffarm-data:/data \
  -v $(pwd):/backup \
  busybox tar czvf /backup/selffarm-backup-$(date +%F).tar.gz -C / data
```

### Restore
```bash
docker compose down
docker run --rm \
  -v selffarm-data:/data \
  -v $(pwd):/backup \
  busybox tar xzvf /backup/selffarm-backup-2026-04-24.tar.gz -C /
docker compose up -d
```

### Migration vers un autre PC
1. Backup sur l'ancien (cf. ci-dessus).
2. Copie le `.tar.gz` sur le nouveau.
3. Installe Docker + docker-compose.yml sur le nouveau.
4. Restore (cf. ci-dessus).
5. C'est tout.

---

## 5. Diagnostic

### Voir les logs en direct
```bash
docker compose logs -f selffarm
```

### Vérifier que ça tourne
```bash
docker compose ps
curl http://localhost:8001/healthz
```
Attendu : `{"status":"ok","version":"0.x.x","env":"prod"}`

### Redémarrer
```bash
docker compose restart selffarm
```

### Tout arrêter (sans perdre les données)
```bash
docker compose down
```

### Tout supprimer (⚠ y compris les données)
```bash
docker compose down -v
```

---

## 6. Aller plus loin

### Le téléphone et le réseau local : pas sous Docker
Sous Docker, SelfFarm ne répond qu'au PC qui le fait tourner, par `http://localhost:8001`. **Ne change pas la
ligne `ports` de `docker-compose.yml`.**

Pourquoi : SelfFarm n'a pas de mot de passe, et reconnaît « ton PC » à la connexion elle-même. Dans un
conteneur, cette connexion arrive toujours de Docker, jamais de ton navigateur : SelfFarm ne peut donc pas
distinguer ton PC d'un autre appareil. Il se fie à la publication du port sur `127.0.0.1`. Si tu publies le
port sur `0.0.0.0`, un appareil du réseau qui se présente sous le nom `localhost` a tous tes droits.

Pour la caisse sur téléphone, installe SelfFarm sans Docker (`install.sh`) et lance `serve-lan.sh` : ton PC
garde tout, le téléphone ne reçoit que sa caisse.

> ⚠️ **Le réseau sur lequel tu l'ouvres doit être à toi.** Le réseau ne reçoit que la caisse du téléphone,
> mais SelfFarm n'a pas de mot de passe et le réseau local n'est pas chiffré : sur un wifi partagé —
> marché, coopérative, gîte, café —, qui l'écoute peut se faire passer pour ton téléphone, et lire les
> ventes qu'il dépose, montants et noms de clients compris. Au marché,
> passe par le partage 4G de ton téléphone ou le hotspot de ton PC.

> ⚠️ **Sous Docker, ne compte pas sur le pare-feu (ufw) pour refermer un port** : Docker écrit ses règles
> de redirection avant celles d'ufw, et un port publié reste joignable malgré un `ufw deny`. La seule
> chose qui ferme ici est la publication sur `127.0.0.1`.

### Fournir ta propre clé de session
Sans rien configurer, SelfFarm tire sa clé au premier démarrage et la garde dans le volume. Pour la fournir toi-même, ajoute sous `environment:` :
```yaml
      SELFFARM_SESSION_SECRET: "<le résultat de : openssl rand -hex 32>"
```

### Reverse proxy HTTPS (Caddy / nginx)
Cf. `docs/deploy-reverse-proxy.md` (à venir).

### Lancer la CLI (export FEC, calcul DNJA, etc.)
```bash
docker compose exec selffarm python -m self_dnja.cli --help
docker compose exec selffarm python -m self_aid.cli list-aides
```

---

## Questions fréquentes

**Q : Docker, c'est lourd ?**
R : ~250 Mo l'image + 80 Mo de RAM en idle. Tourne nickel sur un PC fixe, un mini-PC, un Raspberry Pi 4 (l'image est multi-arch amd64+arm64).

**Q : Mes données partent dans le cloud ?**
R : **Non.** Tout est local dans `selffarm-data`. Aucune télémétrie, aucune connexion sortante hors mises à jour Docker que tu déclenches.

**Q : Je peux passer à une autre version puis revenir en arrière ?**
R : Oui, change le tag dans `docker-compose.yml` (`v0.3.0` → `v0.4.0` ou inverse) puis `docker compose up -d`. Le volume reste compatible.

**Q : Et si le format compta change ?**
R : Les migrations SQLite tournent au boot. Pour les ruptures majeures (rares), une note est ajoutée dans le `CHANGELOG.md` avec la marche à suivre.

**Q : C'est vraiment AGPL ?**
R : Oui. Code source : https://github.com/Pierroons/selffarm-lite — tu peux fork, modifier, redistribuer (sous AGPL, contrib bienvenues).

---

## Support

- Bugs / questions : https://github.com/Pierroons/selffarm-lite/issues
- Site projet : https://selffarm.my-self.fr
- Écosystème global : https://my-self.fr
