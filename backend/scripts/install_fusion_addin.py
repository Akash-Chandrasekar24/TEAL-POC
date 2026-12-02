"""Install (or update) the TealCam add-in in Autodesk Fusion: the folder Fusion loads add-ins from gets TealCam/ with TealCam.py (the
inbox watcher), its manifest and fusion_script.py. Run again after changing the script: the add-in reloads it before every job.

    ..\\.venv\\Scripts\\python scripts\\install_fusion_addin.py [--to <AddIns folder>]

Then in Fusion: Utilities > Add-Ins > Scripts and Add-Ins > Add-Ins > TealCam > Run, and tick Run on Startup (first install only)."""
import argparse
import json
import os
import shutil
import sys
import uuid
from pathlib import Path

SRC = Path(__file__).resolve().parents[1] / "app" / "integrations" / "fusion"
NAME = "TealCam"


def default_folder() -> Path:
    if sys.platform == "win32":
        return Path(os.environ["APPDATA"]) / "Autodesk" / "Autodesk Fusion 360" / "API" / "AddIns"
    return Path.home() / "Library" / "Application Support" / "Autodesk" / "Autodesk Fusion 360" / "API" / "AddIns"


def install(addins: Path) -> Path:
    target = addins / NAME
    target.mkdir(parents=True, exist_ok=True)
    shutil.copy2(SRC / "fusion_addin.py", target / f"{NAME}.py")             # Fusion runs <folder>/<folder>.py
    shutil.copy2(SRC / "fusion_script.py", target / "fusion_script.py")
    shutil.copy2(SRC / "fusion_planner.py", target / "fusion_planner.py")     # the plan is made inside Fusion
    manifest = target / f"{NAME}.manifest"
    old = json.loads(manifest.read_text(encoding="utf-8")) if manifest.is_file() else {}
    manifest.write_text(json.dumps({"autodeskProduct": "Fusion", "type": "addin", "id": old.get("id") or str(uuid.uuid4()), "author": "",
                                    "description": {"": "Runs the CAM jobs the drawing app sends (inbox folder)"}, "version": "1.0.0",
                                    "runOnStartup": True, "supportedOS": "windows|mac", "editEnabled": True}, indent=1), encoding="utf-8")
    return target


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--to", type=Path, default=None, help="Fusion's AddIns folder (default: the usual one for this user)")
    a = ap.parse_args()
    folder = a.to or default_folder()
    if not a.to and not folder.parent.is_dir():
        sys.exit(f"Fusion's API folder was not found ({folder.parent}): is Fusion installed for this user? Pass --to <AddIns folder>.")
    print("installed:", install(folder))
