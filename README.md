# XAPK Installer for ArmadaOS (Decky Loader Plugin)

A Decky Loader plugin for **ArmadaOS** that installs split Android APK bundles (`.xapk`, `.apkm`, `.apks`) and standalone `.apk` files directly into **ArmadaOS Lepton** and creates a Steam shortcut configured with `lepton_armada`.

## How It Works

ArmadaOS's `lepton-armada` compatibility tool natively supports split APKs when a package directory contains:
- `base.apk`
- Sanitized split APK files (`^[A-Za-z0-9_.-]+\.apk$`)
- A `.armada-apks` manifest listing `base.apk` on line 1 followed by each split APK filename

This plugin automates the entire workflow from Game Mode:
1. Browse `~/Downloads`, `~`, or SD cards (`/run/media/$USER`) directly in the Decky Quick Access Menu.
2. Inspect `.xapk` (APKPure), `.apkm` (APKMirror), `.apks` (SAI / bundletool), or `.apk` files to preview package metadata, split count, and OBB files.
3. Automatically filter out incompatible `x86` / `x86_64` / `mips` (and redundant `armeabi-v7a` when `arm64-v8a` is present) splits for ARM64 handhelds.
4. Atomically extract `base.apk`, split APKs, `.armada-apks`, and any `.obb` files into `~/Applications/Android/<package_name>/`.
5. Register a non-Steam shortcut via `SteamClient.Apps.AddShortcut` and set its compatibility tool to `lepton_armada`.

## Building & Packaging

```bash
npm install
npm run build
./package-plugin.sh
```

This produces `xapk-installer-armadaos.zip`, which you can install on ArmadaOS via **Decky Loader → Settings → Developer → Install Plugin from ZIP** (or extract to `~/homebrew/plugins/xapk-installer-armadaos`).

## Testing

```bash
npm run test:py
npm run typecheck
```
