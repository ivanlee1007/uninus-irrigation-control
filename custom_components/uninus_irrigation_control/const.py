"""Constants for the UNiNUS Irrigation Control integration."""

DOMAIN = "uninus_irrigation_control"

# Static prefix the card is served from, and the URL registered as a Lovelace
# module resource. Kept in sync with the version in manifest.json.
CARD_VERSION = "0.7.4"
CARD_PREFIX = "/uninus-irrigation-control"
CARD_PATH = f"{CARD_PREFIX}/card.js"
CARD_URL = f"{CARD_PATH}?v={CARD_VERSION}"

# Persistence: one small JSON document per field.
STORE_VERSION = 1

# Safety-wait limits (seconds). A failed valve/motor confirmation aborts the
# cycle and logs a warning rather than forcing a second command blindly.
VALVE_WAIT_TIMEOUT = 30
MOTOR_WAIT_TIMEOUT = 30
MOTOR_OFF_TIMEOUT = 10
VALVE_OFF_TIMEOUT = 10

# Fault notification (v0.7.0). The structured event always fires on a latched
# fault; the entry options may additionally configure one direct service call.
# Notification is best-effort and never gates irrigation safety behaviour.
EVENT_FAULT = "uninus_irrigation_control_fault"
FAULT_NOTIFY_ENABLED = "fault_notify_enabled"
FAULT_NOTIFY_SERVICE = "fault_notify_service"
FAULT_NOTIFY_TEMPLATE = "fault_notify_template"
DEFAULT_FAULT_TEMPLATE = (
    "灌溉故障：{{ field_name }}{{ ' / ' ~ zone_name if zone_name else '' }}"
    " — {{ reason }}（{{ entities | join('、') }}）"
)
