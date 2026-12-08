"""后台服务生命周期控制器与网络状态机。"""

from __future__ import annotations

import errno
import io
import json
import logging
import socket
import sys
import threading
from pathlib import Path
from typing import TYPE_CHECKING, Callable

from lanimals.cli import change_password, clear_data
from lanimals.config import (
    create_config,
    load_config,
    update_gui_language,
    update_gui_network_preferences,
    update_gui_settings,
    update_max_upload_size,
)
from lanimals.network import (
    MdnsAdvertisement,
    advertise_mdns,
    discover_lan_ipv4,
    is_private_lan_ipv4,
    mdns_name_matches,
)

if TYPE_CHECKING:
    import uvicorn

logger = logging.getLogger("lanimals.controller")


class NullWriter:
    """在无终端（--noconsole）环境下安全替代 sys.stdout / sys.stderr。"""

    def write(self, s: str) -> int:
        return len(s)

    def flush(self) -> None:
        pass


class PortUnavailableError(RuntimeError):
    """新端口已被其他程序占用；设置页据此提示用户换一个端口。"""

    code = "portInUse"

    def __init__(self, port: int) -> None:
        super().__init__(f"端口 {port} 已被占用")
        self.port = port


# 端口被占用：EADDRINUSE；Windows 上被系统保留的端口段（如 Hyper-V）会报 WSAEACCES。
_PORT_BUSY_ERRNOS = {errno.EADDRINUSE, errno.EACCES, 10048, 10013}


def is_port_available(host: str, port: int) -> bool:
    """按 Uvicorn 的方式试绑定一次，提前发现端口被占用。

    Uvicorn 在非 Windows 平台会设置 SO_REUSEADDR（不会被 TIME_WAIT 挡住），
    Windows 上该选项意味着可抢占端口，所以两边保持一致：只在非 Windows 设置。
    只有“端口被占用/被保留”才判定不可用；其他错误交给真正启动时处理。
    """
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        if sys.platform != "win32":
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            probe.bind((host, port))
        except OSError as error:
            return error.errno not in _PORT_BUSY_ERRNOS and getattr(error, "winerror", None) not in _PORT_BUSY_ERRNOS
    return True


def _ensure_stdio() -> None:
    """确保 sys.stdout 和 sys.stderr 在 PyInstaller --noconsole 下不为 None。"""
    if sys.stdout is None:
        sys.stdout = NullWriter()  # type: ignore
    if sys.stderr is None:
        sys.stderr = NullWriter()  # type: ignore
    if sys.stdin is None:
        sys.stdin = io.StringIO()  # type: ignore


class ServerController:
    """管理 Uvicorn 后台服务生命周期、网络切换与主机配置的线程控制器。"""

    def __init__(self, data_dir: Path | str = "data") -> None:
        _ensure_stdio()
        self.data_dir = Path(data_dir).expanduser().resolve()
        self.data_dir.mkdir(parents=True, exist_ok=True)
        self._server: uvicorn.Server | None = None
        self._server_thread: threading.Thread | None = None
        self._advertisement: MdnsAdvertisement | None = None
        self._lock = threading.RLock()
        # 启动线程尚未构造 Uvicorn 实例时，也必须能收到停止请求。
        self._stop_requested = threading.Event()

        self.is_running = False
        self.local_only = False
        self.selected_adapter: str | None = None
        # 关闭后主页只展示 IP，并且不再广播 lanimals.local。
        self.use_domain = True
        # 开启后用自签名证书提供 HTTPS，所有访问地址随之换成 https://。
        self.https = False
        # 控制面板界面语言："auto" 跟随系统。
        self.language = "auto"
        self.bind_host: str = "127.0.0.1"
        self.port: int = 8787
        self.join_url: str = f"http://127.0.0.1:{self.port}/"
        self.ip_url: str = self.join_url
        self.mdns_available: bool = False
        # 上次确认 lanimals.local 正确解析到的本机地址；地址不变时启动即可显示域名。
        self._mdns_cache_path = self.data_dir / ".mdns_cache.json"
        self._mdns_verified_host: str | None = self._load_mdns_cache()
        self.status_listeners: list[Callable[[str, str | None], None]] = []

        if self.has_config():
            config = load_config(self.data_dir)
            self.local_only = config.gui_local_only
            self.selected_adapter = config.gui_selected_adapter
            self.use_domain = config.gui_use_domain
            self.https = config.https
            self.language = config.gui_language

        # 快速计算 IP 目标（主线程 0 阻塞）
        self._update_network_targets_fast()

    def add_status_listener(self, listener: Callable[[str, str | None], None]) -> None:
        with self._lock:
            self.status_listeners.append(listener)

    def _notify_status(self, status: str, detail: str | None = None) -> None:
        logger.info("服务状态变更: status=%s, detail=%s", status, detail)
        for listener in list(self.status_listeners):
            try:
                listener(status, detail)
            except Exception:
                logger.exception("执行状态监听回调异常")

    def has_config(self) -> bool:
        return (self.data_dir / "config.toml").exists()

    def init_config_with_password(self, password: str) -> None:
        with self._lock:
            create_config(self.data_dir, password=password)
            # 首次设密码前在设置页选过语言时，一并写入新配置。
            if self.language != "auto":
                update_gui_language(self.data_dir, self.language)

    def get_max_upload_size(self) -> str:
        with self._lock:
            if not self.has_config():
                return "512MB"
            return load_config(self.data_dir).max_upload_size

    def set_max_upload_size(self, size_str: str) -> str:
        """保存上传限制；服务运行中时重启以载入 FastAPI 的新请求上限。"""
        with self._lock:
            if not self.has_config():
                raise RuntimeError("配置尚未初始化")
            updated = update_max_upload_size(self.data_dir, size_str)
            was_running = self.is_running

        # max_upload_bytes 在 create_app 时固定传入，单纯更新 TOML 不会影响已运行服务。
        if was_running:
            self.restart()
        else:
            self._notify_status("updated")
        return updated.max_upload_size

    def apply_settings(
        self,
        *,
        local_only: bool,
        adapter_name: str | None,
        max_upload_size: str,
        use_domain: bool | None = None,
        https: bool | None = None,
        port: int | None = None,
    ) -> str:
        """一次保存设置页的所有常规选项，并且只重启服务一次。"""
        with self._lock:
            if not self.has_config():
                raise RuntimeError("配置尚未初始化")
            # 换端口前先确认新端口空闲；被占用时不写配置、不停服务，保持原状。
            if port is not None and port != self.port:
                if not is_port_available(self._resolve_bind_host(local_only, adapter_name), port):
                    raise PortUnavailableError(port)
            updated = update_gui_settings(
                self.data_dir,
                local_only=local_only,
                selected_adapter=adapter_name,
                max_upload_size=max_upload_size,
                use_domain=use_domain,
                https=https,
                port=port,
            )
            self.local_only = local_only
            self.selected_adapter = adapter_name
            self.use_domain = updated.gui_use_domain
            self.https = updated.https
            was_running = self.is_running

        if was_running:
            self.restart()
        else:
            self._update_network_targets_fast()
            # “保存并重启”在服务已停时承担启动职责，避免留下仅写入配置的假成功状态。
            self.start()
        return updated.max_upload_size

    def set_language(self, language: str) -> None:
        """保存控制面板界面语言；只影响桌面界面，不重启服务。"""
        with self._lock:
            if self.has_config():
                update_gui_language(self.data_dir, language)
            self.language = language

    def update_password(self, new_password: str) -> None:
        with self._lock:
            if not self.has_config():
                raise RuntimeError("配置尚未初始化")
            change_password(self.data_dir, new_password)
            was_running = self.is_running

        # 清掉会话数据库并不足以立即踢掉已连上的 WebSocket；重启会关闭连接，
        # 使改密码在桌面端与命令行中都满足“立即失效”的安全约束。
        if was_running:
            self.restart()
        else:
            self._notify_status("updated")

    def clear_all_data(self) -> None:
        """在服务停止期间清除消息和附件，随后恢复原有的运行状态。"""
        with self._lock:
            was_running = self.is_running

        if was_running:
            self.stop()

        try:
            clear_data(self.data_dir)
        except Exception:
            # 即使清除失败，也尽量恢复原先服务，避免一次管理操作把聊天室永久停掉。
            if was_running:
                try:
                    self.start()
                except Exception:
                    logger.exception("清除失败后恢复服务也失败")
            raise

        if was_running:
            self.start()
        else:
            self._notify_status("updated")

    def get_lan_candidates(self) -> list[tuple[str, str]]:
        """返回所有可用的局域网适配器列表 [(adapter_name, ip_address), ...]"""
        try:
            selection = discover_lan_ipv4()
            return [(c.adapter, c.address) for c in selection.candidates]
        except Exception:
            return []

    def _update_network_targets_fast(self) -> None:
        """主线程快速更新网络地址（毫秒级无阻塞）。"""
        if not self.has_config():
            config_port = 8787
        else:
            config = load_config(self.data_dir)
            config_port = config.port

        self.port = config_port

        if self.local_only:
            self.bind_host = "127.0.0.1"
            self.ip_url = f"{self._scheme}://127.0.0.1:{config_port}/"
            self.join_url = self.ip_url
            self.mdns_available = False
            return

        # 局域网模式（仅枚举本地网卡，不发网络请求）
        self.bind_host = self._resolve_bind_host(False, self.selected_adapter)

        self.ip_url = f"{self._scheme}://{self.bind_host}:{config_port}/"
        # 同一地址已确认过域名时乐观显示 lanimals.local，后台重新注册并验证，失败再退回 IP。
        self.mdns_available = self.use_domain and self._mdns_verified_host == self.bind_host
        self.join_url = self._mdns_url(config_port) if self.mdns_available else self.ip_url

    @staticmethod
    def _resolve_bind_host(local_only: bool, adapter_name: str | None) -> str:
        """按访问模式与所选网卡算出监听地址；找不到网卡时退回自动选择。"""
        if local_only:
            return "127.0.0.1"
        try:
            selection = discover_lan_ipv4()
            if adapter_name:
                matched = next((c.address for c in selection.candidates if c.adapter == adapter_name), None)
                return matched if matched else selection.address
            return selection.address
        except Exception:
            return "127.0.0.1"

    @property
    def _scheme(self) -> str:
        return "https" if self.https else "http"

    def _mdns_url(self, port: int) -> str:
        return f"{self._scheme}://lanimals.local:{port}/"

    def _load_mdns_cache(self) -> str | None:
        try:
            address = json.loads(self._mdns_cache_path.read_text(encoding="utf-8")).get("address")
        except (OSError, ValueError, AttributeError):
            return None
        return address if isinstance(address, str) and is_private_lan_ipv4(address) else None

    def _remember_mdns_host(self, address: str | None) -> None:
        """调用方必须持有 _lock。缓存只是加速提示，写入失败不影响服务。"""
        self._mdns_verified_host = address
        try:
            if address is None:
                self._mdns_cache_path.unlink(missing_ok=True)
            else:
                self._mdns_cache_path.write_text(json.dumps({"address": address}), encoding="utf-8")
        except OSError as error:
            logger.debug("更新 mDNS 缓存失败: %s", error)

    def _advertise_and_verify_mdns(self, bind_host: str, port: int) -> None:
        """注册 lanimals.local 并确认系统解析结果；只在显示的地址真正变化时通知界面。"""
        verified = False
        with self._lock:
            if not self.use_domain:
                return
        try:
            advertisement = advertise_mdns(bind_host, port)
            with self._lock:
                if self._stop_requested.is_set():
                    advertisement.close()
                    return
                self._advertisement = advertisement
            verified = mdns_name_matches(bind_host)
        except Exception as error:
            logger.debug("异步 mDNS 探测或注册失败: %s", error)

        with self._lock:
            if self._stop_requested.is_set() or self.bind_host != bind_host or not self.use_domain:
                return
            previous_url = self.join_url
            self._remember_mdns_host(bind_host if verified else None)
            self.mdns_available = verified
            self.join_url = self._mdns_url(port) if verified else self.ip_url
            changed = self.join_url != previous_url
        if changed:
            self._notify_status("updated")

    def start(self) -> None:
        """非阻塞启动后台服务，mDNS 在独立线程后台探测。"""
        _ensure_stdio()

        # 首次导入 FastAPI 可能耗时数秒。若把它留在服务器线程中，刚点击“保存并
        # 重启”就会遇到还没有 Uvicorn 实例可停止的窗口，从而造成端口竞争。启动
        # 操作本身由 GUI 工作线程调用，故在此预热并同步构造服务对象不会阻塞界面。
        import asyncio
        import uvicorn
        from lanimals.main import create_app

        with self._lock:
            if self.is_running or (self._server_thread is not None and self._server_thread.is_alive()):
                return

            if not self.has_config():
                raise RuntimeError("首次启动需要先配置群聊密码")

            config = load_config(self.data_dir)
            self._update_network_targets_fast()
            self._stop_requested.clear()

            logger.info("启动后台服务: host=%s, port=%s", self.bind_host, self.port)

            bind_host = self.bind_host
            target_port = self.port
            data_dir = self.data_dir
            max_upload = config.max_upload_bytes
            should_advertise = self.use_domain and not self.local_only and is_private_lan_ipv4(bind_host)
            ssl_options: dict[str, str] = {}
            if config.https:
                from lanimals.tls import ensure_certificate

                cert_path, key_path = ensure_certificate(data_dir, bind_host)
                ssl_options = {"ssl_certfile": str(cert_path), "ssl_keyfile": str(key_path)}

            app = create_app(
                data_dir=data_dir,
                password_hash_provider=lambda: load_config(data_dir).password_hash,
                max_upload_bytes=max_upload,
            )
            uvicorn_config = uvicorn.Config(
                app=app,
                host=bind_host,
                port=target_port,
                log_level="warning",
                access_log=False,
                log_config=None,
                **ssl_options,
            )
            server = uvicorn.Server(uvicorn_config)
            server.install_signal_handlers = lambda: None
            self._server = server

            def run_server():
                _ensure_stdio()
                with self._lock:
                    if self._stop_requested.is_set():
                        server.should_exit = True

                loop = asyncio.new_event_loop()
                asyncio.set_event_loop(loop)
                try:
                    loop.run_until_complete(server.serve())
                except (Exception, SystemExit) as err:
                    logger.exception("Uvicorn 服务在子线程异常退出: %s", err)
                finally:
                    try:
                        loop.close()
                    except Exception:
                        pass
                    with self._lock:
                        if self._advertisement:
                            try:
                                self._advertisement.close()
                            except Exception:
                                pass
                            self._advertisement = None
                        self.is_running = False
                        self._server = None
                        self._server_thread = None
                        self._stop_requested.set()
                    self._notify_status("stopped")

            thread = threading.Thread(target=run_server, daemon=True, name="lanimals-server")
            self._server_thread = thread
            self.is_running = True

        # 绝不在持有控制器锁时等待/启动子线程，否则子线程无法写入 _server，
        # 紧接着的设置变更也就无法向它发出停止请求。
        thread.start()

        # 启动独立 mDNS 广播与解析探测线程（绝不阻塞主界面）。
        if should_advertise:
            threading.Thread(
                target=self._advertise_and_verify_mdns,
                args=(bind_host, target_port),
                daemon=True,
                name="mdns-setup",
            ).start()

        with self._lock:
            still_starting = self._server_thread is thread and self.is_running
        if still_starting:
            self._notify_status("running")

    def stop(self) -> None:
        """优雅停止后台服务与广播。"""
        with self._lock:
            thread = self._server_thread
            if not self.is_running and not (thread and thread.is_alive()):
                return

            self._stop_requested.set()
            server = self._server
            if server:
                server.should_exit = True

            if self._advertisement:
                try:
                    self._advertisement.close()
                except Exception:
                    pass
                self._advertisement = None

            self.is_running = False

        if thread and thread.is_alive():
            # 先给正常请求一个短暂的收尾机会；如果有长连接未退出，再强制退出，
            # 这样重启不会与旧监听端口重叠，也能立即断开被撤销的会话。
            thread.join(timeout=2.0)
            if thread.is_alive():
                with self._lock:
                    if self._server is not None:
                        self._server.force_exit = True
                thread.join(timeout=1.5)
            if thread.is_alive():
                raise RuntimeError("服务未能在 3.5 秒内停止，已取消后续重启以避免端口冲突")
        self._notify_status("stopped")

    def restart(self) -> None:
        """平滑重启后台服务。"""
        self.stop()
        self.start()

    def set_local_only(self, local_only: bool) -> None:
        """切换局域网 / 仅本机访问模式。"""
        with self._lock:
            if self.local_only == local_only:
                return
            previous_local_only = self.local_only
            self.local_only = local_only
            try:
                self._save_network_preferences_locked()
            except Exception:
                self.local_only = previous_local_only
                raise

        if self.is_running:
            self.restart()
        else:
            self._update_network_targets_fast()
            self._notify_status("updated")

    def set_adapter(self, adapter_name: str | None) -> None:
        """切换绑定的局域网网卡。"""
        with self._lock:
            if self.selected_adapter == adapter_name:
                return
            previous_adapter = self.selected_adapter
            self.selected_adapter = adapter_name
            try:
                self._save_network_preferences_locked()
            except Exception:
                self.selected_adapter = previous_adapter
                raise

        if self.is_running:
            self.restart()
        else:
            self._update_network_targets_fast()
            self._notify_status("updated")

    def _save_network_preferences_locked(self) -> None:
        """仅在已有配置时持久化 GUI 网络选择；调用方必须持有 _lock。"""
        if self.has_config():
            update_gui_network_preferences(
                self.data_dir,
                local_only=self.local_only,
                selected_adapter=self.selected_adapter,
            )
