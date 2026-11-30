/**
 * 视图：AI 数据源助手
 *
 * 左侧对话与输入区，右侧会话列表、配置概览、数据源与待确认动作。
 * 对话在后台任务中运行，页面只订阅 SSE；写配置的动作只在用户点击「批准」后执行。
 */

import { button, el, empty, fmtTime, iconButton, panel, select, textInput } from "./ui.js";
import { fmtMessageTime, renderMarkdown } from "./markdown.js";

export async function renderAgent(root, ctx) {
  let activeController = null;
  ctx.onTeardown?.(() => {
    if (activeController) activeController.abort();
  });

  const state = {
    sessionId: "",
    sessions: [],
    sessionsTotal: 0,
    sessionsOffset: 0,
    sessionsLimit: 8,
    runId: "",
    lastEvent: 0,
    messages: [],
    settings: null,
    selectors: [],
    sources: [],
    pending: [],
    bootstrap: null,
    streaming: false,
  };

  // ---------- 外壳 ----------

  const sessionBox = el("div", { class: "agent-sessions" });
  const sessionPager = el("div", { class: "agent-pager" });
  const sessionDetails = el("details", { class: "agent-session-details" }, [
    el("summary", { text: "列表" }),
    sessionBox,
    sessionPager,
  ]);
  const sessionIdCode = el("code", { text: "未选择" });
  const copySessionButton = iconButton("copy", "复制会话 ID", "ghost");
  copySessionButton.addEventListener("click", async () => {
    if (!state.sessionId) return;
    try {
      await navigator.clipboard.writeText(state.sessionId);
      ctx.notice("会话 ID 已复制", "ok");
    } catch {
      ctx.notice("浏览器不允许自动复制，请手动选择会话 ID", "warn");
    }
  });
  // 会话 ID 跟在「对话」标题旁边：不占输入区，也随时可见
  const sessionIdBox = el("div", { class: "agent-session-id" }, [
    sessionIdCode,
    copySessionButton,
  ]);
  const messageBox = el("div", { class: "agent-messages" });
  const input = el("textarea", { rows: 3, placeholder: "描述要新增的数据源，例如：帮我接入 https://api.example.com/v1，模型接口是 /models" });
  const sendButton = iconButton("send", "发送（Ctrl+Enter）", "primary");
  const stopButton = iconButton("stop", "停止生成", "danger");
  stopButton.hidden = true;
  // Agent 运行状态：空闲时不占位，只在启动、生成、出错、停止、完成时出现
  const statusLine = el("div", {
    class: "muted agent-status",
    role: "status",
    "aria-live": "polite",
    hidden: true,
  });
  const sidebar = el("div", { class: "agent-side" });
  const newSessionButton = iconButton("plus", "新建会话");
  const modelSelect = select([], "");
  const sessionPanel = panel("会话", [sessionDetails]);

  modelSelect.title = "切换后自动保存";
  // 选项与输入框放在同一个操作区：上方整块区域都留给消息阅读
  const composerBar = el("div", { class: "agent-composer-bar" }, [
    el("span", { class: "muted", text: "模型" }),
    modelSelect,
    el("span", { class: "agent-composer-spacer" }),
    newSessionButton,
    sendButton,
    stopButton,
  ]);
  const chatPanel = panel("对话", [
    messageBox,
    el("div", { class: "agent-composer" }, [input, composerBar, statusLine]),
  ], sessionIdBox);
  const layout = el("div", { class: "agent-layout" }, [chatPanel, sidebar]);
  root.append(layout);

  newSessionButton.addEventListener("click", () => createSession());
  sendButton.addEventListener("click", send);
  stopButton.addEventListener("click", stopRun);
  input.addEventListener("keydown", (event) => {
    if (event.key === "Enter" && (event.ctrlKey || event.metaKey)) send();
  });
  modelSelect.addEventListener("change", saveAgentSettings);
  const onVisibility = () => {
    if (document.visibilityState === "visible" && !state.streaming) loadAll();
  };
  document.addEventListener("visibilitychange", onVisibility);
  ctx.onTeardown?.(() => document.removeEventListener("visibilitychange", onVisibility));

  await loadAll();

  // ---------- 数据加载 ----------

  async function loadAll() {
    await Promise.all([loadSessions(), loadSettings(), loadSources(), loadPending(), loadBootstrap()]);
    if (!state.sessionId && state.sessions.length) state.sessionId = state.sessions[0].id;
    if (state.sessionId) await loadSession(state.sessionId);
    renderAll();
    maybeShowBootstrap();
    await resumeRun();
  }

  async function loadBootstrap() {
    try {
      state.bootstrap = await ctx.api.get("/admin/bootstrap/status");
    } catch (error) {
      // 首启接口不可用时不阻塞对话页，也不要反复弹配置框
      state.bootstrap = { configured: false, unavailable: true };
    }
  }

  async function loadSessions(offset = state.sessionsOffset) {
    try {
      const result = await ctx.api.get("/admin/agent/sessions", {
        limit: state.sessionsLimit,
        offset,
      });
      const items = result.items || [];
      const total = Number(result.total ?? items.length) || 0;
      if (!items.length && total > 0 && offset > 0) {
        return loadSessions(Math.max(0, offset - state.sessionsLimit));
      }
      state.sessions = items;
      state.sessionsTotal = total;
      state.sessionsOffset = offset;
      renderSessions();
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function loadSettings() {
    try {
      const result = await ctx.api.get("/admin/agent/settings");
      state.settings = result.settings || {};
      state.selectors = result.selectors || [];
      renderModelSelect();
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function loadSources() {
    try {
      const result = await ctx.api.get("/admin/sources");
      state.sources = result.items || [];
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function loadPending() {
    try {
      const result = await ctx.api.get("/admin/agent/pending");
      state.pending = result.items || [];
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function loadSession(sessionId) {
    try {
      const session = await ctx.api.get(`/admin/agent/sessions/${sessionId}`);
      state.messages = (session.messages || [])
        .filter((item) => item.role !== "assistant" || (item.content || "").trim() || !item.tool_calls)
        .map((item) => ({
          role: item.role === "tool" ? "tool-result" : item.role,
          content: item.role === "tool" ? formatToolContent(item.content) : (item.content || ""),
          name: item.name,
          toolCallId: item.tool_call_id,
          created_at: item.created_at,
        }));
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function createSession() {
    try {
      const session = await ctx.api.post("/admin/agent/sessions", { title: "新对话" });
      state.sessionId = session.id;
      state.messages = [];
      await loadSessions();
      renderAll();
    } catch (error) {
      ctx.guard(error);
    }
  }

  // ---------- 对话 ----------

  async function send(textOverride) {
    const fromInput = typeof textOverride !== "string";
    const text = (fromInput ? input.value : textOverride).trim();
    if (!text || state.streaming) return;
    if (fromInput) input.value = "";
    state.streaming = true;
    sendButton.disabled = true;
    stopButton.hidden = false;
    state.terminal = false;
    state.messages.push({ role: "user", content: text, created_at: new Date().toISOString() });
    renderMessages();
    setStatus("正在启动…");

    try {
      const response = await fetch("/admin/agent/chat", {
        method: "POST",
        headers: {
          Authorization: `Bearer ${ctx.api.key}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify({ session_id: state.sessionId || null, message: text }),
      });
      const payload = await response.json().catch(() => ({}));
      if (!response.ok) {
        throw new Error((payload.error && payload.error.message) || `HTTP ${response.status}`);
      }
      state.sessionId = payload.session?.id || state.sessionId;
      state.runId = payload.run?.run_id || "";
      state.lastEvent = 0;
      if (payload.resumed) await loadSession(state.sessionId);
      saveRunState();
      renderSessions();
      await connectRun(state.runId, 0);
    } catch (error) {
      ctx.notice(error.message, "bad");
      setStatus("出错");
      state.streaming = false;
      sendButton.disabled = false;
      stopButton.hidden = true;
      if (state.sessionId) {
        await loadSession(state.sessionId);
      } else {
        state.messages.pop();
      }
      renderAll();
      if (!input.value.trim()) input.value = text;
    }
  }

  async function connectRun(runId, fromSeq) {
    if (!runId) return;
    state.streaming = true;
    state.terminal = false;
    sendButton.disabled = true;
    stopButton.hidden = false;
    stopButton.disabled = false;
    setStatus("已连接，等待模型输出（可随时停止）…");
    if (activeController) activeController.abort();
    activeController = new AbortController();
    try {
      const response = await fetch(`/admin/agent/runs/${encodeURIComponent(runId)}/events?from=${Number(fromSeq) || 0}`, {
        headers: { Authorization: `Bearer ${ctx.api.key}` },
        signal: activeController.signal,
      });
      if (!response.ok || !response.body) {
        const payload = await response.json().catch(() => ({}));
        throw new Error((payload.error && payload.error.message) || `HTTP ${response.status}`);
      }
      const reader = response.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      while (true) {
        const { value, done } = await reader.read();
        if (done) break;
        buffer += decoder.decode(value, { stream: true });
        const parts = buffer.split("\n\n");
        buffer = parts.pop() || "";
        parts.forEach((part) => handleEvent(parseSse(part)));
      }
    } catch (error) {
      if (error.name !== "AbortError") {
        ctx.notice(error.message, "bad");
        setStatus("连接断开，刷新页面可重连");
      }
    } finally {
      state.streaming = false;
      sendButton.disabled = false;
      if (state.terminal) {
        stopButton.hidden = true;
        state.runId = "";
        clearRunState();
      }
      await loadPending();
      await loadSessions();
      renderAll();
    }
  }

  async function stopRun() {
    if (!state.runId) return;
    stopButton.disabled = true;
    setStatus("正在停止…");
    try {
      await ctx.api.post(`/admin/agent/runs/${state.runId}/stop`, {});
    } catch (error) {
      ctx.notice(error.message, "bad");
      stopButton.disabled = false;
    }
  }

  async function resumeRun() {
    if (!state.sessionId) return;
    try {
      const result = await ctx.api.get("/admin/agent/runs/active", { session_id: state.sessionId });
      if (!result.run) {
        stopButton.hidden = true;
        clearRunState();
        return;
      }
      const saved = loadRunState(state.sessionId);
      state.runId = result.run.run_id;
      state.lastEvent = saved && saved.runId === state.runId
        ? Number(saved.lastEvent) || 0
        : Number(result.run.event_count) || 0;
      stopButton.hidden = false;
      await connectRun(state.runId, state.lastEvent);
    } catch (error) {
      // 重连失败不阻塞页面，下一次刷新还可以继续
      console.debug("resume run failed", error);
    }
  }

  function runStorageKey(sessionId) {
    return `gateway.agent.run.${sessionId || "new"}`;
  }

  function saveRunState() {
    if (!state.sessionId) return;
    try {
      sessionStorage.setItem(runStorageKey(state.sessionId), JSON.stringify({
        runId: state.runId,
        lastEvent: state.lastEvent,
      }));
    } catch {
      // sessionStorage 不可用时只影响刷新重连
    }
  }

  function loadRunState(sessionId) {
    try {
      return JSON.parse(sessionStorage.getItem(runStorageKey(sessionId)) || "null");
    } catch {
      return null;
    }
  }

  function clearRunState() {
    if (!state.sessionId) return;
    try {
      sessionStorage.removeItem(runStorageKey(state.sessionId));
    } catch {
      // ignore
    }
  }

  async function removeSession(session) {
    if (!window.confirm(`删除会话「${session.title || "未命名"}」？消息会一并删除。`)) return;
    if (state.sessionId === session.id && state.runId) await stopRun();
    try {
      await ctx.api.del(`/admin/agent/sessions/${session.id}`);
      if (state.sessionId === session.id) {
        state.sessionId = "";
        state.messages = [];
      }
      await loadSessions();
      if (!state.sessionId && state.sessions.length) {
        state.sessionId = state.sessions[0].id;
        await loadSession(state.sessionId);
      }
      renderAll();
    } catch (error) {
      ctx.guard(error);
    }
  }

  function handleEvent(event) {
    if (!event || !event.type) return;
    if (typeof event.seq === "number") {
      state.lastEvent = event.seq + 1;
      saveRunState();
    }
    if (event.type === "session") {
      state.sessionId = event.session.id;
      loadSessions().then(renderSessions);
      return;
    }
    if (event.type === "status") {
      setStatus(`第 ${event.step} 步 · ${event.model || ""}`);
      return;
    }
    if (event.type === "delta") {
      const last = state.messages[state.messages.length - 1];
      if (last && last.role === "assistant" && !last.toolCallId) last.content += event.text;
      else state.messages.push({ role: "assistant", content: event.text });
      renderMessages();
      return;
    }
    if (event.type === "tool_start") {
      state.messages.push({ role: "tool-call", content: `${event.name} ${JSON.stringify(event.arguments || {})}` });
      renderMessages();
      setStatus(`调用工具 ${event.name}…`);
      return;
    }
    if (event.type === "tool_result") {
      state.messages.push({ role: "tool-result", name: event.name, content: JSON.stringify(event.output, null, 2) });
      renderMessages();
      return;
    }
    if (event.type === "error") {
      state.terminal = true;
      ctx.notice(event.message || "Agent 出错", "bad");
      setStatus("出错");
      return;
    }
    if (event.type === "stopped") {
      state.terminal = true;
      setStatus("已停止");
      return;
    }
    if (event.type === "done") {
      state.terminal = true;
      setStatus(`完成 · ${event.model || ""}`);
      loadSources().then(renderSidebar);
    }
  }

  // ---------- 渲染 ----------

  function renderAll() {
    renderSessionId();
    renderSessions();
    renderMessages();
    renderSidebar();
    renderModelSelect();
  }

  function renderSessions() {
    const summary = sessionDetails.querySelector("summary");
    if (summary) summary.textContent = `列表（${state.sessionsTotal}）`;
    if (!state.sessions.length) {
      sessionBox.replaceChildren(empty("还没有会话，点「新建会话」开始"));
      sessionPager.replaceChildren();
      return;
    }
    const nodes = state.sessions.map((session) => {
      const open = el("button", {
        class: `agent-session${session.id === state.sessionId ? " active" : ""}`,
        type: "button",
        onclick: async () => {
          state.sessionId = session.id;
          await loadSession(session.id);
          renderAll();
          await resumeRun();
        },
      }, [
        el("span", { text: session.title || "未命名" }),
        el("small", { class: "muted", text: fmtTime(session.updated_at) }),
      ]);
      const remove = iconButton("trash", "删除这个会话", "danger");
      remove.classList.add("agent-session-delete");
      remove.addEventListener("click", (event) => {
        event.stopPropagation();
        removeSession(session);
      });
      return el("div", { class: "agent-session-row" }, [open, remove]);
    });
    sessionBox.replaceChildren(...nodes);
    renderSessionPager();
  }

  function renderSessionId() {
    sessionIdCode.textContent = state.sessionId || "未选择";
    copySessionButton.hidden = !state.sessionId;
  }

  function renderSessionPager() {
    const total = state.sessionsTotal;
    const page = Math.floor(state.sessionsOffset / state.sessionsLimit) + 1;
    const pages = Math.max(1, Math.ceil(total / state.sessionsLimit));
    const prev = iconButton("chevron-left", "上一页", "ghost");
    const next = iconButton("chevron-right", "下一页", "ghost");
    prev.disabled = state.sessionsOffset <= 0;
    next.disabled = state.sessionsOffset + state.sessionsLimit >= total;
    prev.addEventListener("click", () => loadSessions(Math.max(0, state.sessionsOffset - state.sessionsLimit)));
    next.addEventListener("click", () => loadSessions(state.sessionsOffset + state.sessionsLimit));
    sessionPager.replaceChildren(
      prev,
      el("span", { class: "muted", text: `${page} / ${pages} · 共 ${total} 个` }),
      next,
    );
  }

  function renderMessages() {
    if (!state.messages.length) {
      messageBox.replaceChildren(el("p", { class: "muted", text: "直接描述需求；Agent 会探测接口、写插件、预览，最后让你确认激活。" }));
      return;
    }
    const nodes = state.messages.map((message) => {
      if (message.role === "tool-call") {
        return el("div", { class: "agent-tool" }, [el("strong", { text: "调用工具" }), el("code", { text: message.content })]);
      }
      if (message.role === "tool-result") {
        return el("details", { class: "agent-tool-result" }, [
          el("summary", { text: `工具结果 · ${message.name || ""}` }),
          el("pre", { text: message.content || "" }),
        ]);
      }
      const role = message.role === "user" ? "user" : "assistant";
      return el("div", { class: `agent-message ${role}` }, [
        el("div", { class: "agent-role" }, [
          el("span", { text: role === "user" ? "你" : "Agent" }),
          message.created_at
            ? el("time", {
              class: "agent-time",
              datetime: message.created_at,
              text: fmtMessageTime(message.created_at),
            })
            : null,
        ]),
        renderMarkdown(message.content || ""),
      ]);
    });
    const last = state.messages[state.messages.length - 1];
    if (state.streaming && (!last || last.role !== "assistant" || !last.content)) {
      nodes.push(el("div", { class: "agent-message assistant pending" }, [
        el("div", { class: "agent-role", text: "Agent" }),
        el("div", { class: "agent-text", text: "正在生成，模型返回后会一次性显示…" }),
      ]));
    }
    if (!state.streaming && last && last.role === "user") {
      const retry = button("重新发送");
      retry.addEventListener("click", () => send(last.content));
      nodes.push(el("div", { class: "agent-retry" }, [
        el("span", { class: "muted", text: "这条消息没有收到回复" }),
        retry,
      ]));
    }
    messageBox.replaceChildren(...nodes);
    messageBox.scrollTop = messageBox.scrollHeight;
  }

  function renderModelSelect() {
    const options = [{ value: "", label: "（默认）" }];
    (state.selectors || []).forEach((item) => options.push({ value: item.selector, label: item.label || item.selector }));
    modelSelect.replaceChildren(...options.map((item) => el("option", { value: item.value, text: item.label })));
    modelSelect.value = (state.settings && state.settings.model) || "";
  }

  function renderSidebar() {
    const settingsPanel = panel("配置概览", [renderOverview()]);
    const pendingPanel = panel("待确认动作", [renderPending()]);
    const sourcePanel = panel("当前数据源", [renderSources()]);
    const panels = [sessionPanel, settingsPanel];
    if (state.pending.length) panels.push(pendingPanel);
    panels.push(sourcePanel);
    sidebar.replaceChildren(...panels);
  }

  function renderOverview() {
    const settings = state.settings || {};
    const boot = state.bootstrap || {};
    return el("dl", { class: "kv agent-overview" }, [
      el("dt", { text: "Agent 模型" }),
      el("dd", {}, [el("code", { text: settings.model || "未配置" })]),
      el("dt", { text: "配置版本" }),
      el("dd", { text: String(boot.config_version || "-") }),
      el("dt", { text: "已配置模型" }),
      el("dd", { text: boot.configured ? "是" : "否" }),
      el("dt", { text: "数据源" }),
      el("dd", { text: String(state.sources.length) }),
    ]);
  }

  function renderPending() {
    if (!state.pending.length) return empty("没有待确认动作");
    return el("div", { class: "agent-pending-list" }, state.pending.map((action) => {
      const missing = action.payload && action.payload.missing_secrets || [];
      const inputs = missing.map((name) => {
        const value = textInput("", "输入后保存");
        value.type = "password";
        const save = button("保存密钥");
        save.addEventListener("click", async () => {
          try {
            await ctx.api.post("/admin/secrets", { name, value: value.value });
            value.value = "";
            ctx.notice(`已保存密钥 ${name}`, "ok");
          } catch (error) {
            ctx.guard(error);
          }
        });
        return el("div", { class: "agent-secret-row" }, [el("code", { text: name }), value, save]);
      });

      const approve = button("批准", "primary");
      approve.addEventListener("click", async () => {
        try {
          const result = await ctx.api.post(`/admin/agent/pending/${action.id}/approve`);
          ctx.notice(result.write && result.write.reloaded ? "已应用并热加载" : "已应用", "ok");
          await loadPending();
          await loadSources();
          renderAll();
        } catch (error) {
          ctx.guard(error);
        }
      });
      const reject = button("拒绝", "danger");
      reject.addEventListener("click", async () => {
        try {
          await ctx.api.post(`/admin/agent/pending/${action.id}/reject`);
          await loadPending();
          renderSidebar();
        } catch (error) {
          ctx.guard(error);
        }
      });

      return el("div", { class: "agent-pending" }, [
        el("div", { class: "agent-pending-title", text: action.summary }),
        el("div", { class: "muted", text: `类型：${action.kind}` }),
        ...inputs,
        el("div", { class: "row-actions" }, [approve, reject]),
      ]);
    }));
  }

  function renderSources() {
    if (!state.sources.length) return empty("还没有数据源");
    return el("div", { class: "agent-source-list" }, state.sources.map((source) => {
      const plugin = source.plugin || {};
      return el("div", { class: "agent-source" }, [
        el("div", { class: "agent-source-title", text: source.platform }),
        el("div", { class: "muted", text: `${plugin.source || "static"} · ${source.model_count || 0} 个模型` }),
        source.has_plugin ? el("code", { text: plugin.code || "" }) : el("span", { class: "muted", text: "静态模型" }),
      ]);
    }));
  }

  function maybeShowBootstrap() {
    if (state.bootstrap && state.bootstrap.unavailable) return;
    const configured = state.bootstrap && state.bootstrap.configured;
    if (configured || state.sources.length) return;
    if (document.getElementById("agent-bootstrap")) return;

    const platform = textInput("bootstrap", "平台名，例如 example-platform");
    const baseUrl = textInput("https://api.example.com/v1", "https://api.example.com/v1");
    const model = textInput("model-a", "model-a");
    const apiKey = textInput("", "可留空；填写后只写入加密密钥库");
    apiKey.type = "password";
    const submit = button("保存并开始", "primary");
    const later = button("稍后配置", "ghost");
    const error = el("p", { class: "issue error", text: "" });

    const dialog = el("dialog", { id: "agent-bootstrap", class: "agent-bootstrap" }, [
      el("h3", { text: "添加第一个平台" }),
      el("p", { class: "muted", text: "保存后平台会写入插件目录，和后续添加的平台完全一致；Agent 会自动使用 agent 别名。" }),
      el("div", { class: "agent-bootstrap-form" }, [
        el("label", {}, [el("span", { text: "平台名" }), platform]),
        el("label", {}, [el("span", { text: "baseUrl" }), baseUrl]),
        el("label", {}, [el("span", { text: "model" }), model]),
        el("label", {}, [el("span", { text: "apiKey" }), apiKey]),
      ]),
      error,
      el("div", { class: "row-actions" }, [submit, later]),
    ]);

    submit.addEventListener("click", async () => {
      submit.disabled = true;
      error.textContent = "";
      try {
        await ctx.api.post("/admin/bootstrap", {
          platform: platform.value.trim() || "bootstrap",
          base_url: baseUrl.value.trim(),
          model: model.value.trim(),
          api_key: apiKey.value,
        });
        dialog.close();
        dialog.remove();
        await loadAll();
        ctx.notice("首个平台已添加", "ok");
      } catch (exc) {
        error.textContent = exc.message || String(exc);
      } finally {
        submit.disabled = false;
      }
    });
    later.addEventListener("click", () => {
      dialog.close();
      dialog.remove();
    });

    document.body.appendChild(dialog);
    dialog.showModal();
  }

  async function saveAgentSettings() {
    try {
      await ctx.api.post("/admin/agent/settings", { model: modelSelect.value });
      await loadSettings();
      ctx.notice("Agent 模型已更新", "ok");
    } catch (error) {
      await loadSettings();
      ctx.guard(error);
    }
  }

  function formatToolContent(value) {
    try {
      return JSON.stringify(JSON.parse(value || "{}"), null, 2);
    } catch {
      return value || "";
    }
  }

  function setStatus(text) {
    statusLine.textContent = text;
    statusLine.hidden = !text;
  }
}

function parseSse(block) {
  const line = block.split("\n").find((item) => item.startsWith("data: "));
  if (!line) return null;
  try {
    return JSON.parse(line.slice(6));
  } catch (error) {
    return null;
  }
}