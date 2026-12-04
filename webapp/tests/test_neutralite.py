"""Les textes que lit l'utilisateur ne recommandent aucune marque.

Trois en citaient une — un VPN dans la page du marché, un stockage en ligne dans la page des
sauvegardes et dans la feuille de route. Un outil libre ne pousse pas vers un service tiers,
et la recommandation vieillit avec le service. Ce banc balaie les gabarits, les scripts servis
au navigateur et les deux guides de l'utilisateur."""

from __future__ import annotations

import re
from pathlib import Path

import pytest

RACINE = Path(__file__).resolve().parents[2]
TEXTES_LUS = sorted({
    *(RACINE / "webapp" / "templates").rglob("*.html"),
    # Les gabarits `.j2` (le PDF de la facture) : relevé par une relecture du lot 0.5.0.
    *(RACINE / "webapp" / "templates").rglob("*.j2"),
    *(RACINE / "webapp" / "static" / "pos").glob("*.js"),
    *(RACINE / "webapp" / "static" / "js").glob("*.js"),
    RACINE / "README.md",
    RACINE / "INSTALL-DOCKER.md",
})
MARQUES = re.compile(r"\b(proton\w*|nordvpn|expressvpn|mullvad|surfshark|cyberghost|dropbox|google drive|"
                     r"icloud|onedrive|mega\.nz|pcloud|rethink\w*|netguard|adguard)\b",
                     re.IGNORECASE)


@pytest.mark.parametrize("fichier", TEXTES_LUS, ids=lambda p: str(p.relative_to(RACINE)))
def test_aucune_marque_dans_un_texte_lu(fichier):
    trouvees = sorted({m.group(0) for m in MARQUES.finditer(fichier.read_text(encoding="utf-8"))})
    assert not trouvees, f"{fichier.relative_to(RACINE)} cite : {', '.join(trouvees)}"


def test_le_balayage_couvre_les_pages_qui_en_citaient():
    """Sans ce témoin, une liste de fichiers vide rendrait tout vert."""
    noms = {p.name for p in TEXTES_LUS}
    assert {"mode_marche.html", "index.html", "roadmap.html", "mobile.js", "README.md", "facture.html.j2"} <= noms
    assert len(TEXTES_LUS) > 20
