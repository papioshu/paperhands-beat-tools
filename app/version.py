"""Single source of truth for the app version (compared against GitHub releases)."""

__version__ = "1.3.0"

# Shared SOUNDANCE update manifest (also read by the SOUNDANCE launcher). Hosting it
# elsewhere (e.g. the BOMBSQUAD site) means changing only this URL.
UPDATE_MANIFEST = "https://github.com/papioshu/SOUNDANCE/releases/latest/download/updates.json"
