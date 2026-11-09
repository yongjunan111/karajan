"""Call-local bridge, hard stop if requested installation fails."""

import os, sys
from pathlib import Path

if os.environ.get("KJ_BRIDGE_CONFIG"):
    try:
        from provider_bridge_core import install

        install(os.environ["KJ_BRIDGE_CONFIG"])
    except BaseException as error:
        sys.stderr.write(
            "Protected provider bridge installation failed: " + type(error).__name__ + "\n"
        )
        sys.stderr.flush()
        os._exit(74)
