"""Point d'entrée : `python -m aiguilleur <commande>` (ou le lanceur `./aiguilleur`)."""

import sys

from .cli import principal

sys.exit(principal())
