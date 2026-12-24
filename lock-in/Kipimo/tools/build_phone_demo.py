"""Build the in-browser phone demo: out/phone/index.html + out/phone/kipimo.json.

The page loads Pyodide (CPython compiled to WebAssembly) and runs this package
unchanged in the browser on synthetic data, so the dashboard can be tried on a
phone with no server. Nothing leaves the browser and nothing is sent to WhatsApp.

    python3 tools/build_phone_demo.py [OUT_DIR]
"""

from __future__ import annotations

import json
import shutil
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def build(out: Path) -> Path:
    out.mkdir(parents=True, exist_ok=True)
    files = {}
    for p in sorted((ROOT / "kipimo").rglob("*")):
        if p.is_file() and p.suffix in (".py", ".json") and "__pycache__" not in p.parts:
            files[p.relative_to(ROOT).as_posix()] = p.read_text(encoding="utf-8")
    (out / "kipimo.json").write_text(json.dumps(files), encoding="utf-8")
    shutil.copy(ROOT / "tools" / "phone_demo.html", out / "index.html")
    return out


if __name__ == "__main__":
    out = build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "out" / "phone")
    print(f"wrote {out}/index.html and kipimo.json")
