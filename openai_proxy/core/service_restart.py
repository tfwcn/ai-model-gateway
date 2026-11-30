"""服务重启

模式：
- exec：当前进程直接 exec 成 start.sh（默认，Docker/裸进程都适用）
- exit：退出当前进程，交给 Docker/systemd 等重启策略
- spawn：启动 detached helper，等待旧进程退出后执行 start.sh
"""
import logging
import os
import shlex
import signal
import subprocess
import threading
import time
from dataclasses import dataclass
from typing import Dict, Optional

from openai_proxy.core.startup_check import CheckResult, StartupCheck

logger = logging.getLogger(__name__)


class StartupCheckError(RuntimeError):
    """重启前自检未通过；携带明细供接口展示"""

    def __init__(self, result: CheckResult):
        super().__init__(result.summary())
        self.result = result


@dataclass
class RestartPlan:
    mode: str
    command: str
    cwd: str
    log_path: str

    def to_dict(self) -> Dict[str, str]:
        return {
            "mode": self.mode,
            "command": self.command,
            "cwd": self.cwd,
            "log_path": self.log_path,
        }


class ServiceRestarter:
    """构造并执行一次服务重启"""

    def __init__(
        self,
        project_root: str,
        host: str = "0.0.0.0",
        port: int = 8000,
        mode: Optional[str] = None,
        command: Optional[str] = None,
        enabled: Optional[bool] = None,
        exit_delay: float = 0.8,
        preflight: Optional[bool] = None,
        check: Optional[StartupCheck] = None,
    ):
        self.project_root = os.path.abspath(project_root)
        self.host = host or "0.0.0.0"
        self.port = int(port or 8000)
        self.mode = (mode or "auto").strip().lower()
        self.command = (command or "").strip()
        self._enabled = True if enabled is None else bool(enabled)
        self.exit_delay = max(0.1, float(exit_delay))
        # 默认开启：重启前先确认新代码至少能编译、能导入
        self._preflight = True if preflight is None else bool(preflight)
        self.check = check or StartupCheck(self.project_root)

    @property
    def enabled(self) -> bool:
        return self._enabled

    def describe(self) -> Dict[str, object]:
        plan = self.plan()
        return {
            "enabled": self.enabled,
            "preflight": self._preflight,
            "mode": plan.mode,
            "command": plan.command,
            "cwd": plan.cwd,
            "log_path": plan.log_path,
        }

    def preflight(self) -> Dict[str, object]:
        """单独执行一次启动自检，不重启"""
        return self.check.run().to_dict()

    def plan(self) -> RestartPlan:
        mode = self.mode
        if mode == "auto":
            mode = "exec"
        start_script = os.path.join(self.project_root, "start.sh")
        start_command = f"bash {shlex.quote(start_script)} --host {shlex.quote(self.host)} --port {self.port}"
        command = self.command or start_command
        if mode == "spawn":
            # helper 先等旧进程退出，再执行 start.sh；start.sh 自己会处理端口占用
            command = f"sleep 1.5; exec {command}"
        return RestartPlan(
            mode=mode,
            command=command,
            cwd=self.project_root,
            log_path=os.path.join(self.project_root, "logs", "restart.log"),
        )

    def restart(self) -> Dict[str, object]:
        if not self.enabled:
            raise RuntimeError("服务重启已关闭（runtime.restart.enabled=false）")
        # 自检失败时直接拒绝：不 exec、不退出，旧进程继续服务
        if self._preflight:
            check = self.check.run()
            if not check.ok:
                raise StartupCheckError(check)
        plan = self.plan()
        if plan.mode == "spawn":
            self._spawn(plan)
            self._schedule_exit()
        elif plan.mode == "exec":
            self._schedule_exec()
        else:
            self._schedule_exit()
        logger.warning(f"服务重启已请求: mode={plan.mode}, command={plan.command}")
        return {
            "ok": True,
            "mode": plan.mode,
            "message": "服务正在重启，请稍候刷新页面",
            "log_path": plan.log_path,
        }

    # ---------- 内部 ----------

    def _spawn(self, plan: RestartPlan) -> None:
        os.makedirs(os.path.dirname(plan.log_path) or ".", exist_ok=True)
        log = open(plan.log_path, "a", encoding="utf-8")
        try:
            subprocess.Popen(
                ["bash", "-lc", plan.command],
                cwd=plan.cwd,
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
                close_fds=True,
            )
        except Exception:
            log.close()
            raise

    def _exec_argv(self):
        """构造 exec 的 argv；自定义命令统一交给 bash -lc"""
        if self.command:
            return ["/bin/bash", "-lc", self.command]
        start_script = os.path.join(self.project_root, "start.sh")
        return ["/bin/bash", start_script, "--host", self.host, "--port", str(self.port)]

    def _schedule_exec(self) -> None:
        """延迟把当前进程替换成 start.sh；容器 PID 1 也不会退出"""
        delay = self.exit_delay
        argv = self._exec_argv()

        def _run() -> None:
            time.sleep(delay)
            logger.warning("正在 exec 重启服务")
            os.execv(argv[0], argv)

        threading.Thread(target=_run, name="service-restart-exec", daemon=True).start()

    def _schedule_exit(self) -> None:
        delay = self.exit_delay

        def _stop() -> None:
            time.sleep(delay)
            logger.warning("正在退出当前进程以完成重启")
            try:
                os.kill(os.getpid(), signal.SIGTERM)
            except Exception:  # noqa: BLE001 - 最后兜底
                os._exit(0)

        threading.Thread(target=_stop, name="service-restart", daemon=True).start()