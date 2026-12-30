"""Install the twelve Figshare exports after checking every input digest."""
import argparse
from hashlib import file_digest
import json
from pathlib import Path
from shutil import copyfileobj
from tempfile import TemporaryDirectory
from urllib.request import urlopen
from zipfile import ZipFile

ROOT = Path(__file__).resolve().parent
URL = "https://ndownloader.figshare.com/files/73167325"


def verify(path, expected):
    with path.open("rb") as stream:
        if file_digest(stream, "sha256").hexdigest() != expected:
            raise ValueError(f"Unexpected contents in {path.name}")


def install(archive):
    target = ROOT / "experiments" / "schemas"
    files = json.loads((ROOT / "inputs.json").read_text())
    target.mkdir(exist_ok=True)
    with TemporaryDirectory(dir=target) as tmp:
        if archive is None:
            archive = Path(tmp) / "datasets_and_schemas.zip"
            with urlopen(URL, timeout=120) as response, archive.open("wb") as stream:
                copyfileobj(response, stream)
        with ZipFile(archive) as source:
            for name, digest in files.items():
                dest = ROOT / name
                if dest.parent != target:
                    raise ValueError(name)
                if dest.exists():
                    verify(dest, digest)
                    continue
                staged = Path(tmp) / dest.name
                with source.open(dest.name) as src, staged.open("wb") as dst:
                    copyfileobj(src, dst)
                verify(staged, digest)
        for name in files:
            staged = Path(tmp) / Path(name).name
            if staged.exists():
                staged.rename(ROOT / name)
    print(f"Verified {len(files)} inputs in {target}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", nargs="?", type=Path, help="Local copy of the Figshare ZIP")
    install(parser.parse_args().archive)
