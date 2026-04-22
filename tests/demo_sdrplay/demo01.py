#!/usr/bin/env python3
"""Enumerate SDRplay devices through the bundled SoapySDR runtime."""

from __future__ import annotations

import ctypes
import os
import sys
from pathlib import Path
from typing import Any, Mapping


REPO_ROOT = Path(__file__).resolve().parents[2]
BUNDLE_ROOT = REPO_ROOT / "tmp-workspace" / "soapysdr-sdrplay-bundle"


def configure_bundle(bundle_root: Path = BUNDLE_ROOT) -> None:
    """Make the relocatable SoapySDR/SDRplay bundle visible to this process."""
    if not bundle_root.exists():
        raise FileNotFoundError(f"SoapySDR bundle not found: {bundle_root}")

    lib_dir = bundle_root / "lib"
    python_dir = bundle_root / "python"
    plugin_dir = lib_dir / "SoapySDR" / "modules0.8"

    os.environ["SOAPY_SDR_ROOT"] = str(bundle_root)
    os.environ["SOAPY_SDR_PLUGIN_PATH"] = str(plugin_dir)
    os.environ["PATH"] = f"{bundle_root / 'bin'}:{os.environ.get('PATH', '')}"
    os.environ["LD_LIBRARY_PATH"] = f"{lib_dir}:{os.environ.get('LD_LIBRARY_PATH', '')}"

    # LD_LIBRARY_PATH is normally captured at process startup, so preload the
    # bundle libraries by absolute path before importing the SWIG extension.
    ctypes.CDLL(str(lib_dir / "libsdrplay_api.so"), mode=ctypes.RTLD_GLOBAL)
    ctypes.CDLL(str(lib_dir / "libSoapySDR.so"), mode=ctypes.RTLD_GLOBAL)

    if str(python_dir) not in sys.path:
        sys.path.insert(0, str(python_dir))


def format_kwargs(kwargs: Mapping[str, Any]) -> str:
    if not kwargs:
        return "(empty)"
    return ", ".join(f"{key}={value}" for key, value in sorted(kwargs.items()))


def print_modules(SoapySDR: Any) -> None:
    print("== SoapySDR runtime ==")
    print(f"python module: {Path(SoapySDR.__file__).resolve()}")
    print(f"SOAPY_SDR_ROOT: {os.environ['SOAPY_SDR_ROOT']}")
    print(f"SOAPY_SDR_PLUGIN_PATH: {os.environ['SOAPY_SDR_PLUGIN_PATH']}")

    try:
        modules = list(SoapySDR.listModules())
    except Exception as exc:
        print(f"modules: failed to list modules: {exc}")
        return

    print("modules:")
    if not modules:
        print("  (none)")
        return

    for module_path in modules:
        try:
            version = SoapySDR.getModuleVersion(module_path)
        except Exception:
            version = "unknown"
        print(f"  {module_path} ({version})")


def maybe_show_sdrplay_service_hint(bundle_root: Path) -> None:
    service = bundle_root / "bin" / "sdrplay_apiService"
    if service.exists():
        print()
        print("If enumeration hangs or fails, start the SDRplay API service in another shell:")
        print(f"  {service}")


def enumerate_devices(SoapySDR: Any) -> int:
    print()
    print("== SDRplay devices ==")

    try:
        devices = list(SoapySDR.Device.enumerate({"driver": "sdrplay"}))
    except Exception as exc:
        print(f"enumeration failed: {exc}")
        maybe_show_sdrplay_service_hint(BUNDLE_ROOT)
        return 2

    if not devices:
        print("No SDRplay devices found.")
        print("Check USB connection, permissions, and whether sdrplay_apiService is running.")
        maybe_show_sdrplay_service_hint(BUNDLE_ROOT)
        return 1

    for index, device in enumerate(devices, start=1):
        print(f"[{index}] {format_kwargs(device)}")

    return 0


def main() -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(line_buffering=True)

    configure_bundle()

    import SoapySDR  # type: ignore[import-not-found]

    print_modules(SoapySDR)
    return enumerate_devices(SoapySDR)


if __name__ == "__main__":
    raise SystemExit(main())
