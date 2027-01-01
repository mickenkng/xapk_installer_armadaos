export interface EnvironmentStatus {
  leptonAvailable: boolean;
  compatTool: string;
  compatToolDir: string;
  appsRoot: string;
  defaultBrowsePath?: string;
}

export interface DirectoryEntry {
  name: string;
  path: string;
  isDir: boolean;
  size: number;
  ext?: string;
}

export interface QuickPath {
  label: string;
  path: string;
}

export interface DirectoryListing {
  currentPath: string;
  parentPath: string | null;
  entries: DirectoryEntry[];
  quickPaths: QuickPath[];
}

export interface StorageTarget {
  id: string;
  label: string;
  path: string;
  freeBytes: number;
  totalBytes: number;
  fsType?: string;
  supportsCompatData?: boolean;
}

export interface BundleInfo {
  path: string;
  format: string;
  name: string;
  packageName: string;
  version: string;
  baseApk: string;
  splitApks: string[];
  skippedSplits: string[];
  obbFiles: string[];
  totalSize: number;
  hasIcon: boolean;
  existingApp?: InstalledApp | null;
}

export interface LaunchSpec {
  name: string;
  exe: string;
  startDir: string;
  launchOptions: string;
  compatTool: string;
}

export interface InstalledApp {
  id: string;
  packageName: string;
  name: string;
  version: string;
  format: string;
  installDir: string;
  storageRoot?: string;
  compatDataPath?: string | null;
  triggerFix?: boolean;
  baseApk: string;
  splitCount: number;
  obbCount: number;
  skippedSplits: number;
  installedAt: number;
  steamAppId?: number | null;
  launchSpec?: LaunchSpec;
}

export interface InstallResult {
  app: InstalledApp;
  launchSpec: LaunchSpec;
  isUpdate: boolean;
  movedStorage: boolean;
}

export interface EnableCompatDataResult {
  app: InstalledApp;
  launchSpec: LaunchSpec;
}

export interface UninstallResult {
  removed: boolean;
  steamAppId?: number | null;
}

declare global {
  interface Window {
    SteamClient?: {
      Apps?: {
        AddShortcut?: (
          name: string,
          exe: string,
          startDir: string,
          launchOptions: string
        ) => Promise<number>;
        SetShortcutName?: (appid: number, name: string) => void;
        SetShortcutLaunchOptions?: (appid: number, launchOptions: string) => void;
        SetAppLaunchOptions?: (appid: number, launchOptions: string) => Promise<void> | void;
        SpecifyCompatTool?: (appid: number, toolName: string) => Promise<void>;
        RemoveShortcut?: (appid: number) => void;
        RunGame?: (gameid: string, unknown1: string, unknown2: number, unknown3: number) => void;
      };
      URL?: {
        ExecuteSteamURL?: (url: string) => void;
      };
    };
  }
}
