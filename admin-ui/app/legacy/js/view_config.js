/**
 * 视图：模型配置
 *
 * 流程（与后端一致，避免「预演通过、写盘却不同」）：
 *   1. POST /admin/config/document + /admin/config/schema  → 渲染表单
 *   2. 用户改动 → 攒成补丁操作（ops）
 *   3. POST /admin/config/plan  → 看行级差异与校验结果
 *   4. POST /admin/config/apply → 带 If-Match 版本号写盘（冲突返回 409）
 * 插件平台配置来自 data/plugins/<来源>/<id>/platform.yaml：每个区块独立保存，
 *   调用 /admin/sources/platforms/{name}/config/apply，写盘后立即热更新。
 * 写盘前后端一定会备份；只有 audit 等启动时配置会标记 needs_restart。
 */

import { button, el, empty, fmtTime, iconButton, issues, openTitles, panel, restoreTitles, setCollapsed, textInput } from "./ui.js";
import {
  agentPanel, aliasPanel, auditPanel, fieldDictionary,
  passthroughFileCreatePanel, passthroughFilePanel, passthroughPanel,
  platformPanel, removePlatformButton, runtimePanel,
} from "./config_fields.js";
import { diffLegend, diffSections, stagedGrid } from "./diff_view.js";

// 改动刚加入清单时不要立刻打接口：连着点几条时合成一次预演
const LIVE_PLAN_DELAY_MS = 350;

export async function renderConfig(root, ctx) {
  const state = {
    document: null,
    schema: null,
    runtime: null,
    sources: [],
    platformFiles: [],
    platformOps: {},
    platformUpdaters: {},
    passthroughFiles: [],
    passthroughOps: {},
    passthroughUpdaters: {},
    ops: [],
    plan: null,
    planFor: "",
  };
  let liveTimer = null;
  const stagedBox = el("div");
  const planBox = el("div");
  const pluginPlatformsBox = el("div");
  const platformsBox = el("div");
  const passthroughFilesBox = el("div");

  // 有未提交改动时，切标签 / 刷新 / 关页面都要先确认，别让改动悄悄丢掉
  ctx.setLeaveGuard?.(() => {
    const total = state.ops.length + pendingPlatformOps() + pendingPassthroughOps();
    return total ? `还有 ${total} 处改动没有保存` : "";
  });

  const noteInput = textInput("", "写进备份元数据的备注");
  const planButton = button("重新预演", "ghost");
  const applyButton = button("应用并写盘");
  const clearButton = button("清空改动", "ghost");
  const reloadButton = button("让改动立即生效（进程内重载）");
  const expandButton = button("全部展开", "ghost");
  const collapseButton = button("全部折叠", "ghost");

  root.append(
    el("section", { id: "config-head" }),
    panel("待提交的改动", [stagedBox], el("div", { class: "row-actions" }, [planButton, applyButton, clearButton, noteInput])),
    planBox,
    el("div", { class: "row-actions" }, [
      el("span", { class: "muted", text: "下面每个平台与每一段配置都是折叠的，摘要就够判断要不要展开：" }),
      expandButton, collapseButton,
    ]),
    pluginPlatformsBox,
    platformsBox,
    passthroughFilesBox,
    el("div", { id: "config-tail" }),
  );

  const stage = (op) => {
    state.ops.push(op);
    renderStaged();
    scheduleLivePlan();
  };

  const undoAt = (index) => {
    state.ops.splice(index, 1);
    renderStaged();
    scheduleLivePlan();
  };

  planButton.addEventListener("click", () => runPlan());
  applyButton.addEventListener("click", () => runApply());
  clearButton.addEventListener("click", () => {
    state.ops = [];
    renderStaged();
    showPlan(null);
  });
  expandButton.addEventListener("click", () => setCollapsed(root, true));
  collapseButton.addEventListener("click", () => setCollapsed(root, false));
  reloadButton.addEventListener("click", async () => {
    try {
      const result = await ctx.api.post("/admin/config/reload", {});
      ctx.notice(result.message || "已重载", "ok");
    } catch (error) {
      ctx.guard(error);
    }
  });

  function editables() {
    const editable = state.document.editable;
    const schema = state.schema;
    return {
      platformFields: editable.platform_fields,
      modelFields: editable.model_fields,
      auditFields: editable.audit_fields,
      agentFields: editable.agent_fields || [],
      runtimeFields: editable.runtime_fields || [],
      passthroughFields: editable.passthrough_fields || [],
      kinds: {
        ...schema.platform_fields,
        ...schema.model_fields,
        ...schema.audit_fields,
        ...schema.agent_fields,
        ...(schema.runtime_fields || {}),
        ...(schema.passthrough_fields || {}),
      },
      limits: schema.limits,
      // 只有有限几种取值的字段：界面给下拉，不让人在输入框里猜写法
      enums: schema.enums || {},
      // 字段字典按作用域给出：同一个 enabled 在平台级和 audit 段含义不同
      docs: schema.docs || {},
    };
  }

  // ---------- 读取 ----------

  async function refresh() {
    try {
      const [document, schema, runtime, sources, platformFiles, passthroughFiles] = await Promise.all([
        ctx.api.postQuery("/admin/config/document"),
        ctx.api.postQuery("/admin/config/schema"),
        // 爬虫平台的模型只存在于进程里：屏蔽模型与别名指向的候选要从这里拿
        // 这一路失败不该让整个配置页读不出来：候选变少而已，页面照常可用
        ctx.api.postQuery("/admin/config/models").catch(() => ({
          loaded: false, total: 0, platforms: [], note: "运行时模型清单读不到，下拉里只有配置文件里的条目",
        })),
        ctx.api.get("/admin/sources").catch(() => ({ items: [] })),
        // 平台配置在插件目录里：插件自动发现，页面只负责展示与编辑
        ctx.api.get("/admin/sources/platforms").catch(() => ({ items: [] })),
        // 透传路由：一条路由一个文件
        ctx.api.get("/admin/passthrough").catch(() => ({ items: [] })),
      ]);
      state.document = document;
      state.schema = schema;
      state.runtime = runtime;
      state.sources = sources.items || [];
      state.platformFiles = platformFiles.items || [];
      state.passthroughFiles = passthroughFiles.items || [];
      // 平台/路由文件被移除后，别让残留的待保存操作继续拦着页面
      const liveNames = new Set(state.platformFiles.map((file) => file.name));
      Object.keys(state.platformOps).forEach((name) => {
        if (!liveNames.has(name)) delete state.platformOps[name];
      });
      const liveRoutes = new Set(state.passthroughFiles.map((file) => file.name));
      Object.keys(state.passthroughOps).forEach((name) => {
        if (!liveRoutes.has(name)) delete state.passthroughOps[name];
      });
      renderHead(document);
      renderForm();
      renderStaged();
    } catch (error) {
      ctx.guard(error);
    }
  }

  function renderHead(document) {
    const runtime = state.runtime || {};
    root.querySelector("#config-head").replaceChildren(panel("当前配置", [
      el("dl", { class: "kv" }, [
        dt("文件"), dd(document.path),
        dt("版本"), dd(document.version.slice(0, 12)),
        dt("大小"), dd(`${document.bytes} 字节`),
        dt("修改时间"), dd(fmtTime(document.modified_at)),
        // 平台配置在插件目录：插件自动发现，这里展示插件平台与运行中数据源的数量
        dt("插件平台"), dd(`${state.platformFiles.length} 个`),
        dt("运行中数据源"), dd(`${state.sources.length} 个`),
        dt("进程里的模型"), dd(runtime.loaded ? `${runtime.total} 个（含插件灌进来的）` : (runtime.note || "未知")),
      ]),
      issues(document.errors, document.warnings),
      document.errors.length ? el("p", { class: "issue error", text: "当前配置文件已有硬错误：先修好再改，否则任何写盘都会被拒绝" }) : null,
    ]));
  }

  // ---------- 插件平台配置 ----------

  function pendingPlatformOps() {
    return Object.values(state.platformOps).reduce((total, ops) => total + ops.length, 0);
  }

  function stagePlatform(name, op) {
    state.platformOps[name] = [...(state.platformOps[name] || []), op];
    // 只更新按钮状态，不重绘表单：刚点完「加入改动」的控件与展开状态都应该留在原处
    state.platformUpdaters[name]?.();
  }

  function platformFilePanel(file, fields) {
    const status = el("span", { class: "muted", text: "已同步" });
    const undo = iconButton("undo", "撤销本平台的待保存改动", "ghost");
    const save = iconButton("save", "保存平台", "primary");

    const update = () => {
      const count = (state.platformOps[file.name] || []).length;
      status.textContent = count ? `${count} 处待保存` : "已同步";
      status.className = count ? "chip" : "muted";
      undo.disabled = !count;
      save.disabled = !count;
    };
    state.platformUpdaters[file.name] = update;
    update();

    undo.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      state.platformOps[file.name] = [];
      update();
    });
    save.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      savePlatform(file);
    });

    return platformPanel(file.view, fields, (op) => stagePlatform(file.name, op), [status, undo, save], state.runtime, {
      title: `插件平台：${file.name}`,
      showPlugin: false,
      meta: `${file.code} · ${(file.view.models || []).length} 个模型`,
    });
  }

  async function savePlatform(file) {
    const ops = state.platformOps[file.name] || [];
    if (!ops.length) return;
    try {
      const result = await ctx.api.post(
        `/admin/sources/platforms/${encodeURIComponent(file.name)}/config/apply`,
        { ops, version: file.version, note: "管理台编辑平台配置", reload: true },
      );
      if (!result.valid) {
        const reasons = (result.errors || []).map((item) => item.message).filter(Boolean).join("；");
        ctx.notice(`平台 ${file.name} 校验未通过：${reasons || "请检查配置"}`, "bad");
        return;
      }
      state.platformOps[file.name] = [];
      await refresh();
      const effect = result.pending
        ? "已保存，等待当前连接结束后热更新"
        : (result.reloaded ? "已保存并热更新" : "已保存");
      ctx.notice(`${file.name}：${effect}`, "ok");
    } catch (error) {
      if (error.status === 409) {
        state.platformOps[file.name] = [];
        await refresh();
        ctx.notice(`平台 ${file.name} 已被别处修改，页面已刷新`, "bad");
        return;
      }
      ctx.guard(error);
    }
  }

  // ---------- 透传路由文件（一条路由一个 yaml） ----------

  function pendingPassthroughOps() {
    return Object.values(state.passthroughOps).reduce((total, ops) => total + ops.length, 0);
  }

  function stagePassthrough(name, op) {
    state.passthroughOps[name] = [...(state.passthroughOps[name] || []), op];
    state.passthroughUpdaters[name]?.();
  }

  function passthroughFileCard(file, fields) {
    const status = el("span", { class: "muted", text: "已同步" });
    const undo = iconButton("undo", "撤销本路由的待保存改动", "ghost");
    const save = iconButton("save", "保存透传路由", "primary");
    const remove = button("删除", "ghost");

    const update = () => {
      const count = (state.passthroughOps[file.name] || []).length;
      status.textContent = count ? `${count} 处待保存` : "已同步";
      status.className = count ? "chip" : "muted";
      undo.disabled = !count;
      save.disabled = !count;
    };
    state.passthroughUpdaters[file.name] = update;
    update();

    undo.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      state.passthroughOps[file.name] = [];
      update();
    });
    save.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      savePassthrough(file);
    });
    remove.addEventListener("click", (event) => {
      event.preventDefault();
      event.stopPropagation();
      deletePassthrough(file);
    });

    return passthroughFilePanel(
      file.view,
      fields,
      (op) => stagePassthrough(file.name, op),
      [status, undo, save, remove],
    );
  }

  async function savePassthrough(file) {
    const ops = state.passthroughOps[file.name] || [];
    if (!ops.length) return;
    try {
      const result = await ctx.api.post(
        `/admin/passthrough/${encodeURIComponent(file.name)}/config/apply`,
        { ops, version: file.version, note: "管理台编辑透传路由", reload: true },
      );
      if (!result.valid) {
        const reasons = (result.errors || []).map((item) => item.message).filter(Boolean).join("；");
        ctx.notice(`透传 ${file.name} 校验未通过：${reasons || "请检查配置"}`, "bad");
        return;
      }
      state.passthroughOps[file.name] = [];
      await refresh();
      const reload = result.reload || {};
      const effect = reload.pending ? "已保存，等待当前连接结束后热更新" : "已保存并热更新";
      ctx.notice(`${file.name}：${effect}`, "ok");
    } catch (error) {
      if (error.status === 409) {
        state.passthroughOps[file.name] = [];
        await refresh();
        ctx.notice(`透传 ${file.name} 已被别处修改，页面已刷新`, "bad");
        return;
      }
      ctx.guard(error);
    }
  }

  async function deletePassthrough(file) {
    if (!window.confirm(`确认删除透传路由 ${file.name}？删除前会先备份。`)) return;
    try {
      await ctx.api.del(`/admin/passthrough/${encodeURIComponent(file.name)}`);
      delete state.passthroughOps[file.name];
      await refresh();
      ctx.notice(`透传 ${file.name} 已删除并热更新`, "ok");
    } catch (error) {
      ctx.guard(error);
    }
  }

  async function createPassthrough(name, config) {
    await ctx.api.post("/admin/passthrough", { name, config, reload: true });
    await refresh();
    ctx.notice(`透传 ${name} 已新增并热更新`, "ok");
  }

  function renderPassthroughFiles(fields) {
    const files = state.passthroughFiles || [];
    state.passthroughUpdaters = {};
    passthroughFilesBox.replaceChildren(
      el("p", { class: "muted", text: "透传路由从 data/passthrough/*.yaml 自动发现，一条路由一个文件；每个路由的改动独立保存。" }),
      ...(files.length
        ? files.map((file) => passthroughFileCard(file, fields))
        : [panel("透传路由（0）", [empty("data/passthrough/ 下还没有路由文件：在下面新增一条即可。")])]),
      passthroughFileCreatePanel(createPassthrough),
    );
  }

  function renderPlatforms() {
    const keep = openTitles(root);
    const fields = editables();
    const files = state.platformFiles || [];
    state.platformUpdaters = {};
    pluginPlatformsBox.replaceChildren(
      el("p", { class: "muted", text: "插件平台从 data/plugins/*/platform.yaml 自动发现，不需要注册；每个平台的改动单独保存。" }),
      ...(files.length
        ? files.map((file) => platformFilePanel(file, fields))
        : [panel("插件平台配置（0）", [empty("插件目录里还没有 platform.yaml：把平台配置放进去就会自动出现。")])]),
    );

    // 兼容以前直接写在 models.yaml 里的平台；新平台应放进插件目录
    if (state.document.platforms.length) {
      platformsBox.hidden = false;
      platformsBox.replaceChildren(
        panel("models.yaml 内联平台（旧写法）", [
          el("p", { class: "muted", text: "这些平台仍写在 models.yaml 里；插件目录里的平台配置在上一节，新增平台建议直接用插件目录。" }),
        ]),
        ...state.document.platforms.map((platform) => platformPanel(
          platform, fields, stage, [removePlatformButton(platform, stage)], state.runtime,
        )),
      );
    } else {
      platformsBox.hidden = true;
      platformsBox.replaceChildren();
    }
    restoreTitles(root, keep);
  }

  function renderForm() {
    const fields = editables();
    renderPlatforms();
    renderPassthroughFiles(fields);

    root.querySelector("#config-tail").replaceChildren(
      ...fieldDictionary(fields.docs, state.schema.sections),
      aliasPanel(state.document, stage, state.runtime),
      agentPanel(state.document.agent || {}, fields, stage),
      runtimePanel(state.document.runtime || {}, fields, stage),
      auditPanel(state.document.audit, fields, stage),
      passthroughPanel(state.document.passthrough || [], fields, stage),
      el("p", { class: "muted", text: `支持的补丁操作：${state.document.editable.ops.join(" / ")}` }),
      el("p", { class: "muted", text: "注释保留规则：只改取值不会动注释；删除条目或整列表覆盖会丢掉附着在那些行上的注释（预演结果里会逐条列出）。" }),
    );
  }

  // ---------- 待提交清单 ----------

  function renderStaged() {
    if (!state.ops.length) {
      stagedBox.replaceChildren(empty("还没有 models.yaml 改动：在别名/审计/透传表单里改字段后点「加入改动」；插件平台的改动在各自区块里直接保存。"));
      return;
    }
    stagedBox.replaceChildren(stagedGrid(state.ops, undoAt));
  }

  // ---------- 实时差异（只读预演，不写盘） ----------

  /** 改动一进清单就自动预演：差异按新增/修改/删除着色，不必先点按钮 */
  function scheduleLivePlan() {
    if (liveTimer) clearTimeout(liveTimer);
    liveTimer = setTimeout(() => {
      liveTimer = null;
      runPlan({ live: true });
    }, LIVE_PLAN_DELAY_MS);
  }

  function showPlan(plan) {
    state.plan = plan;
    state.planFor = plan ? opsSignature() : "";
    if (!plan) {
      planBox.replaceChildren();
      return;
    }
    planBox.replaceChildren(panel("实时差异（预演出来的，没有写盘）", renderPlanBody(plan)));
  }

  const opsSignature = () => JSON.stringify(state.ops);

  // ---------- 预演与写盘 ----------

  async function runPlan(options = {}) {
    if (!state.ops.length) {
      showPlan(null);
      if (!options.live) ctx.notice("没有改动可预演", "warn");
      return false;
    }
    planButton.disabled = true;
    try {
      const plan = await ctx.api.post("/admin/config/plan", { ops: state.ops, version: state.document.version });
      showPlan(plan);
      if (!options.live) {
        ctx.notice(plan.valid ? `预演通过：${plan.changes.length} 处变更` : `预演失败：${plan.errors.length} 处问题`, plan.valid ? "ok" : "bad");
      }
      return plan.valid;
    } catch (error) {
      handleConflict(error);
      return false;
    } finally {
      planButton.disabled = false;
    }
  }

  async function runApply() {
    if (!state.ops.length) return ctx.notice("没有改动可写盘", "warn");
    // 预演的必须是「即将写盘的那批改动」：清单在预演之后又变过时，先补一次预演
    if (!state.plan || !state.plan.valid || state.planFor !== opsSignature()) {
      const passed = await runPlan();
      if (!passed) return ctx.notice("预演没有通过：先按差异里的错误改好，再写盘", "bad");
    }
    applyButton.disabled = true;
    try {
      const applied = await ctx.api.post("/admin/config/apply", {
        ops: state.ops,
        version: state.document.version,
        note: noteInput.value.trim(),
        reload: true,
      });
      planBox.replaceChildren(panel("写盘结果", [
        el("dl", { class: "kv" }, [
          dt("备份"), dd(applied.backup),
          dt("新版本"), dd((applied.version_after || "").slice(0, 12)),
          dt("进程内重载"), dd(applied.pending ? "已排队，等待连接结束" : (applied.reloaded ? "已重载" : "未重载")),
        ]),
        diffLegend(),
        ...diffSections(applied),
        issues(applied.errors, applied.warnings),
        applied.needs_restart
          ? el("p", { class: "issue warning", text: "这些改动需要你自行重启服务才会完全生效（通常是 audit 段）。" })
          : el("p", { class: "issue", text: applied.message || "改动已生效。" }),
      ]));
      state.ops = [];
      await refresh();
      ctx.notice(`已写盘（旧内容备份在 ${applied.backup}）`, "ok");
    } catch (error) {
      handleConflict(error);
    } finally {
      applyButton.disabled = false;
    }
  }

  function handleConflict(error) {
    if (error.status === 409) {
      const actual = (error.detail && error.detail.actual) || "";
      ctx.notice(`配置在你编辑期间被别人改过（当前版本 ${actual.slice(0, 12)}）：已刷新页面，请重新提交改动`, "bad");
      state.ops = [];
      refresh();
      return;
    }
    ctx.guard(error);
    if (error.issues && error.issues.length) {
      planBox.replaceChildren(panel("校验未通过", [issues(error.issues, [])]));
    }
  }

  await refresh();
}

// ---------- 呈现细节 ----------

function renderPlanBody(plan) {
  return [
    el("dl", { class: "kv" }, [
      dt("变更数"), dd(plan.changes.length),
      dt("需要重启"), dd(plan.needs_restart ? "是" : "否"),
      dt("校验"), dd(plan.valid ? "通过" : "不通过"),
    ]),
    diffLegend(),
    ...diffSections(plan),
    issues(plan.errors, plan.warnings),
  ];
}

function dt(text) { return el("dt", { class: "muted", text }); }
function dd(value) { return el("dd", { text: value === null || value === undefined ? "-" : String(value) }); }
