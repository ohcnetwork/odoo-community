"""Check release metadata and produce reproducible, source-only Odoo add-on archives."""

import ast
import csv
import sys
from pathlib import Path
from xml.etree import ElementTree
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

ROOT = Path(__file__).resolve().parents[1]
ADDONS = ("care_connector", "care_inventory", "care_l10n_in", "account_discounts", "cash_denomination")


def check(addon):
    folder = ROOT / addon
    manifest = ast.literal_eval((folder / "__manifest__.py").read_text())
    if not manifest["installable"] or not manifest["version"].startswith("20.0."):
        raise ValueError(f"Invalid Odoo version or installability for {addon}")
    for key in ("name", "summary", "author", "license", "website"):
        if not manifest.get(key):
            raise ValueError(f"{addon} lacks {key}")
    for dep in manifest["depends"]:
        if (ROOT / dep / "__manifest__.py").exists() and dep not in ADDONS:
            raise ValueError(f"Missing local dependency {dep}")
    for filename in [
        *manifest["data"],
        *manifest.get("images", []),
        "__init__.py",
        "static/description/index.html",
        "static/description/icon.png",
    ]:
        if not (folder / filename).is_file():
            raise FileNotFoundError(folder / filename)
    for path in sorted(folder.rglob("*")):
        if not path.is_file() or any(
            part.startswith(".") or part == "__pycache__" for part in path.relative_to(ROOT).parts
        ):
            continue
        if path.is_symlink() or path.suffix not in {
            ".py",
            ".xml",
            ".rst",
            ".md",
            ".html",
            ".png",
            ".csv",
            ".po",
            ".pot",
        }:
            raise ValueError(f"Unexpected file {path}")
        if path.suffix == ".py":
            ast.parse(path.read_text())
        elif path.suffix == ".xml":
            ElementTree.parse(path)
        elif path.suffix == ".csv":
            with path.open(newline="") as stream:
                records = csv.reader(stream)
                header = next(records)
                if any(len(row) != len(header) for row in records if row):
                    raise ValueError(f"Invalid CSV row in {path}")
        yield path


def build(dest):
    sources = {name: list(check(name)) for name in ADDONS}
    dest.mkdir(exist_ok=True, parents=True)
    for name, files in {**sources, "care-odoo-20": sum(sources.values(), [])}.items():
        archive = dest / f"{name}.zip"
        with ZipFile(archive, "w") as output:
            for file in files:
                entry = ZipInfo(file.relative_to(ROOT).as_posix())
                entry.external_attr = 0o100644 << 16
                output.writestr(entry, file.read_bytes(), compress_type=ZIP_DEFLATED)
        with ZipFile(archive) as output:
            if damaged := output.testzip():
                raise ValueError(f"Invalid ZIP entry {damaged}")
        print(archive)


if __name__ == "__main__":
    build(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist")
