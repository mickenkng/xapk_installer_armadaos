import React, { useCallback, useEffect, useState } from "react";
import { definePlugin, FileSelectionType, openFilePicker, toaster } from "@decky/api";
import {
  ConfirmModal,
  DialogButton,
  DialogButtonPrimary,
  Focusable,
  PanelSection,
  PanelSectionRow,
  showModal,
  Spinner,
  staticClasses,
  TextField,
} from "@decky/ui";
import {
  FaAndroid,
  FaCheckCircle,
  FaExclamationTriangle,
  FaFolderOpen,
  FaGamepad,
  FaHdd,
  FaPlay,
  FaPlus,
  FaSdCard,
  FaSync,
  FaTimes,
  FaTrash,
} from "react-icons/fa";
import {
  checkEnvironment,
  enableSdCompatData,
  inspectBundle,
  installBundle,
  listInstalled,
  listStorageTargets,
  saveSteamAppId,
  setTriggerFix,
  uninstallApp,
} from "./api";
import { addToSteam, launchShortcut, removeFromSteam } from "./steamShortcuts";
import type {
  BundleInfo,
  EnvironmentStatus,
  InstalledApp,
  StorageTarget,
} from "./types";

type TabId = "install" | "library";

function formatBytes(bytes: number): string {
  if (bytes < 1024) return `${bytes} B`;
  const kb = bytes / 1024;
  if (kb < 1024) return `${kb.toFixed(1)} KB`;
  const mb = kb / 1024;
  if (mb < 1024) return `${mb.toFixed(1)} MB`;
  return `${(mb / 1024).toFixed(2)} GB`;
}

function storageBadgeForApp(app: InstalledApp, targets: StorageTarget[]): string {
  const root = app.storageRoot || "";
  const match = targets.find((t) => t.path === root);
  if (match) return match.id === "internal" ? "Internal" : match.label;
  if (root.includes("/run/media/")) return "SD Card";
  return "Internal";
}

// Persist UI state across QAM close/reopen (e.g. while Decky's file picker is open)
let persistedTab: TabId = "install";
let persistedBundle: BundleInfo | null = null;
let persistedCustomName: string = "";
let persistedStorage: string = "";

const chipStyle: React.CSSProperties = {
  display: "inline-block",
  padding: "2px 6px",
  borderRadius: "4px",
  fontSize: "11px",
  backgroundColor: "rgba(255, 255, 255, 0.08)",
  color: "#d1d5db",
};

const cardStyle: React.CSSProperties = {
  backgroundColor: "rgba(255, 255, 255, 0.05)",
  border: "1px solid rgba(255, 255, 255, 0.08)",
  borderRadius: "8px",
  padding: "10px 12px",
  width: "100%",
  boxSizing: "border-box",
};

const Content: React.FC = () => {
  const [tab, setTabState] = useState<TabId>(persistedTab);
  const [env, setEnv] = useState<EnvironmentStatus | null>(null);
  const [storageTargets, setStorageTargets] = useState<StorageTarget[]>([]);
  const [selectedStorage, setSelectedStorageState] = useState<string>(persistedStorage);
  const [selectedBundle, setSelectedBundleState] = useState<BundleInfo | null>(persistedBundle);
  const [customName, setCustomNameState] = useState<string>(persistedCustomName);
  const [installed, setInstalled] = useState<InstalledApp[]>([]);
  const [busy, setBusy] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);

  const setTab = useCallback((next: TabId) => {
    persistedTab = next;
    setTabState(next);
  }, []);

  const setSelectedStorage = useCallback((path: string) => {
    persistedStorage = path;
    setSelectedStorageState(path);
  }, []);

  const setSelectedBundle = useCallback((bundle: BundleInfo | null) => {
    persistedBundle = bundle;
    setSelectedBundleState(bundle);
    const name = bundle?.name || "";
    persistedCustomName = name;
    setCustomNameState(name);
  }, []);

  const setCustomName = useCallback((name: string) => {
    persistedCustomName = name;
    setCustomNameState(name);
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
      setBusy("Inspecting package...");
      const info = await inspectBundle(res.path);
      setSelectedBundle(info);
      if (info.existingApp?.storageRoot) {
        setSelectedStorage(info.existingApp.storageRoot);
      }
      setTab("install");
    } catch (err) {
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
    const finalName = customName.trim() || selectedBundle.name;
    setBusy(`${isUpdate ? "Updating" : "Installing"} ${finalName}...`);
    setError(null);
    try {
      const result = await installBundle(
        selectedBundle.path,
        finalName,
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
        title: result.isUpdate ? "App Updated" : "Installed to Lepton",
        body: result.isUpdate
          ? `${result.app.name} updated in place`
          : `${result.app.name} added to Steam`,
      });
      setSelectedBundle(null);
      await Promise.all([refreshInstalled(), refreshStorage()]);
      setTab("library");
    } catch (err) {
      const msg = err instanceof Error ? err.message : String(err);
      setError(msg);
      toaster.toast({
        title: isUpdate ? "Update Failed" : "Install Failed",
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
        title: "Shortcut Created",
        body: `${app.name} configured with Lepton`,
      });
      await refreshInstalled();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const handleEnableSdData = async (app: InstalledApp) => {
    setBusy(`Configuring SD storage for ${app.name}...`);
    setError(null);
    try {
      const res = await enableSdCompatData(app.id);
      const appid = await addToSteam(res.launchSpec, res.app.steamAppId);
      await saveSteamAppId(res.app.id, appid);
      toaster.toast({
        title: "SD Data Enabled",
        body: `${res.app.name} downloads will now use the SD card`,
      });
      await refreshInstalled();
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    } finally {
      setBusy(null);
    }
  };

  const handleToggleTriggerFix = async (app: InstalledApp) => {
    const next = !app.triggerFix;
    setBusy(`${next ? "Enabling" : "Disabling"} L2/R2 trigger fix for ${app.name}...`);
    setError(null);
    try {
      const res = await setTriggerFix(app.id, next);
      const appid = await addToSteam(res.launchSpec, res.app.steamAppId);
      await saveSteamAppId(res.app.id, appid);
      toaster.toast({
        title: next ? "Trigger Fix Enabled" : "Trigger Fix Disabled",
        body: next
          ? `${res.app.name} will use digital + analog L2/R2 bridge`
          : `${res.app.name} restored to default Steam gamepad`,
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
      setError("No Steam shortcut yet. Click 'Add to Steam' first.");
      return;
    }
    try {
      launchShortcut(app.steamAppId);
    } catch (err) {
      setError(err instanceof Error ? err.message : String(err));
    }
  };

  const executeUninstall = async (app: InstalledApp) => {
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

  const confirmUninstall = (app: InstalledApp) => {
    showModal(
      <ConfirmModal
        strTitle={`Uninstall ${app.name}?`}
        strDescription={`This will delete the extracted APK files (${app.packageName}) and remove its Steam shortcut.`}
        strOKButtonText="Uninstall"
        strCancelButtonText="Cancel"
        bDestructiveWarning={true}
        onOK={() => {
          executeUninstall(app);
        }}
      />
    );
  };

  return (
    <div style={{ paddingBottom: "12px" }}>
      {/* Top Tab Switcher */}
      <PanelSection>
        <PanelSectionRow>
          <Focusable
            flow-children="horizontal"
            style={{ display: "flex", gap: "8px", width: "100%" }}
          >
            <DialogButton
              style={{
                flex: 1,
                minWidth: 0,
                padding: "8px 6px",
                fontSize: "13px",
                fontWeight: tab === "install" ? 600 : 400,
                backgroundColor:
                  tab === "install" ? "rgba(59, 130, 246, 0.35)" : "rgba(255, 255, 255, 0.08)",
                border:
                  tab === "install"
                    ? "1px solid rgba(96, 165, 250, 0.7)"
                    : "1px solid transparent",
              }}
              onClick={() => setTab("install")}
            >
              Install
            </DialogButton>
            <DialogButton
              style={{
                flex: 1,
                minWidth: 0,
                padding: "8px 6px",
                fontSize: "13px",
                fontWeight: tab === "library" ? 600 : 400,
                backgroundColor:
                  tab === "library" ? "rgba(59, 130, 246, 0.35)" : "rgba(255, 255, 255, 0.08)",
                border:
                  tab === "library"
                    ? "1px solid rgba(96, 165, 250, 0.7)"
                    : "1px solid transparent",
              }}
              onClick={() => setTab("library")}
            >
              Installed ({installed.length})
            </DialogButton>
          </Focusable>
        </PanelSectionRow>
      </PanelSection>

      {/* Environment Warning */}
      {env && !env.leptonAvailable && (
        <PanelSection>
          <PanelSectionRow>
            <div
              style={{
                ...cardStyle,
                borderColor: "rgba(245, 158, 11, 0.5)",
                backgroundColor: "rgba(245, 158, 11, 0.12)",
                fontSize: "12px",
                color: "#fcd34d",
                display: "flex",
                gap: "8px",
                alignItems: "flex-start",
              }}
            >
              <FaExclamationTriangle style={{ marginTop: "2px", flexShrink: 0 }} />
              <span>Lepton not detected at {env.compatToolDir}.</span>
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Busy Indicator */}
      {busy && (
        <PanelSection>
          <PanelSectionRow>
            <div
              style={{
                ...cardStyle,
                borderColor: "rgba(96, 165, 250, 0.45)",
                backgroundColor: "rgba(59, 130, 246, 0.12)",
                display: "flex",
                alignItems: "center",
                gap: "10px",
                fontSize: "12px",
                color: "#93c5fd",
              }}
            >
              <Spinner style={{ width: "16px", height: "16px", flexShrink: 0 }} />
              <span>{busy}</span>
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* Error Banner */}
      {error && (
        <PanelSection>
          <PanelSectionRow>
            <div
              style={{
                ...cardStyle,
                borderColor: "rgba(239, 68, 68, 0.5)",
                backgroundColor: "rgba(239, 68, 68, 0.12)",
                fontSize: "12px",
                color: "#fca5a5",
                wordBreak: "break-word",
              }}
            >
              {error}
            </div>
          </PanelSectionRow>
        </PanelSection>
      )}

      {/* INSTALL TAB */}
      {tab === "install" && (
        <>
          <PanelSection title="Package">
            <PanelSectionRow>
              <DialogButton
                disabled={Boolean(busy)}
                onClick={handlePickFile}
                style={{
                  width: "100%",
                  padding: "10px 12px",
                  display: "flex",
                  alignItems: "center",
                  justifyContent: "center",
                  gap: "8px",
                  fontSize: "13px",
                }}
              >
                <FaFolderOpen />
                <span>{selectedBundle ? "Choose Different File" : "Choose APK / XAPK / APKM / APKS"}</span>
              </DialogButton>
            </PanelSectionRow>

            {selectedBundle && (
              <>
                <PanelSectionRow>
                  <div style={cardStyle}>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "6px",
                        marginBottom: "4px",
                      }}
                    >
                      <span
                        style={{
                          fontWeight: 700,
                          fontSize: "13px",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {customName.trim() || selectedBundle.name}
                      </span>
                      <span
                        style={{
                          ...chipStyle,
                          flexShrink: 0,
                          fontWeight: 600,
                          backgroundColor: selectedBundle.existingApp
                            ? "rgba(16, 185, 129, 0.25)"
                            : "rgba(59, 130, 246, 0.25)",
                          color: selectedBundle.existingApp ? "#6ee7b7" : "#93c5fd",
                        }}
                      >
                        {selectedBundle.existingApp ? "UPDATE" : "NEW"}
                      </span>
                    </div>

                    <div
                      style={{
                        fontSize: "11px",
                        opacity: 0.72,
                        wordBreak: "break-all",
                        marginBottom: "8px",
                      }}
                    >
                      {selectedBundle.packageName}
                      {selectedBundle.version ? ` • v${selectedBundle.version}` : ""}
                    </div>

                    <div style={{ display: "flex", flexWrap: "wrap", gap: "5px" }}>
                      <span style={chipStyle}>.{selectedBundle.format}</span>
                      <span style={chipStyle}>{formatBytes(selectedBundle.totalSize)}</span>
                      <span style={chipStyle}>{selectedBundle.splitApks.length} splits</span>
                      {selectedBundle.obbFiles.length > 0 && (
                        <span style={chipStyle}>{selectedBundle.obbFiles.length} OBB</span>
                      )}
                      {selectedBundle.skippedSplits.length > 0 && (
                        <span style={chipStyle}>
                          {selectedBundle.skippedSplits.length} non-ARM64 skipped
                        </span>
                      )}
                    </div>

                    {selectedBundle.existingApp && (
                      <div style={{ fontSize: "11px", color: "#6ee7b7", marginTop: "8px" }}>
                        Replaces existing install
                        {selectedBundle.existingApp.version
                          ? ` (v${selectedBundle.existingApp.version})`
                          : ""}{" "}
                        and keeps your Steam shortcut.
                      </div>
                    )}
                  </div>
                </PanelSectionRow>

                <PanelSectionRow>
                  <TextField
                    label="Steam Shortcut Name"
                    value={customName}
                    disabled={Boolean(busy)}
                    onChange={(e) => setCustomName(e.target.value)}
                  />
                </PanelSectionRow>

                <PanelSectionRow>
                  <Focusable
                    flow-children="horizontal"
                    style={{ display: "flex", gap: "8px", width: "100%" }}
                  >
                    <DialogButtonPrimary
                      disabled={Boolean(busy)}
                      onClick={handleInstall}
                      style={{
                        flex: 1,
                        minWidth: 0,
                        padding: "9px 8px",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                        gap: "6px",
                        fontSize: "13px",
                      }}
                    >
                      {selectedBundle.existingApp ? <FaSync /> : <FaPlus />}
                      <span>{selectedBundle.existingApp ? "Update App" : "Install"}</span>
                    </DialogButtonPrimary>
                    <DialogButton
                      disabled={Boolean(busy)}
                      onClick={() => setSelectedBundle(null)}
                      style={{
                        width: "44px",
                        minWidth: "44px",
                        padding: "9px 0",
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "center",
                      }}
                    >
                      <FaTimes />
                    </DialogButton>
                  </Focusable>
                </PanelSectionRow>
              </>
            )}
          </PanelSection>

          {storageTargets.length > 0 && (
            <PanelSection title="Install Location">
              {storageTargets.map((target) => {
                const isSelected = selectedStorage === target.path;
                const usedRatio =
                  target.totalBytes > 0
                    ? Math.min(1, Math.max(0, (target.totalBytes - target.freeBytes) / target.totalBytes))
                    : 0;
                const isSd = target.id !== "internal";

                return (
                  <PanelSectionRow key={target.path}>
                    <DialogButton
                      disabled={Boolean(busy)}
                      onClick={() => setSelectedStorage(target.path)}
                      style={{
                        width: "100%",
                        padding: "8px 10px",
                        textAlign: "left",
                        backgroundColor: isSelected
                          ? "rgba(16, 185, 129, 0.16)"
                          : "rgba(255, 255, 255, 0.05)",
                        border: isSelected
                          ? "1px solid rgba(52, 211, 153, 0.65)"
                          : "1px solid rgba(255, 255, 255, 0.08)",
                      }}
                    >
                      <div
                        style={{
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "space-between",
                          gap: "8px",
                          marginBottom: "5px",
                        }}
                      >
                        <span
                          style={{
                            display: "flex",
                            alignItems: "center",
                            gap: "6px",
                            fontSize: "12px",
                            fontWeight: isSelected ? 600 : 400,
                            overflow: "hidden",
                            textOverflow: "ellipsis",
                            whiteSpace: "nowrap",
                          }}
                        >
                          {isSelected ? (
                            <FaCheckCircle style={{ color: "#34d399", flexShrink: 0 }} />
                          ) : isSd ? (
                            <FaSdCard style={{ opacity: 0.7, flexShrink: 0 }} />
                          ) : (
                            <FaHdd style={{ opacity: 0.7, flexShrink: 0 }} />
                          )}
                          <span>{target.label}</span>
                        </span>
                        <span style={{ fontSize: "11px", opacity: 0.8, flexShrink: 0 }}>
                          {formatBytes(target.freeBytes)} free
                        </span>
                      </div>
                      {isSd && (
                        <div style={{ fontSize: "10px", opacity: 0.72, marginBottom: "5px" }}>
                          {target.supportsCompatData === false
                            ? `${target.fsType || "Non-Linux FS"} — APKs only (format ext4/btrfs for game data)`
                            : `${target.fsType ? `${target.fsType} • ` : ""}APKs + in-game downloads on SD`}
                        </div>
                      )}
                      <div
                        style={{
                          height: "4px",
                          width: "100%",
                          borderRadius: "2px",
                          backgroundColor: "rgba(255, 255, 255, 0.12)",
                          overflow: "hidden",
                        }}
                      >
                        <div
                          style={{
                            height: "100%",
                            width: `${Math.round(usedRatio * 100)}%`,
                            backgroundColor:
                              usedRatio > 0.9 ? "#ef4444" : isSelected ? "#34d399" : "#60a5fa",
                          }}
                        />
                      </div>
                    </DialogButton>
                  </PanelSectionRow>
                );
              })}
            </PanelSection>
          )}
        </>
      )}

      {/* INSTALLED / LIBRARY TAB */}
      {tab === "library" && (
        <PanelSection title={`Installed Apps (${installed.length})`}>
          {installed.length === 0 ? (
            <PanelSectionRow>
              <div style={{ ...cardStyle, textAlign: "center", padding: "16px 12px" }}>
                <div style={{ fontSize: "12px", opacity: 0.75, marginBottom: "10px" }}>
                  No Android apps installed yet.
                </div>
                <DialogButton
                  onClick={() => setTab("install")}
                  style={{ width: "100%", padding: "8px" }}
                >
                  Install a Package
                </DialogButton>
              </div>
            </PanelSectionRow>
          ) : (
            installed.map((app) => {
              const isExternal = Boolean(
                app.storageRoot && env?.appsRoot && app.storageRoot !== env.appsRoot
              );
              const needsSdData = isExternal && !app.compatDataPath;

              return (
                <PanelSectionRow key={app.id}>
                  <div style={cardStyle}>
                    <div
                      style={{
                        display: "flex",
                        alignItems: "center",
                        justifyContent: "space-between",
                        gap: "6px",
                        marginBottom: "2px",
                      }}
                    >
                      <span
                        style={{
                          fontWeight: 700,
                          fontSize: "13px",
                          overflow: "hidden",
                          textOverflow: "ellipsis",
                          whiteSpace: "nowrap",
                        }}
                      >
                        {app.name}
                      </span>
                      <span
                        style={{
                          ...chipStyle,
                          flexShrink: 0,
                          color: app.compatDataPath ? "#6ee7b7" : "#d1d5db",
                        }}
                      >
                        {storageBadgeForApp(app, storageTargets)}
                        {app.compatDataPath ? " • Data" : ""}
                      </span>
                    </div>

                    <div
                      style={{
                        fontSize: "11px",
                        opacity: 0.7,
                        marginBottom: "8px",
                        overflow: "hidden",
                        textOverflow: "ellipsis",
                        whiteSpace: "nowrap",
                      }}
                    >
                      {app.packageName}
                      {app.version ? ` • v${app.version}` : ""} • {app.splitCount} splits
                      {app.obbCount > 0 ? ` • ${app.obbCount} OBB` : ""}
                    </div>

                    {needsSdData && (
                      <div style={{ marginBottom: "6px" }}>
                        <DialogButton
                          disabled={Boolean(busy)}
                          onClick={() => handleEnableSdData(app)}
                          style={{
                            width: "100%",
                            padding: "6px 8px",
                            fontSize: "11px",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            gap: "6px",
                            backgroundColor: "rgba(16, 185, 129, 0.2)",
                            border: "1px solid rgba(52, 211, 153, 0.5)",
                          }}
                        >
                          <FaSdCard />
                          <span>Store In-Game Downloads on SD</span>
                        </DialogButton>
                      </div>
                    )}

                    <div style={{ marginBottom: "6px" }}>
                      <DialogButton
                        disabled={Boolean(busy)}
                        onClick={() => handleToggleTriggerFix(app)}
                        style={{
                          width: "100%",
                          padding: "6px 8px",
                          fontSize: "11px",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          gap: "6px",
                          backgroundColor: app.triggerFix
                            ? "rgba(59, 130, 246, 0.22)"
                            : "rgba(255, 255, 255, 0.06)",
                          border: app.triggerFix
                            ? "1px solid rgba(96, 165, 250, 0.55)"
                            : "1px solid rgba(255, 255, 255, 0.08)",
                          color: app.triggerFix ? "#93c5fd" : "#d1d5db",
                        }}
                      >
                        <FaGamepad />
                        <span>
                          {app.triggerFix ? "L2/R2 Trigger Fix: ON" : "L2/R2 Trigger Fix: OFF"}
                        </span>
                      </DialogButton>
                    </div>

                    <Focusable
                      flow-children="horizontal"
                      style={{ display: "flex", gap: "6px", width: "100%" }}
                    >
                      {app.steamAppId ? (
                        <DialogButtonPrimary
                          disabled={Boolean(busy)}
                          onClick={() => handleLaunch(app)}
                          style={{
                            flex: 1,
                            minWidth: 0,
                            padding: "7px 8px",
                            fontSize: "12px",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            gap: "6px",
                          }}
                        >
                          <FaPlay />
                          <span>Launch</span>
                        </DialogButtonPrimary>
                      ) : (
                        <DialogButton
                          disabled={Boolean(busy)}
                          onClick={() => handleReaddShortcut(app)}
                          style={{
                            flex: 1,
                            minWidth: 0,
                            padding: "7px 8px",
                            fontSize: "12px",
                            display: "flex",
                            alignItems: "center",
                            justifyContent: "center",
                            gap: "6px",
                          }}
                        >
                          <FaPlus />
                          <span>Add to Steam</span>
                        </DialogButton>
                      )}

                      <DialogButton
                        disabled={Boolean(busy)}
                        onClick={() => confirmUninstall(app)}
                        style={{
                          width: "40px",
                          minWidth: "40px",
                          padding: "7px 0",
                          display: "flex",
                          alignItems: "center",
                          justifyContent: "center",
                          color: "#fca5a5",
                        }}
                      >
                        <FaTrash />
                      </DialogButton>
                    </Focusable>
                  </div>
                </PanelSectionRow>
              );
            })
          )}

          <PanelSectionRow>
            <DialogButton
              disabled={Boolean(busy)}
              onClick={() => Promise.all([refreshInstalled(), refreshStorage()])}
              style={{
                width: "100%",
                padding: "7px",
                fontSize: "12px",
                display: "flex",
                alignItems: "center",
                justifyContent: "center",
                gap: "6px",
              }}
            >
              <FaSync />
              <span>Refresh</span>
            </DialogButton>
          </PanelSectionRow>
        </PanelSection>
      )}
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
