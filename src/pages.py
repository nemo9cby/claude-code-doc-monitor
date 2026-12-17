"""Build the Pages upload separately from the original reports."""

import asyncio
import os
import shutil
from argparse import ArgumentParser
from collections import defaultdict
from datetime import date, datetime
from html import escape
from pathlib import Path
from tempfile import TemporaryDirectory
from zipfile import ZIP_DEFLATED, ZipFile

from src.config import load_config
from src.notifier import TelegramNotifier
from src.reporter import EST

VISUAL_DAYS = 90
ONLINE_DAYS = 365
WARN_BYTES = 700_000_000
ARCHIVE_BYTES = 850_000_000
MAX_BYTES = 1_000_000_000


def compact_diff(content: bytes) -> bytes:
    """Remove only the visual section of a known report with a unified diff."""
    prefix, marker, rest = content.partition(b'<div class="diff-container">')
    if not marker:
        return content
    visual, heading, unified = rest.partition(b"<h2")
    if (
        visual.rstrip().endswith(b"</div>")
        and b"Unified Diff</h2>" in unified
        and b"<pre><code>" in unified
        and b"</code></pre>" in unified
    ):
        return prefix + heading + unified
    return content


def verify_archive(site: Path, files: list[Path], path: Path) -> None:
    with ZipFile(path) as archive:
        if sorted(archive.namelist()) != sorted(str(f.relative_to(site)) for f in files):
            raise ValueError(f"Unexpected file list in archive {path}")
        for file in files:
            if archive.read(str(file.relative_to(site))) != file.read_bytes():
                raise ValueError(f"Content mismatch in archive {path}: {file}")


def archive_month(site: Path, month: Path, path: Path) -> None:
    """Create a complete monthly snapshot once, including indexes and metadata."""
    files = sorted(f for f in month.rglob("*") if f.is_file())
    if path.exists():
        verify_archive(site, files, path)
        return
    with TemporaryDirectory(dir=path.parent) as tmp:
        candidate = Path(tmp) / path.name
        with ZipFile(candidate, "w", compression=ZIP_DEFLATED) as archive:
            for file in files:
                archive.write(file, file.relative_to(site))
        verify_archive(site, files, candidate)
        candidate.rename(path)


def link_archive(site: Path, day: Path, url: str) -> int:
    """Keep daily summaries and old URLs, returning the change in bytes."""
    link = f'<p><a href="{escape(url)}">Download monthly report archive (ZIP)</a></p>'
    index = day / "index.html"
    delta = 0
    for file in day.rglob("*.html"):
        before = file.stat().st_size
        if file == index:
            html = file.read_text().replace("<body>", "<body>" + link, 1)
        else:
            back = os.path.relpath(index, file.parent)
            name = escape(str(file.relative_to(site)))
            html = (
                '<!doctype html><meta charset="utf-8"><title>Archived report</title>'
                f'<a href="{back}">Daily report</a><p>Archived file: <code>{name}</code></p>{link}'
            )
        file.write_text(html)
        delta += file.stat().st_size - before
    return delta


def build_site(root: Path, site: Path, archives: Path, url: str, today: date) -> int:
    """Stage a fresh site. Never rewrite source reports or existing archives."""
    if site.resolve().is_relative_to(root.resolve()) or site.resolve().is_relative_to(
        archives.resolve()
    ):
        raise ValueError("Build outside the reports and archives directories")
    site.mkdir(parents=True)
    archives.mkdir(parents=True, exist_ok=True)
    months: dict[Path, dict[Path, int]] = defaultdict(dict)
    size = 0
    for source in root.rglob("*"):
        relative = source.relative_to(root)
        if not source.is_file() or any(part.startswith(".") for part in relative.parts):
            continue
        dest = site / relative
        dest.parent.mkdir(parents=True, exist_ok=True)
        compact = False
        if len(relative.parts) >= 4 and all(part.isdigit() for part in relative.parts[:3]):
            day = site.joinpath(*relative.parts[:3])
            age = (today - date(*map(int, relative.parts[:3]))).days
            months[day.parent][day] = age
            compact = age >= VISUAL_DAYS and dest.suffix == ".html" and dest != day / "index.html"

        if compact:
            dest.write_bytes(compact_diff(source.read_bytes()))
        else:
            shutil.copyfile(source, dest)
        size += dest.stat().st_size

    for month, ages in sorted(months.items()):
        # Only freeze a month once all its diffs are in compact form.
        if min(ages.values()) < VISUAL_DAYS:
            continue
        selected = [day for day, age in ages.items() if age >= ONLINE_DAYS or size >= ARCHIVE_BYTES]
        if selected:
            path = archives / f"{month.parent.name}-{month.name}.zip"
            archive_month(site, month, path)
            for day in selected:
                size += link_archive(site, day, f"{url}/{path.name}")
    return size


def check_storage(size: int, archives: Path, notifier: TelegramNotifier | None) -> None:
    marker = archives / "storage-warning.txt"
    print(f"Pages upload: {size:,} bytes")
    if size < WARN_BYTES:
        marker.unlink(missing_ok=True)
        return
    message = f"Staged reports occupy {size / 1_000_000:.1f} MB of the GitHub Pages 1 GB limit."
    print(f"::warning::{message}")
    if notifier and not marker.exists() and asyncio.run(notifier.send_error_notification(message)):
        marker.write_text(message + "\n")
    if size >= MAX_BYTES:
        raise SystemExit("Pages size limit reached. The previous deployment remains live.")


def main() -> None:
    parser = ArgumentParser(description=__doc__)
    parser.add_argument(
        "--output", type=Path, default=Path("build/pages"), help="New site directory"
    )
    parser.add_argument("--notify", action="store_true", help="Send Telegram storage warnings")
    args = parser.parse_args()
    config = load_config(Path("config/config.yaml"))
    if not (config.reports_dir / "index.html").is_file():
        raise SystemExit("Missing report index. Refusing to publish an empty site.")
    archives = Path("archives")
    url = f"https://github.com/{os.environ['GITHUB_REPOSITORY']}/raw/refs/heads/main/archives"
    size = build_site(config.reports_dir, args.output, archives, url, datetime.now(EST).date())
    telegram = config.telegram
    notifier = None
    if args.notify and telegram.enabled and telegram.bot_token and telegram.chat_id:
        notifier = TelegramNotifier(telegram.bot_token, telegram.chat_id)
    check_storage(size, archives, notifier)


if __name__ == "__main__":
    main()
