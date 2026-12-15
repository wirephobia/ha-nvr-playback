"""Constants for NVR Playback."""

DOMAIN = "nvr_playback"

CONF_USE_SSL = "use_ssl"
CONF_VERIFY_SSL = "verify_ssl"

DEFAULT_PORT = 443
DEFAULT_USE_SSL = True
DEFAULT_VERIFY_SSL = False

SERVICE_SPEED_TEST = "speed_test"

# Safety limits for the speed test.
MAX_TEST_SECONDS = 600
MAX_DOWNLOAD_BYTES = 400 * 1024 * 1024
DOWNLOAD_TIMEOUT = 180

MEDIA_SUBDIR = "nvr_playback_test"
