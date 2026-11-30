"""服务重启计划测试（不真正退出进程）"""
import pytest

from openai_proxy.core.service_restart import ServiceRestarter, StartupCheckError
from openai_proxy.core.startup_check import CheckResult, CheckStep


@pytest.mark.unit
def test_spawn_模式生成_start_脚本命令(tmp_path):
    restarter = ServiceRestarter(
        str(tmp_path), host="127.0.0.1", port=9000, mode="spawn", enabled=True
    )

    plan = restarter.plan()

    assert plan.mode == "spawn"
    assert "start.sh" in plan.command
    assert "--port 9000" in plan.command
    assert plan.command.startswith("sleep ")


@pytest.mark.unit
def test_exit_模式不启动_helper(tmp_path):
    restarter = ServiceRestarter(str(tmp_path), mode="exit", enabled=True, preflight=False)

    plan = restarter.plan()

    assert plan.mode == "exit"
    assert "sleep " not in plan.command


@pytest.mark.unit
def test_自定义命令优先(tmp_path):
    restarter = ServiceRestarter(
        str(tmp_path), mode="spawn", command="echo custom-restart", enabled=True, preflight=False
    )

    assert "echo custom-restart" in restarter.plan().command


@pytest.mark.unit
def test_重启只调度不真正执行(tmp_path, monkeypatch):
    restarter = ServiceRestarter(str(tmp_path), mode="spawn", enabled=True, preflight=False)
    calls = []
    monkeypatch.setattr(restarter, "_spawn", lambda plan: calls.append("spawn"))
    monkeypatch.setattr(restarter, "_schedule_exit", lambda: calls.append("exit"))

    result = restarter.restart()

    assert result["ok"] is True
    assert calls == ["spawn", "exit"]


@pytest.mark.unit
def test_禁用时拒绝(tmp_path):
    restarter = ServiceRestarter(str(tmp_path), mode="exit", enabled=False, preflight=False)

    with pytest.raises(RuntimeError):
        restarter.restart()


@pytest.mark.unit
def test_exec_模式替换当前进程(tmp_path, monkeypatch):
    restarter = ServiceRestarter(str(tmp_path), mode="exec", enabled=True, preflight=False)
    calls = []
    monkeypatch.setattr(restarter, "_schedule_exec", lambda: calls.append("exec"))

    result = restarter.restart()

    assert result["mode"] == "exec"
    assert calls == ["exec"]

class _FakeCheck:
    """固定结果的自检替身"""

    def __init__(self, result):
        self.result = result
        self.calls = 0

    def run(self):
        self.calls += 1
        return self.result


@pytest.mark.unit
def test_preflight_failure_blocks_restart(tmp_path, monkeypatch):
    failed = CheckResult([CheckStep("compile", ok=False, output="SyntaxError: invalid syntax")])
    restarter = ServiceRestarter(str(tmp_path), mode="exec", enabled=True, check=_FakeCheck(failed))
    calls = []
    monkeypatch.setattr(restarter, "_schedule_exec", lambda: calls.append("exec"))

    with pytest.raises(StartupCheckError) as excinfo:
        restarter.restart()

    assert "启动自检未通过" in str(excinfo.value)
    assert "SyntaxError" in str(excinfo.value)
    assert calls == []


@pytest.mark.unit
def test_preflight_pass_allows_restart(tmp_path, monkeypatch):
    passed = CheckResult([CheckStep("compile", ok=True)])
    fake = _FakeCheck(passed)
    restarter = ServiceRestarter(str(tmp_path), mode="exec", enabled=True, check=fake)
    calls = []
    monkeypatch.setattr(restarter, "_schedule_exec", lambda: calls.append("exec"))

    assert restarter.restart()["ok"] is True
    assert fake.calls == 1
    assert calls == ["exec"]


@pytest.mark.unit
def test_preflight_can_be_disabled(tmp_path, monkeypatch):
    failed = CheckResult([CheckStep("compile", ok=False, output="boom")])
    fake = _FakeCheck(failed)
    restarter = ServiceRestarter(
        str(tmp_path), mode="exec", enabled=True, preflight=False, check=fake
    )
    monkeypatch.setattr(restarter, "_schedule_exec", lambda: None)

    assert restarter.restart()["ok"] is True
    assert fake.calls == 0
