"""管理台前端编译：临时目录构建 + 合并产物"""
import pathlib

import pytest

from openai_proxy.core.ui_build import UiBuildBusy, UiBuildError, UiBuilder


def _prepare(tmp_path, node_modules: bool = True):
    """构造一个最小的 admin-ui 目录"""
    root = tmp_path / "gateway"
    ui = root / "admin-ui"
    (ui / "node_modules").mkdir(parents=True) if node_modules else ui.mkdir(parents=True)
    (ui / "package.json").write_text("{}", encoding="utf-8")
    live = ui / ".output" / "public"
    (live / "_nuxt").mkdir(parents=True)
    (live / "index.html").write_text("old-index", encoding="utf-8")
    (live / "_nuxt" / "old.js").write_text("old-chunk", encoding="utf-8")
    return root


def _fake_runner(env):
    """模拟 npm run generate：往 NUXT_OUTPUT_DIR 写一份新产物"""
    public = pathlib.Path(env["NUXT_OUTPUT_DIR"]) / "public"
    (public / "_nuxt").mkdir(parents=True)
    (public / "index.html").write_text("new-index", encoding="utf-8")
    (public / "_nuxt" / "new.js").write_text("new-chunk", encoding="utf-8")


@pytest.mark.unit
def test_编译成功后合并产物并保留旧_chunk(tmp_path):
    root = _prepare(tmp_path)
    builder = UiBuilder(str(root), runner=_fake_runner)

    result = builder.build()

    live = root / "admin-ui" / ".output" / "public"
    assert (live / "index.html").read_text(encoding="utf-8") == "new-index"
    assert (live / "_nuxt" / "new.js").exists()
    # 旧页面仍可能引用旧 hash，必须保留
    assert (live / "_nuxt" / "old.js").exists()
    assert result["ok"] is True
    assert result["files"] == 2
    # 临时构建目录要清理干净
    assert not list((root / "admin-ui").glob(".ui-build-*"))


@pytest.mark.unit
def test_编译失败时不改线上产物(tmp_path):
    root = _prepare(tmp_path)

    def boom(_env):
        raise UiBuildError("npm 挂了")

    builder = UiBuilder(str(root), runner=boom)

    with pytest.raises(UiBuildError):
        builder.build()

    live = root / "admin-ui" / ".output" / "public"
    assert (live / "index.html").read_text(encoding="utf-8") == "old-index"
    assert not list((root / "admin-ui").glob(".ui-build-*"))


@pytest.mark.unit
def test_已有编译任务时直接拒绝(tmp_path):
    root = _prepare(tmp_path)
    builder = UiBuilder(str(root), runner=_fake_runner)
    assert builder._lock.acquire(blocking=False) is True
    try:
        with pytest.raises(UiBuildBusy):
            builder.build()
    finally:
        builder._lock.release()


@pytest.mark.unit
def test_依赖未安装时给出可读错误(tmp_path):
    root = _prepare(tmp_path, node_modules=False)
    builder = UiBuilder(str(root), runner=_fake_runner)

    with pytest.raises(UiBuildError) as exc:
        builder.build()

    assert "node_modules" in str(exc.value)
