"""GUI 控制器生命周期与网络模式切换测试。"""

from __future__ import annotations

import socket
from pathlib import Path

import pytest

from lanimals.config import create_config, load_config
from lanimals.gui.controller import ServerController
from lanimals.network import LanCandidate, LanSelection


@pytest.fixture(autouse=True)
def mock_lan_network(monkeypatch):
    """隔离真实网络探测与 mDNS 广播，确保单元测试快速稳定。"""
    monkeypatch.setattr(
        "lanimals.gui.controller.discover_lan_ipv4",
        lambda: LanSelection(
            address="192.168.1.100",
            adapter="Wi-Fi",
            candidates=(
                LanCandidate(address="192.168.1.100", adapter="Wi-Fi", score=120),
                LanCandidate(address="192.168.1.101", adapter="以太网", score=30),
            ),
        ),
    )
    monkeypatch.setattr("lanimals.gui.controller.advertise_mdns", lambda *_a, **_k: None)
    monkeypatch.setattr("lanimals.gui.controller.mdns_name_matches", lambda *_a, **_k: False)


@pytest.fixture
def temp_data_dir(tmp_path: Path) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    return data_dir


def _available_local_port() -> int:
    """为会启动真实 Uvicorn 的生命周期测试分配临时端口。"""
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def test_controller_init_and_lifecycle(temp_data_dir: Path) -> None:
    ctrl = ServerController(data_dir=temp_data_dir)
    assert not ctrl.has_config()
    assert not ctrl.is_running

    # 初始化配置
    ctrl.init_config_with_password("secret-pwd-123")
    assert ctrl.has_config()
    create_config(temp_data_dir, password="secret-pwd-123", port=_available_local_port())

    # 设为仅本机模式
    ctrl.set_local_only(True)
    assert ctrl.local_only is True
    assert "127.0.0.1" in ctrl.join_url

    # 状态监听器
    events = []
    ctrl.add_status_listener(lambda status, detail: events.append(status))

    # 启动服务
    ctrl.start()
    assert ctrl.is_running is True
    assert "running" in events

    # 验证上传大小配置
    assert ctrl.get_max_upload_size() == "2GB"
    ctrl.set_max_upload_size("1GB")
    assert ctrl.get_max_upload_size() == "1GB"

    # 验证修改密码
    ctrl.update_password("new-secret-456")
    config = load_config(temp_data_dir)
    assert config.password_hash != ""

    # 验证清空数据
    ctrl.clear_all_data()

    # 停止服务
    ctrl.stop()
    assert ctrl.is_running is False
    assert "stopped" in events


def test_controller_local_only_switch(temp_data_dir: Path) -> None:
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")

    ctrl.set_local_only(True)
    assert ctrl.bind_host == "127.0.0.1"
    assert "127.0.0.1" in ctrl.join_url

    ctrl.set_local_only(False)
    assert ctrl.local_only is False
    assert ctrl.bind_host == "192.168.1.100"

    candidates = ctrl.get_lan_candidates()
    assert len(candidates) == 2
    assert candidates[0][0] == "Wi-Fi"


def test_network_preferences_survive_reopening_the_gui_controller(temp_data_dir: Path) -> None:
    """局域网模式与指定网卡是设置页选项，重开桌面端后不能静默回到默认值。"""
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.set_adapter("以太网")
    ctrl.set_local_only(True)

    reopened = ServerController(data_dir=temp_data_dir)

    assert reopened.local_only is True
    assert reopened.selected_adapter == "以太网"


def test_save_and_restart_applies_network_and_upload_settings_together(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """设置页保存应只触发一次重启，并将三个字段写入同一份配置。"""
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.is_running = True
    restarts: list[str] = []
    monkeypatch.setattr(ctrl, "restart", lambda: restarts.append("restart"))

    assert ctrl.apply_settings(local_only=True, adapter_name="以太网", max_upload_size="1.5GB") == "1.5GB"

    stored = load_config(temp_data_dir)
    assert stored.gui_local_only is True
    assert stored.gui_selected_adapter == "以太网"
    assert stored.max_upload_size == "1.5GB"
    assert restarts == ["restart"]


def test_running_controller_restarts_after_upload_limit_change(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """上传限制属于 FastAPI 启动配置，运行中修改后必须重启才会生效。"""
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.is_running = True
    restarts: list[str] = []
    monkeypatch.setattr(ctrl, "restart", lambda: restarts.append("restart"))

    assert ctrl.set_max_upload_size("1GB") == "1GB"
    assert restarts == ["restart"]


def test_password_rotation_restarts_an_active_server_and_drops_websockets(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """改密码清掉会话后必须重启活动服务，以立刻断开已有 WebSocket。"""
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("old-password")
    ctrl.is_running = True
    restarts: list[str] = []
    monkeypatch.setattr(ctrl, "restart", lambda: restarts.append("restart"))

    ctrl.update_password("new-password")

    assert restarts == ["restart"]


def test_clearing_data_stops_and_restarts_an_active_server(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """清空本机数据不能与活动中的消息/上传写入并发进行。"""
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.is_running = True
    calls: list[str] = []

    def fake_stop() -> None:
        calls.append("stop")
        ctrl.is_running = False

    def fake_start() -> None:
        calls.append("start")
        ctrl.is_running = True

    monkeypatch.setattr(ctrl, "stop", fake_stop)
    monkeypatch.setattr(ctrl, "start", fake_start)
    monkeypatch.setattr("lanimals.gui.controller.clear_data", lambda _data_dir: calls.append("clear"))

    ctrl.clear_all_data()

    assert calls == ["stop", "clear", "start"]


def test_fixed_domain_defaults_on_for_existing_configs(temp_data_dir: Path) -> None:
    """旧配置没有该字段时保持原行为：已验证过域名就在主页展示 lanimals.local。"""
    create_config(temp_data_dir, password="pwd-test")
    config_path = temp_data_dir / "config.toml"
    config_path.write_text(
        "\n".join(line for line in config_path.read_text(encoding="utf-8").splitlines() if "gui_use_domain" not in line),
        encoding="utf-8",
    )
    (temp_data_dir / ".mdns_cache.json").write_text('{"address": "192.168.1.100"}', encoding="utf-8")

    ctrl = ServerController(data_dir=temp_data_dir)

    assert load_config(temp_data_dir).gui_use_domain is True
    assert ctrl.use_domain is True
    assert ctrl.join_url == "http://lanimals.local:8787/"
    assert ctrl.ip_url == "http://192.168.1.100:8787/"


def test_disabling_fixed_domain_shows_ip_and_skips_mdns(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """关闭固定域名后主页只展示 IP，也不再广播 lanimals.local。"""
    create_config(temp_data_dir, password="pwd-test")
    (temp_data_dir / ".mdns_cache.json").write_text('{"address": "192.168.1.100"}', encoding="utf-8")
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.is_running = True
    monkeypatch.setattr(ctrl, "restart", lambda: None)

    ctrl.apply_settings(local_only=False, adapter_name=None, max_upload_size="2GB", use_domain=False)

    assert load_config(temp_data_dir).gui_use_domain is False
    assert ctrl.use_domain is False
    ctrl._update_network_targets_fast()
    assert ctrl.join_url == "http://192.168.1.100:8787/"
    assert ctrl.mdns_available is False

    advertised: list[str] = []
    monkeypatch.setattr(
        "lanimals.gui.controller.advertise_mdns", lambda host, _port: advertised.append(host)
    )
    ctrl._advertise_and_verify_mdns("192.168.1.100", 8787)
    assert advertised == []
    assert ctrl.join_url == "http://192.168.1.100:8787/"

    # 重新打开桌面端后仍记住该选择。
    assert ServerController(data_dir=temp_data_dir).join_url == "http://192.168.1.100:8787/"


def test_save_and_restart_moves_the_service_to_a_new_port(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.is_running = True
    restarts: list[str] = []

    def fake_restart() -> None:
        restarts.append("restart")
        ctrl._update_network_targets_fast()

    monkeypatch.setattr(ctrl, "restart", fake_restart)
    new_port = _available_local_port()

    ctrl.apply_settings(local_only=False, adapter_name=None, max_upload_size="2GB", port=new_port)

    assert load_config(temp_data_dir).port == new_port
    assert restarts == ["restart"]
    assert ctrl.port == new_port
    assert ctrl.ip_url.endswith(f":{new_port}/")


def test_busy_port_is_rejected_without_touching_config_or_service(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from lanimals.gui.controller import PortUnavailableError

    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    ctrl.is_running = True
    restarts: list[str] = []
    monkeypatch.setattr(ctrl, "restart", lambda: restarts.append("restart"))

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as busy:
        busy.bind(("127.0.0.1", 0))
        busy.listen()
        busy_port = busy.getsockname()[1]
        with pytest.raises(PortUnavailableError) as raised:
            ctrl.apply_settings(local_only=True, adapter_name=None, max_upload_size="1GB", port=busy_port)

    assert raised.value.port == busy_port
    stored = load_config(temp_data_dir)
    assert stored.port == 8787
    assert stored.max_upload_size == "2GB"
    assert restarts == []


def test_same_port_is_not_probed_while_the_service_holds_it(
    temp_data_dir: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ctrl = ServerController(data_dir=temp_data_dir)
    ctrl.init_config_with_password("pwd-test")
    monkeypatch.setattr(ctrl, "restart", lambda: None)
    ctrl.is_running = True
    monkeypatch.setattr(
        "lanimals.gui.controller.is_port_available",
        lambda _host, _port: pytest.fail("当前端口正被自己的服务占用，不应再探测"),
    )

    ctrl.apply_settings(local_only=False, adapter_name=None, max_upload_size="1GB", port=ctrl.port)
    assert load_config(temp_data_dir).max_upload_size == "1GB"


def test_language_choice_is_saved_and_survives_reopening(temp_data_dir: Path) -> None:
    ctrl = ServerController(data_dir=temp_data_dir)
    # 设密码前选的语言也要写进随后创建的配置。
    ctrl.set_language("en")
    ctrl.init_config_with_password("pwd-test")
    assert load_config(temp_data_dir).gui_language == "en"

    ctrl.set_language("zh-CN")
    assert ServerController(data_dir=temp_data_dir).language == "zh-CN"
