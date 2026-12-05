# Settings named with an earlier release's prefix (legacy.ENV_PREFIX) become
# TRACKMANIA_MAC_* before any module reads the environment; common.sh does the same.
from . import legacy as _legacy  # noqa: E402

_legacy.adopt_settings()
