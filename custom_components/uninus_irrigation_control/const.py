"""Constants for the UNiNUS Irrigation Control integration."""

DOMAIN = "uninus_irrigation_control"

# Static path the card is served from, and the URL registered as a Lovelace
# module resource. Kept in sync with the version in manifest.json.
CARD_VERSION = "0.1.0"
CARD_PATH = "/uninus-irrigation-control/card.js"
CARD_URL = f"{CARD_PATH}?v={CARD_VERSION}"
