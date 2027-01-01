import io
import json
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "py_modules"))

from split_apk_installer import ANDROID_COMPAT_TOOL, SplitApkInstaller


def _make_fake_apk_bytes(label: str = "app") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("AndroidManifest.xml", f"<manifest package='{label}'/>")
        zf.writestr("classes.dex", b"dex\n035\x00")
    return buf.getvalue()


class TestSplitApkInstaller(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.root = Path(self.tmp.name)
        self.apps_root = self.root / "Applications" / "Android"
        self.state_file = self.root / "state" / "installed.json"
        self.installer = SplitApkInstaller(
            apps_root=self.apps_root,
            state_file=self.state_file,
            compat_tool_dir=str(self.root / "lepton-armada"),
        )

    def tearDown(self) -> None:
        self.tmp.cleanup()

    def test_xapk_install_with_splits_obb_and_abi_filtering(self) -> None:
        xapk_path = self.root / "CoolGame_1.2.xapk"
        manifest = {
            "package_name": "com.example.coolgame",
            "name": "Cool Game",
            "version_name": "1.2.0",
            "split_apks": [
                {"id": "base", "file": "com.example.coolgame.apk"},
                {"id": "config.arm64_v8a", "file": "config.arm64_v8a.apk"},
                {"id": "config.armeabi_v7a", "file": "config.armeabi_v7a.apk"},
                {"id": "config.x86_64", "file": "config.x86_64.apk"},
                {"id": "config.en", "file": "config.en.apk"},
            ],
        }
        with zipfile.ZipFile(xapk_path, "w") as zf:
            zf.writestr("manifest.json", json.dumps(manifest))
            zf.writestr("com.example.coolgame.apk", _make_fake_apk_bytes("base"))
            zf.writestr("config.arm64_v8a.apk", _make_fake_apk_bytes("arm64"))
            zf.writestr("config.armeabi_v7a.apk", _make_fake_apk_bytes("arm32"))
            zf.writestr("config.x86_64.apk", _make_fake_apk_bytes("x86_64"))
            zf.writestr("config.en.apk", _make_fake_apk_bytes("en"))
            zf.writestr("Android/obb/com.example.coolgame/main.12.com.example.coolgame.obb", b"OBBDATA")
            zf.writestr("icon.png", b"\x89PNG\r\n\x1a\n")

        info = self.installer.inspect_bundle(str(xapk_path))
        self.assertEqual(info["packageName"], "com.example.coolgame")
        self.assertEqual(info["name"], "Cool Game")
        self.assertEqual(info["version"], "1.2.0")
        self.assertEqual(len(info["splitApks"]), 2)  # arm64_v8a + en
        self.assertEqual(len(info["skippedSplits"]), 2)  # armeabi_v7a + x86_64
        self.assertEqual(len(info["obbFiles"]), 1)

        res = self.installer.install_bundle(str(xapk_path))
        app = res["app"]
        spec = res["launchSpec"]

        dest = self.apps_root / "com.example.coolgame"
        self.assertTrue((dest / "base.apk").is_file())
        self.assertTrue((dest / "config.arm64_v8a.apk").is_file())
        self.assertTrue((dest / "config.en.apk").is_file())
        self.assertFalse((dest / "config.x86_64.apk").exists())
        self.assertTrue((dest / "Android" / "obb" / "com.example.coolgame" / "main.12.com.example.coolgame.obb").is_file())
        self.assertTrue((dest / "icon.png").is_file())

        armada_apks = (dest / ".armada-apks").read_text(encoding="utf-8").splitlines()
        self.assertEqual(armada_apks, ["base.apk", "config.arm64_v8a.apk", "config.en.apk"])

        self.assertEqual(spec["compatTool"], ANDROID_COMPAT_TOOL)
        self.assertEqual(spec["exe"], str(dest / "base.apk"))
        self.assertEqual(app["splitCount"], 2)
        self.assertEqual(app["obbCount"], 1)

        # Save Steam AppID & verify list_installed
        self.assertTrue(self.installer.save_steam_appid(app["id"], 123456789))
        listed = self.installer.list_installed()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["steamAppId"], 123456789)

        # Uninstall
        unres = self.installer.uninstall_app(app["id"])
        self.assertTrue(unres["removed"])
        self.assertEqual(unres["steamAppId"], 123456789)
        self.assertFalse(dest.exists())

    def test_apkm_install(self) -> None:
        apkm_path = self.root / "SampleApp.apkm"
        with zipfile.ZipFile(apkm_path, "w") as zf:
            zf.writestr(
                "info.json",
                json.dumps(
                    {
                        "pname": "org.test.sample",
                        "app_name": "Sample App",
                        "release_version": "3.4.5",
                    }
                ),
            )
            zf.writestr("base.apk", _make_fake_apk_bytes("base"))
            zf.writestr("split_config.arm64_v8a.apk", _make_fake_apk_bytes("arm64"))
            zf.writestr("split_config.xxhdpi.apk", _make_fake_apk_bytes("dpi"))

        res = self.installer.install_bundle(str(apkm_path))
        dest = self.apps_root / "org.test.sample"
        armada_apks = (dest / ".armada-apks").read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            armada_apks,
            ["base.apk", "split_config.arm64_v8a.apk", "split_config.xxhdpi.apk"],
        )
        self.assertEqual(res["app"]["name"], "Sample App")

    def test_apks_bundletool_with_spaces_sanitized(self) -> None:
        apks_path = self.root / "My Game.apks"
        with zipfile.ZipFile(apks_path, "w") as zf:
            zf.writestr("splits/base-master.apk", _make_fake_apk_bytes("base"))
            zf.writestr("splits/base arm64_v8a.apk", _make_fake_apk_bytes("arm64"))

        res = self.installer.install_bundle(str(apks_path))
        dest = Path(res["app"]["installDir"])
        armada_apks = (dest / ".armada-apks").read_text(encoding="utf-8").splitlines()
        self.assertEqual(armada_apks, ["base.apk", "base_arm64_v8a.apk"])

    def test_standalone_apk_install(self) -> None:
        apk_path = self.root / "Retro_App.apk"
        apk_path.write_bytes(_make_fake_apk_bytes("retro"))
        res = self.installer.install_bundle(str(apk_path))
        dest = Path(res["app"]["installDir"])
        self.assertTrue((dest / "base.apk").is_file())
        self.assertFalse((dest / ".armada-apks").exists())
        self.assertEqual(res["app"]["splitCount"], 0)

    def test_asset_pack_not_mistaken_for_base_apk(self) -> None:
        bundle_path = self.root / "com.hoyoverse.nap_388.xapk"

        def _make_asset_apk() -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr("AndroidManifest.xml", "<manifest split='AssetPack'/>")
                zf.writestr("assets/big.bin", b"0" * 1024)
            return buf.getvalue()

        def _make_real_base_apk() -> bytes:
            buf = io.BytesIO()
            with zipfile.ZipFile(buf, "w") as zf:
                zf.writestr(
                    "AndroidManifest.xml",
                    "<manifest><action name='android.intent.action.MAIN'/></manifest>",
                )
                zf.writestr("classes.dex", b"dex\n035\x00")
            return buf.getvalue()

        with zipfile.ZipFile(bundle_path, "w") as zf:
            # Alphabetically before com.HoYoverse.Nap-388.apk
            zf.writestr("AssetPack-388.apk", _make_asset_apk())
            zf.writestr("com.HoYoverse.Nap-388.apk", _make_real_base_apk())
            zf.writestr("config.arm64_v8a-388.apk", _make_asset_apk())

        res = self.installer.install_bundle(str(bundle_path))
        dest = Path(res["app"]["installDir"])
        armada_apks = (dest / ".armada-apks").read_text(encoding="utf-8").splitlines()
        self.assertEqual(
            armada_apks,
            ["base.apk", "AssetPack-388.apk", "config.arm64_v8a-388.apk"],
        )
        # Verify base.apk is the real base APK with classes.dex
        with zipfile.ZipFile(dest / "base.apk") as zf:
            self.assertIn("classes.dex", zf.namelist())

    def test_update_in_place_preserves_steam_appid(self) -> None:
        v1 = self.root / "Game_v1.apkm"
        v2 = self.root / "Game_v2.apkm"
        for path, ver in ((v1, "1.0"), (v2, "2.0")):
            with zipfile.ZipFile(path, "w") as zf:
                zf.writestr(
                    "info.json",
                    json.dumps({"pname": "com.example.upd", "app_name": "My Game", "release_version": ver}),
                )
                zf.writestr("base.apk", _make_fake_apk_bytes(ver))
                zf.writestr("split_config.arm64_v8a.apk", _make_fake_apk_bytes(ver))

        res1 = self.installer.install_bundle(str(v1))
        self.assertFalse(res1["isUpdate"])
        self.installer.save_steam_appid(res1["app"]["id"], 987654321)

        info2 = self.installer.inspect_bundle(str(v2))
        self.assertIsNotNone(info2["existingApp"])
        self.assertEqual(info2["existingApp"]["steamAppId"], 987654321)

        res2 = self.installer.install_bundle(str(v2))
        self.assertTrue(res2["isUpdate"])
        self.assertFalse(res2["movedStorage"])
        self.assertEqual(res2["app"]["version"], "2.0")
        self.assertEqual(res2["app"]["steamAppId"], 987654321)

    def test_install_to_sd_storage_and_uninstall(self) -> None:
        sd_root = self.root / "sd_card" / "Applications" / "Android"
        apk_path = self.root / "BigGame.apk"
        apk_path.write_bytes(_make_fake_apk_bytes("big"))

        res = self.installer.install_bundle(str(apk_path), storage_root=str(sd_root))
        dest = Path(res["app"]["installDir"])
        compat_dir = Path(res["app"]["compatDataPath"])
        self.assertTrue(str(dest).startswith(str(sd_root)))
        self.assertTrue((dest / "base.apk").is_file())
        self.assertTrue(compat_dir.is_dir())
        self.assertNotEqual(compat_dir.parent, dest)  # sibling .compatdata, not inside APK dir
        self.assertIn(f"STEAM_COMPAT_DATA_PATH={compat_dir}", res["launchSpec"]["launchOptions"])
        self.assertIn("%command%", res["launchSpec"]["launchOptions"])

        # Updating the app must preserve compatDataPath and its files
        marker = compat_dir / "external" / "downloaded_assets.bin"
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_bytes(b"BIGDATA")
        res2 = self.installer.install_bundle(str(apk_path), storage_root=str(sd_root))
        self.assertTrue(res2["isUpdate"])
        self.assertTrue(marker.is_file())

        # Uninstalling cleans up both APK folder and SD compatdata folder
        unres = self.installer.uninstall_app(res["app"]["id"])
        self.assertTrue(unres["removed"])
        self.assertFalse(dest.exists())
        self.assertFalse(compat_dir.exists())

    def test_set_trigger_fix_launch_options(self) -> None:
        apk_path = self.root / "ActionGame.apk"
        apk_path.write_bytes(_make_fake_apk_bytes("action"))
        res = self.installer.install_bundle(str(apk_path))
        app_id = res["app"]["id"]
        self.assertFalse(res["app"]["triggerFix"])
        self.assertNotIn("trigger_bridge.py", res["launchSpec"]["launchOptions"])

        enabled = self.installer.set_trigger_fix(app_id, True)
        self.assertTrue(enabled["app"]["triggerFix"])
        self.assertIn("trigger_bridge.py", enabled["launchSpec"]["launchOptions"])
        self.assertIn("%command%", enabled["launchSpec"]["launchOptions"])

        disabled = self.installer.set_trigger_fix(app_id, False)
        self.assertFalse(disabled["app"]["triggerFix"])
        self.assertNotIn("trigger_bridge.py", disabled["launchSpec"]["launchOptions"])


if __name__ == "__main__":
    unittest.main()
