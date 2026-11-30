"""管理台前端编译

只重建 `admin-ui` 的静态产物，不重启后端进程：
- 先把产物编译到临时目录，避免编译失败把线上文件弄坏；
- 成功后把新文件合并回 `admin-ui/.output/public`，不删除旧 hash 产物，
  已经打开但还没刷新的页面仍然能加载旧 chunk；
- 整个动作有并发锁，重复点击只会返回 409。

需要运行环境里能直接调用 `npm`（`start.sh` 启动时会准备好 Node）。
"""
import os
import shutil
import subprocess
import tempfile
import threading
import time
from typing import Any, Dict, Optional


class UiBuildBusy(RuntimeError):
    """已有编译任务在执行"""


class UiBuildError(RuntimeError):
    """编译失败或环境不满足"""


class UiBuilder:
    """管理台静态产物编译器"""

    def __init__(self, project_root: str, timeout: int = 900, runner: Optional[Any] = None):
        self.project_root = os.path.abspath(project_root)
        self.ui_dir = os.path.join(self.project_root, "admin-ui")
        self.live_dir = os.path.join(self.ui_dir, ".output", "public")
        self.timeout = max(60, int(timeout))
        self._lock = threading.Lock()
        # 单测可注入假的编译函数；签名 (env: Dict[str, str]) -> None
        self._runner = runner or self._npm_generate

    def build(self) -> Dict[str, Any]:
        """执行一次前端编译并合并产物"""
        if not self._lock.acquire(blocking=False):
            raise UiBuildBusy("前端正在编译中，请稍候再试")

        started = time.time()
        staging = ""
        try:
            self._ensure_ready()
            # 临时目录放在 admin-ui 下，和线上产物同一文件系统，合并更快
            staging = tempfile.mkdtemp(prefix=".ui-build-", dir=self.ui_dir)
            env = os.environ.copy()
            # nuxt.config.ts 读取该变量决定输出目录
            env["NUXT_OUTPUT_DIR"] = staging
            env.setdefault("NODE_ENV", "production")
            self._runner(env)

            public_dir = os.path.join(staging, "public")
            if not os.path.isfile(os.path.join(public_dir, "index.html")):
                raise UiBuildError("编译完成但未找到 index.html，产物目录可能被改动")
            files = self._merge(public_dir)
            duration_ms = int((time.time() - started) * 1000)
            return {
                "ok": True,
                "files": files,
                "duration_ms": duration_ms,
                "message": "前端编译完成，刷新页面即可加载新版本",
            }
        finally:
            if staging:
                shutil.rmtree(staging, ignore_errors=True)
            self._lock.release()

    # ---------- 内部 ----------

    def _ensure_ready(self) -> None:
        if not os.path.isdir(self.ui_dir):
            raise UiBuildError(f"管理台目录不存在: {self.ui_dir}")
        if not os.path.isfile(os.path.join(self.ui_dir, "package.json")):
            raise UiBuildError("管理台缺少 package.json，无法编译")
        if not os.path.isdir(os.path.join(self.ui_dir, "node_modules")):
            raise UiBuildError("管理台依赖未安装（node_modules 不存在），请先执行 start.sh 或 npm ci")

    def _npm_generate(self, env: Dict[str, str]) -> None:
        npm = self._find_npm(env)
        try:
            proc = subprocess.run(
                [npm, "run", "generate"],
                cwd=self.ui_dir,
                env=env,
                capture_output=True,
                text=True,
                timeout=self.timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise UiBuildError(f"前端编译超时（>{self.timeout}s）") from exc
        if proc.returncode != 0:
            raise UiBuildError(
                f"前端编译失败（exit {proc.returncode}）:\n{_tail(proc.stdout, proc.stderr)}"
            )

    def _find_npm(self, env: Dict[str, str]) -> str:
        """优先用 PATH 里的 npm；没有时回退到 start.sh 安装的 .tools"""
        npm = shutil.which("npm", path=env.get("PATH"))
        if npm:
            return npm
        candidate = os.path.join(self.project_root, ".tools", "npm")
        if os.path.isfile(candidate):
            # .tools/npm 是软链，真实目录里有配套的 node，需补进 PATH
            env["PATH"] = os.path.dirname(os.path.realpath(candidate)) + os.pathsep + env.get("PATH", "")
            return candidate
        raise UiBuildError("未找到 npm，请确认 Node.js 已安装并在 PATH 中")

    def _merge(self, source_dir: str) -> int:
        """把新产物合并到线上目录；只覆盖同名文件，不删除旧文件"""
        os.makedirs(self.live_dir, exist_ok=True)
        count = 0
        for root, _dirs, files in os.walk(source_dir):
            relative = os.path.relpath(root, source_dir)
            target_dir = self.live_dir if relative == "." else os.path.join(self.live_dir, relative)
            os.makedirs(target_dir, exist_ok=True)
            for name in files:
                shutil.copy2(os.path.join(root, name), os.path.join(target_dir, name))
                count += 1
        return count


def _tail(stdout: Optional[str], stderr: Optional[str], lines: int = 40) -> str:
    text = "\n".join(part for part in (stdout or "", stderr or "") if part)
    return "\n".join(text.strip().splitlines()[-lines:])
