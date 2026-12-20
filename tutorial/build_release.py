"""Build the downloadable Hello-Argus course archive."""

import argparse
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo

COURSE_ROOT = Path(__file__).resolve().parent
ROOT_FILES = (
    ".nojekyll",
    "README.md",
    "_coverpage.md",
    "_sidebar.md",
    "_sidebar.docsify.md",
    "index.html",
    "release-guide.md",
    "request-walkthrough.md",
    "real-module-trace.md",
    "trace_real_modules.py",
    "sync_sidebar.py",
    "writing-guide.md",
    "planning/mapping.md",
)
COURSE_DIRECTORIES = ("chapters", "code", "course", "domain_cases", "labs", "extra", "mini_argus", "projects")
COURSE_SUFFIXES = {".csv", ".html", ".json", ".md", ".py", ".txt", ".yaml"}
ARCHIVE_ROOT = "hello-argus"


def write_member(archive, name, content):
    entry = ZipInfo(name)
    entry.compress_type = ZIP_DEFLATED
    entry.external_attr = 0o100644 << 16
    archive.writestr(entry, content)


def build_archive(destination):
    files = [COURSE_ROOT / name for name in ROOT_FILES]
    for directory in COURSE_DIRECTORIES:
        files.extend(
            path for path in (COURSE_ROOT / directory).rglob("*")
            if path.is_file()
            and path.suffix in COURSE_SUFFIXES
            and not any(part.startswith(".") for part in path.relative_to(COURSE_ROOT).parts)
        )

    destination.parent.mkdir(parents=True, exist_ok=True)
    with ZipFile(destination, "x") as archive:
        write_member(archive, f"{ARCHIVE_ROOT}/README.md", (COURSE_ROOT / "release-guide.md").read_bytes())
        for path in sorted(files):
            relative = path.relative_to(COURSE_ROOT).as_posix()
            write_member(archive, f"{ARCHIVE_ROOT}/tutorial/{relative}", path.read_bytes())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path, help="Path to a new ZIP file")
    args = parser.parse_args()
    build_archive(args.destination)
    print(args.destination)


if __name__ == "__main__":
    main()
