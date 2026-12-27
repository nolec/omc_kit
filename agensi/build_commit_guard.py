"""Build deterministic standalone Commit Guard ZIP from selected OMC sources."""
from io import BytesIO
from pathlib import Path
from zipfile import ZipFile, ZipInfo

HERE = Path(__file__).resolve().parent
OUTPUT = HERE / "dist/omc-commit-guard.zip"
SCRIPTS = HERE.parent / "scripts"


def read(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Expected a regular file: {path}")
    return path.read_bytes().decode("utf-8")


def package(folder, script, source):
    data = source.encode()
    if len(data) >= 20 * 1024:
        raise ValueError(f"Review {script} size before packaging: {len(data)}")
    buffer = BytesIO()
    with ZipFile(buffer, "w") as archive:
        archive.writestr(ZipInfo("SKILL.md"), read(HERE / folder / "SKILL.md"))
        archive.writestr(ZipInfo("scripts/" + script), data)
    return buffer.getvalue()


def build():
    return package("commit-guard", "omc_scope_check.py", read(SCRIPTS / "omc_scope_check.py"))


if __name__ == "__main__":
    payload = build()
    OUTPUT.parent.mkdir(exist_ok=True)
    if not OUTPUT.exists() or OUTPUT.read_bytes() != payload:
        OUTPUT.write_bytes(payload)
    print(OUTPUT)
