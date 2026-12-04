"""Les bancs ne lisent aucune variable `SELFFARM_` du shell qui les lance.

Mesuré par les deux relectures du lot 0.5.0 : la suite lancée dans un shell où
`SELFFARM_COMPTA_DB` était exportée — ce que posent l'image Docker et la ligne de cron des
sauvegardes — écrivait dans la base qu'elle nomme, 29 écritures dont 9 verrouillées. Ce fichier,
à la racine, est chargé avant tout autre et avant tout import de l'application : chaque banc
part d'un environnement sans réglage hérité, et pose ce dont il a besoin."""

import os

for _nom in [n for n in os.environ if n.startswith("SELFFARM_")]:
    del os.environ[_nom]
