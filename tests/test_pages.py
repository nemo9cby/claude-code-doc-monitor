from datetime import date
from pathlib import Path
from zipfile import ZipFile

import pytest

from src import pages

TODAY = date(2026, 12, 16)
URL = "https://github.com/owner/repo/raw/main/archives"
VISUAL = b'<div class="diff-container">visual</div>'
UNIFIED = b"<h2>Unified Diff</h2><pre><code>+preserved</code></pre>"


def add_day(root: Path, day: str) -> Path:
    path = Path(day) / "source/nested/test.html"
    (root / path).parent.mkdir(parents=True)
    (root / day / "index.html").write_text("<body>AI summary</body>")
    (root / day / "meta.json").write_text("{}")
    (root / path).write_bytes(b"<header>title</header>" + VISUAL + UNIFIED)
    return path


def test_retention_boundaries_and_repeat_build(tmp_path: Path) -> None:
    root = tmp_path / "reports"
    archives = tmp_path / "archives"
    recent = add_day(root, "2026/09/18")  # 89 days
    compact = add_day(root, "2026/09/17")
    archived = add_day(root, "2025/12/16")
    same_month = add_day(root, "2025/12/17")
    (root / "index.html").write_text("all dates")
    for run in range(2):
        site = tmp_path / str(run)
        size = pages.build_site(root, site, archives, URL, TODAY)
        assert size == sum(p.stat().st_size for p in site.rglob("*") if p.is_file())
        assert (site / recent).read_bytes() == (root / recent).read_bytes()
        for path in [compact, same_month]:
            assert (site / path).read_bytes() == b"<header>title</header>" + UNIFIED
        assert (site / "index.html").read_text() == "all dates"
        index = (site / "2025/12/16/index.html").read_text()
        assert "AI summary" in index and f"{URL}/2025-12.zip" in index
        assert (site / "2025/12/16/meta.json").read_text() == "{}"
        assert f"{URL}/2025-12.zip" in (site / archived).read_text()
        assert "../../../index.html" not in (site / archived).read_text()
        assert "../../index.html" in (site / archived).read_text()
        assert VISUAL in (root / archived).read_bytes()
        with ZipFile(archives / "2025-12.zip") as archive:
            assert archive.read(str(archived)).endswith(UNIFIED)
            assert archive.read("2025/12/16/index.html") == b"<body>AI summary</body>"


def test_pressure_archives_oldest_month_and_keeps_recent(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "reports"
    old = add_day(root, "2026/01/02")
    (root / old).write_bytes(VISUAL + UNIFIED + b"x" * 10000)
    add_day(root, "2026/02/02")
    add_day(root, "2026/12/01")
    monkeypatch.setattr(pages, "ARCHIVE_BYTES", 5000)
    size = pages.build_site(root, tmp_path / "site", tmp_path / "archives", URL, TODAY)
    assert size < 5000
    assert [p.name for p in (tmp_path / "archives").glob("*.zip")] == ["2026-01.zip"]


def test_invalid_archive_stops_build(tmp_path: Path) -> None:
    root = tmp_path / "reports"
    path = add_day(root, "2024/03/01")
    target = tmp_path / "archives"
    target.mkdir()
    with ZipFile(target / "2024-03.zip", "w") as z:
        z.writestr(str(path), b"wrong")
    with pytest.raises(ValueError, match="archive"):
        pages.build_site(root, tmp_path / "site", target, URL, TODAY)
    assert (root / path).read_bytes().endswith(UNIFIED)


def test_unrecognized_diff_is_preserved() -> None:
    for content in [b"other format", VISUAL, b"no visual" + UNIFIED]:
        assert pages.compact_diff(content) == content


def test_warning_rearms_after_recovery(tmp_path: Path) -> None:
    from unittest.mock import Mock

    notifier = Mock(spec=pages.TelegramNotifier)
    notifier.send_error_notification.return_value = True
    pages.check_storage(pages.WARN_BYTES, tmp_path, notifier)
    pages.check_storage(pages.WARN_BYTES + 1, tmp_path, notifier)
    notifier.send_error_notification.assert_awaited_once()
    pages.check_storage(pages.WARN_BYTES - 1, tmp_path, notifier)
    pages.check_storage(pages.WARN_BYTES, tmp_path, notifier)
    assert notifier.send_error_notification.await_count == 2


def test_size_guard_without_telegram(tmp_path: Path) -> None:
    with pytest.raises(SystemExit, match="size limit"):
        pages.check_storage(pages.MAX_BYTES, tmp_path, None)


def test_pressure_preserves_month_with_recent_reports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "reports"
    add_day(root, "2026/09/01")
    recent = add_day(root, "2026/09/30")
    monkeypatch.setattr(pages, "ARCHIVE_BYTES", 1)
    site = tmp_path / "site"
    archives = tmp_path / "archives"
    pages.build_site(root, site, archives, URL, TODAY)
    assert (site / recent).read_bytes() == (root / recent).read_bytes()
    assert not list(archives.glob("*.zip"))


def test_refuses_to_build_inside_reports(tmp_path: Path) -> None:
    root = tmp_path / "reports"
    add_day(root, "2026/10/01")
    with pytest.raises(ValueError, match="outside"):
        pages.build_site(root, root / "pages", tmp_path / "archives", URL, TODAY)
