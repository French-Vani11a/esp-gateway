"""Constants for the SmartAware integration."""
DOMAIN = "smartaware"
DEFAULT_SERVER = "https://smartaware.africa"

CONF_CODE = "pairing_code"
CONF_SERVER = "server"
ADVANCED = "advanced"           # collapsed form section holding the server address
CONF_TOKEN = "token"          # the gateway's connection key (from pairing); never logged
CONF_GATEWAY_ID = "gateway_id"
CONF_GATEWAY_NAME = "gateway_name"

# development only: allow an http:// server (set in Home Assistant's environment, never for clients)
INSECURE_ENV = "SMARTAWARE_ALLOW_INSECURE_HTTP"
