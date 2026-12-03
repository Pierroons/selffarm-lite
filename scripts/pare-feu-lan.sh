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

if ! command -v ufw >/dev/null 2>&1; then
  echo "⚠  Pas de pare-feu UFW sur ce PC : le port $PORT est ouvert à tout ce qui joint ce PC."
  echo "   Pour le réserver à ton réseau : sudo apt install ufw && $REGLE && sudo ufw enable"
elif ETAT=$(sudo -n ufw status 2>/dev/null); then
  if [[ "$ETAT" != *"Status: active"* ]]; then
    echo "⚠  UFW installé mais pas actif : le port $PORT est ouvert à tout ce qui joint ce PC."
    echo "   $REGLE && sudo ufw enable"
  elif grep -qE "^$PORT(/tcp)?[[:space:]]" <<< "$ETAT"; then
    echo "✓  UFW actif, et une règle porte sur le port $PORT."
  else
    echo "⚠  UFW est actif et aucune règle n'ouvre le port $PORT : le téléphone ne joindra pas sa caisse."
    echo "   $REGLE"
  fi
elif grep -qs '^ENABLED=yes' "$UFW_CONF"; then
  echo "⚠  UFW est actif, mais ses règles ne se lisent qu'avec sudo."
  echo "   S'il n'ouvre pas le port $PORT à ton réseau, le téléphone ne joindra pas sa caisse."
  echo "   Pour vérifier : sudo ufw status — et si la règle manque : $REGLE"
else
  echo "⚠  UFW installé mais pas actif : le port $PORT est ouvert à tout ce qui joint ce PC."
  echo "   $REGLE && sudo ufw enable"
fi
exit 0
