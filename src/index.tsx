import React, { useCallback, useEffect, useState } from "react";
import { definePlugin, FileSelectionType, openFilePicker, toaster } from "@decky/api";
import {
  ButtonItem,
  PanelSection,
  PanelSectionRow,
  staticClasses,
} from "@decky/ui";
import {
  FaAndroid,
  FaCheck,
  FaFolderOpen,
  FaHdd,
  FaPlay,
  FaPlus,
  FaSync,
  FaTrash,
} from "react-icons/fa";
import {
  checkEnvironment,
  inspectBundle,
  installBundle,
  listInstalled,
  listStorageTargets,
  saveSteamAppId,
  uninstallApp,
} from "./api";
import { addToSteam, launchShortcut, removeFromSteam } from "./steamShortcuts";
import type {
  BundleInfo,
  EnvironmentStatus,
  InstalledApp,
  StorageTarget,
} from "./types";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb.toFixed(1)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

// Persist selection across QAM close/reopen (e.g. while Decky's file picker is open)
let persistedBundle: BundleInfo | null = null;
let persistedStorage: string = "";

const Content: React.FC = () => {
  const [env, setEnv] = useState<EnvironmentStatus | null>(null);
  const [storageTargets, setStorageTargets] = useState<StorageTarget[]>([]);
  const [selectedStorage, setSelectedStorageState] = useState<string>(persistedStorage);
  const [selectedBundle, setSelectedBundleState] = useState<BundleInfo | null>(persistedBundle);
  const [installed, setInstalled] = useState<InstalledApp[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const setSelectedStorage = useCallback((path: string) => {
    persistedStorage = path;
    setSelectedStorageState(path);
  }, []);

  const setSelectedBundle = useCallback((bundle: BundleInfo | null) => {
    persistedBundle = bundle;
    setSelectedBundleState(bundle);
  }, []);

  const refreshInstalled = useCallback(async () => {
    try {
      const apps = await listInstalled();
      setInstalled(apps);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  }, []);

  const refreshStorage = useCallback(async () => {
    try {
      const targets = await listStorageTargets();
      setStorageTargets(targets);
      if (!persistedStorage || !targets.some((t) => t.path === persistedStorage)) {
        const fallback = targets[0]?.path || "";
        persistedStorage = fallback;
        setSelectedStorageState(fallback);
      }
    } catch {
      // Best-effort storage discovery
    }
  }, []);

  useEffect(() => {
    checkEnvironment().then(setEnv).catch(() => {});
    refreshStorage();
    refreshInstalled();
  }, [refreshInstalled, refreshStorage]);

  const handlePickFile = async () => {
    setError(null);
    const startPath = env?.defaultBrowsePath || "/home";
    try {
      const res = await openFilePicker(
        FileSelectionType.FILE,
        startPath,
        true,
        true,
        undefined,
        ["xapk", "apkm", "apks", "apk"],
        false,
        false
      );
      if (!res?.path) return;
      setBusy("Inspecting archive...");
      const info = await inspectBundle(res.path);
      setSelectedBundle(info);
      if (info.existingApp?.storageRoot) {
        setSelectedStorage(info.existingApp.storageRoot);
      }
    } catch (err) {
      // User cancelling the file picker may reject; ignore empty/cancel errors
      const msg = err instanceof Error ? err.message : String(err);
      if (msg && !msg.toLowerCase().includes("cancel")) {
        setError(msg);
      }
    } finally {
      setBusy(null);
    }
  };

  const handleInstall = async () => {
    if (!selectedBundle) return;
    const isUpdate = Boolean(selectedBundle.existingApp);
    setBusy(`${isUpdate ? "Updating" : "Installing"} ${selectedBundle.name}...`);
    setError(null);
    try {
      const result = await installBundle(
        selectedBundle.path,
        selectedBundle.name,
        selectedStorage || null
      );

      let appid: number;
      if (result.movedStorage && result.app.steamAppId) {
        removeFromSteam(result.app.steamAppId);
        appid = await addToSteam(result.launchSpec, null);
      } else {
        appid = await addToSteam(result.launchSpec, result.app.steamAppId);
      }
      await saveSteamAppId(result.app.id, appid);

      toaster.toast({
        title: result.isUpdate ? "Updated in Lepton" : "Installed to Lepton",
        body: result.isUpdate
          ? `${result.app.name} updated in place (${result.app.splitCount} splits)`
          : `${result.app.name} added to Steam (${result.app.splitCount} splits)`,
      });
      setSelectedBundle(null);
      await Promise.all([refreshInstalled(), refreshStorage()]);
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toaster.toast({
        title: isUpdate ? "Update failed" : "Install failed",
        body: msg,
      });
    } finally {
      setBusy(null);
    }
  };

  const handleReaddShortcut = async (app: InstalledApp) => {
    if (!app.launchSpec) return;
    setBusy(`Adding ${app.name} to Steam...`);
    setError(null);
    try {
      const appid = await addToSteam(app.launchSpec, null);
      await saveSteamAppId(app.id, appid);
      toaster.toast({
        title: "Shortcut created",
        body: `${app.name} configured with Lepton`,
      });
      await refreshInstalled();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const handleLaunch = (app: InstalledApp) => {
    if (!app.steamAppId) {
      setError("No Steam shortcut yet. Use 'Add to Steam' first.");
      return;
    }
    try {
      launchShortcut(app.steamAppId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const handleUninstall = async (app: InstalledApp) => {
    setBusy(`Removing ${app.name}...`);
    setError(null);
    try {
      const res = await uninstallApp(app.id);
      if (res.steamAppId) {
        removeFromSteam(res.steamAppId);
      }
      toaster.toast({
        title: "Uninstalled",
        body: `${app.name} removed`,
      });
      await Promise.all([refreshInstalled(), refreshStorage()]);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  return (
    <div>
      {env && !env.leptonAvailable && (
        <PanelSection title="Warning">
          <PanelSectionRow>
            <div style={{ fontSize: "12px", color: "#f59e0b" }}>
              ArmadaOS Lepton tool not found at {env.compatToolDir}. Make sure you are running
              ArmadaOS with Lepton installed.
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {error && (
        <PanelSection title="Error">
          <PanelSectionRow>
            <div style={{ fontSize: "12px", color: "#ef4444", wordBreak: "break-word" }}>
              {error}
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {busy && (
        <PanelSection>
          <PanelSectionRow>
            <div style={{ fontSize: "13px", color: "#60a5fa" }}>{busy}</div>
          </PanelSectionRow>
        </PanelSection>
      )}

      <PanelSection title="Install Split APK">
        <PanelSectionRow>
          <ButtonItem layout="below" disabled={Boolean(busy)} onClick={handlePickFile}>
            <FaFolderOpen style={{ marginRight: "6px" }} />
            Choose .xapk / .apkm / .apks / .apk
          </ButtonItem>
        </PanelSectionRow>
      </PanelSection>

      {storageTargets.length > 0 && (
        <PanelSection title="Install Location">
          {storageTargets.map((target) => {
            const isSelected = selectedStorage === target.path;
            return (
              <PanelSectionRow key={target.path}>
                <ButtonItem
                  layout="below"
                  disabled={Boolean(busy)}
                  onClick={() => setSelectedStorage(target.path)}
                >
                  <div
                    style={{
                      display: "flex",
                      alignItems: "center",
                      justifyContent: "space-between",
                      width: "100%",
                      gap: "8px",
                    }}
                  >
                    <span
                      style={{
                        display: "flex",
                        alignItems: "center",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {isSelected ? (
                        <FaCheck style={{ marginRight: "6px", color: "#34d399", flexShrink: 0 }} />
                      ) : (
                        <FaHdd style={{ marginRight: "6px", opacity: 0.6, flexShrink: 0 }} />
                      )}
                      {target.label}
                    </span>
                    <span style={{ fontSize: "11px", opacity: 0.75, flexShrink: 0 }}>
                      {formatBytes(target.freeBytes)} free
                    </span>
                  </div>
                </ButtonItem>
              </PanelSectionRow>
            );
          })}
        </PanelSection>
      )}

      {selectedBundle && (
        <PanelSection title={selectedBundle.existingApp ? "Ready to Update" : "Ready to Install"}>
          <PanelSectionRow>
            <div style={{ fontSize: "12px", lineHeight: 1.5 }}>
              <div>
                <strong>{selectedBundle.name}</strong>
              </div>
              <div style={{ opacity: 0.8 }}>{selectedBundle.packageName}</div>
              {selectedBundle.existingApp && (
                <div style={{ color: "#34d399" }}>
                  Already installed
                  {selectedBundle.existingApp.version
                    ? ` (v${selectedBundle.existingApp.version})`
                    : ""}
                  {" — will update without creating a duplicate Steam shortcut"}
                </div>
              )}
              <div style={{ opacity: 0.8 }}>
                Format: .{selectedBundle.format}
                {selectedBundle.version ? ` • v${selectedBundle.version}` : ""} •{" "}
                {formatBytes(selectedBundle.totalSize)}
              </div>
              <div style={{ opacity: 0.8 }}>
                Splits: {selectedBundle.splitApks.length}
                {selectedBundle.obbFiles.length > 0
                  ? ` • OBBs: ${selectedBundle.obbFiles.length}`
                  : ""}
                {selectedBundle.skippedSplits.length > 0
                  ? ` • Skipped non-ARM64: ${selectedBundle.skippedSplits.length}`
                  : ""}
              </div>
            </div>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem layout="below" disabled={Boolean(busy)} onClick={handleInstall}>
              {selectedBundle.existingApp ? (
                <>
                  <FaSync style={{ marginRight: "6px" }} />
                  Update App (Keep Shortcut)
                </>
              ) : (
                <>
                  <FaPlus style={{ marginRight: "6px" }} />
                  Install &amp; Add to Steam
                </>
              )}
            </ButtonItem>
          </PanelSectionRow>
          <PanelSectionRow>
            <ButtonItem
              layout="below"
              disabled={Boolean(busy)}
              onClick={() => setSelectedBundle(null)}
            >
              Cancel
            </ButtonItem>
          </PanelSectionRow>
        </PanelSection>
      )}

      <PanelSection title={`Installed (${installed.length})`}>
        <PanelSectionRow>
          <ButtonItem
            layout="below"
            disabled={Boolean(busy)}
            onClick={() => Promise.all([refreshInstalled(), refreshStorage()])}
          >
            <FaSync style={{ marginRight: "6px" }} />
            Refresh List
          </ButtonItem>
        </PanelSectionRow>

        {installed.length === 0 ? (
          <PanelSectionRow>
            <div style={{ fontSize: "12px", opacity: 0.7 }}>
              No split APK apps installed yet.
            </div>
          </PanelSectionRow>
        ) : (
          installed.map((app) => (
            <React.Fragment key={app.id}>
              <PanelSectionRow>
                <div style={{ fontSize: "12px", lineHeight: 1.4 }}>
                  <div>
                    <strong>{app.name}</strong>
                  </div>
                  <div style={{ opacity: 0.75 }}>
                    {app.packageName} • {app.splitCount} splits
                    {app.obbCount > 0 ? ` • ${app.obbCount} OBB` : ""}
                  </div>
                </div>
              </PanelSectionRow>
              <PanelSectionRow>
                {app.steamAppId ? (
                  <ButtonItem
                    layout="below"
                    disabled={Boolean(busy)}
                    onClick={() => handleLaunch(app)}
                  >
                    <FaPlay style={{ marginRight: "6px" }} />
                    Launch {app.name}
                  </ButtonItem>
                ) : (
                  <ButtonItem
                    layout="below"
                    disabled={Boolean(busy)}
                    onClick={() => handleReaddShortcut(app)}
                  >
                    <FaPlus style={{ marginRight: "6px" }} />
                    Add to Steam
                  </ButtonItem>
                )}
              </PanelSectionRow>
              <PanelSectionRow>
                <ButtonItem
                  layout="below"
                  disabled={Boolean(busy)}
                  onClick={() => handleUninstall(app)}
                >
                  <FaTrash style={{ marginRight: "6px" }} />
                  Uninstall
                </ButtonItem>
              </PanelSectionRow>
            </React.Fragment>
          ))
        )}
      </PanelSection>
    </div>
  );
};

export default definePlugin(() => {
  return {
    name: "XAPK Installer",
    titleView: <div className={staticClasses.Title}>XAPK Installer</div>,
    content: <Content />,
    icon: <FaAndroid />,
  };
});
