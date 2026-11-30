"""
services/updater_service.py — Модуль удаленных обновлений WaterMetrics.
Обеспечивает:
1. Высокоскоростной опрос манифеста релизов в Яндекс Облаке S3 (без лимитов GitHub API).
2. Резервную проверку релизов через GitHub Releases API при сбоях сети (Fallback).
3. Нативный C++ стек сетевых запросов Qt (QNetworkAccessManager) с системными Windows Schannel SSL
   (полностью исключает ошибку '[Errno 2] No such file or directory: base_library.zip' в PyInstaller).
4. Криптографическую валидацию целостности архивов по хэшу SHA-256.
5. Генерацию аппаратного ID (HWID) для лицензирования.
6. Безопасную замену исполняемых файлов на Windows и накат патчей.
"""

import os
import sys
import json
import re
import hashlib
import tempfile
import subprocess
import time
from typing import Optional, Tuple, List, Dict, Any, Callable
from dataclasses import dataclass

from PySide6.QtCore import QThread, Signal, QObject, QSettings, QUrl, QEventLoop, QTimer
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkRequest, QNetworkReply

from config import APP_VERSION, UPDATE_MANIFEST_URL, DEFAULT_GITHUB_REPO, GITHUB_API_BASE, DATA_DIR


def parse_version(version_str: str) -> Tuple[int, ...]:
    """
    Преобразует строку версии (например 'v1.3.1', '1.3.2-patch', 'v2.0') в кортеж чисел.
    """
    if not version_str:
        return (0, 0, 0)

    clean = version_str.strip().lstrip('vV')
    main_part = clean.split('-')[0].split('+')[0]
    tokens = re.findall(r'\d+', main_part)
    if not tokens:
        return (0, 0, 0)
    return tuple(int(t) for t in tokens)


def is_newer_version(current_ver: str, remote_ver: str) -> bool:
    """
    Проверяет, является ли remote_ver более новой, чем current_ver.
    """
    curr = parse_version(current_ver)
    rem = parse_version(remote_ver)

    max_len = max(len(curr), len(rem), 3)
    curr_pad = curr + (0,) * (max_len - len(curr))
    rem_pad = rem + (0,) * (max_len - len(rem))

    return rem_pad > curr_pad


def calculate_file_sha256(filepath: str) -> str:
    """Вычисляет SHA-256 хэш файла."""
    if not os.path.isfile(filepath):
        return ""
    h = hashlib.sha256()
    with open(filepath, "rb") as f:
        while chunk := f.read(65536):
            h.update(chunk)
    return h.hexdigest().lower()


def verify_file_sha256(filepath: str, expected_sha256: str) -> bool:
    """Сверяет SHA-256 хэш файла с ожидаемым."""
    if not expected_sha256 or not str(expected_sha256).strip():
        return True
    actual = calculate_file_sha256(filepath)
    return actual == expected_sha256.strip().lower()


def get_system_hwid() -> str:
    """Генерирует стабильный аппаратный идентификатор системы (HWID)."""
    try:
        if sys.platform == 'win32':
            import winreg
            try:
                with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Cryptography") as key:
                    guid, _ = winreg.QueryValueEx(key, "MachineGuid")
                    if guid:
                        return hashlib.sha256(guid.encode('utf-8')).hexdigest()[:32].upper()
            except Exception:
                pass
        import uuid
        node_id = str(uuid.getnode())
        return hashlib.sha256(node_id.encode('utf-8')).hexdigest()[:32].upper()
    except Exception:
        return "WM-DEFAULT-HWID-0001"


import ssl
import http.client
import urllib.parse


def _get_direct_ssl_context() -> ssl.SSLContext:
    """Создает неблокирующий прямой SSLContext без обращения к certifi / base_library.zip."""
    try:
        ctx = ssl._create_unverified_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    except Exception:
        pass
    try:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        return ctx
    except Exception:
        return ssl.create_default_context()


def fetch_json_via_http_client(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout_ms: int = 10000,
    max_redirects: int = 5
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Резервный HTTP GET запрос и парсинг JSON через чистый http.client.
    """
    curr_url = url
    for _ in range(max_redirects):
        try:
            p = urllib.parse.urlparse(curr_url)
            port = p.port or (443 if p.scheme == 'https' else 80)
            ctx = _get_direct_ssl_context() if p.scheme == 'https' else None

            timeout_sec = max(1.0, timeout_ms / 1000.0)
            if p.scheme == 'https':
                conn = http.client.HTTPSConnection(p.hostname, port, context=ctx, timeout=timeout_sec)
            else:
                conn = http.client.HTTPConnection(p.hostname, port, timeout=timeout_sec)

            req_headers = {"User-Agent": f"WaterMetrics-App/{APP_VERSION}"}
            if headers:
                req_headers.update(headers)

            path = p.path or '/'
            if p.query:
                path += '?' + p.query

            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()

            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if loc:
                    curr_url = urllib.parse.urljoin(curr_url, loc)
                    conn.close()
                    continue

            if resp.status == 200:
                body = resp.read().decode('utf-8', errors='replace')
                conn.close()
                try:
                    return json.loads(body), None
                except Exception as ex:
                    return None, f"Ошибка парсинга ответа: {ex}"

            err = f"HTTP {resp.status} {resp.reason}"
            conn.close()
            return None, err

        except Exception as e:
            return None, str(e)

    return None, "Превышено максимальное количество редиректов"


def download_file_via_http_client(
    url: str,
    dest_path: str,
    progress_cb: Optional[Callable[[int, int, int], None]] = None,
    cancel_chk: Optional[Callable[[], bool]] = None,
    timeout_ms: int = 120000,
    max_redirects: int = 5
) -> Tuple[bool, Optional[str]]:
    """
    Резервное потоковое скачивание файла через http.client.
    """
    curr_url = url
    for _ in range(max_redirects):
        try:
            os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
            p = urllib.parse.urlparse(curr_url)
            port = p.port or (443 if p.scheme == 'https' else 80)
            ctx = _get_direct_ssl_context() if p.scheme == 'https' else None

            timeout_sec = max(10.0, timeout_ms / 1000.0)
            if p.scheme == 'https':
                conn = http.client.HTTPSConnection(p.hostname, port, context=ctx, timeout=timeout_sec)
            else:
                conn = http.client.HTTPConnection(p.hostname, port, timeout=timeout_sec)

            req_headers = {"User-Agent": f"WaterMetrics-App/{APP_VERSION}"}
            path = p.path or '/'
            if p.query:
                path += '?' + p.query

            conn.request("GET", path, headers=req_headers)
            resp = conn.getresponse()

            if resp.status in (301, 302, 303, 307, 308):
                loc = resp.getheader("Location")
                if loc:
                    curr_url = urllib.parse.urljoin(curr_url, loc)
                    conn.close()
                    continue

            if resp.status == 200:
                total_size = int(resp.getheader("Content-Length", 0))
                downloaded = 0
                chunk_size = 64 * 1024

                with open(dest_path, "wb") as f:
                    while True:
                        if cancel_chk and cancel_chk():
                            f.close()
                            conn.close()
                            if os.path.exists(dest_path):
                                try: os.remove(dest_path)
                                except Exception: pass
                            return False, "Загрузка отменена пользователем"

                        chunk = resp.read(chunk_size)
                        if not chunk:
                            break

                        f.write(chunk)
                        downloaded += len(chunk)

                        pct = int((downloaded / total_size) * 100) if total_size > 0 else 0
                        if progress_cb:
                            progress_cb(pct, downloaded, total_size)

                conn.close()
                return True, None

            err = f"HTTP {resp.status} {resp.reason}"
            conn.close()
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            return False, err

        except Exception as e:
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            return False, str(e)

    return False, "Превышено максимальное количество редиректов"


def fetch_json_via_qt(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout_ms: int = 10000
) -> Tuple[Optional[Dict[str, Any]], Optional[str]]:
    """
    Выполняет нативный асинхронный HTTP/HTTPS запрос и парсинг JSON через Qt C++ (QNetworkAccessManager).
    Использует системный криптопровайдер Windows Schannel, полностью минуя Python base_library.zip.
    """
    from PySide6.QtCore import QCoreApplication
    if not QCoreApplication.instance():
        # Fallback на чистый http.client если Qt-приложение не инициализировано
        return fetch_json_via_http_client(url, headers=headers, timeout_ms=timeout_ms)

    try:
        manager = QNetworkAccessManager()
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, f"WaterMetrics-App/{APP_VERSION}")
        if headers:
            for k, v in headers.items():
                req.setRawHeader(k.encode('utf-8'), v.encode('utf-8'))

        reply = manager.get(req)
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)

        timed_out = [False]

        def on_timeout():
            timed_out[0] = True
            reply.abort()
            loop.quit()

        timer.timeout.connect(on_timeout)
        reply.finished.connect(loop.quit)
        timer.start(timeout_ms)
        loop.exec()

        if timed_out[0]:
            reply.deleteLater()
            return None, "Таймаут подключения к серверу обновлений"

        if reply.error() != QNetworkReply.NetworkError.NoError:
            err_msg = reply.errorString()
            reply.deleteLater()
            return None, err_msg

        raw_data = reply.readAll().data()
        reply.deleteLater()
        try:
            return json.loads(raw_data.decode('utf-8', errors='replace')), None
        except Exception as ex:
            return None, f"Ошибка парсинга JSON: {ex}"

    except Exception as e:
        return None, str(e)


def download_file_via_qt(
    url: str,
    dest_path: str,
    progress_cb: Optional[Callable[[int, int, int], None]] = None,
    cancel_chk: Optional[Callable[[], bool]] = None,
    timeout_ms: int = 120000
) -> Tuple[bool, Optional[str]]:
    """
    Потоковое скачивание файла через нативный Qt C++ QNetworkAccessManager с отслеживанием прогресса.
    """
    from PySide6.QtCore import QCoreApplication
    if not QCoreApplication.instance():
        return download_file_via_http_client(url, dest_path, progress_cb, cancel_chk, timeout_ms)

    try:
        os.makedirs(os.path.dirname(os.path.abspath(dest_path)), exist_ok=True)
        manager = QNetworkAccessManager()
        req = QNetworkRequest(QUrl(url))
        req.setAttribute(QNetworkRequest.Attribute.RedirectPolicyAttribute, QNetworkRequest.RedirectPolicy.NoLessSafeRedirectPolicy)
        req.setHeader(QNetworkRequest.KnownHeaders.UserAgentHeader, f"WaterMetrics-App/{APP_VERSION}")

        reply = manager.get(req)
        loop = QEventLoop()
        timer = QTimer()
        timer.setSingleShot(True)

        file_handle = open(dest_path, "wb")
        cancelled = [False]
        timed_out = [False]

        def on_ready_read():
            if cancel_chk and cancel_chk():
                cancelled[0] = True
                reply.abort()
                return
            chunk = reply.readAll().data()
            if chunk:
                file_handle.write(chunk)

        def on_progress(bytes_received: int, bytes_total: int):
            if cancel_chk and cancel_chk():
                cancelled[0] = True
                reply.abort()
                return
            pct = int((bytes_received / bytes_total) * 100) if bytes_total > 0 else 0
            if progress_cb:
                progress_cb(pct, bytes_received, bytes_total)

        def on_timeout():
            timed_out[0] = True
            reply.abort()
            loop.quit()

        reply.readyRead.connect(on_ready_read)
        reply.downloadProgress.connect(on_progress)
        reply.finished.connect(loop.quit)
        timer.timeout.connect(on_timeout)
        timer.start(timeout_ms)

        loop.exec()

        # Дочитываем остаток буфера
        chunk = reply.readAll().data()
        if chunk:
            file_handle.write(chunk)
        file_handle.close()

        if cancelled[0]:
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            return False, "Загрузка отменена пользователем"

        if timed_out[0]:
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            return False, "Превышено время ожидания загрузки файла"

        if reply.error() != QNetworkReply.NetworkError.NoError:
            err_msg = reply.errorString()
            reply.deleteLater()
            if os.path.exists(dest_path):
                try: os.remove(dest_path)
                except Exception: pass
            return False, err_msg

        reply.deleteLater()
        return True, None

    except Exception as e:
        if os.path.exists(dest_path):
            try: os.remove(dest_path)
            except Exception: pass
        return False, str(e)


class VersionManager:
    """
    Менеджер версий кодовой базы, безопасного отката и Crash-Guard системы.
    """
    VERSIONS_DIR = os.path.join(DATA_DIR, "versions")
    MAX_STORED_VERSIONS = 3

    @classmethod
    def get_versions_dir(cls) -> str:
        os.makedirs(cls.VERSIONS_DIR, exist_ok=True)
        return cls.VERSIONS_DIR

    @classmethod
    def get_installed_versions(cls) -> List[str]:
        """Возвращает список установленных локальных версий, отсортированных по убыванию."""
        v_dir = cls.get_versions_dir()
        versions = [APP_VERSION]
        if os.path.exists(v_dir):
            for d in os.listdir(v_dir):
                d_path = os.path.join(v_dir, d)
                if os.path.isdir(d_path) and (d.startswith("v") or d[0].isdigit()):
                    v_str = d.lstrip("vV")
                    if v_str not in versions:
                        versions.append(v_str)

        versions.sort(key=lambda v: parse_version(v), reverse=True)
        return versions

    @classmethod
    def get_active_version(cls) -> str:
        settings = QSettings("WaterMetrics", "VersionControl")
        active = settings.value("ActiveVersion", APP_VERSION, type=str)
        if not active:
            return APP_VERSION
        clean_v = active.lstrip("vV")
        if clean_v != APP_VERSION.lstrip("vV"):
            v_dir = os.path.join(cls.get_versions_dir(), f"v{clean_v}")
            if not os.path.isdir(v_dir):
                return APP_VERSION
        return clean_v

    @classmethod
    def set_active_version(cls, version_str: str):
        settings = QSettings("WaterMetrics", "VersionControl")
        clean_v = version_str.lstrip("vV")
        settings.setValue("ActiveVersion", clean_v)

    @classmethod
    def install_patch(cls, zip_path: str, version_str: str) -> bool:
        """Распаковывает zip-патч в папку новой версии и активирует ее."""
        import zipfile
        import shutil
        try:
            clean_v = version_str.lstrip("vV")
            target_dir = os.path.join(cls.get_versions_dir(), f"v{clean_v}")
            os.makedirs(target_dir, exist_ok=True)

            with zipfile.ZipFile(zip_path, 'r') as z:
                z.extractall(target_dir)

            entries = [e for e in os.listdir(target_dir) if not e.startswith('.')]
            if len(entries) == 1:
                single_sub = os.path.join(target_dir, entries[0])
                if os.path.isdir(single_sub):
                    for item in os.listdir(single_sub):
                        dst = os.path.join(target_dir, item)
                        if os.path.exists(dst):
                            if os.path.isdir(dst):
                                shutil.rmtree(dst, ignore_errors=True)
                            else:
                                os.remove(dst)
                        shutil.move(os.path.join(single_sub, item), dst)
                    try:
                        shutil.rmtree(single_sub, ignore_errors=True)
                    except Exception:
                        pass

            cls.set_active_version(clean_v)
            cls.cleanup_old_versions()
            return True
        except Exception as e:
            print(f"[VersionManager] Ошибка установки патча: {e}")
            return False

    @classmethod
    def cleanup_old_versions(cls):
        """Удаляет старые версии, оставляя только последние MAX_STORED_VERSIONS."""
        import shutil
        installed = cls.get_installed_versions()
        active = cls.get_active_version()
        to_keep = set(installed[:cls.MAX_STORED_VERSIONS])
        to_keep.add(active)
        to_keep.add(APP_VERSION)

        v_dir = cls.get_versions_dir()
        if os.path.exists(v_dir):
            for d in os.listdir(v_dir):
                d_clean = d.lstrip("vV")
                if d_clean not in to_keep:
                    full_p = os.path.join(v_dir, d)
                    try:
                        shutil.rmtree(full_p, ignore_errors=True)
                    except Exception:
                        pass

    @classmethod
    def rollback_to_previous_version(cls) -> Optional[str]:
        """Откатывает активную версию на предыдущую стабильную."""
        installed = cls.get_installed_versions()
        current = cls.get_active_version()

        try:
            idx = installed.index(current)
            if idx + 1 < len(installed):
                fallback = installed[idx + 1]
                cls.set_active_version(fallback)
                return fallback
        except ValueError:
            pass

        if installed:
            fallback = installed[-1]
            cls.set_active_version(fallback)
            return fallback
        return None

    @classmethod
    def crash_guard_mark_starting(cls, version_str: str):
        """Фиксирует начало запуска версии."""
        settings = QSettings("WaterMetrics", "CrashGuard")
        settings.setValue("Status", "STARTING")
        settings.setValue("Version", version_str.lstrip("vV"))

    @classmethod
    def crash_guard_mark_success(cls):
        """Фиксирует успешный старт программы (окно открыто)."""
        settings = QSettings("WaterMetrics", "CrashGuard")
        settings.setValue("Status", "SUCCESS")

    @classmethod
    def crash_guard_check_crashed(cls) -> Optional[Tuple[str, str]]:
        """
        Проверяет, не упал ли прошлый запуск.
        Если упал — автоматически откатывает на предыдущую версию.
        Возвращает (failed_version, fallback_version) или None.
        """
        settings = QSettings("WaterMetrics", "CrashGuard")
        status = settings.value("Status", "SUCCESS", type=str)
        crashed_ver = settings.value("Version", APP_VERSION, type=str)

        if status == "STARTING":
            fallback = cls.rollback_to_previous_version()
            settings.setValue("Status", "RECOVERED")
            return (crashed_ver, fallback or APP_VERSION)
        return None


@dataclass
class GitHubReleaseInfo:
    tag_name: str
    version: str
    name: str
    body: str
    published_at: str
    html_url: str
    asset_name: Optional[str] = None
    asset_download_url: Optional[str] = None
    asset_size: int = 0
    is_patch: bool = False
    sha256: Optional[str] = None
    source: str = "yandex_s3"


ReleaseInfo = GitHubReleaseInfo


class GitHubUpdateChecker(QThread):
    """
    Асинхронный воркер проверки обновлений.
    1. Приоритетно опрашивает манифест в Яндекс Облаке S3 (РФ).
    2. При отсутствии связи выполняет Fallback на GitHub Releases API.
    """
    update_available = Signal(object)      # GitHubReleaseInfo
    already_latest = Signal(str)          # current_version
    check_failed = Signal(str)            # error_message

    def __init__(
        self,
        manifest_url: str = UPDATE_MANIFEST_URL,
        repo: str = DEFAULT_GITHUB_REPO,
        current_ver: str = APP_VERSION,
        parent: Optional[QObject] = None
    ):
        super().__init__(parent)
        self.manifest_url = manifest_url.strip() if manifest_url else UPDATE_MANIFEST_URL
        self.repo = repo.strip() if repo else DEFAULT_GITHUB_REPO
        self.current_ver = current_ver
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        try:
            # ─── 1. КАНАЛ ЯНДЕКС ОБЛАКО S3 (ОСНОВНОЙ) ───
            s3_data, s3_err = None, None
            if self.manifest_url:
                s3_data, s3_err = fetch_json_via_qt(self.manifest_url, timeout_ms=6000)

            if self._is_cancelled:
                return

            if s3_data and isinstance(s3_data, dict) and "version" in s3_data:
                remote_v = str(s3_data.get("version", "")).strip()
                tag = f"v{remote_v}" if not remote_v.startswith("v") else remote_v
                r_name = s3_data.get("release_name", f"WaterMetrics {tag}")
                notes = s3_data.get("release_notes", s3_data.get("body", "Плановое обновление WaterMetrics."))
                pub_at = s3_data.get("published_at", "")
                dl_url = s3_data.get("download_url", "")
                h_url = s3_data.get("html_url", f"https://github.com/{self.repo}/releases")
                sha = s3_data.get("sha256", "")
                a_name = s3_data.get("asset_name", os.path.basename(dl_url) if dl_url else f"WaterMetrics_{tag}.zip")
                a_size = int(s3_data.get("size", 0))
                is_patch = bool(s3_data.get("is_patch", dl_url.lower().endswith(".zip")))

                release_info = GitHubReleaseInfo(
                    tag_name=tag,
                    version=remote_v.lstrip("vV"),
                    name=r_name,
                    body=notes,
                    published_at=pub_at,
                    html_url=h_url,
                    asset_name=a_name,
                    asset_download_url=dl_url,
                    asset_size=a_size,
                    is_patch=is_patch,
                    sha256=sha,
                    source="yandex_s3"
                )

                if is_newer_version(self.current_ver, remote_v):
                    self.update_available.emit(release_info)
                else:
                    self.already_latest.emit(self.current_ver)
                return

            # ─── 2. РЕЗЕРВНЫЙ КАНАЛ GITHUB RELEASES API (FALLBACK) ───
            if self._is_cancelled:
                return

            if not self.repo or "/" not in self.repo:
                self.check_failed.emit(f"Не удалось подключиться к серверу обновлений (S3: {s3_err})")
                return

            gh_url = f"{GITHUB_API_BASE}/{self.repo}/releases/latest"
            gh_data, gh_err = fetch_json_via_qt(
                gh_url,
                headers={"Accept": "application/vnd.github.v3+json"},
                timeout_ms=8000
            )

            if self._is_cancelled:
                return

            if gh_data and isinstance(gh_data, dict) and "tag_name" in gh_data:
                tag_name = gh_data.get("tag_name", "")
                release_name = gh_data.get("name", tag_name)
                body = gh_data.get("body", "")
                published_at = gh_data.get("published_at", "")
                html_url = gh_data.get("html_url", f"https://github.com/{self.repo}/releases")
                assets = gh_data.get("assets", [])

                chosen_asset_name = None
                chosen_download_url = None
                chosen_size = 0
                is_patch = False

                is_frozen = getattr(sys, 'frozen', False)

                if is_frozen:
                    # Для standalone EXE: сначала инсталлятор/exe
                    for asset in assets:
                        name = asset.get("name", "")
                        if "setup" in name.lower() and name.lower().endswith(".exe"):
                            chosen_asset_name = name
                            chosen_download_url = asset.get("browser_download_url")
                            chosen_size = asset.get("size", 0)
                            break
                    if not chosen_download_url:
                        for asset in assets:
                            name = asset.get("name", "")
                            if name.lower() == "watermetrics.exe":
                                chosen_asset_name = name
                                chosen_download_url = asset.get("browser_download_url")
                                chosen_size = asset.get("size", 0)
                                break
                    if not chosen_download_url:
                        for asset in assets:
                            name = asset.get("name", "")
                            if name.lower().endswith(".zip"):
                                chosen_asset_name = name
                                chosen_download_url = asset.get("browser_download_url")
                                chosen_size = asset.get("size", 0)
                                is_patch = True
                                break
                else:
                    # В режиме скрипта Python: приоритет легковесному patch.zip
                    for asset in assets:
                        name = asset.get("name", "")
                        if "patch" in name.lower() and name.lower().endswith(".zip"):
                            chosen_asset_name = name
                            chosen_download_url = asset.get("browser_download_url")
                            chosen_size = asset.get("size", 0)
                            is_patch = True
                            break
                    if not chosen_download_url:
                        for asset in assets:
                            name = asset.get("name", "")
                            if name.lower().endswith(".zip"):
                                chosen_asset_name = name
                                chosen_download_url = asset.get("browser_download_url")
                                chosen_size = asset.get("size", 0)
                                is_patch = True
                                break

                if not chosen_download_url:
                    chosen_download_url = gh_data.get("zipball_url") or f"https://github.com/{self.repo}/archive/refs/tags/{tag_name}.zip"
                    chosen_asset_name = f"WaterMetrics_{tag_name}.zip"
                    is_patch = True

                release_info = GitHubReleaseInfo(
                    tag_name=tag_name,
                    version=tag_name.lstrip('vV'),
                    name=release_name,
                    body=body,
                    published_at=published_at,
                    html_url=html_url,
                    asset_name=chosen_asset_name,
                    asset_download_url=chosen_download_url,
                    asset_size=chosen_size,
                    is_patch=is_patch,
                    source="github"
                )

                if is_newer_version(self.current_ver, tag_name):
                    self.update_available.emit(release_info)
                else:
                    self.already_latest.emit(self.current_ver)
                return

            # Оба канала недоступны
            err_msg = s3_err or gh_err or "Не удалось связаться с серверами обновлений"
            self.check_failed.emit(f"Не удалось подключиться к серверу обновлений: {err_msg}")

        except Exception as e:
            self.check_failed.emit(f"Ошибка проверки обновлений: {str(e)}")


RemoteUpdateChecker = GitHubUpdateChecker


class GitHubAssetDownloader(QThread):
    """
    Асинхронный воркер потокового скачивания файла обновления с валидацией SHA-256.
    """
    progress = Signal(int, int, int)       # percent (0-100), bytes_downloaded, total_bytes
    finished = Signal(str)                 # local_temp_file_path
    failed = Signal(str)                   # error_message

    def __init__(
        self,
        download_url: str,
        filename: str = "WaterMetrics_update.zip",
        expected_sha256: Optional[str] = None,
        parent: Optional[QObject] = None
    ):
        super().__init__(parent)
        self.download_url = download_url
        self.filename = filename
        self.expected_sha256 = expected_sha256
        self._is_cancelled = False

    def cancel(self):
        self._is_cancelled = True

    def run(self):
        temp_file_path = ""
        try:
            temp_dir = os.path.join(tempfile.gettempdir(), "watermetrics_updater")
            os.makedirs(temp_dir, exist_ok=True)
            temp_file_path = os.path.join(temp_dir, self.filename)

            def on_progress(pct: int, received: int, total: int):
                self.progress.emit(pct, received, total)

            success, err_msg = download_file_via_qt(
                url=self.download_url,
                dest_path=temp_file_path,
                progress_cb=on_progress,
                cancel_chk=lambda: self._is_cancelled
            )

            if self._is_cancelled:
                return

            if not success:
                self.failed.emit(f"Ошибка загрузки файла: {err_msg}")
                return

            # Валидация SHA-256
            if self.expected_sha256 and str(self.expected_sha256).strip():
                if not verify_file_sha256(temp_file_path, self.expected_sha256):
                    if os.path.exists(temp_file_path):
                        try: os.remove(temp_file_path)
                        except Exception: pass
                    self.failed.emit("Контрольная сумма SHA-256 не совпадает (файл поврежден при передаче)!")
                    return

            self.finished.emit(temp_file_path)

        except Exception as e:
            if temp_file_path and os.path.exists(temp_file_path):
                try: os.remove(temp_file_path)
                except Exception: pass
            self.failed.emit(f"Ошибка при сохранении обновления: {str(e)}")


RemoteAssetDownloader = GitHubAssetDownloader


class WindowsUpdateDeployer:
    """
    Утилита для развертывания и безопасной замены исполняемого файла на Windows.
    """

    @staticmethod
    def apply_update(downloaded_file: str, version_str: str = "") -> bool:
        """
        Применяет обновление (zip-патч, инсталлятор Inno Setup или бинарник EXE).
        """
        try:
            is_frozen = getattr(sys, 'frozen', False)
            current_exe = sys.executable if is_frozen else os.path.abspath(sys.argv[0])
            current_pid = os.getpid()

            # Изолированное окружение без _MEIPASS / _MEIPASS2 для дочерних процессов
            clean_env = os.environ.copy()
            clean_env.pop('_MEIPASS2', None)
            clean_env.pop('_MEIPASS', None)

            # 1. ОБРАБОТКА ИНСТАЛЛЯТОРА (Inno Setup)
            if "setup" in os.path.basename(downloaded_file).lower() or "install" in os.path.basename(downloaded_file).lower():
                if sys.platform == 'win32':
                    try:
                        os.startfile(downloaded_file)
                    except Exception:
                        subprocess.Popen([downloaded_file], creationflags=subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP, close_fds=True, env=clean_env)
                else:
                    subprocess.Popen([downloaded_file], env=clean_env)
                return True

            # 2. ОБРАБОТКА ZIP-ПАТЧА
            if downloaded_file.lower().endswith(".zip"):
                ok = VersionManager.install_patch(downloaded_file, version_str or APP_VERSION)
                if not ok:
                    return False

                # В режиме исходного кода (Python) копируем файлы в рабочую директорию
                if not is_frozen:
                    import shutil
                    clean_v = (version_str or APP_VERSION).lstrip("vV")
                    target_dir = os.path.join(VersionManager.get_versions_dir(), f"v{clean_v}")
                    if os.path.exists(target_dir):
                        root_app_dir = os.path.abspath(os.path.dirname(os.path.dirname(__file__)))
                        for item in os.listdir(target_dir):
                            src_item = os.path.join(target_dir, item)
                            dst_item = os.path.join(root_app_dir, item)
                            if os.path.isdir(src_item) and item not in ('.git', '__pycache__', '.pytest_cache', 'versions'):
                                shutil.copytree(src_item, dst_item, dirs_exist_ok=True)
                            elif os.path.isfile(src_item):
                                shutil.copy2(src_item, dst_item)

                if is_frozen:
                    temp_dir = tempfile.gettempdir()
                    bat_path = os.path.join(temp_dir, "watermetrics_restart.bat")
                    bat_content = f"""@echo off
chcp 65001 > nul
set _MEIPASS2=
set _MEIPASS=
:wait_loop
tasklist /FI "PID eq {current_pid}" 2>NUL | find /I "{current_pid}" >NUL
if not errorlevel 1 (
    timeout /t 1 /nobreak > nul
    goto wait_loop
)
timeout /t 1 /nobreak > nul
start "" "{current_exe}"
del "%~f0" > nul 2>&1
exit
"""
                    with open(bat_path, "w", encoding="utf-8") as f:
                        f.write(bat_content)

                    creation_flags = 0
                    if sys.platform == 'win32':
                        creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000

                    subprocess.Popen(["cmd.exe", "/c", bat_path], creationflags=creation_flags, close_fds=True, env=clean_env)
                else:
                    subprocess.Popen([sys.executable, current_exe], close_fds=True, env=clean_env)
                return True

            # 3. В РЕЖИМЕ ПРЯМОГО .EXE БИНАРНИКА (автономная замена через bat-скрипт)
            if is_frozen and downloaded_file.lower().endswith(".exe"):
                temp_dir = tempfile.gettempdir()
                bat_path = os.path.join(temp_dir, "watermetrics_apply_update.bat")

                bat_content = f"""@echo off
chcp 65001 > nul
echo Ожидание завершения WaterMetrics (PID: {current_pid})...
:wait_loop
tasklist /FI "PID eq {current_pid}" 2>NUL | find /I "{current_pid}" >NUL
if not errorlevel 1 (
    timeout /t 1 /nobreak > nul
    goto wait_loop
)

timeout /t 1 /nobreak > nul
echo Замена файла программы...
copy /Y "{downloaded_file}" "{current_exe}" > nul

echo Запуск обновленного WaterMetrics...
start "" "{current_exe}"

del "{downloaded_file}" > nul 2>&1
del "%~f0" > nul 2>&1
exit
"""
                with open(bat_path, "w", encoding="utf-8") as f:
                    f.write(bat_content)

                creation_flags = 0
                if sys.platform == 'win32':
                    creation_flags = subprocess.CREATE_NEW_PROCESS_GROUP | 0x08000000

                subprocess.Popen(["cmd.exe", "/c", bat_path], creationflags=creation_flags, close_fds=True, env=clean_env)
                return True

            return True

        except Exception as e:
            print(f"[UpdateDeployer] Ошибка развертывания: {e}")
            return False
