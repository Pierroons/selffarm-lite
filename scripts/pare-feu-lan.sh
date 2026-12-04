#!/usr/bin/env bash
#
# pare-feu-lan.sh — ce que le pare-feu de ce PC laisse passer vers SelfFarm.
# Usage : scripts/pare-feu-lan.sh <port> <réseau local, notation CIDR>
#
# Appelé par serve-lan.sh avant d'ouvrir le port. Il renseigne et n'échoue jamais.
#
# Sans droits, les règles d'ufw sont illisibles : /etc/ufw/user.rules est réservé à root.
# Un `sudo -n` qui échoue n'est donc pas une réponse, et ce script ne conclut pas
# « inactif » de ce qu'il n'a pas pu lire — il le faisait, et annonçait un pare-feu inactif
# alors qu'il était actif et bloquait le téléphone. Ce qui se lit sans droits, c'est
# ufw.conf, qui dit si le pare-feu démarre activé.

PORT="${1:?port attendu}"
RESEAU="${2:?réseau attendu}"
UFW_CONF="${SELFFARM_UFW_CONF:-/etc/ufw/ufw.conf}"
REGLE="sudo ufw allow from $RESEAU to any port $PORT proto tcp"

# ufw vit dans /usr/sbin, absent du PATH d'un utilisateur Debian (/etc/profile) : chercher
# seulement dans le PATH faisait dire « pas de pare-feu » à un compte ordinaire, pendant que
# ufw bloquait le téléphone (mesuré par une relecture du lot 0.5.0).
UFW=$(command -v ufw || true)
IFS=: read -r -a CHEMINS <<< "${SELFFARM_UFW_CHEMINS:-/usr/sbin:/sbin}"
for d in "${CHEMINS[@]}"; do
  if [ -z "$UFW" ] && [ -x "$d/ufw" ]; then UFW="$d/ufw"; fi
done

# La première règle qui porte sur ce port depuis ce réseau, dans l'ordre où ufw les applique :
# « ouvre », « ferme:<la règle> » ou « aucune ». Lire le seul port donnait « ✓ » sur une règle
# DENY, sur une source étrangère ou sur une règle IPv6, et manquait une plage de ports.
premiere_regle() {
  python3 -c '
import ipaddress, re, sys
port, reseau = int(sys.argv[1]), ipaddress.ip_network(sys.argv[2], strict=False)
table = False
for ligne in sys.stdin.read().splitlines():
    if ligne.startswith("--"):
        table = True
        continue
    cols = re.split(r"\s{2,}", ligne.strip())
    if not table or len(cols) < 3:          # une règle IPv6 porte « (v6) » : rien ne lui correspond
        continue
    vers, action, depuis = cols[0], cols[1].upper().split(), cols[2]
    if not action or action[0] not in ("ALLOW", "LIMIT", "DENY", "REJECT") or "OUT" in action:
        continue
    m = re.fullmatch(r"(\d+)(?::(\d+))?(?:/(tcp|udp))?", vers.split()[-1])
    couvre = vers == "Anywhere" or bool(m and int(m.group(1)) <= port <= int(m.group(2) or m.group(1))
                                        and m.group(3) in (None, "tcp"))
    try:
        source = depuis == "Anywhere" or reseau.subnet_of(ipaddress.ip_network(depuis.split()[0], strict=False))
    except (ValueError, TypeError):
        source = False
    if couvre and source:
        print("ouvre" if action[0] in ("ALLOW", "LIMIT") else "ferme:" + ligne.strip())
        break
else:
    print("aucune")
' "$PORT" "$RESEAU"
}

if [ -z "$UFW" ]; then
  echo "⚠  Pas de pare-feu UFW sur ce PC : le port $PORT est ouvert à tout ce qui joint ce PC."
  echo "   Pour le réserver à ton réseau : sudo apt install ufw && $REGLE && sudo ufw enable"
elif ETAT=$(sudo -n "$UFW" status 2>/dev/null); then
  if [[ "$ETAT" != *"Status: active"* ]]; then
    echo "⚠  UFW installé mais pas actif : le port $PORT est ouvert à tout ce qui joint ce PC."
    echo "   $REGLE && sudo ufw enable"
  else
    VERDICT=$(premiere_regle <<< "$ETAT")
    case "$VERDICT" in
      ouvre)
        echo "✓  UFW actif, et la première règle qui porte sur le port $PORT depuis $RESEAU l'ouvre." ;;
      ferme:*)
        echo "⚠  UFW actif, et une règle FERME le port $PORT à ton réseau : ${VERDICT#ferme:}"
        echo "   Le téléphone ne joindra pas sa caisse. ufw applique la première règle qui correspond :"
        echo "   sudo ufw insert 1 allow from $RESEAU to any port $PORT proto tcp" ;;
      *)
        echo "⚠  UFW est actif et aucune règle n'ouvre le port $PORT à $RESEAU : le téléphone ne joindra pas sa caisse."
        echo "   $REGLE" ;;
    esac
  fi
elif [ ! -r "$UFW_CONF" ]; then
  echo "⚠  UFW est installé, mais ni ses règles ni $UFW_CONF ne se lisent sans sudo : je ne sais pas s'il est actif."
  echo "   Pour vérifier : sudo ufw status — et si la règle manque : $REGLE"
elif grep -qsiE '^[[:space:]]*ENABLED[[:space:]]*=[[:space:]]*"?yes"?[[:space:]]*$' "$UFW_CONF"; then
  echo "⚠  UFW est actif, mais ses règles ne se lisent qu'avec sudo."
  echo "   S'il n'ouvre pas le port $PORT à ton réseau, le téléphone ne joindra pas sa caisse."
  echo "   Pour vérifier : sudo ufw status — et si la règle manque : $REGLE"
else
  echo "⚠  UFW installé mais pas actif : le port $PORT est ouvert à tout ce qui joint ce PC."
  echo "   $REGLE && sudo ufw enable"
fi
exit 0
