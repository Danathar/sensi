#!/usr/bin/env python3
"""Pick the next release version, and set it in the component manifest.

This is the rule the `prepare` job of `.github/workflows/release.yml` uses,
moved out of the workflow so the hive can open the version-bump pull request
itself (#778) and pick the same number. `prepare` calls this script, so the
two cannot disagree.

The number comes from the date and the tags, never from commit messages:
this month's line (`YYYY.M.0`) if it has not been released yet, otherwise the
next patch in it. Pre-release tags (`b1`, `rc1`) do not count as a release of
the line. A version given with `--version` is used as given, once it passes
`CALVER_PATTERN`. Either way the version must not be tagged already.

Run it from the repository root, with the tags fetched (`git fetch --tags`):

    python3 scripts/next_version.py                  # print the next version
    python3 scripts/next_version.py --write          # and set it in the manifest
    python3 scripts/next_version.py --version=2026.12.1rc1 --write

The version alone goes to stdout; every other message goes to stderr, so
`version="$(python3 scripts/next_version.py)"` captures just the number.
`--date=YYYY-MM-DD` picks for that day instead of today (UTC); the tests use it.

Exit status: 0 the version was printed (and written); 1 it was refused (not
CalVer, already tagged, or the manifest could not be set to it).

Standard library only: `prepare` runs it with the runner's own `python3`, in a
job that can write to the repository.
"""

import argparse
import datetime
import json
from pathlib import Path
import re
import subprocess
import sys

MANIFEST = Path("custom_components/sensi/manifest.json")

# The same text as CALVER_PATTERN in release.yml's top-level env:, which the
# release job applies; tests/test_next_version.py fails if the two differ.
CALVER_PATTERN = r"^[0-9]{4}\.(1[0-2]|[1-9])\.(0|[1-9][0-9]*)((b|rc)[1-9][0-9]*)?$"

_PRERELEASE = re.compile(r"(b|rc)[0-9]+$")


class Refused(Exception):
    """The version cannot be used; the message is the `::error::` text."""


def is_calver(value: str) -> bool:
    """Return whether the whole value is one CalVer version, on one line.

    The same rule the release job applies with bash `[[ $v =~ $CALVER_PATTERN ]]`,
    which anchors at the ends of the whole value. A version given to `prepare` is
    written to $GITHUB_OUTPUT, where a second line would become a forged
    output, so the pattern must match the value whole and a line break, a
    trailing one included, is refused (`$` alone would allow a trailing one).
    """
    return "\n" not in value and re.fullmatch(CALVER_PATTERN, value) is not None


def _version_key(tag: str) -> list:
    """Order like `sort -V` for these tags: digit runs compare as numbers."""
    parts = re.split(r"([0-9]+)", tag)
    return [int(part) if index % 2 else part for index, part in enumerate(parts)]


def latest_release(tags: list[str]) -> str | None:
    """Return the highest tag that is not a pre-release, or None."""
    stable = [tag for tag in tags if tag and not _PRERELEASE.search(tag)]
    return max(stable, key=_version_key) if stable else None


def derive(month: str, tags: list[str]) -> tuple[str, str | None]:
    """Return the next version in `month` (`YYYY.M`) and the latest release."""
    latest = latest_release(tags)
    if latest is None:
        return f"{month}.0", None
    patch = latest.rsplit(".", 1)[-1]
    if not re.fullmatch(r"0|[1-9][0-9]*", patch):
        raise Refused(f"cannot read a patch number from tag {latest}.")
    return f"{month}.{int(patch) + 1}", latest


def _git(*args: str) -> subprocess.CompletedProcess[str]:
    """Run git in the current directory and capture what it prints."""
    return subprocess.run(  # noqa: S603
        ["git", *args], capture_output=True, text=True, check=False
    )


def month_tags(month: str) -> list[str]:
    """Return the tags in `month`'s line, as `git tag --list` prints them."""
    result = _git("tag", "--list", f"{month}.*")
    if result.returncode != 0:
        raise Refused(f"git tag --list failed: {result.stderr.strip()}")
    return result.stdout.splitlines()


def tag_exists(version: str) -> bool:
    """Return whether `refs/tags/<version>` resolves."""
    return _git("rev-parse", f"refs/tags/{version}").returncode == 0


def decide(given: str, today: datetime.date) -> str:
    """Return the version to use, printing the messages `prepare` prints."""
    if given:
        # Checked before it is used for anything: as a branch name, as a
        # commit message, or written to $GITHUB_OUTPUT, where an unchecked
        # value carrying a newline forges outputs for later steps.
        if not is_calver(given):
            raise Refused(
                f"'{given}' is not CalVer YYYY.M.PATCH (e.g. 2026.9.0),\n"
                "optionally with a b1/rc1 suffix for a pre-release.\n"
                "Month must not be zero-padded; no 'v' prefix."
            )
        version = given
        print(f"Using the version given: {version}", file=sys.stderr)
    else:
        month = f"{today.year}.{today.month}"
        version, latest = derive(month, month_tags(month))
        print(
            f"Derived {version} (latest this month: {latest or 'none'}).",
            file=sys.stderr,
        )

    if tag_exists(version):
        raise Refused(f"Tag {version} already exists.")
    return version


def write_manifest(version: str, path: Path = MANIFEST) -> None:
    """Set `.version` and write the file back the way `jq` prints it."""
    manifest = json.loads(path.read_text(encoding="utf-8"))
    manifest["version"] = version
    path.write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    read_back = json.loads(path.read_text(encoding="utf-8")).get("version")
    if read_back != version:
        raise Refused(f"{path} reads back as {read_back}, not {version}.")


def main(argv: list[str]) -> int:
    """Print the next version, and write it with --write."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument(
        "--version", default="", help="use this CalVer version instead of deriving one"
    )
    parser.add_argument(
        "--write", action="store_true", help=f"set the version in {MANIFEST}"
    )
    parser.add_argument(
        "--date",
        type=datetime.date.fromisoformat,
        default=None,
        help="pick for this day (YYYY-MM-DD) instead of today in UTC",
    )
    args = parser.parse_args(argv)
    today = args.date or datetime.datetime.now(datetime.UTC).date()

    try:
        version = decide(args.version, today)
        if args.write:
            write_manifest(version)
    except Refused as exc:
        print(f"::error::{exc}", file=sys.stderr)
        return 1
    print(version)
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
