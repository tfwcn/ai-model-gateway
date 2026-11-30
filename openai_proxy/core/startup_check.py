"""重启前自检

重启会把当前进程替换掉，新进程如果连初始化都过不去，服务就直接下线了。
这里在真正重启前跑几项很便宜、但能覆盖大多数「一升级就起不来」的检查：

1. 编译 `openai_proxy/` 与 `run.py`：语法错误；
2. 装了 flake8 时检查未定义名字（F821）：漏 import 的典型症状；
3. 子进程 `import run`：模块级导入错误。

任何一项失败都不会重启，旧进程继续服务，并在接口里返回失败原因。
"""
import os
import subprocess
import sys
from dataclasses import dataclass, field
from typing import Dict, List, Optional

_MAX_OUTPUT = 2000


@dataclass
class CheckStep:
    """单项检查结果"""

    name: str
    ok: bool
    skipped: bool = False
    output: str = ""

    def to_dict(self) -> Dict[str, object]:
        return {
            "name": self.name,
            "ok": self.ok,
            "skipped": self.skipped,
            "output": self.output,
        }


@dataclass
class CheckResult:
    """一次完整自检结果"""

    steps: List[CheckStep] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return all(step.ok for step in self.steps)

    def summary(self) -> str:
        """给接口/日志用的一句话，优先指出第一项失败"""
        failed = [step for step in self.steps if not step.ok]
        if not failed:
            return "启动自检通过"
        step = failed[0]
        detail = " ".join(step.output.split())
        if len(detail) > 300:
            detail = detail[:300] + "…"
        return f"启动自检未通过（{step.name}）：{detail or '未知错误'}"

    def to_dict(self) -> Dict[str, object]:
        return {
            "ok": self.ok,
            "message": self.summary(),
            "steps": [step.to_dict() for step in self.steps],
        }


class StartupCheck:
    """在项目根目录执行重启前自检"""

    def __init__(
        self,
        project_root: str,
        python: Optional[str] = None,
        timeout: float = 30.0,
    ):
        self.project_root = os.path.abspath(project_root)
        # 用当前服务同一个解释器，避免自检环境和运行环境不一致
        self.python = python or sys.executable
        self.timeout = max(1.0, float(timeout))
        self._has_flake8: Optional[bool] = None

    # ---------- 对外 ----------

    def run(self) -> CheckResult:
        """依次执行所有检查；不抛异常，结果里带每项输出"""
        result = CheckResult()
        result.steps.append(self._compile())
        result.steps.append(self._undefined_names())
        result.steps.append(self._import_app())
        if not result.ok:
            for step in result.steps:
                if not step.ok:
                    self._log_failure(step)
        return result

    # ---------- 单项 ----------

    def _compile(self) -> CheckStep:
        return self._run(
            "compile",
            [self.python, "-m", "compileall", "-q", "openai_proxy", "run.py"],
        )

    def _undefined_names(self) -> CheckStep:
        if not self._flake8_available():
            return CheckStep("undefined-name", ok=True, skipped=True, output="未安装 flake8，已跳过")
        return self._run(
            "undefined-name",
            [
                self.python, "-m", "flake8",
                "--select=F821",
                "--format=%(path)s:%(row)d:%(col)d %(code)s %(text)s",
                "openai_proxy",
            ],
        )

    def _import_app(self) -> CheckStep:
        env = dict(os.environ)
        env.setdefault("PYTHONPATH", self.project_root)
        return self._run("import-app", [self.python, "-c", "import run"], env=env)

    # ---------- 内部 ----------

    def _flake8_available(self) -> bool:
        if self._has_flake8 is None:
            probe = subprocess.run(
                [self.python, "-c", "import flake8"],
                cwd=self.project_root,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
            self._has_flake8 = probe.returncode == 0
        return self._has_flake8

    def _run(self, name: str, argv: List[str], env: Optional[Dict[str, str]] = None) -> CheckStep:
        try:
            completed = subprocess.run(
                argv,
                cwd=self.project_root,
                capture_output=True,
                text=True,
                timeout=self.timeout,
                env=env,
            )
        except subprocess.TimeoutExpired:
            return CheckStep(name, ok=False, output=f"检查超时（>{self.timeout:g}s）")
        except OSError as exc:
            return CheckStep(name, ok=False, output=f"{type(exc).__name__}: {exc}")
        output = (completed.stderr or completed.stdout or "").strip()
        if len(output) > _MAX_OUTPUT:
            output = output[-_MAX_OUTPUT:]
        return CheckStep(name, ok=completed.returncode == 0, output=output)

    @staticmethod
    def _log_failure(step: CheckStep) -> None:
        import logging

        logging.getLogger(__name__).error(f"启动自检失败 [{step.name}]: {step.output}")
