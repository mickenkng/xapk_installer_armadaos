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


if __name__ == "__main__":
    unittest.main()
