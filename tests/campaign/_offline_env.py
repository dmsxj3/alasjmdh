"""Set up a standalone regression test in the current candidate worktree."""
import sys
from pathlib import Path
from types import SimpleNamespace


def _load_for_packaged_windows(package, relative_dir):
    # The bundled Python 3.7 / SciPy 1.4 wheel appends .libs to PATH. Windows
    # skips PATH for processes launched with an app package identity.
    if sys.platform != 'win32' or sys.version_info >= (3, 8):
        return
    import ctypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    package_name = getattr(kernel, 'GetCurrentPackageFullName', None)
    size = ctypes.c_uint()
    if package_name is None or package_name(ctypes.byref(size), None) != 122:  # ERROR_INSUFFICIENT_BUFFER
        return

    libs = Path(sys.executable).resolve().parent / 'Lib/site-packages' / relative_dir
    if not libs.is_dir():
        return
    previous = ctypes.create_unicode_buffer(max(1, kernel.GetDllDirectoryW(0, None)))
    kernel.GetDllDirectoryW(len(previous), previous)
    if not kernel.SetDllDirectoryW(str(libs)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if package == 'scipy':
            from scipy import optimize, signal  # noqa: F401
        else:
            import mxnet  # noqa: F401
    finally:
        if not kernel.SetDllDirectoryW(previous.value or None):
            raise ctypes.WinError(ctypes.get_last_error())


def prepare_standalone(real_ocr=False):
    # Dev's test files also run against master. Import application code from cwd.
    root = Path.cwd()
    if not (root / 'module/campaign/campaign_status.py').is_file():
        sys.exit('Run from the candidate repository root')
    sys.path.insert(0, str(root))
    sys.modules.setdefault('pytest', None)  # Suppress module.logger's file output.
    _load_for_packaged_windows('scipy', 'scipy/.libs')
    if real_ocr:
        _load_for_packaged_windows('mxnet', 'mxnet')
    from module.webui.setting import State

    State.deploy_config = SimpleNamespace(UseOcrServer=False)
    return root
