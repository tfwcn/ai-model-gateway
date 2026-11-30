# Skills

Skill 是给 Agent 按需展开的说明书。系统提示只注入目录，Agent 调用 `skill_load` 后才读取正文。

## 目录

```text
skills/
├─ api-data-source/SKILL.md
├─ scrape-data-source/SKILL.md
├─ preview-activate/SKILL.md
└─ troubleshoot-source/SKILL.md
```

## 格式

```markdown
---
name: example-skill
description: 一句话说明
when_to_use: 什么时候加载
allowed_tools: [http_probe, plugin_write]
---

正文 Markdown。
```

- `name` 默认取目录名。
- `allowed_tools` 只是提示，不是强制限制。
- Skill 文件变化后会自动重载；下一次 catalog/load 时生效，不需要手动点按钮。
- `AGENT_SKILLS_DIR` 可以指向其他目录。

## 编写建议

- 只写步骤、模板和检查清单，不粘贴大段真实配置。
- 示例使用通用占位符：`example-platform`、`model-a`、`https://api.example.com/v1`、`EXAMPLE_PLATFORM_API_KEY`。
- 明确「预览通过后再激活」。
- 把常见失败模式和排查顺序写清楚。