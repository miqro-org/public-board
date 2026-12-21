#!/usr/bin/env python3
"""Verify packaged MiQroForge Desktop artifacts.

Works on local electron-builder output (`dist-new/`) or a directory of assets
downloaded from a public-board Release. Uses only the Python standard library so
it can run in every build job and in the public-board unit tests.

Checks include:
  - latest.yml / latest-mac.yml structure, filenames, sha512 and size;
  - required Windows / macOS installers and archives exist;
  - zip archives contain the app binary, bridge, app.asar and qraft-demo files;
  - bundled demo config/token are valid, non-expired and consistent across
    every zip archive;
  - macOS Info.plist version matches the artifact version.

The demo access token is intentionally never printed.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import plistlib
import sys
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import unquote

DEMO = "qraft-demo"
DEMO_TOKEN = "qraft-post-fallback-token.json"
DEMO_CONFIG = "qraft-post-fallback.json"
DEMO_APP_CONFIG = "config.json"
DEFAULT_BASE_URL = "http://192.168.40.70:8000/api"
MIN_LARGE_FILE_BYTES = 1024 * 1024
MAX_JSON_BYTES = 1024 * 1024


class VerificationError(Exception):
    pass


def _fail(message: str) -> None:
    raise VerificationError(message)


def _unquote(value: str) -> str:
    value = value.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def parse_electron_builder_yml(text: str, name: str) -> dict:
    """Parse the small YAML subset emitted by electron-builder for latest*.yml."""
    data: dict = {"files": []}
    current: dict | None = None
    in_files = False
    for raw in text.splitlines():
        if not raw.strip() or raw.lstrip().startswith("#"):
            continue
        stripped = raw.strip()
        indent = len(raw) - len(raw.lstrip())
        if indent == 0:
            in_files = False
            if stripped == "files:":
                in_files = True
                continue
            if ":" in stripped:
                key, value = stripped.split(":", 1)
                data[key.strip()] = _unquote(value)
                continue
        if in_files:
            if stripped.startswith("- "):
                current = {}
                data["files"].append(current)
                item = stripped[2:].strip()
                if ":" in item:
                    key, value = item.split(":", 1)
                    current[key.strip()] = _unquote(value)
            elif current is not None and ":" in stripped:
                key, value = stripped.split(":", 1)
                current[key.strip()] = _unquote(value)
    if not data.get("version"):
        _fail(f"{name}: 缺少 version")
    if not isinstance(data.get("files"), list) or not data["files"]:
        _fail(f"{name}: files 为空或无法解析")
    return data


def _safe_asset_name(url: str, metadata_name: str) -> str:
    decoded = unquote(url)
    if not decoded or "/" in decoded or "\\" in decoded or decoded in (".", ".."):
        _fail(f"{metadata_name}: 非法文件名 {url!r}")
    return decoded


def _sha512_b64(path: Path) -> str:
    digest = hashlib.sha512()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return base64.b64encode(digest.digest()).decode("ascii")


def _verify_metadata(dist_dir: Path, yml_name: str) -> tuple[dict, str, list[dict]]:
    yml_path = dist_dir / yml_name
    if not yml_path.is_file():
        _fail(f"{dist_dir}: 缺少 {yml_name}")
    meta = parse_electron_builder_yml(yml_path.read_text(encoding="utf-8"), yml_name)
    version = str(meta["version"]).strip()
    files = []
    seen: set[str] = set()
    for index, entry in enumerate(meta["files"]):
        if not isinstance(entry, dict) or not entry.get("url"):
            _fail(f"{yml_name}: files[{index}] 缺少 url")
        name = _safe_asset_name(str(entry["url"]), yml_name)
        if name in seen:
            _fail(f"{yml_name}: 重复的资产 {name}")
        seen.add(name)
        asset = dist_dir / name
        if not asset.is_file():
            _fail(f"{yml_name}: 资产不存在 {name}")
        if not entry.get("sha512"):
            _fail(f"{yml_name}: {name} 缺少 sha512")
        if entry.get("size") in (None, ""):
            _fail(f"{yml_name}: {name} 缺少 size")
        try:
            expected_size = int(str(entry["size"]))
        except ValueError:
            _fail(f"{yml_name}: {name} 的 size 不是整数: {entry.get('size')!r}")
        actual_size = asset.stat().st_size
        if actual_size != expected_size:
            _fail(f"{yml_name}: {name} 大小不一致（实际 {actual_size}，元数据 {expected_size}）")
        actual_sha = _sha512_b64(asset)
        if actual_sha != str(entry["sha512"]):
            _fail(f"{yml_name}: {name} 的 sha512 不一致")
        files.append({"url": str(entry["url"]), "name": name, "size": actual_size})
    if meta.get("path") and str(meta["path"]) != str(meta["files"][0]["url"]):
        _fail(f"{yml_name}: 顶层 path 与 files[0].url 不一致")
    if meta.get("sha512") and str(meta["sha512"]) != str(meta["files"][0].get("sha512")):
        _fail(f"{yml_name}: 顶层 sha512 与 files[0].sha512 不一致")
    return meta, version, files


def _read_member(zf: zipfile.ZipFile, name: str) -> bytes:
    try:
        info = zf.getinfo(name)
    except KeyError:
        _fail(f"{zf.filename}: 缺少 {name}")
    if info.file_size > MAX_JSON_BYTES:
        _fail(f"{zf.filename}: {name} 过大（{info.file_size} 字节）")
    return zf.read(info)


def _verify_demo_bundle(zf: zipfile.ZipFile, prefix: str, expected_base_url: str) -> dict:
    token_raw = _read_member(zf, f"{prefix}/{DEMO_TOKEN}")
    config_raw = _read_member(zf, f"{prefix}/{DEMO_CONFIG}")
    app_config_raw = _read_member(zf, f"{prefix}/{DEMO_APP_CONFIG}")
    token = json.loads(token_raw.decode("utf-8"))
    config = json.loads(config_raw.decode("utf-8"))
    app_config = json.loads(app_config_raw.decode("utf-8"))

    access_token = token.get("accessToken") if isinstance(token, dict) else None
    if not isinstance(access_token, str) or not access_token.strip():
        _fail(f"{zf.filename}: 内置 token 缺少 accessToken")
    expires_at = token.get("expiresAt") if isinstance(token, dict) else None
    if not isinstance(expires_at, (int, float)) or isinstance(expires_at, bool) or expires_at <= 0:
        _fail(f"{zf.filename}: 内置 token 缺少合法 expiresAt")
    now_ms = datetime.now(tz=timezone.utc).timestamp() * 1000
    if expires_at <= now_ms:
        expiry = datetime.fromtimestamp(expires_at / 1000, tz=timezone.utc).isoformat()
        _fail(f"{zf.filename}: 内置 token 已过期（expiresAt={expiry}）")

    if not isinstance(config, dict):
        _fail(f"{zf.filename}: qraft-post-fallback.json 不是对象")
    base_url = str(config.get("baseUrl", "")).strip()
    if base_url != expected_base_url:
        _fail(
            f"{zf.filename}: baseUrl 不符合预期（实际 {base_url!r}，期望 {expected_base_url!r}）"
        )
    token_file = str(config.get("tokenFile", "")).strip()
    if token_file != DEMO_TOKEN:
        _fail(f"{zf.filename}: tokenFile 应为 {DEMO_TOKEN}，实际 {token_file!r}")
    if app_config != {}:
        _fail(f"{zf.filename}: qraft-demo/config.json 应为空对象 {{}}")
    return {
        "accessToken": access_token.strip(),
        "baseUrl": base_url,
        "expiresAt": expires_at,
    }


def _verify_zip_structure(zf: zipfile.ZipFile) -> None:
    bad = zf.testzip()
    if bad:
        _fail(f"{zf.filename}: zip 条目校验失败 {bad}")


def _verify_win_zip(path: Path, expected_base_url: str, expected_version: str | None = None) -> dict:
    if not path.is_file():
        _fail(f"Windows zip 不存在: {path.name}")
    if expected_version:
        expected_names = {
            f"MiQroForge.Desktop-{expected_version}-win.zip",
            f"MiQroForge Desktop-{expected_version}-win.zip",
        }
        if path.name not in expected_names:
            _fail(
                f"Windows zip 名称不符合版本：期望 {' 或 '.join(sorted(expected_names))}，实际 {path.name}"
            )
    with zipfile.ZipFile(path) as zf:
        _verify_zip_structure(zf)
        names = set(zf.namelist())
        required = (
            "MiQroForge Desktop.exe",
            "resources/miqi-bridge.exe",
            "resources/app.asar",
            "resources/app-update.yml",
        )
        missing = [name for name in required if name not in names]
        if missing:
            _fail(f"{path.name}: 缺少必要文件 {', '.join(missing)}")
        return _verify_demo_bundle(zf, f"resources/{DEMO}", expected_base_url)


def _verify_mac_zip(
    path: Path,
    expected_base_url: str,
    expected_version: str,
    expected_arch: str,
) -> dict:
    if not path.is_file():
        _fail(f"macOS zip 不存在: {path.name}")
    expected_name = f"MiQroForge.Desktop-{expected_version}-{expected_arch}-mac.zip"
    if path.name != expected_name:
        _fail(f"macOS zip 名称不符合版本/架构：期望 {expected_name}，实际 {path.name}")
    app_root = "MiQroForge Desktop.app/Contents"
    with zipfile.ZipFile(path) as zf:
        _verify_zip_structure(zf)
        names = set(zf.namelist())
        required = (
            f"{app_root}/MacOS/MiQroForge Desktop",
            f"{app_root}/Resources/miqi-bridge",
            f"{app_root}/Resources/app.asar",
            f"{app_root}/Resources/app-update.yml",
            f"{app_root}/Info.plist",
        )
        missing = [name for name in required if name not in names]
        if missing:
            _fail(f"{path.name}: 缺少必要文件 {', '.join(missing)}")
        plist = plistlib.loads(_read_member(zf, f"{app_root}/Info.plist"))
        if plist.get("CFBundleShortVersionString") != expected_version:
            _fail(
                f"{path.name}: Info.plist 版本不一致（实际 {plist.get('CFBundleShortVersionString')!r}，期望 {expected_version!r}）"
            )
        if plist.get("CFBundleIdentifier") != "com.miqi.desktop":
            _fail(f"{path.name}: Info.plist bundle id 异常 {plist.get('CFBundleIdentifier')!r}")
        return _verify_demo_bundle(zf, f"{app_root}/Resources/{DEMO}", expected_base_url)


def _check_large_file(path: Path, label: str) -> None:
    if not path.is_file():
        _fail(f"{label} 不存在: {path.name}")
    if path.stat().st_size < MIN_LARGE_FILE_BYTES:
        _fail(f"{label} 大小异常: {path.name} ({path.stat().st_size} 字节)")


def _resolve_asset(dist_dir: Path, canonical_name: str, raw_name: str | None = None) -> Path:
    """electron-builder writes spaces in names, GitHub releases turn them into dots."""
    canonical = dist_dir / canonical_name
    if raw_name is None or raw_name == canonical_name:
        return canonical
    raw = dist_dir / raw_name
    if canonical.is_file() and raw.is_file():
        _fail(f"资产命名冲突：同时存在 {canonical_name} 与 {raw_name}")
    if raw.is_file():
        return raw
    return canonical


def verify_win_dist(
    dist_dir: Path,
    expected_base_url: str = DEFAULT_BASE_URL,
    expected_version: str | None = None,
) -> dict:
    _meta, version, files = _verify_metadata(dist_dir, "latest.yml")
    if expected_version and version != expected_version:
        _fail(f"latest.yml 版本不一致（实际 {version}，期望 {expected_version}）")
    setup_name = f"MiQroForge.Desktop.Setup.{version}.exe"
    if [item["name"] for item in files] != [setup_name]:
        _fail(f"latest.yml 应只包含 {setup_name}，实际 {[item['name'] for item in files]}")
    portable = f"MiQroForge.Desktop.{version}.exe"
    msi = f"MiQroForge.Desktop.{version}.msi"
    win_zip = f"MiQroForge.Desktop-{version}-win.zip"
    _check_large_file(dist_dir / setup_name, "NSIS 安装包")
    _check_large_file(
        _resolve_asset(dist_dir, portable, f"MiQroForge Desktop {version}.exe"),
        "便携版 exe",
    )
    _check_large_file(
        _resolve_asset(dist_dir, msi, f"MiQroForge Desktop {version}.msi"),
        "MSI 安装包",
    )
    demo = _verify_win_zip(
        _resolve_asset(dist_dir, win_zip, f"MiQroForge Desktop-{version}-win.zip"),
        expected_base_url,
        version,
    )
    return {"target": "win", "version": version, "files": files, "demo": demo}


def verify_mac_dist(
    dist_dir: Path,
    expected_base_url: str = DEFAULT_BASE_URL,
    expected_version: str | None = None,
) -> dict:
    _meta, version, files = _verify_metadata(dist_dir, "latest-mac.yml")
    if expected_version and version != expected_version:
        _fail(f"latest-mac.yml 版本不一致（实际 {version}，期望 {expected_version}）")
    expected_names = {
        f"MiQroForge.Desktop-{version}-x64-mac.zip",
        f"MiQroForge.Desktop-{version}-arm64-mac.zip",
        f"MiQroForge.Desktop-{version}-x64.dmg",
        f"MiQroForge.Desktop-{version}-arm64.dmg",
    }
    actual_names = {item["name"] for item in files}
    if actual_names != expected_names:
        _fail(
            f"latest-mac.yml 资产集合不符：期望 {sorted(expected_names)}，实际 {sorted(actual_names)}"
        )
    demos = {}
    for arch in ("x64", "arm64"):
        zip_path = dist_dir / f"MiQroForge.Desktop-{version}-{arch}-mac.zip"
        dmg_path = dist_dir / f"MiQroForge.Desktop-{version}-{arch}.dmg"
        _check_large_file(dmg_path, f"macOS {arch} dmg")
        demos[arch] = _verify_mac_zip(zip_path, expected_base_url, version, arch)
    if demos["x64"]["accessToken"] != demos["arm64"]["accessToken"]:
        _fail("x64 与 arm64 macOS 包内置 token 不一致")
    return {"target": "mac", "version": version, "files": files, "demo": demos["x64"], "demos": demos}


def verify_release_dir(
    root: Path,
    tag: str | None = None,
    expected_base_url: str = DEFAULT_BASE_URL,
) -> dict:
    win = verify_win_dist(root, expected_base_url)
    mac = verify_mac_dist(root, expected_base_url)
    if win["version"] != mac["version"]:
        _fail(f"latest.yml 与 latest-mac.yml 版本不一致：{win['version']} != {mac['version']}")
    version = win["version"]
    if tag is not None:
        tag_version = tag[1:] if tag.startswith("v") else tag
        if tag_version != version:
            _fail(f"Release tag 与产物版本不一致：tag={tag}，version={version}")
    if win["demo"]["accessToken"] != mac["demo"]["accessToken"]:
        _fail("Windows 与 macOS 包内置 token 不一致")
    expected_assets = {
        "latest.yml",
        "latest-mac.yml",
        f"MiQroForge.Desktop.Setup.{version}.exe",
        f"MiQroForge.Desktop.{version}.exe",
        f"MiQroForge.Desktop.{version}.msi",
        f"MiQroForge.Desktop-{version}-win.zip",
        f"MiQroForge.Desktop-{version}-x64-mac.zip",
        f"MiQroForge.Desktop-{version}-arm64-mac.zip",
        f"MiQroForge.Desktop-{version}-x64.dmg",
        f"MiQroForge.Desktop-{version}-arm64.dmg",
    }
    missing = sorted(name for name in expected_assets if not (root / name).is_file())
    if missing:
        _fail(f"Release 缺少资产：{', '.join(missing)}")
    return {"target": "release", "version": version, "win": win, "mac": mac}


def _describe_demo(demo: dict, label: str) -> str:
    expiry = datetime.fromtimestamp(demo["expiresAt"] / 1000, tz=timezone.utc).strftime(
        "%Y-%m-%dT%H:%M:%SZ"
    )
    return f"{label} demo account OK (baseUrl={demo['baseUrl']}, token valid until {expiry})"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Verify packaged MiQroForge Desktop artifacts")
    parser.add_argument("dist_dir", help="electron-builder output dir or downloaded release dir")
    parser.add_argument("--target", choices=("win", "mac", "release"), required=True)
    parser.add_argument("--tag", help="release tag (for --target release), e.g. v0.47.1")
    parser.add_argument("--expected-base-url", default=DEFAULT_BASE_URL)
    args = parser.parse_args(argv)
    root = Path(args.dist_dir)
    if not root.is_dir():
        print(f"[verify-artifacts] ERROR: 目录不存在: {root}", file=sys.stderr)
        return 1
    try:
        if args.target == "win":
            result = verify_win_dist(root, args.expected_base_url)
            print(f"[verify-artifacts] OK win {result['version']}")
            print(f"[verify-artifacts] {_describe_demo(result['demo'], 'windows zip')}")
            for item in result["files"]:
                print(f"[verify-artifacts] metadata OK: {item['name']} ({item['size']} bytes)")
        elif args.target == "mac":
            result = verify_mac_dist(root, args.expected_base_url)
            print(f"[verify-artifacts] OK mac {result['version']}")
            for arch in ("x64", "arm64"):
                print(f"[verify-artifacts] {_describe_demo(result['demos'][arch], f'mac {arch} zip')}")
            for item in result["files"]:
                print(f"[verify-artifacts] metadata OK: {item['name']} ({item['size']} bytes)")
        else:
            result = verify_release_dir(root, tag=args.tag, expected_base_url=args.expected_base_url)
            print(f"[verify-artifacts] OK release {result['version']}")
            print(f"[verify-artifacts] {_describe_demo(result['win']['demo'], 'windows zip')}")
            for arch in ("x64", "arm64"):
                print(
                    f"[verify-artifacts] "
                    f"{_describe_demo(result['mac']['demos'][arch], f'mac {arch} zip')}"
                )
            print("[verify-artifacts] demo token matches across all zip archives")
    except VerificationError as exc:
        print(f"[verify-artifacts] ERROR: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
