"""重启前自检测试：语法、未定义名字、导入失败都要拦住"""
import pytest

from openai_proxy.core.startup_check import StartupCheck


def _project(tmp_path):
    """最小项目骨架：一个包 + 一个入口"""
    (tmp_path / "openai_proxy").mkdir()
    (tmp_path / "openai_proxy" / "__init__.py").write_text("", encoding="utf-8")
    (tmp_path / "run.py").write_text("value = 1\n", encoding="utf-8")
    return tmp_path


@pytest.mark.unit
def test_clean_project_passes(tmp_path):
    root = _project(tmp_path)

    result = StartupCheck(str(root)).run()

    assert result.ok is True
    assert result.summary() == "启动自检通过"
    assert {step.name for step in result.steps} == {"compile", "undefined-name", "import-app"}


@pytest.mark.unit
def test_syntax_error_blocked(tmp_path):
    root = _project(tmp_path)
    (root / "openai_proxy" / "bad.py").write_text("def broken(:\n", encoding="utf-8")

    result = StartupCheck(str(root)).run()

    assert result.ok is False
    assert "启动自检未通过" in result.summary()
    assert result.steps[0].name == "compile"
    assert result.steps[0].ok is False


@pytest.mark.unit
def test_undefined_name_blocked(tmp_path):
    flake8 = pytest.importorskip("flake8")
    assert flake8 is not None
    root = _project(tmp_path)
    (root / "openai_proxy" / "missing.py").write_text(
        "def use():\n    return NotImportedName()\n", encoding="utf-8"
    )

    result = StartupCheck(str(root)).run()

    assert result.ok is False
    undefined = next(step for step in result.steps if step.name == "undefined-name")
    assert undefined.ok is False
    assert "F821" in undefined.output


@pytest.mark.unit
def test_import_failure_blocked(tmp_path):
    root = _project(tmp_path)
    (root / "run.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")

    result = StartupCheck(str(root)).run()

    assert result.ok is False
    import_step = next(step for step in result.steps if step.name == "import-app")
    assert import_step.ok is False
    assert "boom" in import_step.output
