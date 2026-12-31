"""DDL Bridge FR : indexeur Newznab et addon Stremio pour sources DDL."""

import os

__version__ = "0.10.0"
# Commit de l'image, fourni à la construction.
__revision__ = os.environ.get("DDL_BRIDGE_REVISION") or "inconnue"
