"""Collect redistributable text notices for the target selected by Cargo.lock."""
import json
import subprocess
from pathlib import Path

host = next(line.split(": ")[1] for line in subprocess.check_output(
    ["rustc", "-vV"], text=True).splitlines() if line.startswith("host:"))
packages = json.loads(subprocess.check_output(
    ["cargo", "metadata", "--locked", "--offline", "--format-version", "1",
     "--filter-platform", host]))["packages"]
notices = {}
for package in packages:
    if not package["source"]:
        continue
    name, version = package["name"], package["version"]
    label = f"{name} {version} ({package['license']})"
    base = Path(package["manifest_path"]).parent
    files = [p for p in base.iterdir() if p.name.upper().startswith(
        ("LICENSE", "LICENCE", "COPYING", "NOTICE", "COPYRIGHT", "THIRD-PARTY"))]
    if name == "aws-lc-sys":
        files.append(base / "aws-lc/LICENSE")
    if name == "cookie-factory":
        # The 0.3.3 crate declares MIT but omits its upstream LICENSES directory.
        authors = " and ".join(a.split("<")[0].strip() for a in package["authors"])
        text = "Copyright (c) " + authors + "\n\n" + Path("LICENSE").read_text().split("\n\n", 2)[2]
        notices.setdefault(text, []).append(label)
        continue
    if not files:
        raise SystemExit(f"Review missing license text for {label}")
    for item in sorted(files):
        for path in (sorted(item.rglob("*")) if item.is_dir() else [item]):
            if path.is_file():
                notices.setdefault(path.read_text(encoding="utf-8").strip(), []).append(label)
for text, names in notices.items():
    print("=" * 72, *sorted(set(names)), "", text, "", sep="\n")
