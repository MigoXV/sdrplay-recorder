#!/usr/bin/env python3
"""Enumerate SDRplay devices with SoapySDR."""

from __future__ import annotations

from typing import Any, Mapping

import SoapySDR  # type: ignore[import-not-found]


def format_kwargs(kwargs: Mapping[str, Any]) -> str:
    if not kwargs:
        return "(empty)"
    return ", ".join(f"{key}={value}" for key, value in sorted(kwargs.items()))


def main() -> int:
    print("== SDRplay devices ==")

    devices = list(SoapySDR.Device.enumerate({"driver": "sdrplay"}))
    if not devices:
        print("No SDRplay devices found.")
        return 0

    for index, device in enumerate(devices, start=1):
        print(f"[{index}] {format_kwargs(device)}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())
