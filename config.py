import os

BOT_TOKEN = os.getenv("BOT_TOKEN", "9227983358:AAGhfUR6EfNU62YcvTt3n4N7OOkFKYnQX6k")
DEV_CHANNEL_URL = "https://t.me/flowvpn_mod"

# Flask Keep-Alive Server Settings
HOST = "0.0.0.0"
PORT = int(os.getenv("PORT", 5000))

# Limits
MAX_GEN_LIMIT = 500000
PREVIEW_LIMIT = 10
MAX_TEXT_CHECK_LIMIT = 50
MAX_FILE_CHECK_LIMIT = 5000
MAX_FILE_BYTES = 5 * 1024 * 1024  # 5 MB

# Online BIN Lookup Settings
ENABLE_ONLINE_BIN_LOOKUP = True
BIN_LOOKUP_TIMEOUT = 1.5
