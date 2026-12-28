"""Read-only check of an installed tree against a trusted git archive tarball."""
import argparse
from hashlib import file_digest
from pathlib import Path, PurePosixPath
import re
import tarfile


def digest(stream):
    return file_digest(stream, "sha256").hexdigest()


def verify(root, archive, sha256, revision=None):
    root = root.resolve(strict=True)
    if revision is None:
        revision = (root / "REVISION").read_text(encoding="ascii").strip()
    if not re.fullmatch(r"[0-9a-f]{40}", revision):
        raise ValueError("Invalid revision")
    files = set()
    with archive.open("rb") as stream:
        if digest(stream) != sha256.lower():
            raise ValueError("Checksum mismatch")
        stream.seek(0)
        with tarfile.open(fileobj=stream, mode="r:gz") as bundle:
            if bundle.pax_headers.get("comment") != revision:
                raise ValueError("Revision mismatch")
            for member in bundle:
                name = member.name
                path = PurePosixPath(name)
                if (path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name
                        or not path.parts or path.as_posix() != name):
                    raise ValueError("Unexpected archive path")
                if member.isdir():
                    continue
                if not member.isfile() or name in files:
                    raise ValueError("Unexpected archive entry")
                target = root.joinpath(*path.parts)
                if target.resolve(strict=True) != target or not target.is_file():
                    raise ValueError("Expected a regular release file")
                with target.open("rb") as local, bundle.extractfile(member) as source:
                    if digest(local) != digest(source):
                        raise ValueError("Installed bytes differ from release")
                files.add(name)
    if not {"pyproject.toml","uv.lock","README.md","fdu_mcp/__main__.py","fdu_mcp/dispatch.py"} <= files:
        raise ValueError("Incomplete package")
    for path in (root / "fdu_mcp").rglob("*"):
        if path.suffix.lower() in {".py", ".js", ".so", ".pyd"} and path.relative_to(root).as_posix() not in files:
            raise ValueError("Unexpected runtime source")
    return revision, len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("archive", type=Path)
    parser.add_argument("--sha256", required=True, help="SHA-256 from the original build")
    parser.add_argument("--root", type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument("--revision", help="Staging only. By default read the installed REVISION file.")
    args = parser.parse_args()
    try:
        revision, count = verify(args.root, args.archive, args.sha256, args.revision)
    except (OSError, EOFError, tarfile.TarError, ValueError) as error:
        reason = str(error) if type(error) is ValueError else "Cannot read release files"
        parser.exit(1, f"Verification failed. {reason}\n")
    print(f"Verified {count} files at {revision}")


if __name__ == "__main__":
    main()
