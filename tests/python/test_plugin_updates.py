import asyncio
import hashlib
import json
import zipfile
from pathlib import Path

import pytest

from main import (
    PLUGIN_UPDATE_CHECK_INTERVAL,
    PLUGIN_UPDATE_RETRY_INTERVAL,
    PluginUpdater,
    get_plugin_release_info,
    parse_plugin_version,
    validate_plugin_zip,
)

PLUGIN_NAME = "Game Theme Music"
ZIP_NAME = "SDH-GameThemeMusic.zip"
REPO = "MegalonVII/SDH-GameThemeMusic"


def make_plugin_zip(path: Path, version: str = "1.8.3", plugin_name: str = PLUGIN_NAME):
    with zipfile.ZipFile(path, "w") as archive:
        archive.writestr(f"{plugin_name}/", "")
        archive.writestr(f"{plugin_name}/plugin.json",
            json.dumps({"name": plugin_name, "api_version": 1}),
        )
        archive.writestr(
            f"{plugin_name}/package.json",
            json.dumps({"name": "sdh-gamethememusic", "version": version}),
        )
        archive.writestr(f"{plugin_name}/main.py", "print('hi')")
        archive.writestr(f"{plugin_name}/dist/index.js", "export default {}")
    return path


def make_release(version: str = "1.8.3", tag: str | None = None):
    tag = tag or version
    url = f"https://github.com/{REPO}/releases/download/{tag}/{ZIP_NAME}"
    return {
        "tag_name": tag,
        "draft": False,
        "prerelease": False,
        "published_at": "2026-01-01T00:00:00Z",
        "html_url": f"https://github.com/{REPO}/releases/tag/{tag}",
        "assets": [
            {
                "name": ZIP_NAME,
                "size": 1234,
                "digest": "sha256:" + "a" * 64,
                "browser_download_url": url,
            }
        ],
    }


def make_updater(tmp_path: Path, current_version: str = "1.8.2"):
    plugin_dir = tmp_path / "plugin"
    plugin_dir.mkdir()
    (plugin_dir / "plugin.json").write_text(json.dumps({"name": PLUGIN_NAME}))
    (plugin_dir / "package.json").write_text(
        json.dumps({"version": current_version})
    )
    settings_dir = tmp_path / "settings"
    settings_dir.mkdir()
    return PluginUpdater(str(settings_dir), str(plugin_dir), None)


def test_parse_plugin_version_orders_semver_values():
    assert parse_plugin_version("1.8.3") > parse_plugin_version("1.8.2")
    assert parse_plugin_version("v1.8.3") == parse_plugin_version("1.8.3")
    assert parse_plugin_version("1.8.2") > parse_plugin_version("1.8.2-1")
    assert parse_plugin_version("1.10.0") > parse_plugin_version("1.9.9")

    with pytest.raises(ValueError):
        parse_plugin_version("not-a-version")


def test_get_plugin_release_info_accepts_stable_release():
    info = get_plugin_release_info(make_release("1.8.3"))
    assert info["version"] == "1.8.3"
    assert info["tag"] == "1.8.3"
    assert info["sha256"] == "a" * 64
    assert info["size"] == 1234
    assert info["url"].endswith(f"/releases/download/1.8.3/{ZIP_NAME}")


def test_get_plugin_release_info_accepts_v_prefixed_tag():
    info = get_plugin_release_info(make_release("1.8.3", tag="v1.8.3"))
    assert info["version"] == "1.8.3"
    assert info["tag"] == "v1.8.3"


@pytest.mark.parametrize(
    "mutate",
    [
        lambda item: item.update(draft=True),
        lambda item: item.update(prerelease=True),
        lambda item: item.update(tag_name="1.8.2-1"),
        lambda item: item["assets"][0].update(digest="md5:abc"),
        lambda item: item["assets"][0].update(size=0),
        lambda item: item["assets"][0].update(
            browser_download_url="https://example.com/plugin.zip"
        ),
        lambda item: item["assets"].clear(),
    ],
)
def test_get_plugin_release_info_rejects_invalid_release(mutate):
    item = make_release()
    mutate(item)
    with pytest.raises(ValueError):
        get_plugin_release_info(item)


def test_validate_plugin_zip_accepts_valid_archive(tmp_path):
    archive = make_plugin_zip(tmp_path / "plugin.zip")
    validate_plugin_zip(archive, "1.8.3", PLUGIN_NAME)


def test_validate_plugin_zip_rejects_version_mismatch(tmp_path):
    archive = make_plugin_zip(tmp_path / "plugin.zip", version="1.8.2")
    with pytest.raises(ValueError):
        validate_plugin_zip(archive, "1.8.3", PLUGIN_NAME)


def test_validate_plugin_zip_rejects_missing_files(tmp_path):
    archive = tmp_path / "plugin.zip"
    with zipfile.ZipFile(archive, "w") as zf:
        zf.writestr(f"{PLUGIN_NAME}/plugin.json", json.dumps({"name": PLUGIN_NAME}))
        zf.writestr(
            f"{PLUGIN_NAME}/package.json", json.dumps({"version": "1.8.3"})
        )
    with pytest.raises(ValueError):
        validate_plugin_zip(archive, "1.8.3", PLUGIN_NAME)


def test_validate_plugin_zip_rejects_path_traversal(tmp_path):
    archive = tmp_path / "plugin.zip"
    make_plugin_zip(archive)
    with zipfile.ZipFile(archive, "a") as zf:
        zf.writestr("../evil.txt", "bad")
    with pytest.raises(ValueError):
        validate_plugin_zip(archive, "1.8.3", PLUGIN_NAME)


def test_updater_reports_available_update(tmp_path):
    updater = make_updater(tmp_path, current_version="1.8.2")
    updater.release = get_plugin_release_info(make_release("1.8.3"))
    updater.checked_at = 1000.0
    updater.attempted_at = 1000.0

    status = updater.status()
    assert status["current_version"] == "1.8.2"
    assert status["latest_version"] == "1.8.3"
    assert status["update_available"] is True
    assert status["error"] == ""


def test_updater_starts_with_fresh_check_schedule_on_load(tmp_path):
    first = make_updater(tmp_path, current_version="1.8.2")
    first.release = get_plugin_release_info(make_release("1.8.3"))
    first.checked_at = 1000.0
    first.attempted_at = 1000.0

    reloaded = PluginUpdater(
        str(tmp_path / "settings"), str(tmp_path / "plugin"), None
    )
    status = reloaded.status()
    assert status["latest_version"] is None
    assert status["update_available"] is False
    assert status["checked_at"] == 0
    assert status["attempted_at"] == 0
    assert reloaded.due() is True


def test_updater_marks_current_version_as_up_to_date(tmp_path):
    updater = make_updater(tmp_path, current_version="1.8.3")
    updater.release = get_plugin_release_info(make_release("1.8.3"))
    assert updater.status()["update_available"] is False


def test_updater_due_respects_check_and_retry_intervals(tmp_path):
    updater = make_updater(tmp_path)
    updater.checked_at = 1000.0
    updater.attempted_at = 1000.0
    assert updater.due(1000.0 + 60) is False
    assert (
        updater.due(1000.0 + PLUGIN_UPDATE_CHECK_INTERVAL + 1) is True
    )

    base = 1_000_000_000.0
    updater.checked_at = 0.0
    updater.attempted_at = base
    assert updater.due(base + PLUGIN_UPDATE_RETRY_INTERVAL - 1) is False
    assert updater.due(base + PLUGIN_UPDATE_RETRY_INTERVAL + 1) is True


@pytest.mark.asyncio
async def test_concurrent_check_waits_for_running_request(tmp_path):
    updater = make_updater(tmp_path)
    started = asyncio.Event()
    release_feed = asyncio.Event()
    calls = []

    async def fake_fetch_releases():
        calls.append(1)
        started.set()
        await release_feed.wait()
        return [make_release("1.8.3")]

    updater._fetch_releases = fake_fetch_releases

    first = asyncio.create_task(updater.check())
    await started.wait()
    second = asyncio.create_task(updater.check())
    await asyncio.sleep(0)
    release_feed.set()
    first_status, second_status = await asyncio.gather(first, second)

    assert calls == [1]
    assert first_status["latest_version"] == "1.8.3"
    assert second_status["latest_version"] == "1.8.3"


@pytest.mark.asyncio
async def test_updater_prepare_downloads_validates_and_reuses_archive(tmp_path):
    updater = make_updater(tmp_path, current_version="1.8.2")

    archive = make_plugin_zip(tmp_path / "valid.zip")
    data = archive.read_bytes()
    release = {
        "version": "1.8.3",
        "tag": "1.8.3",
        "page": f"https://github.com/{REPO}/releases/tag/1.8.3",
        "url": f"https://github.com/{REPO}/releases/download/1.8.3/{ZIP_NAME}",
        "sha256": hashlib.sha256(data).hexdigest(),
        "size": len(data),
    }
    updater.release = release
    downloads = []

    async def fake_check(force=False):
        return updater.status()

    async def fake_download(release, destination):
        downloads.append(release["version"])
        destination.write_bytes(data)

    updater.check = fake_check
    updater._download_release = fake_download

    first = await updater.prepare()
    assert first["artifact"].startswith("file://")
    assert first["name"] == PLUGIN_NAME
    assert first["version"] == "1.8.3"
    assert first["sha256"] == release["sha256"]
    assert first["install_type"] == 2
    artifact_path = Path(first["artifact"][len("file://") :])
    assert artifact_path.is_file()
    assert artifact_path.read_bytes() == data
    assert updater.status()["pending"] is True
    assert downloads == ["1.8.3"]

    second = await updater.prepare()
    assert second["artifact"] == first["artifact"]
    assert downloads == ["1.8.3"]

    cancelled = updater.cancel()
    assert cancelled["pending"] is False
    assert not artifact_path.exists()


@pytest.mark.asyncio
async def test_updater_prepare_rejects_bad_download(tmp_path):
    updater = make_updater(tmp_path, current_version="1.8.2")
    release = get_plugin_release_info(make_release("1.8.3"))
    updater.release = release

    async def fake_check(force=False):
        return updater.status()

    async def fake_download(release, destination):
        destination.write_bytes(b"not a zip")

    updater.check = fake_check
    updater._download_release = fake_download

    with pytest.raises(ValueError, match="verification failed"):
        await updater.prepare()
    assert updater.status()["pending"] is False
    assert not list((tmp_path / "settings" / "plugin-updates").iterdir())


@pytest.mark.asyncio
async def test_updater_prepare_rejects_up_to_date_plugin(tmp_path):
    updater = make_updater(tmp_path, current_version="1.8.3")
    updater.release = get_plugin_release_info(make_release("1.8.3"))

    async def fake_check(force=False):
        return updater.status()

    updater.check = fake_check

    with pytest.raises(ValueError, match="already up to date"):
        await updater.prepare()


def test_updater_cleanup_staged_removes_owned_files(tmp_path):
    updater = make_updater(tmp_path)
    stage = tmp_path / "settings" / "plugin-updates"
    stage.mkdir()
    owned = [stage / "update-1.8.3-abcd.zip", stage / ".download-1234"]
    keep = stage / "keep.txt"
    for path in owned + [keep]:
        path.write_text("x")

    updater.cleanup_staged()

    assert not owned[0].exists()
    assert not owned[1].exists()
    assert keep.exists()
    assert updater.status()["pending"] is False
