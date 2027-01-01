import hashlib
import json
import os
import re
import shlex
import shutil
import tempfile
import time
import zipfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from .axml import extract_apk_metadata_from_path, extract_apk_metadata_from_zip

ANDROID_COMPAT_TOOL = "lepton_armada"
ANDROID_COMPAT_TOOL_DIR = "/usr/share/steam/compatibilitytools.d/lepton-armada"
ARMADA_LAUNCH_WRAPPER = "/usr/libexec/armada/armada-game-launch"
SUPPORTED_EXTENSIONS = (".xapk", ".apkm", ".apks", ".apk")
UNSUPPORTED_COMPATDATA_FS_TYPES = frozenset({"vfat", "exfat", "fat32", "msdos", "ntfs", "ntfs3"})


def _detect_fs_type(path: Path) -> str:
    """Detect filesystem type for a path via /proc/mounts (longest mount-point match)."""
    try:
        target = os.path.realpath(str(path))
        best_mount = ""
        best_fs = ""
        with open("/proc/mounts", "r", encoding="utf-8") as fh:
            for line in fh:
                parts = line.split()
                if len(parts) < 3:
                    continue
                mount_point = parts[1].replace("\\040", " ")
                fs_type = parts[2]
                if target == mount_point or (
                    mount_point == "/" or target.startswith(mount_point.rstrip("/") + "/")
                ):
                    if len(mount_point) > len(best_mount):
                        best_mount = mount_point
                        best_fs = fs_type
        return best_fs
    except OSError:
        return ""

# Matches ArmadaOS liblepton-armada.sh: [[ "${NAME}" =~ ^[A-Za-z0-9_.-]+\.apk$ ]]
VALID_LEPTON_APK_NAME = re.compile(r"^[A-Za-z0-9_.-]+\.apk$")
PACKAGE_NAME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9_]*(\.[A-Za-z0-9_]+)+$")

# ABIs that are incompatible with ARM64 ArmadaOS handhelds
INCOMPATIBLE_ABI_PATTERNS = (
    re.compile(r"(^|[._-])x86_64([._-]|\.apk$)", re.I),
    re.compile(r"(^|[._-])x86([._-]|\.apk$)", re.I),
    re.compile(r"(^|[._-])mips(64)?([._-]|\.apk$)", re.I),
)
ARM64_PATTERN = re.compile(r"(^|[._-])arm64[-_]?v8a([._-]|\.apk$)", re.I)
ARM32_PATTERN = re.compile(r"(^|[._-])armeabi[-_]?v7a([._-]|\.apk$)", re.I)


def _sanitize_apk_filename(raw_name: str, used_names: set) -> str:
    """Sanitize a split APK filename to satisfy Lepton's ^[A-Za-z0-9_.-]+\\.apk$ rule."""
    base = Path(raw_name).name
    if not base.lower().endswith(".apk"):
        base += ".apk"
    stem = base[:-4]
    stem = re.sub(r"[^A-Za-z0-9_.-]", "_", stem).strip("._-") or "split"
    candidate = f"{stem}.apk"
    if candidate == "base.apk":
        candidate = "split_base.apk"
    idx = 1
    while candidate in used_names or not VALID_LEPTON_APK_NAME.fullmatch(candidate):
        candidate = f"{stem}_{idx}.apk"
        idx += 1
    used_names.add(candidate)
    return candidate


def _sanitize_package_dir(name: str) -> str:
    """Produce a safe directory name for ~/Applications/Android/<dir>."""
    cleaned = re.sub(r"[^A-Za-z0-9_.-]", "_", name.strip()).strip("._-")
    return cleaned or "android_app"


def _is_valid_apk_bytes(zf: zipfile.ZipFile, member: str) -> bool:
    """Quickly verify a zip member is itself a valid APK (ZIP with AndroidManifest.xml)."""
    try:
        with zf.open(member) as inner_stream:
            with zipfile.ZipFile(inner_stream) as inner_zip:
                return "AndroidManifest.xml" in inner_zip.namelist()
    except (zipfile.BadZipFile, OSError, KeyError):
        return False


def _filter_arm64_splits(split_members: List[str]) -> Tuple[List[str], List[str]]:
    """
    Filter out x86/x86_64/mips ABI splits on ARM64 ArmadaOS.
    If both arm64-v8a and armeabi-v7a splits exist, keep arm64-v8a and drop armeabi-v7a.
    Returns (kept_members, skipped_members).
    """
    has_arm64 = any(ARM64_PATTERN.search(Path(m).name) for m in split_members)
    kept: List[str] = []
    skipped: List[str] = []
    for member in split_members:
        fname = Path(member).name
        if any(pat.search(fname) for pat in INCOMPATIBLE_ABI_PATTERNS):
            skipped.append(member)
            continue
        if has_arm64 and ARM32_PATTERN.search(fname):
            skipped.append(member)
            continue
        kept.append(member)
    return kept, skipped


def _apk_has_member(zf: zipfile.ZipFile, apk_member: str, inner_name: str) -> bool:
    try:
        with zf.open(apk_member) as inner_stream:
            with zipfile.ZipFile(inner_stream) as inner_zip:
                return inner_name in inner_zip.namelist()
    except (zipfile.BadZipFile, OSError, KeyError):
        return False


def _apk_manifest_has_launcher(zf: zipfile.ZipFile, apk_member: str) -> bool:
    """Check if binary AndroidManifest.xml mentions MAIN/LAUNCHER (UTF-8 or UTF-16LE)."""
    try:
        with zf.open(apk_member) as inner_stream:
            with zipfile.ZipFile(inner_stream) as inner_zip:
                raw = inner_zip.read("AndroidManifest.xml")
                return (
                    b"android.intent.action.MAIN" in raw
                    or "android.intent.action.MAIN".encode("utf-16le") in raw
                )
    except (zipfile.BadZipFile, OSError, KeyError):
        return False


def _detect_base_apk(
    zf: zipfile.ZipFile,
    apk_members: List[str],
    manifest: Optional[Dict[str, Any]],
    package_name: Optional[str],
) -> str:
    """Determine which APK member in a bundle is the base APK."""
    if not apk_members:
        raise ValueError("Bundle contains no APK files")
    if len(apk_members) == 1:
        return apk_members[0]

    # 1. Explicit XAPK manifest.json split_apks with id == "base"
    if manifest and isinstance(manifest.get("split_apks"), list):
        for entry in manifest["split_apks"]:
            if isinstance(entry, dict) and entry.get("id") == "base":
                target = entry.get("file", "")
                for m in apk_members:
                    if m == target or Path(m).name == Path(target).name:
                        return m

    # 2. Exact base.apk or base-master.apk
    for preferred in ("base.apk", "base-master.apk"):
        for m in apk_members:
            if Path(m).name.lower() == preferred:
                return m

    # 3. <package_name>.apk or <package_name>-<version>.apk (e.g. com.HoYoverse.Nap-388.apk)
    if package_name:
        pkg_lower = package_name.lower()
        for m in apk_members:
            fname = Path(m).name.lower()
            if fname == f"{pkg_lower}.apk" or fname.startswith(f"{pkg_lower}-"):
                return m

    # 4. Content-based detection: base APK has AndroidManifest.xml with MAIN action and/or classes.dex
    #    whereas asset packs and config splits do not.
    non_config = [
        m
        for m in apk_members
        if not re.match(r"^(split_)?config\.", Path(m).name, re.I)
        and not Path(m).name.lower().startswith("split_")
    ]
    candidates = non_config if non_config else apk_members

    launcher_apks = [m for m in candidates if _apk_manifest_has_launcher(zf, m)]
    if len(launcher_apks) == 1:
        return launcher_apks[0]
    if launcher_apks:
        candidates = launcher_apks

    dex_apks = [m for m in candidates if _apk_has_member(zf, m, "classes.dex")]
    if len(dex_apks) == 1:
        return dex_apks[0]
    if dex_apks:
        candidates = dex_apks

    return candidates[0]


def _read_json_member(zf: zipfile.ZipFile, name: str) -> Optional[Dict[str, Any]]:
    try:
        with zf.open(name) as fh:
            data = json.load(fh)
            return data if isinstance(data, dict) else None
    except (KeyError, json.JSONDecodeError, UnicodeDecodeError):
        return None


def _friendly_name_from_path(file_path: Path) -> str:
    stem = file_path.stem
    cleaned = re.sub(r"[-_.]+", " ", stem).strip()
    return cleaned or file_path.name


class SplitApkInstaller:
    """Manages inspecting, extracting, installing, and uninstalling split APKs for ArmadaOS Lepton."""

    def __init__(
        self,
        apps_root: Optional[Path] = None,
        state_file: Optional[Path] = None,
        compat_tool_dir: str = ANDROID_COMPAT_TOOL_DIR,
    ) -> None:
        home = Path(os.environ.get("HOME", str(Path.home())))
        self.apps_root = Path(apps_root) if apps_root else (home / "Applications" / "Android")
        default_state = home / ".local" / "share" / "xapk-installer-armadaos" / "installed.json"
        self.state_file = Path(state_file) if state_file else default_state
        self.compat_tool_dir = compat_tool_dir

    def check_environment(self) -> Dict[str, Any]:
        """Check whether ArmadaOS Lepton compatibility tool is present."""
        home = Path(os.environ.get("HOME", str(Path.home())))
        downloads = home / "Downloads"
        lepton_available = os.path.isdir(self.compat_tool_dir)
        return {
            "leptonAvailable": lepton_available,
            "compatTool": ANDROID_COMPAT_TOOL,
            "compatToolDir": self.compat_tool_dir,
            "appsRoot": str(self.apps_root),
            "defaultBrowsePath": str(downloads if downloads.is_dir() else home),
        }

    def _load_state(self) -> Dict[str, Dict[str, Any]]:
        if not self.state_file.is_file():
            return {}
        try:
            with open(self.state_file, "r", encoding="utf-8") as fh:
                data = json.load(fh)
                return data if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _save_state(self, state: Dict[str, Dict[str, Any]]) -> None:
        self.state_file.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = self.state_file.with_suffix(".json.tmp")
        with open(tmp_path, "w", encoding="utf-8") as fh:
            json.dump(state, fh, indent=2)
        os.replace(tmp_path, self.state_file)

    def list_storage_targets(self) -> List[Dict[str, Any]]:
        """List available storage locations (Internal + deduplicated mounted SD cards)."""
        targets: List[Dict[str, Any]] = []
        seen_devs: set = set()
        seen_realpaths: set = set()

        def _add_target(target_id: str, label: str, apps_dir: Path, probe_path: Path) -> None:
            real_probe = os.path.realpath(str(probe_path))
            if real_probe in seen_realpaths:
                return
            try:
                dev = os.stat(real_probe).st_dev
            except OSError:
                return
            if dev in seen_devs:
                return
            seen_devs.add(dev)
            seen_realpaths.add(real_probe)

            free_bytes = 0
            total_bytes = 0
            try:
                usage = shutil.disk_usage(real_probe)
                free_bytes = usage.free
                total_bytes = usage.total
            except OSError:
                pass
            fs_type = _detect_fs_type(Path(real_probe))
            supports_compatdata = fs_type.lower() not in UNSUPPORTED_COMPATDATA_FS_TYPES
            targets.append(
                {
                    "id": target_id,
                    "label": label,
                    "path": str(apps_dir),
                    "freeBytes": free_bytes,
                    "totalBytes": total_bytes,
                    "fsType": fs_type,
                    "supportsCompatData": supports_compatdata,
                }
            )

        # 1. Internal storage (default ~/Applications/Android)
        home = Path(os.environ.get("HOME", str(Path.home())))
        _add_target("internal", "Internal Storage", self.apps_root, home)

        # 2. Mounted SD cards / removable media under /run/media/<user>/* first, then /run/media/*
        user = os.environ.get("USER") or home.name
        media_roots = [Path("/run/media") / user, Path("/run/media")]
        for media_root in media_roots:
            if not media_root.is_dir():
                continue
            try:
                for mount in sorted(media_root.iterdir(), key=lambda p: p.name.lower()):
                    if not mount.is_dir() or mount.name == user:
                        continue
                    if not os.access(mount, os.W_OK):
                        continue
                    _add_target(
                        f"sd:{mount.name}",
                        f"SD / {mount.name}",
                        mount / "Applications" / "Android",
                        mount,
                    )
            except PermissionError:
                pass

        return targets

    def _find_existing_app(self, package_name: str) -> Optional[Dict[str, Any]]:
        """Find an already-installed app matching packageName or sanitized id."""
        state = self._load_state()
        pkg_id = _sanitize_package_dir(package_name)
        if pkg_id in state and Path(state[pkg_id].get("baseApk", "")).is_file():
            return state[pkg_id]
        pkg_lower = package_name.lower()
        for record in state.values():
            if (
                str(record.get("packageName", "")).lower() == pkg_lower
                and Path(record.get("baseApk", "")).is_file()
            ):
                return record
        return None

    def inspect_bundle(self, path_str: str) -> Dict[str, Any]:
        """Inspect a .xapk, .apkm, .apks, or .apk file and return metadata without installing."""
        bundle_path = Path(path_str)
        if not bundle_path.is_file():
            raise FileNotFoundError(f"File not found: {path_str}")

        ext = bundle_path.suffix.lower()
        if ext not in SUPPORTED_EXTENSIONS:
            raise ValueError(
                f"Unsupported file type '{ext}'. Supported: {', '.join(SUPPORTED_EXTENSIONS)}"
            )

        file_size = bundle_path.stat().st_size

        if ext == ".apk":
            try:
                with zipfile.ZipFile(bundle_path, "r") as zf:
                    if "AndroidManifest.xml" not in zf.namelist():
                        raise ValueError("Invalid APK: missing AndroidManifest.xml")
            except zipfile.BadZipFile:
                raise ValueError("Invalid APK: file is not a valid ZIP archive") from None

            apk_meta = extract_apk_metadata_from_path(bundle_path)
            package_name = apk_meta.get("package") or _sanitize_package_dir(bundle_path.stem)
            app_name = apk_meta.get("label") or _friendly_name_from_path(bundle_path)
            version = apk_meta.get("versionName") or apk_meta.get("versionCode") or ""
            existing = self._find_existing_app(package_name)

            return {
                "path": str(bundle_path),
                "format": "apk",
                "name": app_name,
                "packageName": package_name,
                "version": version,
                "baseApk": bundle_path.name,
                "splitApks": [],
                "skippedSplits": [],
                "obbFiles": [],
                "totalSize": file_size,
                "hasIcon": False,
                "existingApp": existing,
            }

        try:
            zf = zipfile.ZipFile(bundle_path, "r")
        except zipfile.BadZipFile:
            raise ValueError(f"Invalid {ext} archive: not a valid ZIP file") from None

        with zf:
            names = [n for n in zf.namelist() if not n.endswith("/")]
            manifest = _read_json_member(zf, "manifest.json")
            apkm_info = _read_json_member(zf, "info.json")

            package_name = None
            app_name = None
            version = ""

            if manifest:
                package_name = manifest.get("package_name") or manifest.get("package")
                app_name = manifest.get("name")
                version = str(manifest.get("version_name") or manifest.get("version_code") or "")
            elif apkm_info:
                package_name = apkm_info.get("pname") or apkm_info.get("package_name")
                app_name = apkm_info.get("app_name") or apkm_info.get("name")
                version = str(
                    apkm_info.get("release_version") or apkm_info.get("release_versioncode") or ""
                )

            apk_members = [n for n in names if n.lower().endswith(".apk")]
            if not apk_members:
                raise ValueError(f"No APK files found inside {bundle_path.name}")

            base_member = _detect_base_apk(zf, apk_members, manifest, package_name)
            raw_splits = [m for m in apk_members if m != base_member]
            kept_splits, skipped_splits = _filter_arm64_splits(raw_splits)

            # Extract real package name, title, and version from base APK's AndroidManifest.xml
            apk_meta = extract_apk_metadata_from_zip(zf, base_member)
            if not package_name and apk_meta.get("package"):
                package_name = apk_meta["package"]
            if not app_name and apk_meta.get("label"):
                app_name = apk_meta["label"]
            if not version:
                version = apk_meta.get("versionName") or apk_meta.get("versionCode") or ""

            obb_members = [n for n in names if n.lower().endswith(".obb")]
            has_icon = any(Path(n).name.lower() == "icon.png" for n in names)

            if not package_name:
                # Fallback to sanitized filename + short hash so two unknown bundles don't collide
                h = hashlib.sha256(str(bundle_path).encode("utf-8")).hexdigest()[:8]
                package_name = f"{_sanitize_package_dir(bundle_path.stem)}_{h}"

            if not app_name:
                app_name = _friendly_name_from_path(bundle_path)

            existing = self._find_existing_app(str(package_name))

            return {
                "path": str(bundle_path),
                "format": ext.lstrip("."),
                "name": str(app_name),
                "packageName": str(package_name),
                "version": version,
                "baseApk": base_member,
                "splitApks": kept_splits,
                "skippedSplits": skipped_splits,
                "obbFiles": obb_members,
                "totalSize": file_size,
                "hasIcon": has_icon,
                "existingApp": existing,
            }

    def install_bundle(
        self,
        path_str: str,
        custom_name: Optional[str] = None,
        storage_root: Optional[str] = None,
    ) -> Dict[str, Any]:
        """
        Extract a split APK bundle (.xapk, .apkm, .apks) or standalone .apk into
        <storage_root>/<packageName>/ with base.apk, sanitized split APKs,
        .armada-apks manifest, and optional OBB files.
        If the package is already installed, updates it in-place while preserving steamAppId.
        """
        info = self.inspect_bundle(path_str)
        bundle_path = Path(path_str)
        existing = info.get("existingApp")
        is_update = existing is not None
        package_dir_name = existing["id"] if existing else _sanitize_package_dir(info["packageName"])
        app_name = (custom_name or info["name"]).strip() or info["name"]

        if storage_root:
            target_root = Path(storage_root)
        elif existing and existing.get("installDir"):
            target_root = Path(existing["installDir"]).parent
        else:
            target_root = self.apps_root

        target_root.mkdir(parents=True, exist_ok=True)
        dest_dir = target_root / package_dir_name
        old_install_dir = Path(existing["installDir"]) if existing and existing.get("installDir") else None
        moved_storage = bool(old_install_dir and old_install_dir.resolve() != dest_dir.resolve())

        # Stage in a sibling temporary directory on the same filesystem for atomic replacement
        staging_dir = Path(
            tempfile.mkdtemp(prefix=f".staging_{package_dir_name}_", dir=str(target_root))
        )
        os.chmod(staging_dir, 0o755)
        try:
            used_names = {"base.apk"}
            installed_splits: List[str] = []
            installed_obbs: List[str] = []

            if info["format"] == "apk":
                shutil.copy2(bundle_path, staging_dir / "base.apk")
            else:
                with zipfile.ZipFile(bundle_path, "r") as zf:
                    # 1. Extract base.apk
                    base_member = info["baseApk"]
                    if not _is_valid_apk_bytes(zf, base_member):
                        raise ValueError(f"Base APK '{base_member}' is not a valid APK")
                    with zf.open(base_member) as src, open(staging_dir / "base.apk", "wb") as dst:
                        shutil.copyfileobj(src, dst)

                    # 2. Extract split APKs with Lepton-safe filenames
                    for split_member in info["splitApks"]:
                        if not _is_valid_apk_bytes(zf, split_member):
                            continue
                        safe_name = _sanitize_apk_filename(split_member, used_names)
                        with (
                            zf.open(split_member) as src,
                            open(staging_dir / safe_name, "wb") as dst,
                        ):
                            shutil.copyfileobj(src, dst)
                        installed_splits.append(safe_name)

                    # 3. Extract OBB files (if any) into Android/obb/<package>/
                    for obb_member in info["obbFiles"]:
                        obb_filename = Path(obb_member).name
                        obb_dir = staging_dir / "Android" / "obb" / package_dir_name
                        obb_dir.mkdir(parents=True, exist_ok=True)
                        with (
                            zf.open(obb_member) as src,
                            open(obb_dir / obb_filename, "wb") as dst,
                        ):
                            shutil.copyfileobj(src, dst)
                        installed_obbs.append(obb_filename)

                    # 4. Extract icon.png if present
                    if info["hasIcon"]:
                        for member in zf.namelist():
                            if Path(member).name.lower() == "icon.png":
                                with (
                                    zf.open(member) as src,
                                    open(staging_dir / "icon.png", "wb") as dst,
                                ):
                                    shutil.copyfileobj(src, dst)
                                break

            # 5. Write .armada-apks if there are splits (always safe to write when splits > 0)
            if installed_splits:
                armada_apks_lines = ["base.apk"] + sorted(installed_splits)
                (staging_dir / ".armada-apks").write_text(
                    "\n".join(armada_apks_lines) + "\n", encoding="utf-8"
                )

            # Atomically replace destination directory
            backup_dir = None
            if dest_dir.exists():
                backup_dir = target_root / f".backup_{package_dir_name}_{int(time.time())}"
                os.replace(dest_dir, backup_dir)
            try:
                os.replace(staging_dir, dest_dir)
            except Exception:
                if backup_dir and backup_dir.exists():
                    os.replace(backup_dir, dest_dir)
                raise
            finally:
                if backup_dir and backup_dir.exists():
                    shutil.rmtree(backup_dir, ignore_errors=True)
        except Exception:
            shutil.rmtree(staging_dir, ignore_errors=True)
            raise

        # If the user moved an existing app to a different storage drive, clean up the old directory
        if moved_storage and old_install_dir and old_install_dir.is_dir():
            shutil.rmtree(old_install_dir, ignore_errors=True)

        # If installing on external/SD storage with a Linux filesystem (ext4/btrfs/etc.),
        # create a dedicated sibling .compatdata/<pkg> directory so Android's /data and
        # /storage/emulated/0 (in-game resource downloads) live on the SD card instead of
        # internal storage, while remaining untouched when the APK folder is updated.
        compat_data_path: Optional[str] = None
        is_external_storage = target_root.resolve() != self.apps_root.resolve()
        if is_external_storage:
            fs_type = _detect_fs_type(target_root)
            if fs_type.lower() not in UNSUPPORTED_COMPATDATA_FS_TYPES:
                compat_dir = target_root / ".compatdata" / package_dir_name
                compat_dir.mkdir(parents=True, exist_ok=True)
                os.chmod(compat_dir, 0o755)
                compat_data_path = str(compat_dir)

        base_apk_path = dest_dir / "base.apk"
        state = self._load_state()
        record = {
            "id": package_dir_name,
            "packageName": info["packageName"],
            "name": app_name,
            "version": info["version"],
            "format": info["format"],
            "installDir": str(dest_dir),
            "storageRoot": str(target_root),
            "compatDataPath": compat_data_path,
            "triggerFix": bool(existing.get("triggerFix", False)) if existing else False,
            "baseApk": str(base_apk_path),
            "splitCount": len(installed_splits),
            "obbCount": len(installed_obbs),
            "skippedSplits": len(info["skippedSplits"]),
            "installedAt": int(time.time()),
            "steamAppId": existing.get("steamAppId") if existing else None,
        }
        state[package_dir_name] = record
        self._save_state(state)

        return {
            "app": record,
            "launchSpec": self._make_launch_spec(record),
            "isUpdate": is_update,
            "movedStorage": moved_storage,
        }

    def set_trigger_fix(self, app_id: str, enabled: bool) -> Dict[str, Any]:
        """Toggle the uinput digital L2/R2 trigger bridge for an installed app."""
        state = self._load_state()
        record = state.get(app_id)
        if not record:
            raise ValueError(f"App not found: {app_id}")

        record["triggerFix"] = bool(enabled)
        state[app_id] = record
        self._save_state(state)

        return {
            "app": record,
            "launchSpec": self._make_launch_spec(record),
        }

    def enable_sd_compatdata(self, app_id: str) -> Dict[str, Any]:
        """Enable SD card STEAM_COMPAT_DATA_PATH for an existing app installed on external storage."""
        state = self._load_state()
        record = state.get(app_id)
        if not record:
            raise ValueError(f"App not found: {app_id}")

        storage_root = Path(record.get("storageRoot") or Path(record["installDir"]).parent)
        if storage_root.resolve() == self.apps_root.resolve():
            raise ValueError("App is installed on internal storage")

        fs_type = _detect_fs_type(storage_root)
        if fs_type and fs_type.lower() in UNSUPPORTED_COMPATDATA_FS_TYPES:
            raise ValueError(
                f"SD card filesystem '{fs_type}' does not support Linux overlayfs; format as ext4 or btrfs"
            )

        compat_dir = storage_root / ".compatdata" / app_id
        compat_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(compat_dir, 0o755)
        record["compatDataPath"] = str(compat_dir)
        record["storageRoot"] = str(storage_root)
        state[app_id] = record
        self._save_state(state)

        return {
            "app": record,
            "launchSpec": self._make_launch_spec(record),
        }

    def _make_launch_spec(self, record: Dict[str, Any]) -> Dict[str, Any]:
        has_wrapper = os.path.isfile(ARMADA_LAUNCH_WRAPPER)
        compat_data_path = record.get("compatDataPath")
        trigger_fix = bool(record.get("triggerFix", False))

        parts: List[str] = []
        if compat_data_path:
            parts.append(f"STEAM_COMPAT_DATA_PATH={shlex.quote(str(compat_data_path))}")
        if trigger_fix:
            bridge_script = Path(__file__).resolve().parent / "trigger_bridge.py"
            parts.append(f"python3 {shlex.quote(str(bridge_script))} --")
        if has_wrapper:
            parts.append(ARMADA_LAUNCH_WRAPPER)

        launch_options = (" ".join(parts) + " %command%") if parts else ""

        return {
            "name": record["name"],
            "exe": record["baseApk"],
            "startDir": record["installDir"],
            "launchOptions": launch_options,
            "compatTool": ANDROID_COMPAT_TOOL,
        }

    def list_installed(self) -> List[Dict[str, Any]]:
        """Return all apps installed by this plugin whose base.apk still exists."""
        state = self._load_state()
        result: List[Dict[str, Any]] = []
        changed = False
        for key, record in list(state.items()):
            if Path(record.get("baseApk", "")).is_file():
                result.append(
                    {
                        **record,
                        "launchSpec": self._make_launch_spec(record),
                    }
                )
            else:
                del state[key]
                changed = True
        if changed:
            self._save_state(state)
        result.sort(key=lambda r: r.get("installedAt", 0), reverse=True)
        return result

    def save_steam_appid(self, app_id: str, steam_appid: int) -> bool:
        """Persist the Steam non-Steam shortcut AppID for an installed app."""
        state = self._load_state()
        if app_id not in state:
            return False
        state[app_id]["steamAppId"] = int(steam_appid)
        self._save_state(state)
        return True

    def uninstall_app(self, app_id: str) -> Dict[str, Any]:
        """Remove an installed app directory, any SD compatdata directory, and its state record."""
        state = self._load_state()
        record = state.pop(app_id, None)
        if not record:
            return {"removed": False, "steamAppId": None}

        allowed_roots = [self.apps_root]
        if record.get("storageRoot"):
            allowed_roots.append(Path(record["storageRoot"]))
        for target in self.list_storage_targets():
            allowed_roots.append(Path(target["path"]))

        def _safe_rmtree(path_str: Optional[str]) -> None:
            if not path_str:
                return
            p = Path(path_str)
            if not p.exists():
                return
            resolved = p.resolve()
            for root in allowed_roots:
                try:
                    resolved.relative_to(root.resolve())
                    if p.is_dir():
                        shutil.rmtree(p, ignore_errors=True)
                    break
                except ValueError:
                    continue

        _safe_rmtree(record.get("installDir"))
        _safe_rmtree(record.get("compatDataPath"))

        self._save_state(state)
        return {"removed": True, "steamAppId": record.get("steamAppId")}

    def list_directory(self, path_str: Optional[str] = None) -> Dict[str, Any]:
        """List directories and supported split-APK files for the Decky file browser."""
        home = Path(os.environ.get("HOME", str(Path.home())))
        if not path_str:
            downloads = home / "Downloads"
            target = downloads if downloads.is_dir() else home
        else:
            target = Path(path_str)

        if not target.is_dir():
            target = home

        entries: List[Dict[str, Any]] = []
        try:
            for item in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
                if item.name.startswith("."):
                    continue
                if item.is_dir():
                    entries.append(
                        {
                            "name": item.name,
                            "path": str(item),
                            "isDir": True,
                            "size": 0,
                        }
                    )
                elif item.is_file() and item.suffix.lower() in SUPPORTED_EXTENSIONS:
                    try:
                        size = item.stat().st_size
                    except OSError:
                        size = 0
                    entries.append(
                        {
                            "name": item.name,
                            "path": str(item),
                            "isDir": False,
                            "size": size,
                            "ext": item.suffix.lower().lstrip("."),
                        }
                    )
        except PermissionError:
            pass

        # Quick-access roots (Downloads, Home, SD cards)
        quick_paths: List[Dict[str, str]] = []
        if (home / "Downloads").is_dir():
            quick_paths.append({"label": "Downloads", "path": str(home / "Downloads")})
        quick_paths.append({"label": "Home", "path": str(home)})
        user = os.environ.get("USER") or home.name
        sd_root = Path("/run/media") / user
        if sd_root.is_dir():
            quick_paths.append({"label": "SD Cards", "path": str(sd_root)})

        parent = str(target.parent) if target.parent != target else None
        return {
            "currentPath": str(target),
            "parentPath": parent,
            "entries": entries,
            "quickPaths": quick_paths,
        }
