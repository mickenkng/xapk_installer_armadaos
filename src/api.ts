import { callable } from "@decky/api";
import type {
  BundleInfo,
  DirectoryListing,
  EnableCompatDataResult,
  EnvironmentStatus,
  InstalledApp,
  InstallResult,
  StorageTarget,
  UninstallResult,
} from "./types";

export const checkEnvironment = callable<[], EnvironmentStatus>("check_environment");
export const listStorageTargets = callable<[], StorageTarget[]>("list_storage_targets");
export const listDirectory = callable<[path?: string | null], DirectoryListing>("list_directory");
export const inspectBundle = callable<[path: string], BundleInfo>("inspect_bundle");
export const installBundle = callable<
  [path: string, customName?: string | null, storageRoot?: string | null],
  InstallResult
>("install_bundle");
export const listInstalled = callable<[], InstalledApp[]>("list_installed");
export const saveSteamAppId = callable<[appId: string, steamAppId: number], boolean>(
  "save_steam_appid"
);
export const enableSdCompatData = callable<[appId: string], EnableCompatDataResult>(
  "enable_sd_compatdata"
);
export const setTriggerFix = callable<[appId: string, enabled: boolean], EnableCompatDataResult>(
  "set_trigger_fix"
);
export const uninstallApp = callable<[appId: string], UninstallResult>("uninstall_app");
