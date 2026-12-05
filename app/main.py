"""PackSwitch desktop launcher — Apple-style HiDPI 2K/4K UI with strict local isolation."""

from __future__ import annotations

import argparse
import ctypes
import os
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

# Enforce strict project-local isolation BEFORE importing third-party libraries
from .env_isolation import APP_ICO_PATH, TMP_DIR, WEBVIEW_DIR, setup_isolation

setup_isolation()


def _ensure_stdio_for_pythonw() -> None:
    """When launched via pythonw.exe on Windows, sys.stdout/stderr are None.

    Redirect them to a project-local log file inside .cache/tmp so uvicorn,
    logging, and print() never crash with AttributeError('isatty').
    """
    log_path = TMP_DIR / "packswitch.log"
    if sys.stdout is None or sys.stderr is None:
        log_file = open(log_path, "a", encoding="utf-8", buffering=1)
        if sys.stdout is None:
            sys.stdout = log_file
        if sys.stderr is None:
            sys.stderr = log_file


_ensure_stdio_for_pythonw()

import uvicorn  # noqa: E402
from .server import app, set_desktop_window  # noqa: E402


def _enable_windows_hidpi() -> None:
    """Enable Per-Monitor-V2 DPI awareness and dedicated AppUserModelID on Windows."""
    if os.name != "nt":
        return
    try:
        # Ensure Windows taskbar displays PackSwitch's own icon rather than pythonw.exe's
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID("PackSwitch.MCResourcePackConverter.1")
    except Exception:
        pass
    try:
        # DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = -4
        ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
    except Exception:
        try:
            ctypes.windll.shcore.SetProcessDpiAwareness(2)
        except Exception:
            try:
                ctypes.windll.user32.SetProcessDPIAware()
            except Exception:
                pass


_WIN32_ICON_HANDLES: list[int] = []
_MAIN_WINDOW_HWND: int = 0


def _capture_win32_hwnd(window: object) -> int:
    """Capture the Win32 HWND safely on the UI thread (called from window.events.shown)."""
    global _MAIN_WINDOW_HWND
    if os.name != "nt":
        return 0
    try:
        native = getattr(window, "native", None)
        if native is not None:
            hwnd = int(native.Handle.ToInt64())
            if hwnd:
                _MAIN_WINDOW_HWND = hwnd
                return hwnd
    except Exception:
        pass
    return _MAIN_WINDOW_HWND


def _apply_win32_window_icon(window: object, ico_path: Path) -> None:
    """Apply crisp multi-resolution Win32 ICON_BIG / ICON_SMALL to the PyWebView window."""
    if os.name != "nt" or not ico_path.is_file():
        return
    try:
        hwnd = _capture_win32_hwnd(window)
        if not hwnd:
            return
        user32 = ctypes.windll.user32
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            ctypes.c_uint,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_uint,
        ]
        user32.SendMessageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_uint,
            ctypes.c_size_t,
            ctypes.c_void_p,
        ]
        IMAGE_ICON = 1
        LR_LOADFROMFILE = 0x00000010
        WM_SETICON = 0x0080
        ICON_SMALL = 0
        ICON_BIG = 1

        big_sz = max(64, int(user32.GetSystemMetrics(11)))   # SM_CXICON
        small_sz = max(24, int(user32.GetSystemMetrics(49)))  # SM_CXSMICON
        h_big = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, big_sz, big_sz, LR_LOADFROMFILE)
        h_small = user32.LoadImageW(None, str(ico_path), IMAGE_ICON, small_sz, small_sz, LR_LOADFROMFILE)
        if h_big:
            _WIN32_ICON_HANDLES.append(int(h_big))
            user32.SendMessageW(ctypes.c_void_p(hwnd), WM_SETICON, ICON_BIG, ctypes.c_void_p(h_big))
        if h_small:
            _WIN32_ICON_HANDLES.append(int(h_small))
            user32.SendMessageW(ctypes.c_void_p(hwnd), WM_SETICON, ICON_SMALL, ctypes.c_void_p(h_small))
    except Exception:
        pass


def _find_free_port(host: str = "127.0.0.1") -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind((host, 0))
        return int(s.getsockname()[1])


def _bind_local_socket(host: str = "127.0.0.1", port: int | None = None) -> tuple[socket.socket, int]:
    """Bind a local TCP socket once and pass it directly to uvicorn (eliminates port TOCTOU races)."""
    last_exc: OSError | None = None
    attempts = 1 if port else 5
    for _ in range(attempts):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.bind((host, port or 0))
            sock.set_inheritable(True)
            bound_port = int(sock.getsockname()[1])
            return sock, bound_port
        except OSError as exc:
            last_exc = exc
            try:
                sock.close()
            except OSError:
                pass
    raise RuntimeError(f"无法绑定本地端口 ({host}:{port or 0})：{last_exc}")


def _wait_for_server(
    host: str,
    port: int,
    timeout: float = 20.0,
    server: object | None = None,
    server_done: threading.Event | None = None,
    server_errors: list[str] | None = None,
) -> tuple[bool, str | None]:
    deadline = time.time() + timeout
    while time.time() < deadline:
        if server_done is not None and server_done.is_set():
            detail = server_errors[0] if server_errors else "后端服务线程意外提前退出"
            return False, detail
        if server is not None and getattr(server, "started", False):
            try:
                with socket.create_connection((host, port), timeout=0.35):
                    return True, None
            except OSError:
                pass
        else:
            try:
                with socket.create_connection((host, port), timeout=0.25):
                    return True, None
            except OSError:
                pass
        time.sleep(0.08)
    if server_errors:
        return False, server_errors[0]
    return False, None


def _apply_windows_titlebar_theme(dark: bool) -> None:
    """Sync Windows 11 native titlebar color with the in-app Light / Dark theme."""
    if os.name != "nt":
        return
    try:
        hwnd = _MAIN_WINDOW_HWND or int(ctypes.windll.user32.GetActiveWindow() or 0)
        if not hwnd:
            return
        value = ctypes.c_int(1 if dark else 0)
        # DWMWA_USE_IMMERSIVE_DARK_MODE = 20 (Windows 10 20H1+ / Windows 11)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            ctypes.c_void_p(hwnd), 20, ctypes.byref(value), ctypes.sizeof(value)
        )
    except Exception:
        pass


class DesktopBridge:
    """JS-to-Python bridge exposed via window.pywebview.api in desktop mode.

    IMPORTANT: Do NOT attach window/CLR objects as attributes on this class, because
    pywebview recursively introspects all attributes of js_api when injecting JS bindings!
    """

    def get_environment_info(self) -> dict[str, str]:
        return {
            "webview_cache": str(WEBVIEW_DIR),
            "platform": sys.platform,
        }

    def set_window_theme(self, theme: str) -> bool:
        _apply_windows_titlebar_theme(theme == "dark")
        return True

    def consume_dropped_paths(self) -> list[str]:
        """Pop native full file/folder paths captured by WebView2 FilesDropped without DOM serialization."""
        try:
            from webview.dom import _dnd_state

            paths_list = _dnd_state.get("paths")
            if not paths_list:
                return []
            raw = list(paths_list)
            paths_list.clear()
            return [full_path for _name, full_path in raw if full_path]
        except Exception:
            return []


def _launch_edge_app_fallback(url: str) -> None:
    """Fallback to Microsoft Edge --app window with 100% project-isolated profile."""
    edge_candidates = [
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ]
    edge = next((p for p in edge_candidates if p.is_file()), None)
    profile_dir = WEBVIEW_DIR / "edge_app_profile"
    profile_dir.mkdir(parents=True, exist_ok=True)
    if edge:
        proc = subprocess.Popen([
            str(edge),
            f"--app={url}",
            f"--user-data-dir={profile_dir}",
            f"--disk-cache-dir={profile_dir / 'cache'}",
            "--window-size=1180,820",
            "--no-first-run",
            "--no-default-browser-check",
        ])
        proc.wait()
    else:
        import webbrowser
        webbrowser.open(url)
        try:
            while True:
                time.sleep(1)
        except KeyboardInterrupt:
            pass


def run_desktop(web_only: bool = False, port: int | None = None) -> None:
    _enable_windows_hidpi()
    host = "127.0.0.1"
    bound_sock, chosen_port = _bind_local_socket(host, port)
    url = f"http://{host}:{chosen_port}"

    config = uvicorn.Config(
        app,
        host=host,
        port=chosen_port,
        log_level="warning",
        log_config=None,
        access_log=False,
    )
    server = uvicorn.Server(config)
    server_done = threading.Event()
    server_errors: list[str] = []

    def _serve_backend() -> None:
        import traceback

        try:
            server.run(sockets=[bound_sock])
        except BaseException as exc:  # noqa: BLE001 (also captures uvicorn SystemExit)
            tb = traceback.format_exc()
            server_errors.append(f"{type(exc).__name__}: {exc}\n{tb}")
            try:
                print(f"[PackSwitch] 后端服务启动异常:\n{tb}", file=sys.stderr)
            except Exception:
                pass
        finally:
            server_done.set()

    server_thread = threading.Thread(target=_serve_backend, daemon=True)
    server_thread.start()

    ready, err_detail = _wait_for_server(
        host,
        chosen_port,
        timeout=20.0,
        server=server,
        server_done=server_done,
        server_errors=server_errors,
    )
    if not ready:
        try:
            bound_sock.close()
        except OSError:
            pass
        if err_detail:
            raise RuntimeError(f"本地后端服务启动失败：\n{err_detail}")
        raise RuntimeError(
            f"本地后端服务启动超时（{host}:{chosen_port}，等待 20 秒无响应）。\n"
            f"请检查是否被杀毒软件/防火墙拦截本地端口，并查看日志：{TMP_DIR / 'packswitch.log'}"
        )

    if web_only:
        print(f"PackSwitch Web UI listening at {url}")
        try:
            while server_thread.is_alive():
                time.sleep(0.5)
        except KeyboardInterrupt:
            server.should_exit = True
        return

    # Prefer native PyWebView (Edge WebView2, isolated to .cache/webview)
    try:
        import webview

        bridge = DesktopBridge()
        window = webview.create_window(
            title="PackSwitch · Minecraft 材质包全版本转换器",
            url=url,
            js_api=bridge,
            width=1200,
            height=820,
            min_size=(960, 680),
            resizable=True,
            background_color="#F5F5F7",
            text_select=False,
        )
        set_desktop_window(window)

        # Enable zero-overhead native full-path drag-and-drop on Edge WebView2!
        # NOTE: Never bind window.dom.document.events.dragover/drop on Windows WebView2 because
        # pywebview's DOMEventHandler serializes the ENTIRE document DOM tree (domJSON.toJSON)
        # on every event (60x/s during dragover!), causing multi-second freezes on drop.
        def _bind_dnd() -> None:
            if os.name == "nt":
                try:
                    from webview.dom import _dnd_state

                    _dnd_state["num_listeners"] = max(1, int(_dnd_state.get("num_listeners", 0)) + 1)
                    return
                except Exception:
                    pass

            # Non-Windows fallback (only drop, never dragover)
            import json
            from webview.dom import DOMEventHandler

            def _on_drop(e: dict) -> None:
                files = e.get("dataTransfer", {}).get("files", [])
                paths = [f.get("pywebviewFullPath") for f in files if f.get("pywebviewFullPath")]
                window.evaluate_js(
                    f"void (window.__onNativeFileDrop && window.__onNativeFileDrop({json.dumps(paths)}));"
                )

            window.dom.document.events.drop += DOMEventHandler(_on_drop, True, False)

        def _on_shown() -> None:
            _capture_win32_hwnd(window)
            if APP_ICO_PATH.is_file():
                _apply_win32_window_icon(window, APP_ICO_PATH)

        window.events.loaded += _bind_dnd
        window.events.shown += _on_shown

        webview.start(
            gui="edgechromium",
            storage_path=str(WEBVIEW_DIR),
            private_mode=False,
            debug=False,
            icon=str(APP_ICO_PATH) if APP_ICO_PATH.is_file() else None,
        )
    except Exception as exc:
        print(f"[PackSwitch] WebView2 启动回退至独立应用窗口: {exc}", file=sys.stderr)
        _launch_edge_app_fallback(url)
    finally:
        server.should_exit = True


def _show_fatal_error(exc: BaseException) -> None:
    import traceback

    err_text = traceback.format_exc()
    log_file = TMP_DIR / "crash.log"
    try:
        log_file.write_text(err_text, encoding="utf-8")
    except OSError:
        pass
    if os.name == "nt":
        try:
            ctypes.windll.user32.MessageBoxW(
                None,
                f"PackSwitch 启动失败：\n{exc}\n\n详细日志已保存至：\n{log_file}",
                "PackSwitch 启动错误",
                0x10,
            )
        except Exception:
            pass
    else:
        print(err_text, file=sys.stderr)


def main() -> None:
    parser = argparse.ArgumentParser(description="PackSwitch Desktop App")
    parser.add_argument("--web", action="store_true", help="Run local web server only without desktop window")
    parser.add_argument("--port", type=int, default=None, help="Bind specific localhost port")
    args = parser.parse_args()
    try:
        run_desktop(web_only=args.web, port=args.port)
    except Exception as exc:
        _show_fatal_error(exc)
        raise SystemExit(1)


if __name__ == "__main__":
    main()
