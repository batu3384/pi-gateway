"""NetAlertX 26.8.5: keep its native maintenance without Workflows actions."""

import importlib
import os
from pathlib import Path
import runpy
import sys


def main():
    app = Path(os.environ.get("NETALERTX_APP", "/app"))
    sys.path.extend([str(app / "front/plugins"), str(app / "server")])
    helper = importlib.import_module("helper")
    get_setting = helper.get_setting_value

    def setting(key, default=""):
        if key == "WORKFLOWS_AppEvents_hist":
            return 20_000
        return get_setting(key, default)

    helper.get_setting_value = setting
    runpy.run_path(str(app / "front/plugins/db_cleanup/script.py"), run_name="__main__")


if __name__ == "__main__":
    main()
