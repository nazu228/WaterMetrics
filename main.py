# main.py
"""
Точка входа в приложение WaterMetrics Professional Edition.
"""
import sys
import os

# Гарантированная регистрация путей DLL для Windows и PyInstaller
if hasattr(sys, '_MEIPASS'):
    if sys.platform == 'win32' and hasattr(os, 'add_dll_directory'):
        try:
            os.add_dll_directory(sys._MEIPASS)
        except Exception:
            pass
    if sys._MEIPASS not in os.environ.get('PATH', ''):
        os.environ['PATH'] = sys._MEIPASS + os.pathsep + os.environ.get('PATH', '')

# Предзагрузка ключевых C-расширений
try:
    import _socket
    import socket
    import _ssl
    import ssl
    import _hashlib
    import hashlib
    import http.client
except Exception:
    pass

import importlib.abc
import importlib.machinery
import importlib.util


class DynamicPatchImporter(importlib.abc.MetaPathFinder):
    """
    Динамический перехватчик модулей (MetaPathFinder) для горячего наката zip-патчей.
    Позволяет скомпилированному PyInstaller .exe исполнять свежие .py модули
    из папки активной версии, перекрывая встроенный байткод.
    """
    def __init__(self, patch_dir: str):
        self.patch_dir = os.path.abspath(patch_dir)
        self.target_packages = {'config', 'core', 'services', 'ui', 'models'}

    def find_spec(self, fullname: str, path, target=None):
        top_pkg = fullname.split('.')[0]
        if top_pkg not in self.target_packages:
            return None

        rel_path = fullname.replace('.', os.sep)
        py_file = os.path.join(self.patch_dir, f"{rel_path}.py")
        if os.path.isfile(py_file):
            return importlib.util.spec_from_file_location(fullname, py_file)

        init_file = os.path.join(self.patch_dir, rel_path, "__init__.py")
        if os.path.isfile(init_file):
            return importlib.util.spec_from_file_location(
                fullname,
                init_file,
                submodule_search_locations=[os.path.join(self.patch_dir, rel_path)]
            )

        dir_path = os.path.join(self.patch_dir, rel_path)
        if os.path.isdir(dir_path):
            spec = importlib.machinery.ModuleSpec(fullname, None, is_package=True)
            spec.submodule_search_locations = [dir_path]
            return spec

        return None


def setup_modular_version_path():
    """Активирует динамический загрузчик патчей для .py модулей."""
    # Получаем версию из реестра/QSettings
    active_ver = "1.4.1"
    try:
        from PySide6.QtCore import QSettings
        settings = QSettings("WaterMetrics", "VersionControl")
        active_ver = settings.value("ActiveVersion", "1.4.1", type=str).lstrip("vV")
    except Exception:
        pass

    data_dir = os.path.join(os.path.expanduser("~"), ".watermetrics")
    versions_dir = os.path.join(data_dir, "versions")
    v_dir = os.path.join(versions_dir, f"v{active_ver}")

    if os.path.isdir(v_dir):
        if v_dir not in sys.path:
            sys.path.insert(0, v_dir)
        importer = DynamicPatchImporter(v_dir)
        sys.meta_path = [f for f in sys.meta_path if not isinstance(f, DynamicPatchImporter)]
        sys.meta_path.insert(0, importer)

    return active_ver


# Активируем динамический загрузчик до импорта проектных модулей
_active_version = setup_modular_version_path()

from PySide6.QtWidgets import QApplication, QMessageBox
from PySide6.QtGui import QSurfaceFormat, QIcon
from config import APP_VERSION
from services.updater_service import VersionManager
from ui.main_window import MainWindow
from ui.styles import DARK_AZURE_QSS


def get_asset_path(filename: str) -> str:
    if getattr(sys, 'frozen', False):
        base_path = sys._MEIPASS
    else:
        base_path = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(base_path, 'assets', filename)


def main():
    if getattr(sys, 'frozen', False):
        base_dir = getattr(sys, '_MEIPASS', os.path.dirname(sys.executable))
        from PySide6.QtCore import QCoreApplication
        for sub in ['plugins', 'PySide6/plugins', 'PySide6/plugins/tls', 'tls']:
            p = os.path.join(base_dir, sub)
            if os.path.isdir(p):
                QCoreApplication.addLibraryPath(p)

    active_ver = setup_modular_version_path()
    VersionManager.crash_guard_mark_starting(active_ver)

    if sys.platform == 'win32':
        try:
            import ctypes
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('watermetrics.calculator.app.1.0')
        except Exception:
            pass

    # Установить OpenGL 3.3 Core + MSAA до создания QApplication
    fmt = QSurfaceFormat()
    fmt.setVersion(3, 3)
    fmt.setProfile(QSurfaceFormat.OpenGLContextProfile.CoreProfile)
    fmt.setSamples(4)
    QSurfaceFormat.setDefaultFormat(fmt)

    app = QApplication(sys.argv)
    
    icon_path = get_asset_path('app_icon.ico')
    if os.path.exists(icon_path):
        app.setWindowIcon(QIcon(icon_path))

    app.setStyleSheet(DARK_AZURE_QSS)

    window = MainWindow()
    if os.path.exists(icon_path):
        window.setWindowIcon(QIcon(icon_path))
        
    window.show()

    # Фиксируем успешный запуск в Crash Guard
    VersionManager.crash_guard_mark_success()

    ret = app.exec()
    try:
        window.close()
        del window
        app.processEvents()
        del app
        import gc
        gc.collect()
    except Exception:
        pass

    sys.exit(ret)

if __name__ == "__main__":
    main()

