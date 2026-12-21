from __future__ import annotations

import base64
import hashlib
import json
import plistlib
import shutil
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import verify_artifacts as va  # noqa: E402


def _future_ms(days: int = 7) -> int:
    import time

    return int(time.time() * 1000) + days * 86400 * 1000


def _demo_token(access_token: str = "unit-test-demo-token", expires_at: int | None = None) -> bytes:
    return json.dumps(
        {"accessToken": access_token, "expiresAt": expires_at if expires_at is not None else _future_ms()}
    ).encode("utf-8")


def _demo_config(base_url: str = va.DEFAULT_BASE_URL, token_file: str = va.DEMO_TOKEN) -> bytes:
    return json.dumps({"baseUrl": base_url, "tokenFile": token_file}).encode("utf-8")


def _write_win_zip(
    path: Path,
    version: str,
    token: bytes | None = None,
    config: bytes | None = None,
    app_config: bytes = b"{}\n",
    entries: dict[str, bytes] | None = None,
) -> None:
    files = entries or {
        "MiQroForge Desktop.exe": b"exe",
        "resources/miqi-bridge.exe": b"bridge",
        "resources/app.asar": b"asar",
        "resources/app-update.yml": b"provider: github\n",
        f"resources/{va.DEMO}/{va.DEMO_TOKEN}": token if token is not None else _demo_token(),
        f"resources/{va.DEMO}/{va.DEMO_CONFIG}": config if config is not None else _demo_config(),
        f"resources/{va.DEMO}/{va.DEMO_APP_CONFIG}": app_config,
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _write_mac_zip(
    path: Path,
    version: str,
    arch: str,
    token: bytes | None = None,
    plist_version: str | None = None,
    entries: dict[str, bytes] | None = None,
) -> None:
    app = "MiQroForge Desktop.app/Contents"
    plist = plistlib.dumps(
        {
            "CFBundleShortVersionString": plist_version or version,
            "CFBundleVersion": plist_version or version,
            "CFBundleIdentifier": "com.miqi.desktop",
        }
    )
    files = entries or {
        f"{app}/MacOS/MiQroForge Desktop": b"exe",
        f"{app}/Resources/miqi-bridge": b"bridge",
        f"{app}/Resources/app.asar": b"asar",
        f"{app}/Resources/app-update.yml": b"provider: github\n",
        f"{app}/Info.plist": plist,
        f"{app}/Resources/{va.DEMO}/{va.DEMO_TOKEN}": token if token is not None else _demo_token(),
        f"{app}/Resources/{va.DEMO}/{va.DEMO_CONFIG}": _demo_config(),
        f"{app}/Resources/{va.DEMO}/{va.DEMO_APP_CONFIG}": b"{}\n",
    }
    with zipfile.ZipFile(path, "w", zipfile.ZIP_DEFLATED) as zf:
        for name, data in files.items():
            zf.writestr(name, data)


def _sha512(path: Path) -> str:
    return base64.b64encode(hashlib.sha512(path.read_bytes()).digest()).decode("ascii")


def _write_latest_yml(path: Path, version: str, files: list[Path]) -> None:
    lines = [f"version: {version}", "files:"]
    for item in files:
        lines += [
            f"  - url: {item.name}",
            f"    sha512: {_sha512(item)}",
            f"    size: {item.stat().st_size}",
        ]
    lines += [
        f"path: {files[0].name}",
        f"sha512: {_sha512(files[0])}",
        "releaseDate: '2026-12-21T00:00:00.000Z'",
        "",
    ]
    path.write_text("\n".join(lines), encoding="utf-8")


def _large(path: Path) -> Path:
    path.write_bytes(b"\0" * (va.MIN_LARGE_FILE_BYTES + 1))
    return path


def _make_win_dist(root: Path, version: str = "1.2.3") -> None:
    setup = _large(root / f"MiQroForge.Desktop.Setup.{version}.exe")
    _large(root / f"MiQroForge.Desktop.{version}.exe")
    _large(root / f"MiQroForge.Desktop.{version}.msi")
    _write_win_zip(root / f"MiQroForge.Desktop-{version}-win.zip", version)
    _write_latest_yml(root / "latest.yml", version, [setup])


def _make_mac_dist(
    root: Path,
    version: str = "1.2.3",
    x64_token: bytes | None = None,
    arm64_token: bytes | None = None,
    arm64_plist_version: str | None = None,
) -> None:
    zips = [
        root / f"MiQroForge.Desktop-{version}-x64-mac.zip",
        root / f"MiQroForge.Desktop-{version}-arm64-mac.zip",
    ]
    _write_mac_zip(zips[0], version, "x64", token=x64_token)
    _write_mac_zip(
        zips[1],
        version,
        "arm64",
        token=arm64_token,
        plist_version=arm64_plist_version,
    )
    dmgs = [
        _large(root / f"MiQroForge.Desktop-{version}-x64.dmg"),
        _large(root / f"MiQroForge.Desktop-{version}-arm64.dmg"),
    ]
    _write_latest_yml(root / "latest-mac.yml", version, zips + dmgs)


class VerifyArtifactsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.root = Path(tempfile.mkdtemp(prefix="public-board-verify-"))

    def tearDown(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def test_valid_win_dist_passes(self) -> None:
        _make_win_dist(self.root)
        result = va.verify_win_dist(self.root)
        self.assertEqual(result["version"], "1.2.3")
        self.assertEqual(result["demo"]["baseUrl"], va.DEFAULT_BASE_URL)
        self.assertTrue(result["demo"]["accessToken"])

    def test_win_dist_accepts_electron_builder_local_names(self) -> None:
        _make_win_dist(self.root)
        renames = {
            "MiQroForge.Desktop.1.2.3.exe": "MiQroForge Desktop 1.2.3.exe",
            "MiQroForge.Desktop.1.2.3.msi": "MiQroForge Desktop 1.2.3.msi",
            "MiQroForge.Desktop-1.2.3-win.zip": "MiQroForge Desktop-1.2.3-win.zip",
        }
        for old, new in renames.items():
            (self.root / old).rename(self.root / new)
        result = va.verify_win_dist(self.root)
        self.assertEqual(result["version"], "1.2.3")
        self.assertTrue(result["demo"]["accessToken"])

    def test_win_dist_rejects_ambiguous_or_wrong_zip_name(self) -> None:
        _make_win_dist(self.root)
        shutil.copyfile(
            self.root / "MiQroForge.Desktop.1.2.3.exe",
            self.root / "MiQroForge Desktop 1.2.3.exe",
        )
        with self.assertRaisesRegex(va.VerificationError, "命名冲突"):
            va.verify_win_dist(self.root)
        (self.root / "MiQroForge Desktop 1.2.3.exe").unlink()
        (self.root / "MiQroForge.Desktop-1.2.3-win.zip").rename(
            self.root / "MiQroForge.Desktop-9.9.9-win.zip"
        )
        with self.assertRaisesRegex(va.VerificationError, "Windows zip 不存在"):
            va.verify_win_dist(self.root)
        with self.assertRaisesRegex(va.VerificationError, "Windows zip 名称不符合版本"):
            va._verify_win_zip(
                self.root / "MiQroForge.Desktop-9.9.9-win.zip",
                va.DEFAULT_BASE_URL,
                "1.2.3",
            )

    def test_win_zip_missing_demo_token_fails(self) -> None:
        _make_win_dist(self.root)
        zip_path = self.root / "MiQroForge.Desktop-1.2.3-win.zip"
        files = {
            "MiQroForge Desktop.exe": b"exe",
            "resources/miqi-bridge.exe": b"bridge",
            "resources/app.asar": b"asar",
            "resources/app-update.yml": b"x",
            f"resources/{va.DEMO}/{va.DEMO_CONFIG}": _demo_config(),
            f"resources/{va.DEMO}/{va.DEMO_APP_CONFIG}": b"{}\n",
        }
        with zipfile.ZipFile(zip_path, "w") as zf:
            for name, data in files.items():
                zf.writestr(name, data)
        with self.assertRaisesRegex(va.VerificationError, "缺少"):
            va.verify_win_dist(self.root)

    def test_win_zip_expired_or_empty_token_fails_without_leaking_token(self) -> None:
        _make_win_dist(self.root)
        zip_path = self.root / "MiQroForge.Desktop-1.2.3-win.zip"
        secret = "secret-token-must-not-leak"
        _write_win_zip(zip_path, "1.2.3", token=_demo_token(secret, expires_at=1))
        with self.assertRaises(va.VerificationError) as ctx:
            va.verify_win_dist(self.root)
        self.assertIn("已过期", str(ctx.exception))
        self.assertNotIn(secret, str(ctx.exception))
        _write_win_zip(zip_path, "1.2.3", token=_demo_token("   "))
        with self.assertRaisesRegex(va.VerificationError, "accessToken"):
            va.verify_win_dist(self.root)

    def test_demo_config_and_app_config_checked(self) -> None:
        _make_win_dist(self.root)
        zip_path = self.root / "MiQroForge.Desktop-1.2.3-win.zip"
        _write_win_zip(zip_path, "1.2.3", config=_demo_config("http://127.0.0.1:9999"))
        with self.assertRaisesRegex(va.VerificationError, "baseUrl"):
            va.verify_win_dist(self.root)
        _write_win_zip(zip_path, "1.2.3", config=_demo_config(token_file="other.json"))
        with self.assertRaisesRegex(va.VerificationError, "tokenFile"):
            va.verify_win_dist(self.root)
        _write_win_zip(zip_path, "1.2.3", app_config=b'{"agents": {}}\n')
        with self.assertRaisesRegex(va.VerificationError, "空对象"):
            va.verify_win_dist(self.root)

    def test_win_zip_missing_core_resource_fails(self) -> None:
        _make_win_dist(self.root)
        zip_path = self.root / "MiQroForge.Desktop-1.2.3-win.zip"
        entries = {
            "MiQroForge Desktop.exe": b"exe",
            f"resources/{va.DEMO}/{va.DEMO_TOKEN}": _demo_token(),
            f"resources/{va.DEMO}/{va.DEMO_CONFIG}": _demo_config(),
            f"resources/{va.DEMO}/{va.DEMO_APP_CONFIG}": b"{}\n",
        }
        _write_win_zip(zip_path, "1.2.3", entries=entries)
        with self.assertRaisesRegex(va.VerificationError, "缺少必要文件"):
            va.verify_win_dist(self.root)

    def test_win_metadata_hash_or_size_mismatch_fails(self) -> None:
        _make_win_dist(self.root)
        yml = self.root / "latest.yml"
        original = yml.read_text(encoding="utf-8")
        yml.write_text(original.replace("sha512: ", "sha512: AAAA", 1), encoding="utf-8")
        with self.assertRaisesRegex(va.VerificationError, "sha512"):
            va.verify_win_dist(self.root)
        yml.write_text(original.replace("size: ", "size: 1", 1), encoding="utf-8")
        with self.assertRaisesRegex(va.VerificationError, "大小"):
            va.verify_win_dist(self.root)

    def test_valid_mac_dist_passes(self) -> None:
        _make_mac_dist(self.root)
        result = va.verify_mac_dist(self.root)
        self.assertEqual(result["version"], "1.2.3")
        self.assertEqual(set(result["demos"]), {"x64", "arm64"})

    def test_mac_plist_version_mismatch_fails(self) -> None:
        _make_mac_dist(self.root, arm64_plist_version="9.9.9")
        with self.assertRaisesRegex(va.VerificationError, "Info.plist 版本不一致"):
            va.verify_mac_dist(self.root)

    def test_mac_tokens_must_match_between_architectures(self) -> None:
        _make_mac_dist(
            self.root,
            x64_token=_demo_token("token-x64"),
            arm64_token=_demo_token("token-arm64"),
        )
        with self.assertRaisesRegex(va.VerificationError, "内置 token 不一致"):
            va.verify_mac_dist(self.root)

    def test_release_dir_checks_version_tag_and_completeness(self) -> None:
        _make_win_dist(self.root)
        _make_mac_dist(self.root)
        result = va.verify_release_dir(self.root, tag="v1.2.3")
        self.assertEqual(result["version"], "1.2.3")
        with self.assertRaisesRegex(va.VerificationError, "tag 与产物版本不一致"):
            va.verify_release_dir(self.root, tag="v9.9.9")

    def test_missing_installer_or_dmg_fails(self) -> None:
        _make_win_dist(self.root)
        (self.root / "MiQroForge.Desktop.1.2.3.msi").unlink()
        with self.assertRaisesRegex(va.VerificationError, "MSI"):
            va.verify_win_dist(self.root)
        shutil.rmtree(self.root)
        self.root.mkdir()
        _make_mac_dist(self.root)
        (self.root / "MiQroForge.Desktop-1.2.3-arm64.dmg").unlink()
        with self.assertRaisesRegex(va.VerificationError, "资产不存在"):
            va.verify_mac_dist(self.root)

    def test_parser_handles_real_electron_builder_format(self) -> None:
        text = """version: 0.47.1
files:
  - url: MiQroForge.Desktop-0.47.1-x64-mac.zip
    sha512: YWJj
    size: 123
  - url: MiQroForge.Desktop-0.47.1-arm64.dmg
    sha512: ZGVm
    size: 456
path: MiQroForge.Desktop-0.47.1-x64-mac.zip
sha512: YWJj
releaseDate: '2026-12-21T14:04:57.603Z'
"""
        parsed = va.parse_electron_builder_yml(text, "latest-mac.yml")
        self.assertEqual(parsed["version"], "0.47.1")
        self.assertEqual([f["url"] for f in parsed["files"]], [
            "MiQroForge.Desktop-0.47.1-x64-mac.zip",
            "MiQroForge.Desktop-0.47.1-arm64.dmg",
        ])
        self.assertEqual(parsed["files"][1]["size"], "456")


if __name__ == "__main__":
    unittest.main()
