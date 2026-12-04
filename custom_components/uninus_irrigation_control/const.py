"""Constants for the UNiNUS Irrigation Control integration."""

DOMAIN = "uninus_irrigation_control"

# Static path the card is served from, and the URL registered as a Lovelace
# module resource. Kept in sync with the version in manifest.json.
CARD_VERSION = "0.3.11"
CARD_PATH = "/uninus-irrigation-control/card.js"
CARD_URL = f"{CARD_PATH}?v={CARD_VERSION}"

# Persistence: one small JSON document per field.
STORE_VERSION = 1

# Safety-wait limits (seconds). A failed valve/motor confirmation aborts the
# cycle and logs a warning rather than forcing a second command blindly.
VALVE_WAIT_TIMEOUT = 30
MOTOR_WAIT_TIMEOUT = 30
MOTOR_OFF_TIMEOUT = 10
VALVE_OFF_TIMEOUT = 10
