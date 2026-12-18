from __future__ import annotations

import argparse
import gzip
import io
import stat
import tarfile
from pathlib import Path
from typing import Sequence


ARCHIVE_ROOT = "bedolaga-cabinet"
EXCLUDED_NAMES = {
    ".git",
    ".env",
    ".env.local",
    "node_modules",
    "dist",
    "build",
    "coverage",
}
SOURCE_OFFER = """RES Connect complete corresponding source offer

Component: bedolaga-cabinet
Repository: https://github.com/BEDOLAGA-DEV/bedolaga-cabinet.git
Tag: v1.62.0
Commit: 37713d07cffe02c65ae265afdb1091466247cbbf
License: GNU Affero General Public License as shipped in LICENSE

This archive contains the source used to build the unmodified pinned Cabinet
frontend. Build instructions are included in the upstream README.md.
"""


def _is_excluded(relative: Path) -> bool:
    return any(
        part in EXCLUDED_NAMES
        or (part.startswith(".env.") and part != ".env.example")
        for part in relative.parts
    )


def _normalized_info(info: tarfile.TarInfo) -> tarfile.TarInfo:
    info.uid = 0
    info.gid = 0
    info.uname = ""
    info.gname = ""
    info.mtime = 0
    info.pax_headers = {}
    if info.isdir():
        info.mode = 0o755
    elif info.isfile():
        info.mode = 0o755 if info.mode & stat.S_IXUSR else 0o644
    return info


def build_source_offer(source: Path, output: Path) -> None:
    source = Path(source).resolve()
    output = Path(output)
    if not source.is_dir():
        raise ValueError("Cabinet source directory does not exist")
    if not (source / "LICENSE").is_file():
        raise ValueError("Cabinet source must include LICENSE")

    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("wb") as raw_output:
        # An empty gzip filename is essential: otherwise GzipFile derives it
        # from ``output.name`` and two byte-identical builds can hash
        # differently merely because their destination filenames differ.
        with gzip.GzipFile(
            filename="",
            fileobj=raw_output,
            mode="wb",
            compresslevel=9,
            mtime=0,
        ) as compressed:
            with tarfile.open(fileobj=compressed, mode="w", format=tarfile.GNU_FORMAT) as archive:
                for path in sorted(source.rglob("*"), key=lambda item: item.as_posix()):
                    relative = path.relative_to(source)
                    if _is_excluded(relative):
                        continue
                    if path.is_symlink():
                        raise ValueError("Cabinet source must not contain symbolic links")
                    if not (path.is_dir() or path.is_file()):
                        raise ValueError("Cabinet source must contain only directories and regular files")
                    archive_name = f"{ARCHIVE_ROOT}/{relative.as_posix()}"
                    archive.add(
                        path,
                        arcname=archive_name,
                        recursive=False,
                        filter=_normalized_info,
                    )

                offer_bytes = SOURCE_OFFER.encode("utf-8")
                offer_info = tarfile.TarInfo(f"{ARCHIVE_ROOT}/SOURCE-OFFER.txt")
                offer_info.size = len(offer_bytes)
                offer_info.mode = 0o644
                archive.addfile(_normalized_info(offer_info), io.BytesIO(offer_bytes))


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build the pinned Cabinet AGPL source offer.")
    parser.add_argument("source", type=Path)
    parser.add_argument("output", type=Path)
    args = parser.parse_args(argv)
    try:
        build_source_offer(args.source, args.output)
    except (OSError, ValueError) as exc:
        print(f"ERROR: source offer could not be built: {type(exc).__name__}")
        return 1
    print(f"Cabinet source offer written to {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
