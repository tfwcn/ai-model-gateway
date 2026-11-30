/**
 * 视图：AI 数据源助手
 *
 * 左侧对话与输入区，右侧会话列表、配置概览、数据源与待确认动作。
 * 对话在后台任务中运行，页面只订阅 SSE；写配置的动作只在用户点击「批准」后执行。
 */

import { button, el, empty, fmtTime, iconButton, panel, select, textInput } from "./ui.js";
import { fmtMessageTime, renderMarkdown } from "./markdown.js";

/** 已经执行完的动作状态：再提示「重新发送指令」会误导用户 */
const DONE_ACTION_STATUSES = new Set(["approved", "acknowledged"]);

export async function renderAgent(root, ctx) {
  let activeController = null;
  // 流式渲染：delta 可能几十毫秒来一次，用 rAF 合并，避免每个 token 全量重建消息
  let liveElement = null;
  let liveMessage = null;
  let renderFrame = 0;
  ctx.onTeardown?.(() => {
    if (activeController) activeController.abort();
    cancelStreamRender();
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
    actionStatus: {},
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
      // 后端回传动作最终状态：历史消息里的「待确认」据此改成已过期/已处理
      state.actionStatus = session.action_status || {};
      state.messages = buildHistoryMessages(session.messages);
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function createSession() {
    try {
      const session = await ctx.api.post("/admin/agent/sessions", { title: "新对话" });
      state.sessionId = session.id;
      state.messages = [];
      state.actionStatus = {};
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
      cancelStreamRender();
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
      cancelStreamRender();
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
      appendDelta(event.text || "");
      return;
    }
    if (event.type === "tool_start") {
      // 并发工具调用按 tool_call_id 建卡，结果回来时回填同一张卡片
      state.messages.push({
        role: "tool-card",
        toolCallId: event.id || "",
        name: event.name || "tool",
        input: formatToolInput(event.arguments),
        output: null,
        done: false,
      });
      renderMessages();
      setStatus(`调用工具 ${event.name}…`);
      return;
    }
    if (event.type === "tool_result") {
      const output = formatToolOutput(event.output);
      const card = findToolCard(event.id);
      if (card) {
        card.output = output;
        card.done = true;
        if (!card.name) card.name = event.name || "tool";
      } else {
        // 没有对应的调用记录（例如刷新时错过了 tool_start）：单独成卡，至少保留输出
        state.messages.push({
          role: "tool-card",
          toolCallId: event.id || "",
          name: event.name || "tool",
          input: null,
          output,
          done: true,
        });
      }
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

  // ---------- 流式渲染 ----------

  /** 用户是否停在底部：只有贴着底部时才自动滚动，避免往上翻历史被拽回 */
  function isNearBottom() {
    return messageBox.scrollHeight - messageBox.scrollTop - messageBox.clientHeight < 48;
  }

  /** 追加一段模型正文：第一条增量走全量渲染以建立气泡，之后走增量更新 */
  function appendDelta(text) {
    if (!text) return;
    const last = state.messages[state.messages.length - 1];
    if (last && last.role === "assistant" && !last.toolCallId) {
      last.content += text;
    } else {
      state.messages.push({ role: "assistant", content: text });
      renderMessages();
      return;
    }
    scheduleStreamRender();
  }

  /** 把一帧内的多次 delta 合并成一次重绘 */
  function scheduleStreamRender() {
    if (renderFrame) return;
    renderFrame = requestAnimationFrame(() => {
      renderFrame = 0;
      renderLiveBubble();
    });
  }

  /** 只替换当前流式气泡的 Markdown，不动其它消息 */
  function renderLiveBubble() {
    if (!liveMessage || !liveElement || !liveElement.isConnected) {
      renderMessages();
      return;
    }
    const stick = isNearBottom();
    const next = renderMarkdown(liveMessage.content || "");
    const current = liveElement.querySelector(".agent-markdown");
    if (current) liveElement.replaceChild(next, current);
    else liveElement.appendChild(next);
    if (stick) messageBox.scrollTop = messageBox.scrollHeight;
  }

  /** 停止或切换会话时清掉未执行的重绘和节点引用 */
  function cancelStreamRender() {
    if (renderFrame) {
      cancelAnimationFrame(renderFrame);
      renderFrame = 0;
    }
    liveElement = null;
    liveMessage = null;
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
    cancelStreamRender();
    if (!state.messages.length) {
      messageBox.replaceChildren(el("p", { class: "muted", text: "直接描述需求；Agent 会探测接口、写插件、预览，最后让你确认激活。" }));
      return;
    }
    const stick = state.streaming ? isNearBottom() : true;
    const nodes = state.messages.map((message, index) => {
      if (message.role === "tool-card") {
        return renderToolCard(message);
      }
      const node = renderMessageBubble(message);
      // 记录当前正在流式输出的气泡：后续 delta 只重绘它
      if (state.streaming && index === state.messages.length - 1
        && message.role === "assistant" && !message.toolCallId) {
        liveElement = node;
        liveMessage = message;
      }
      return node;
    });
    const last = state.messages[state.messages.length - 1];
    // 工具卡片自己会显示「运行中」，不再额外加一个等待气泡
    const runningTool = last && last.role === "tool-card" && !last.done;
    if (state.streaming && !runningTool && (!last || last.role !== "assistant" || !last.content)) {
      nodes.push(el("div", { class: "agent-message assistant pending" }, [
        el("div", { class: "agent-role", text: "Agent" }),
        el("div", { class: "agent-text", text: "正在等待模型输出" }),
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
    if (stick || !state.streaming) messageBox.scrollTop = messageBox.scrollHeight;
  }

  /** 单个消息气泡：用户/Agent 共用，流式与非流式渲染一致 */
  function renderMessageBubble(message) {
    const role = message.role === "user" ? "user" : "assistant";
    const children = [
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
    ];
    // 历史消息里的动作如果已过期/已处理，补一条说明，别再让用户找确认按钮
    const stale = staleActions(message.content);
    if (stale.length) {
      const done = stale.filter((item) => DONE_ACTION_STATUSES.has(item.status));
      const rejected = stale.filter((item) => item.status === "rejected");
      const dead = stale.filter((item) => !DONE_ACTION_STATUSES.has(item.status) && item.status !== "rejected");
      const idsOf = (items) => items.map((item) => `${item.id}（${actionStatusLabel(item.status)}）`).join("、");
      const parts = [];
      // 已经执行的动作不能提示「重新发送指令」，否则用户会以为停用没生效
      if (done.length) {
        parts.push(el("span", { text: `该动作已执行：${idsOf(done)}，无需再确认。` }));
      }
      if (rejected.length) {
        parts.push(el("span", { text: `该动作已被拒绝：${idsOf(rejected)}，如需继续请重新发送指令。` }));
      }
      if (dead.length) {
        parts.push(el("span", { text: `该动作已不可确认：${idsOf(dead)}，如需继续请重新发送指令。` }));
      }
      children.push(el("div", { class: "agent-action-stale" }, parts));
    }
    return el("div", { class: `agent-message ${role}` }, children);
  }

  /**
   * 工具调用卡片：入参和出参放在同一张卡里
   *
   * 并发调用时按 tool_call_id 回填，谁先返回都不会串到别的卡片上。
   */
  function renderToolCard(message) {
    const done = Boolean(message.done);
    const status = done ? "完成" : "运行中";
    const body = el("div", { class: "agent-tool-body" }, [
      el("div", { class: "agent-tool-label", text: "入参" }),
      el("pre", { class: "agent-tool-pre", text: message.input || "{}" }),
      el("div", { class: "agent-tool-label", text: "出参" }),
      el("pre", {
        class: `agent-tool-pre${done ? "" : " pending"}`,
        text: done ? (message.output || "(空)") : "等待返回…",
      }),
    ]);
    return el("details", { class: "agent-tool-card" }, [
      el("summary", {}, [
        el("span", { class: "agent-tool-head" }, [
          el("span", { class: "agent-tool-name", text: `工具 · ${message.name || "tool"}` }),
          el("span", { class: `chip ${done ? "ok" : "warn"}`, text: status }),
        ]),
      ]),
      body,
    ]);
  }

  /** 会话历史中引用了、但已不在待确认状态的动作 */
  function staleActions(text) {
    return actionIdsIn(text)
      .map((actionId) => ({ id: actionId, status: (state.actionStatus || {})[actionId]?.status }))
      .filter((item) => item.status && item.status !== "pending");
  }

  function actionIdsIn(text) {
    const matches = String(text || "").match(/act_[A-Za-z0-9_-]{8,}/g) || [];
    return Array.from(new Set(matches));
  }

  function actionStatusLabel(status) {
    return {
      approved: "已批准",
      rejected: "已拒绝",
      expired: "已过期",
      acknowledged: "已确认",
      unknown: "已失效",
    }[status] || "已失效";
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
          if (state.sessionId) await loadSession(state.sessionId);
          renderAll();
        } catch (error) {
          // 动作可能在其它标签页或重启前已被处理：同步一次实时状态
          await loadPending();
          if (state.sessionId) await loadSession(state.sessionId);
          renderAll();
          ctx.guard(error);
        }
      });
      const reject = button("拒绝", "danger");
      reject.addEventListener("click", async () => {
        try {
          await ctx.api.post(`/admin/agent/pending/${action.id}/reject`);
          await loadPending();
          if (state.sessionId) await loadSession(state.sessionId);
          renderAll();
        } catch (error) {
          await loadPending();
          renderAll();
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

  /**
   * 数据源条目：折叠时也能看到启用状态与模型名，展开后看每个模型的明细
   *
   * 平台多、模型多时整块默认折叠，摘要一行给出「是否启用 + 有哪些模型」。
   */
  function renderSource(source) {
    const plugin = source.plugin || {};
    const models = Array.isArray(source.models) ? source.models : [];
    const count = models.length || Number(source.model_count) || 0;
    const enabled = source.enabled !== false;
    const names = models.map((model) => model.model || model.name).filter(Boolean);

    const summary = el("summary", {}, [
      el("span", { class: "agent-source-head" }, [
        el("span", { class: "agent-source-title", text: source.platform }),
        el("span", { class: `chip ${enabled ? "ok" : "bad"}`, text: enabled ? "已启用" : "已停用" }),
      ]),
      el("span", { class: "muted agent-source-meta", text: `${plugin.source || "static"} · ${count} 个模型${names.length ? `：${names.join("、")}` : ""}` }),
    ]);

    const body = el("div", { class: "agent-source-body" }, [
      source.has_plugin
        ? el("div", { class: "muted" }, [el("span", { text: "插件：" }), el("code", { text: plugin.code || "-" })])
        : el("div", { class: "muted", text: "静态模型" }),
      models.length
        ? el("ul", { class: "agent-source-models" }, models.map((model) => {
          const on = model.enabled !== false;
          return el("li", {}, [
            el("span", { class: `chip ${on ? "ok" : "bad"}`, text: on ? "启用" : "停用" }),
            el("code", { text: model.model || model.name || "-" }),
          ]);
        }))
        : empty("没有可用模型"),
    ]);

    return el("details", { class: "agent-source" }, [summary, body]);
  }

  function renderSources() {
    if (!state.sources.length) return empty("还没有数据源");
    return el("div", { class: "agent-source-list" }, state.sources.map(renderSource));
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

  /**
   * 历史消息重建
   *
   * 工具调用参数只存在 assistant 行的 tool_calls 字段里；
   * 实时对话靠 SSE tool_start 渲染，刷新后必须在这里重新拆出来。
   * 结果行按 tool_call_id 回填到同一张工具卡片上。
   */
  function buildHistoryMessages(rows) {
    const messages = [];
    const cards = new Map();
    (rows || []).forEach((item) => {
      const createdAt = item.created_at;
      if (item.role === "assistant") {
        const content = item.content || "";
        if (content.trim()) {
          messages.push({ role: "assistant", content, created_at: createdAt });
        }
        parseToolCalls(item.tool_calls).forEach((call) => {
          const card = {
            role: "tool-card",
            toolCallId: call.id || "",
            name: toolCallName(call),
            input: toolCallArguments(call),
            output: null,
            done: false,
          };
          messages.push(card);
          if (card.toolCallId) cards.set(card.toolCallId, card);
        });
        return;
      }
      if (item.role === "tool") {
        const card = cards.get(item.tool_call_id || "");
        if (card) {
          card.output = formatToolContent(item.content);
          card.done = true;
          return;
        }
        // 没有匹配到调用记录（旧数据或刷新错过）：单独成卡，至少保留输出
        messages.push({
          role: "tool-card",
          toolCallId: item.tool_call_id || "",
          name: item.name || "tool",
          input: null,
          output: formatToolContent(item.content),
          done: true,
        });
        return;
      }
      messages.push({ role: item.role, content: item.content || "", created_at: createdAt });
    });
    return messages;
  }

  function parseToolCalls(raw) {
    if (Array.isArray(raw)) return raw;
    if (typeof raw !== "string" || !raw.trim()) return [];
    try {
      const parsed = JSON.parse(raw);
      return Array.isArray(parsed) ? parsed : [];
    } catch {
      return [];
    }
  }

  function toolCallName(call) {
    return (call && call.function && call.function.name) || (call && call.name) || "tool";
  }

  /** 入参统一成缩进 JSON，卡片里更容易读 */
  function toolCallArguments(call) {
    const raw = call && call.function ? call.function.arguments : call && call.arguments;
    return formatToolInput(raw);
  }

  /** 实时事件里的入参已经是对象，历史里则是 JSON 字符串，统一格式化 */
  function formatToolInput(raw) {
    if (raw === undefined || raw === null || raw === "") return "{}";
    if (typeof raw !== "string") return JSON.stringify(raw, null, 2);
    try {
      return JSON.stringify(JSON.parse(raw), null, 2);
    } catch {
      return raw;
    }
  }

  /** 实时事件里的出参是已解析对象；历史里是存下来的文本 */
  function formatToolOutput(value) {
    if (value === undefined) return "(无返回)";
    if (typeof value === "string") return value;
    try {
      return JSON.stringify(value, null, 2);
    } catch {
      return String(value);
    }
  }

  /** 并发调用时按 tool_call_id 找卡片；缺失 ID 时退回最后一张未完成的卡 */
  function findToolCard(toolCallId) {
    if (toolCallId) {
      return state.messages.find((item) => item.role === "tool-card" && item.toolCallId === toolCallId) || null;
    }
    for (let index = state.messages.length - 1; index >= 0; index -= 1) {
      const item = state.messages[index];
      if (item.role === "tool-card" && !item.done) return item;
    }
    return null;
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