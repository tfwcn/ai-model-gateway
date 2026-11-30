#!/usr/bin/env python3
"""管理台截图/巡检小工具

把每次临时写的 Playwright 片段收成一个脚本：自动带入 .env 里的密钥、
支持点击、测量元素尺寸、拦截接口，方便复现无数据/首启等特殊页面。

用法示例：
    python scripts/admin_shot.py agent
    python scripts/admin_shot.py config --click 'details.collapsible summary' --measure '.icon-button'
    python scripts/admin_shot.py login --no-key
    python scripts/admin_shot.py agent --mock mocks/first-run.json --full
    python scripts/admin_shot.py usage --eval "document.title" --json

mock 文件格式（对象或数组均可）：
    {
      "**/admin/bootstrap/status": {"configured": false},
      "**/admin/sources": {"status": 200, "body": {"items": []}}
    }
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

try:
    from dotenv import load_dotenv
except ImportError:  # 没有 python-dotenv 时仍允许用环境变量运行
    load_dotenv = None

try:
    from playwright.sync_api import sync_playwright
except ImportError as exc:
    raise SystemExit("需要 Playwright：pip install playwright && playwright install chromium") from exc

ROOT = Path(__file__).resolve().parent.parent
DEFAULT_OUTPUT_DIR = Path("/tmp/opencode")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="管理台截图与元素巡检")
    parser.add_argument("page", help="页面路径（agent/config/login）或完整 URL")
    parser.add_argument("-o", "--output", help="截图路径；默认 /tmp/opencode/admin-<page>.png")
    parser.add_argument("--width", type=int, default=1440, help="视口宽度，默认 1440")
    parser.add_argument("--height", type=int, default=1000, help="视口高度，默认 1000")
    parser.add_argument("--full", action="store_true", help="截整页")
    parser.add_argument("--wait", type=int, default=800, help="加载后的等待时间（毫秒）")
    parser.add_argument("--timeout", type=int, default=30000, help="单步超时（毫秒）")
    parser.add_argument("--click", action="append", default=[], help="截图前依次点击的选择器，可重复")
    parser.add_argument("--eval", dest="evals", action="append", default=[], help="截图前执行的 JS，可重复")
    parser.add_argument("--measure", action="append", default=[], help="输出元素尺寸的选择器，可重复")
    parser.add_argument("--mock", help="接口拦截 JSON 文件")
    parser.add_argument("--key", help="覆盖 .env 里的 GATEWAY_API_KEY")
    parser.add_argument("--no-key", action="store_true", help="不注入管理密钥（登录页/未连接场景）")
    parser.add_argument("--json", action="store_true", help="以 JSON 输出结果")
    parser.add_argument("--console", action="store_true", help="同时输出浏览器 console error")
    return parser.parse_args()


def load_settings() -> dict:
    if load_dotenv is not None:
        load_dotenv(ROOT / ".env")
    port = os.getenv("PORT", "8000")
    return {
        "port": port,
        "key": os.getenv("GATEWAY_API_KEY", ""),
        "base": os.getenv("ADMIN_UI_BASE_URL", f"http://127.0.0.1:{port}/admin/ui"),
    }


def page_url(page: str, base: str) -> str:
    if page.startswith(("http://", "https://")):
        return page
    path = page.lstrip("/")
    # 页面路由统一带尾斜杠；查询参数与 hash 原样保留
    match = re.match(r"^([^?#]*)(.*)$", path)
    clean, rest = match.group(1), match.group(2)
    if clean and not clean.endswith("/"):
        clean += "/"
    return f"{base.rstrip('/')}/{clean}{rest}"


def slug_for(page: str) -> str:
    text = re.sub(r"^https?://", "", page)
    text = re.sub(r"[^A-Za-z0-9._-]+", "-", text).strip("-")
    return text or "page"


def normalize_mock(path: str) -> list:
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    if isinstance(data, dict):
        entries = [{"pattern": pattern, "value": value} for pattern, value in data.items()]
    else:
        entries = data
    normalized = []
    for entry in entries:
        pattern = entry.get("pattern")
        if not pattern:
            raise SystemExit("mock 条目缺少 pattern")
        value = entry.get("value")
        if isinstance(value, dict) and any(key in value for key in ("status", "body", "headers", "content_type")):
            normalized.append({
                "pattern": pattern,
                "status": int(value.get("status", 200)),
                "body": value.get("body", ""),
                "headers": value.get("headers"),
                "content_type": value.get("content_type", "application/json"),
            })
        else:
            normalized.append({
                "pattern": pattern,
                "status": 200,
                "body": value,
                "headers": None,
                "content_type": "application/json",
            })
    return normalized


def mock_body(value) -> str:
    if isinstance(value, str):
        return value
    return json.dumps(value, ensure_ascii=False)


def measure(page, selectors: list) -> list:
    result = []
    for selector in selectors:
        nodes = page.locator(selector)
        count = nodes.count()
        items = []
        for index in range(count):
            items.append(nodes.nth(index).evaluate("""node => {
                const box = node.getBoundingClientRect();
                const style = getComputedStyle(node);
                const glyph = node.querySelector('svg');
                const glyphBox = glyph ? glyph.getBoundingClientRect() : null;
                return {
                    title: node.getAttribute('title') || node.getAttribute('aria-label') || '',
                    width: Math.round(box.width * 100) / 100,
                    height: Math.round(box.height * 100) / 100,
                    radius: style.borderRadius,
                    glyph: glyphBox ? Math.round(glyphBox.width * 100) / 100 : null,
                };
            }"""))
        result.append({"selector": selector, "count": count, "items": items})
    return result


def main() -> int:
    args = parse_args()
    settings = load_settings()
    key = args.key if args.key is not None else settings["key"]
    url = page_url(args.page, settings["base"])
    output = Path(args.output) if args.output else DEFAULT_OUTPUT_DIR / f"admin-{slug_for(args.page)}.png"
    output.parent.mkdir(parents=True, exist_ok=True)

    os.environ.setdefault("PLAYWRIGHT_BROWSERS_PATH", str(ROOT / ".cache" / "ms-playwright"))
    mocks = normalize_mock(args.mock) if args.mock else []
    page_errors = []
    console_errors = []

    with sync_playwright() as playwright:
        browser = playwright.chromium.launch(headless=True, args=["--no-sandbox"])
        context = browser.new_context(viewport={"width": args.width, "height": args.height})
        page = context.new_page()
        page.set_default_timeout(args.timeout)
        page.on("pageerror", lambda error: page_errors.append(str(error)))
        if args.console:
            page.on("console", lambda message: console_errors.append(message.text) if message.type == "error" else None)

        if key and not args.no_key:
            # sessionStorage 在 storage_state 里不保留；用 init script 在页面脚本前注入
            page.add_init_script(
                "sessionStorage.setItem('gateway.admin.apiKey', %s);" % json.dumps(key)
            )

        for mock in mocks:
            def handle(route, spec=mock):
                headers = spec["headers"] or {"Content-Type": spec["content_type"]}
                route.fulfill(
                    status=spec["status"],
                    headers=headers,
                    body=mock_body(spec["body"]),
                )
            page.route(mock["pattern"], handle)

        page.goto(url, wait_until="networkidle")
        page.wait_for_timeout(args.wait)

        for selector in args.click:
            page.locator(selector).first.click()
            page.wait_for_timeout(200)
        for script in args.evals:
            page.evaluate(script)

        measurements = measure(page, args.measure) if args.measure else []
        page.screenshot(path=str(output), full_page=args.full)

        summary = {
            "url": page.url,
            "screenshot": str(output),
            "page_errors": page_errors,
            "console_errors": console_errors,
            "measurements": measurements,
        }
        context.close()
        browser.close()

    if args.json:
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    else:
        print(f"截图: {summary['screenshot']}")
        print(f"页面: {summary['url']}")
        if page_errors:
            print("页面异常:")
            for error in page_errors:
                print(f"  - {error}")
        if console_errors:
            print("Console error:")
            for error in console_errors:
                print(f"  - {error}")
        for group in measurements:
            print(f"尺寸 {group['selector']}（{group['count']} 个）:")
            for item in group["items"]:
                print(
                    f"  - {item['title'] or '-'}: {item['width']}x{item['height']}"
                    f", radius={item['radius']}, icon={item['glyph']}"
                )
    return 1 if page_errors else 0


if __name__ == "__main__":
    sys.exit(main())