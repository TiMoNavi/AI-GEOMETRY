#!/usr/bin/env python
"""Import an OBJ/STL mesh through the SolidWorks LoadFile4 mesh path."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, r"D:\model\solidworks-automation-skill\scripts")

import pythoncom
import win32com.client
from win32com.client import VARIANT

from sw_connect import create_empty_dispatch_variant, get_com_member, connect_solidworks
from sw_preflight import import_com_dependencies
from sw_import_mesh_reference import configure_mesh_import_preferences

import_com_dependencies()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mesh_path", type=Path)
    parser.add_argument("--units", choices=("mm", "cm", "m"), default="mm")
    parser.add_argument("--model-type", choices=("graphics", "surface", "solid"), default="graphics")
    args = parser.parse_args()

    mesh_path = args.mesh_path.resolve()
    if not mesh_path.is_file() or mesh_path.suffix.lower() not in {".obj", ".stl"}:
        raise FileNotFoundError(f"Expected an existing OBJ/STL file, got {mesh_path}")

    sw, _active = connect_solidworks(visible=True, wait_seconds=3)
    preferences = configure_mesh_import_preferences(
        sw,
        units=args.units,
        model_type=args.model_type,
        import_textures=False,
        as_ps_mesh=True,
        segmented=False,
    )
    dynamic_sw = win32com.client.dynamic.DumbDispatch(sw._oleobj_, "SldWorks.Application")
    errors = VARIANT(pythoncom.VT_BYREF | pythoncom.VT_I4, 0)
    model = dynamic_sw.LoadFile4(
        str(mesh_path),
        "r",
        create_empty_dispatch_variant(),
        errors,
    )
    if model is None:
        raise RuntimeError(f"LoadFile4 failed with error code {int(errors.value)}")

    print(json.dumps({
        "status": "ok",
        "mesh_path": str(mesh_path),
        "units": args.units,
        "model_type": args.model_type,
        "loadfile4_error_code": int(errors.value),
        "document_title": get_com_member(model, "GetTitle"),
        "document_type": get_com_member(model, "GetType"),
        "import_preferences": preferences,
    }, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
