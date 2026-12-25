import asyncio
import base64
import contextlib
import datetime
import glob
import hashlib
import json
import os
import re
import ssl
import stat
import time
import uuid
import zipfile
import aiohttp
import certifi
import logging
import platform
import shutil
from pathlib import Path, PurePosixPath
from urllib.parse import urlsplit

import decky
from settings import SettingsManager  # type: ignore

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)


AUDIO_DOWNLOAD_EXTENSIONS = (
    "mp3",
    "ogg",
    "flac",
    "m4a",
    "wav",
    "aac",
    "opus",
    "webm",
    "weba",
    "mp4",
)

MIME_TYPES = {
    "m4a": "audio/mp4",
    "mp3": "audio/mpeg",
    "webm": "audio/webm",
    "ogg": "audio/ogg",
    "wav": "audio/wav",
    "aac": "audio/aac",
    "flac": "audio/flac",
    "opus": "audio/ogg",
    "weba": "audio/webm",
    "mp4": "audio/mp4",
}

PLUGIN_REPO = "MegalonVII/SDH-GameThemeMusic"
PLUGIN_RELEASES_PAGE = f"https://github.com/{PLUGIN_REPO}/releases"
PLUGIN_RELEASES_API = f"https://api.github.com/repos/{PLUGIN_REPO}/releases?per_page=30"
PLUGIN_RELEASE_ZIP_NAME = "SDH-GameThemeMusic.zip"

# Automatic plugin update checks. Tune these constants to change how often the
# plugin asks GitHub for a new release and how quickly it retries after errors.
PLUGIN_UPDATE_CHECK_INTERVAL = 24 * 60 * 60
PLUGIN_UPDATE_RETRY_INTERVAL = 60 * 60
PLUGIN_UPDATE_LOOP_TICK = 60
PLUGIN_UPDATE_MAX_ARCHIVE = 16 << 20
PLUGIN_UPDATE_MAX_EXTRACTED = 64 << 20
PLUGIN_UPDATE_MAX_MEMBERS = 1000

_SEMVER_RE = re.compile(r"^v?(\d+)\.(\d+)\.(\d+)(?:-([0-9A-Za-z.-]+))?$")
_STABLE_SEMVER_RE = re.compile(r"^v?\d+\.\d+\.\d+$")
_SHA256_DIGEST_RE = re.compile(r"sha256:[0-9a-fA-F]{64}")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")


def parse_plugin_version(value: str):
    if not isinstance(value, str):
        raise ValueError("Unsupported plugin version")
    match = _SEMVER_RE.fullmatch(value.strip())
    if not match:
        raise ValueError("Unsupported plugin version")
    numbers = tuple(int(part) for part in match.groups()[:3])
    prerelease = match.group(4)
    # Stable releases sort after pre-releases with the same numeric version.
    return numbers + ((1, "") if prerelease is None else (0, prerelease.lower()))


def get_plugin_release_info(item):
    if not isinstance(item, dict) or item.get("draft") or not item.get("published_at"):
        raise ValueError("Unpublished plugin release")
    if item.get("prerelease"):
        raise ValueError("Pre-release plugin release")
    tag = item.get("tag_name")
    if not isinstance(tag, str) or not _STABLE_SEMVER_RE.fullmatch(tag):
        raise ValueError("Unsupported plugin release tag")
    version = tag.removeprefix("v")
    if item.get("html_url") != f"{PLUGIN_RELEASES_PAGE}/tag/{tag}":
        raise ValueError("Unexpected plugin release page")
    assets = item.get("assets")
    if not isinstance(assets, list):
        raise ValueError("Plugin release has no assets")
    for asset in assets:
        if not isinstance(asset, dict) or asset.get("name") != PLUGIN_RELEASE_ZIP_NAME:
            continue
        url = f"https://github.com/{PLUGIN_REPO}/releases/download/{tag}/{PLUGIN_RELEASE_ZIP_NAME}"
        digest = asset.get("digest", "")
        size = asset.get("size")
        if (
            asset.get("browser_download_url") != url
            or not isinstance(digest, str)
            or not _SHA256_DIGEST_RE.fullmatch(digest)
            or type(size) is not int
            or not 0 < size <= PLUGIN_UPDATE_MAX_ARCHIVE
        ):
            raise ValueError("Plugin release asset metadata is invalid")
        return {
            "version": version,
            "tag": tag,
            "page": item["html_url"],
            "url": url,
            "sha256": digest[7:].lower(),
            "size": size,
        }
    raise ValueError("Plugin release ZIP is missing")


def validate_plugin_zip(path, expected_version: str, plugin_name: str):
    """Verify a staged plugin ZIP before Decky replaces the installed plugin."""
    required = {
        f"{plugin_name}/{name}"
        for name in ("main.py", "plugin.json", "package.json", "dist/index.js")
    }
    with zipfile.ZipFile(path) as archive:
        seen = set()
        files = set()
        total = 0
        entries = archive.infolist()
        if not 1 <= len(entries) <= PLUGIN_UPDATE_MAX_MEMBERS:
            raise ValueError("Invalid plugin ZIP member count")
        for item in entries:
            name = item.filename
            parts = PurePosixPath(name).parts
            canonical = "/".join(parts) + ("/" if item.is_dir() else "")
            total += item.file_size
            if (
                not parts
                or parts[0] != plugin_name
                or (len(parts) < 2 and not item.is_dir())
                or "\\" in name
                or ":" in name
                or ".." in parts
                or PurePosixPath(name).is_absolute()
                or name != canonical
                or canonical.rstrip("/") in seen
                or stat.S_ISLNK(item.external_attr >> 16)
                or item.flag_bits & 1
                or total > PLUGIN_UPDATE_MAX_EXTRACTED
                or (item.compress_size and item.file_size / item.compress_size > 1000)
            ):
                raise ValueError("Unsafe plugin ZIP")
            seen.add(canonical.rstrip("/"))
            if not item.is_dir() and stat.S_IFMT(item.external_attr >> 16) in (0, stat.S_IFREG):
                files.add(canonical)
        if not required <= files:
            raise ValueError("Incomplete plugin ZIP")
        for name in ("plugin.json", "package.json"):
            if archive.getinfo(f"{plugin_name}/{name}").file_size > 64 << 10:
                raise ValueError("Oversized plugin manifest")
        try:
            manifest = json.loads(archive.read(f"{plugin_name}/plugin.json"))
            package = json.loads(archive.read(f"{plugin_name}/package.json"))
        except (KeyError, TypeError, ValueError) as exc:
            raise ValueError("Invalid plugin manifest in ZIP") from exc
        if (
            not isinstance(manifest, dict)
            or manifest.get("name") != plugin_name
            or not isinstance(package, dict)
            or package.get("version") != expected_version
        ):
            raise ValueError("Plugin ZIP identity or version mismatch")
        if archive.testzip() is not None:
            raise ValueError("Corrupt plugin ZIP")


def get_audio_filename(id: str) -> str:
    if id.startswith("https://"):
        return hashlib.md5(id.encode()).hexdigest()
    return id


def infer_download_extension(url: str) -> str:
    ext = urlsplit(url).path.rstrip("/").rsplit(".", 1)[-1].lower()
    if ext not in AUDIO_DOWNLOAD_EXTENSIONS:
        return "webm"
    return ext


def read_audio_data_url(path: str) -> str:
    extension = path.rsplit(".", 1)[-1].lower()
    mime_type = MIME_TYPES.get(extension, "audio/webm")
    logger.info(f"Serving local audio as base64: {path} ({os.path.getsize(path)} bytes)")
    with open(path, "rb") as file:
        return f"data:{mime_type};base64,{base64.b64encode(file.read()).decode()}"


def get_ytdlp_path() -> str:
    binary = "yt-dlp.exe" if platform.system() == "Windows" else "yt-dlp"
    return os.path.join(decky.DECKY_PLUGIN_DIR, "bin", binary)


class PluginUpdater:
    """Checks GitHub releases and stages plugin ZIPs for Decky's installer."""

    def __init__(self, settings_dir: str, plugin_dir: str, ssl_context):
        self.settings_dir = Path(settings_dir)
        self.plugin_dir = Path(plugin_dir)
        self.ssl_context = ssl_context
        self.state_path = self.settings_dir / "plugin-updates.json"
        self.stage_dir = self.settings_dir / "plugin-updates"
        self.plugin_name = "Game Theme Music"
        self.current_version = "0.0.0"

        try:
            manifest = json.loads((self.plugin_dir / "plugin.json").read_text())
            name = manifest.get("name") if isinstance(manifest, dict) else None
            if isinstance(name, str) and name.strip():
                self.plugin_name = name
        except (OSError, ValueError):
            pass

        try:
            package = json.loads((self.plugin_dir / "package.json").read_text())
            version = package.get("version") if isinstance(package, dict) else None
            if isinstance(version, str):
                self.current_version = version
        except (OSError, ValueError):
            pass

        self.auto_check = True
        self.checked_at = 0.0
        self.attempted_at = 0.0
        self.release: dict | None = None
        self.error = ""
        self.pending: Path | None = None
        self.pending_release: dict | None = None
        self._check_lock = asyncio.Lock()
        self._prepare_lock = asyncio.Lock()
        self._load_state()

    def _load_state(self):
        try:
            state = json.loads(self.state_path.read_text())
        except (OSError, ValueError):
            return
        if not isinstance(state, dict):
            return
        if type(state.get("auto_check")) is bool:
            self.auto_check = state["auto_check"]
        checked_at = state.get("checked_at")
        attempted_at = state.get("attempted_at")
        if isinstance(checked_at, (int, float)) and checked_at >= 0:
            self.checked_at = float(checked_at)
        if isinstance(attempted_at, (int, float)) and attempted_at >= 0:
            self.attempted_at = float(attempted_at)
        release = state.get("release")
        if not isinstance(release, dict):
            return
        try:
            version = release.get("version")
            tag = release.get("tag")
            page = release.get("page")
            url = release.get("url")
            sha256 = release.get("sha256")
            size = release.get("size")
            if (
                isinstance(version, str)
                and _STABLE_SEMVER_RE.fullmatch(version)
                and isinstance(tag, str)
                and _STABLE_SEMVER_RE.fullmatch(tag)
                and isinstance(page, str)
                and page == f"{PLUGIN_RELEASES_PAGE}/tag/{tag}"
                and isinstance(url, str)
                and url
                == f"https://github.com/{PLUGIN_REPO}/releases/download/{tag}/{PLUGIN_RELEASE_ZIP_NAME}"
                and isinstance(sha256, str)
                and _SHA256_RE.fullmatch(sha256)
                and type(size) is int
                and 0 < size <= PLUGIN_UPDATE_MAX_ARCHIVE
            ):
                self.release = {
                    "version": version.removeprefix("v"),
                    "tag": tag,
                    "page": page,
                    "url": url,
                    "sha256": sha256,
                    "size": size,
                }
        except (TypeError, ValueError):
            pass

    def _save_state(self):
        state = {
            "auto_check": self.auto_check,
            "checked_at": self.checked_at,
            "attempted_at": self.attempted_at,
            "release": self.release,
        }
        try:
            self.settings_dir.mkdir(parents=True, exist_ok=True)
            temporary = self.settings_dir / f".plugin-updates-{uuid.uuid4().hex}.tmp"
            temporary.write_text(json.dumps(state))
            os.replace(temporary, self.state_path)
        except OSError as exc:
            logger.warning(f"Could not save plugin update state: {exc}")

    def status(self):
        latest = self.release["version"] if self.release else None
        try:
            update_available = bool(
                latest
                and parse_plugin_version(latest)
                > parse_plugin_version(self.current_version)
            )
        except ValueError:
            update_available = False
        return {
            "name": self.plugin_name,
            "current_version": self.current_version,
            "latest_version": latest,
            "update_available": update_available,
            "auto_check": self.auto_check,
            "checked_at": self.checked_at,
            "attempted_at": self.attempted_at,
            "error": self.error,
            "page": self.release["page"] if self.release else PLUGIN_RELEASES_PAGE,
            "pending": bool(self.pending),
        }

    def due(self, now: float | None = None):
        now = time.time() if now is None else now
        return (
            self.auto_check
            and now - self.attempted_at >= PLUGIN_UPDATE_RETRY_INTERVAL
            and now - self.checked_at >= PLUGIN_UPDATE_CHECK_INTERVAL
        )

    async def _fetch_releases(self):
        headers = {
            "Accept": "application/vnd.github+json",
            "User-Agent": f"SDH-GameThemeMusic/{self.current_version}",
            "X-GitHub-Api-Version": "2022-11-28",
        }
        async with aiohttp.ClientSession() as session, session.get(
            PLUGIN_RELEASES_API,
            headers=headers,
            timeout=20,
            ssl=self.ssl_context,
        ) as response:
            if response.status != 200:
                raise ValueError(f"HTTP {response.status}")
            if str(response.url) != PLUGIN_RELEASES_API:
                raise ValueError("Unexpected plugin metadata redirect")
            raw = await response.read()
            if len(raw) > 1 << 20:
                raise ValueError("Plugin metadata too large")
            try:
                return json.loads(raw)
            except ValueError as exc:
                raise ValueError("Invalid plugin release feed") from exc

    async def check(self, force: bool = False):
        if not force and not self.due():
            return self.status()
        async with self._check_lock:
            if not force and not self.due():
                return self.status()
            now = time.time()
            self.attempted_at = now
            try:
                releases = await self._fetch_releases()
                if not isinstance(releases, list):
                    raise ValueError("Invalid plugin release feed")
                candidates = []
                for item in releases:
                    try:
                        candidates.append(get_plugin_release_info(item))
                    except (TypeError, ValueError):
                        continue
                if not candidates:
                    raise ValueError("No eligible plugin release found")
                self.release = max(
                    candidates, key=lambda release: parse_plugin_version(release["version"])
                )
                self.checked_at = now
                self.error = ""
            except Exception as exc:
                self.error = f"Plugin update check failed: {exc}"
                logger.warning(self.error)
            self._save_state()
            return self.status()

    @staticmethod
    def _file_sha256(path: Path):
        digest = hashlib.sha256()
        with path.open("rb") as file:
            while chunk := file.read(1 << 20):
                digest.update(chunk)
        return digest.hexdigest()

    def _verify_artifact(self, path: Path, release: dict):
        try:
            if path.is_symlink() or not path.is_file():
                return False
            if path.stat().st_size != release["size"]:
                return False
            if self._file_sha256(path) != release["sha256"]:
                return False
            validate_plugin_zip(path, release["version"], self.plugin_name)
            return True
        except (OSError, TypeError, ValueError, zipfile.BadZipFile):
            return False

    async def _download_release(self, release: dict, destination: Path):
        headers = {"User-Agent": f"SDH-GameThemeMusic/{self.current_version}"}
        timeout = aiohttp.ClientTimeout(total=120)
        async with aiohttp.ClientSession() as session, session.get(
            release["url"],
            headers=headers,
            timeout=timeout,
            ssl=self.ssl_context,
        ) as response:
            if response.status != 200:
                raise ValueError(
                    f"Failed to download plugin update: HTTP {response.status}"
                )
            parsed = urlsplit(str(response.url))
            if parsed.scheme != "https" or parsed.hostname not in (
                "github.com",
                "release-assets.githubusercontent.com",
                "objects.githubusercontent.com",
            ):
                raise ValueError("Unexpected plugin download host")
            digest = hashlib.sha256()
            count = 0
            with destination.open("xb") as output:
                async for chunk in response.content.iter_chunked(1 << 20):
                    count += len(chunk)
                    if count > release["size"]:
                        raise ValueError(
                            "Plugin download exceeds its declared size"
                        )
                    digest.update(chunk)
                    output.write(chunk)
                output.flush()
                os.fsync(output.fileno())
        if count != release["size"] or digest.hexdigest() != release["sha256"]:
            raise ValueError("Plugin update SHA-256 or size mismatch")

    def _artifact(self, release: dict):
        return {
            "artifact": "file://" + str(self.pending),
            "name": self.plugin_name,
            "version": release["version"],
            "sha256": release["sha256"],
            "install_type": 2,  # Decky InstallType.UPDATE
        }

    async def prepare(self):
        async with self._prepare_lock:
            status = await self.check(True)
            if status["error"]:
                raise ValueError(status["error"])
            if not status["update_available"]:
                raise ValueError("The plugin is already up to date")
            if not isinstance(self.release, dict):
                raise ValueError("No plugin release available")
            release = dict(self.release)
            if self.stage_dir.is_symlink():
                raise ValueError("Plugin update directory is a symlink")
            self.stage_dir.mkdir(parents=True, exist_ok=True)
            cached = self.stage_dir / (
                f"update-{release['version']}-{release['sha256']}.zip"
            )
            if cached.is_symlink():
                raise ValueError("Plugin update artifact is a symlink")
            if cached.exists():
                if self._verify_artifact(cached, release):
                    self.pending = cached
                    self.pending_release = release
                    return self._artifact(release)
                cached.unlink(missing_ok=True)
            temporary = self.stage_dir / f".download-{uuid.uuid4().hex}"
            try:
                await self._download_release(release, temporary)
                if not self._verify_artifact(temporary, release):
                    raise ValueError("Plugin update file verification failed")
                os.replace(temporary, cached)
                self.pending = cached
                self.pending_release = release
                return self._artifact(release)
            finally:
                with contextlib.suppress(OSError):
                    temporary.unlink(missing_ok=True)

    def cancel(self):
        if self.pending is not None:
            try:
                self.pending.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning(f"Could not delete staged plugin update: {exc}")
        self.pending = None
        self.pending_release = None
        return self.status()

    def cleanup_staged(self):
        """Remove update files left over from a previous backend process."""
        self.pending = None
        self.pending_release = None
        if not self.stage_dir.is_dir() or self.stage_dir.is_symlink():
            return
        try:
            for path in self.stage_dir.iterdir():
                if path.is_symlink() or not path.is_file():
                    continue
                if re.fullmatch(r"(?:update-.*\.zip|\.download-[0-9a-f]+)", path.name):
                    with contextlib.suppress(OSError):
                        path.unlink(missing_ok=True)
        except OSError as exc:
            logger.warning(f"Could not clean staged plugin updates: {exc}")


class Plugin:
    yt_process: asyncio.subprocess.Process | None = None

    yt_process_lock = asyncio.Lock()
    ssl_context = ssl.create_default_context(cafile=certifi.where())

    music_path = f"{decky.DECKY_PLUGIN_RUNTIME_DIR}/music"
    cache_path = f"{decky.DECKY_PLUGIN_RUNTIME_DIR}/cache"

    async def _main(self):
        logger.info("Initializing plugin...")
        self.settings = SettingsManager(name="config", settings_directory=decky.DECKY_PLUGIN_SETTINGS_DIR)
        
        os.makedirs(self.music_path, exist_ok=True)
        os.makedirs(self.cache_path, exist_ok=True)

        try:
            path = Path(f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp")
            if path.exists():
                path.chmod(0o755)
        except Exception as e:
            print(f"Error setting permissions for yt-dlp: {e}")

        ffmpeg_path = shutil.which("ffmpeg")
        logger.info(f"ffmpeg available: {ffmpeg_path is not None} ({ffmpeg_path or 'not found'})")

        self.updater = PluginUpdater(
            decky.DECKY_PLUGIN_SETTINGS_DIR,
            decky.DECKY_PLUGIN_DIR,
            self.ssl_context,
        )
        self.updater.cleanup_staged()
        self._plugin_update_task = asyncio.create_task(self._plugin_update_loop())

        logger.info("Settings loaded.")

    async def _unload(self):
        task = getattr(self, "_plugin_update_task", None)
        if task is not None:
            task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await task

        if self.yt_process is not None and self.yt_process.returncode is None:
            logger.info("Terminating yt_process...")
            self.yt_process.terminate()
            async with self.yt_process_lock:
                try:
                    await asyncio.wait_for(self.yt_process.communicate(), timeout=5)
                except TimeoutError:
                    logger.warning("yt_process timeout. Killing process.")
                    self.yt_process.kill()

    async def set_setting(self, key, value):
        logger.info(f"Setting config key: {key} = {value}")
        self.settings.setSetting(key, value)

    async def _plugin_update_loop(self):
        while True:
            try:
                await self.updater.check()
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning(f"Plugin update check failed: {exc}")
            await asyncio.sleep(PLUGIN_UPDATE_LOOP_TICK)

    async def plugin_update_status(self):
        return self.updater.status()

    async def check_plugin_updates(self, force: bool = True):
        return await self.updater.check(bool(force))

    async def prepare_plugin_update(self):
        return await self.updater.prepare()

    async def cancel_plugin_update(self):
        return self.updater.cancel()

    async def get_setting(self, key, default):
        value = self.settings.getSetting(key, default)
        logger.info(f"Retrieved config key: {key} = {value}")
        return value

    async def search_yt(self, term: str):
        logger.info(f"Searching YouTube for: {term}")
        ytdlp_path = get_ytdlp_path()
        if os.path.exists(ytdlp_path):
            os.chmod(ytdlp_path, 0o755)

        if self.yt_process is not None and self.yt_process.returncode is None:
            logger.info("Terminating previous yt_process...")
            self.yt_process.terminate()

        try:
            path = Path(f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp")
            if path.exists():
                path.chmod(0o755)
        except:
            pass

        self.yt_process = await asyncio.create_subprocess_exec(
            ytdlp_path,
            f"ytsearch50:{term}",
            "-j",
            "-f", "bestaudio",
            "--match-filters", f"duration<?{20*60}",
            "--no-playlist",
            "--no-warnings",
            "--quiet",
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
            limit=10 * 1024**2,
            env={**os.environ, 'LD_LIBRARY_PATH': '/usr/lib:/lib'},
        )
        logger.info("yt-dlp search process started.")

        # Log stderr in the background so failures are visible in decky logs
        async def log_stderr():
            if not self.yt_process or not self.yt_process.stderr:
                return
            while True:
                line = await self.yt_process.stderr.readline()
                if not line:
                    break
                logger.warning(f"yt-dlp stderr: {line.decode().strip()}")

        asyncio.create_task(log_stderr())

    async def next_yt_result(self):
        async with self.yt_process_lock:
            if not self.yt_process or not (output := self.yt_process.stdout) or not (line := (await output.readline()).strip()):
                logger.info("No more results from yt_process.")
                return None
            logger.debug(f"Received result line: {line[:100]}...")
            try:
                entry = json.loads(line)
                return self.entry_to_info(entry)
            except json.JSONDecodeError as e:
                logger.error(f"Failed to parse yt-dlp output: {e}. Line: {line[:200]}")
                return None

    @staticmethod
    def entry_to_info(entry):
        thumbnails = entry.get("thumbnails") or []
        thumbnail = entry.get("thumbnail") or (thumbnails[0].get("url") if thumbnails else None)
        return {
            "url": entry.get("url"),
            "title": entry.get("title"),
            "id": entry.get("id"),
            "thumbnail": thumbnail,
        }

    async def fetch_page(self, url: str):
        try:
            async with aiohttp.ClientSession() as session:
                headers = {'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36'}
                async with session.get(url, headers=headers, timeout=10, ssl=self.ssl_context) as response:
                    html = await response.text()
                    error = None
                    if response.status == 429:
                        error = "rate_limited"
                    elif response.status == 403 or response.headers.get("cf-mitigated") == "challenge":
                        error = "blocked"
                    elif response.status >= 400:
                        error = "http_error"
                    ray_id = response.headers.get("cf-ray")
                    logger.info(f"fetch_page {response.url} status={response.status} error={error} ray={ray_id}")
                    return {"html": html if error is None else "", "error": error, "status": response.status}

        except asyncio.TimeoutError:
            logger.warning(f"fetch_page timed out: {url}")
            return {"html": "", "error": "timeout", "status": None}
        except Exception as e:
            logger.warning(f"fetch_page failed for {url}: {e}")
            return {"html": "", "error": "network_error", "status": None}

    async def fetch_url(self, url):
        return (await self.fetch_page(url))["html"]

    def local_match(self, id: str) -> str | None:
        filename = glob.escape(id)
        local_matches = [
            x for x in glob.glob(f"{self.music_path}/{filename}.*")
            if os.path.isfile(x) and x.rsplit('.', 1)[-1].lower() in AUDIO_DOWNLOAD_EXTENSIONS
        ]
        if len(local_matches) == 0:
            return None

        return local_matches[0]

    async def local_audio_url(self, id: str):
        filename = get_audio_filename(id)
        local_match = self.local_match(filename)
        if local_match is None:
            return None

        return read_audio_data_url(local_match)

    async def local_audio_exists(self, id: str):
        filename = get_audio_filename(id)
        return self.local_match(filename) is not None

    async def single_yt_url(self, id: str):
        url = id if id.startswith("https://") else f"https://www.youtube.com/watch?v={id}"

        filename = get_audio_filename(id)
        local_match = self.local_match(filename)

        if local_match is not None:
            return read_audio_data_url(local_match)

        result = await asyncio.create_subprocess_exec(
            f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp",
            url,
            "-j",
            "-f",
            "bestaudio[protocol^=http][protocol!*=m3u8]/bestaudio/best",
            "--no-playlist",
            "--no-warnings",
            "--quiet",
            stdout=asyncio.subprocess.PIPE,
            env={**os.environ, 'LD_LIBRARY_PATH': '/usr/lib:/lib'},
        )
        if result.stdout is None or not (output := (await result.stdout.read()).strip()):
            logger.warning("yt-dlp returned no output.")
            return None
        entry = json.loads(output)
        return entry["url"]

    async def download_yt_audio(self, id: str):
        if id.startswith("https://"):
            url = id
        else:
            url = f"https://www.youtube.com/watch?v={id}"

        filename = get_audio_filename(id)
        if self.local_match(filename) is not None:
            return

        has_ffmpeg = shutil.which("ffmpeg") is not None

        if has_ffmpeg:
            process = await asyncio.create_subprocess_exec(
                f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp",
                url,
                "-x",
                "--audio-format", "mp3",
                "--audio-quality", "128K",
                "-o",
                f"{filename}.%(ext)s",
                "-P",
                self.music_path,
                "--no-playlist",
                "--no-warnings",
                "--quiet",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "LD_LIBRARY_PATH": "/usr/lib:/usr/lib64:/lib:/lib64"},
            )
        else:
            process = await asyncio.create_subprocess_exec(
                f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp",
                url,
                "-f",
                "bestaudio[protocol^=http][protocol!*=m3u8]/bestaudio/best",
                "-o",
                f"{filename}.%(ext)s",
                "-P",
                self.music_path,
                "--no-playlist",
                "--no-warnings",
                "--quiet",
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE,
                env={**os.environ, "LD_LIBRARY_PATH": "/usr/lib:/usr/lib64:/lib:/lib64"},
            )
        stdout, stderr = await process.communicate()
        if process.returncode != 0:
            err_msg = stderr.decode() if stderr else 'Unknown error'
            raise Exception(f"yt-dlp failed to download: {err_msg}")

        if not has_ffmpeg:
            original_path = os.path.join(self.music_path, f"{filename}.m4a")
            renamed_path = os.path.join(self.music_path, f"{filename}.webm")
            if os.path.exists(original_path):
                logger.info(f"Renaming {original_path} to {renamed_path}")
                os.rename(original_path, renamed_path)

        local_file = self.local_match(filename)
        if local_file is not None:
            logger.info(f"Downloaded audio: {local_file} ({os.path.getsize(local_file)} bytes), ffmpeg={has_ffmpeg}")
        else:
            logger.warning(f"Download completed but no output file found for {filename}")

    async def download_url(self, url: str, id: str):
        logger.info(f"Downloading file from URL: {url} for id {id}")

        if url.startswith("data:"):
            logger.info("Skipping download because URL is already local audio data")
            return

        filename = get_audio_filename(id)
        ext = infer_download_extension(url)

        try:
            async with aiohttp.ClientSession() as session:
                headers = {
                    'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/91.0.4472.124 Safari/537.36',
                    'Referer': id if id.startswith('https://') else 'https://downloads.khinsider.com/'
                }
                res = await session.get(url, headers=headers, ssl=self.ssl_context)
                logger.info(f"download_url response status: {res.status}, content-type: {res.headers.get('content-type')}")
                res.raise_for_status()
                file_path = os.path.join(self.music_path, f"{filename}.{ext}")
                with open(file_path, "wb") as file:
                    async for chunk in res.content.iter_chunked(1024):
                        file.write(chunk)
                logger.info(f"Download complete: {file_path}")
        except Exception as e:
            logger.error(f"download_url failed for {url}: {e}")
            raise

    async def clear_downloads(self):
        logger.info("Clearing all downloaded music files...")
        try:
            for file in os.listdir(self.music_path):
                full_path = os.path.join(self.music_path, file)
                if os.path.isfile(full_path):
                    logger.info(f"Removing file: {full_path}")
                    os.remove(full_path)
        except FileNotFoundError:
            logger.warning(f"Music path not found: {self.music_path}")

    async def export_cache(self, cache: dict):
        os.makedirs(self.cache_path, exist_ok=True)
        filename = f"backup-{datetime.datetime.now().strftime('%Y-%m-%d %H:%M')}.json"
        full_path = os.path.join(self.cache_path, filename)
        with open(full_path, "w") as file:
            json.dump(cache, file)
        logger.info(f"Cache exported to {full_path}")

    async def list_cache_backups(self):
        logger.info("Listing cache backup files...")
        try:
            return [
                file.rsplit(".", 1)[0]
                for file in os.listdir(self.cache_path)
                if os.path.isfile(os.path.join(self.cache_path, file))
            ]
        except FileNotFoundError:
            logger.warning(f"Cache path not found: {self.cache_path}")
            return []

    async def import_cache(self, name: str):
        path = os.path.join(self.cache_path, f"{name}.json")
        logger.info(f"Importing cache from {path}")
        with open(path, "r") as file:
            return json.load(file)

    async def clear_cache(self):
        logger.info("Clearing all cache files...")
        try:
            for file in os.listdir(self.cache_path):
                full_path = os.path.join(self.cache_path, file)
                if os.path.isfile(full_path):
                    logger.info(f"Removing file: {full_path}")
                    os.remove(full_path)
        except FileNotFoundError:
            logger.warning(f"Cache path not found: {self.cache_path}")

    async def update_yt_dlp(self):
        try:
            yt_dlp_path = Path(f"{decky.DECKY_PLUGIN_DIR}/bin/yt-dlp")
            bin_dir = yt_dlp_path.parent
            
            bin_dir.mkdir(parents=True, exist_ok=True)
            
            async with aiohttp.ClientSession() as session:
                async with session.get("https://api.github.com/repos/yt-dlp/yt-dlp/releases/latest", ssl=self.ssl_context) as response:
                    if response.status != 200:
                        return {"success": False, "message": f"Failed to fetch release info: HTTP {response.status}"}
                    release_data = await response.json()
                    tag_name = release_data.get("tag_name", "")
                
                assets = release_data.get("assets", [])
                binary_asset = None
                for asset in assets:
                    name = asset.get("name", "")
                    if name == "yt-dlp":
                        binary_asset = asset
                        break
                
                if not binary_asset:
                    return {"success": False, "message": "Could not find yt-dlp binary in release assets"}
                
                download_url = binary_asset.get("browser_download_url")
                if not download_url:
                    return {"success": False, "message": "Could not get download URL"}
                
                async with session.get(download_url, ssl=self.ssl_context) as download_response:
                    if download_response.status != 200:
                        return {"success": False, "message": f"Failed to download binary: HTTP {download_response.status}"}
                    
                    temp_path = yt_dlp_path.with_suffix(".tmp")
                    with open(temp_path, "wb") as f:
                        async for chunk in download_response.content.iter_chunked(8192):
                            f.write(chunk)
                    
                    if yt_dlp_path.exists():
                        yt_dlp_path.unlink()
                    temp_path.rename(yt_dlp_path)
                    
                    yt_dlp_path.chmod(0o755)
                    
                    return {"success": True, "message": f"Successfully updated yt-dlp to {tag_name}"}
        
        except Exception as e:
            return {"success": False, "message": f"Error updating yt-dlp: {str(e)}"}
