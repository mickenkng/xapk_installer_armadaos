import os
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

import decky

PLUGIN_DIR = Path(__file__).resolve().parent
PY_MODULES_DIR = PLUGIN_DIR / "py_modules"
if str(PY_MODULES_DIR) not in sys.path:
    sys.path.insert(0, str(PY_MODULES_DIR))

from split_apk_installer import SplitApkInstaller


class Plugin:
    installer: SplitApkInstaller

    async def _main(self) -> None:
        settings_dir = Path(getattr(decky, "DECKY_PLUGIN_SETTINGS_DIR", ""))
        state_file = (settings_dir / "installed.json") if str(settings_dir) else None
        self.installer = SplitApkInstaller(state_file=state_file)
        decky.logger.info("XAPK Installer for ArmadaOS initialized")

    async def _unload(self) -> None:
        decky.logger.info("XAPK Installer for ArmadaOS unloaded")

    async def check_environment(self) -> Dict[str, Any]:
        return self.installer.check_environment()

    async def list_storage_targets(self) -> List[Dict[str, Any]]:
        return self.installer.list_storage_targets()

    async def list_directory(self, path: Optional[str] = None) -> Dict[str, Any]:
        return self.installer.list_directory(path)

    async def inspect_bundle(self, path: str) -> Dict[str, Any]:
        return self.installer.inspect_bundle(path)

    async def install_bundle(
        self,
        path: str,
        custom_name: Optional[str] = None,
        storage_root: Optional[str] = None,
    ) -> Dict[str, Any]:
        decky.logger.info("Installing bundle: %s (storage=%s)", path, storage_root or "default")
        return self.installer.install_bundle(
            path, custom_name=custom_name, storage_root=storage_root
        )

    async def list_installed(self) -> List[Dict[str, Any]]:
        return self.installer.list_installed()

    async def save_steam_appid(self, app_id: str, steam_appid: int) -> bool:
        return self.installer.save_steam_appid(app_id, steam_appid)

    async def enable_sd_compatdata(self, app_id: str) -> Dict[str, Any]:
        decky.logger.info("Enabling SD compatdata for app: %s", app_id)
        return self.installer.enable_sd_compatdata(app_id)

    async def set_trigger_fix(self, app_id: str, enabled: bool) -> Dict[str, Any]:
        decky.logger.info("Setting trigger fix for %s: %s", app_id, enabled)
        return self.installer.set_trigger_fix(app_id, enabled)

    async def uninstall_app(self, app_id: str) -> Dict[str, Any]:
        decky.logger.info("Uninstalling app: %s", app_id)
        return self.installer.uninstall_app(app_id)
