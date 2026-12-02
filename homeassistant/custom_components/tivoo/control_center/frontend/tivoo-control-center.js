/** HA-owned connection, bounded history and explicit service submissions. */
const PAGE_SIZE = 50;
const STATUS_INTERVAL = 15000;
const WORKFLOW_DRAFT_INTERVAL = 800;
const escapeHTML = (value) => String(value ?? "").replace(/[&<>"']/g, (c) => ({
  "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;",
})[c]);
const LABELS = {
  ready: "正常", degraded: "能力不完整", offline: "离线", unknown: "未知",
  success: "成功", failed: "失败", cancelled: "已取消", interrupted: "已中断",
  partial: "部分完成", local: "本地", qwen: "Qwen", unresolved: "未确定",
  sherpa: "Sherpa", ha: "HA", s3: "S3", user: "你", assistant: "回复", tool: "工具", error: "异常",
  speech_capture_ms: "语音采集", stt_finalize_ms: "语音识别收尾", local_route_ms: "HA 本地识别 / 执行",
  response_prepare_ms: "响应准备 / 首音频等待", qwen_prepare_ms: "Qwen 准备至实际播放", playback_ms: "实际播放",
  qwen_first_output_ms: "Qwen 首响应", qwen_first_audio_ms: "Qwen 首音频",
  qwen_playback_playing_ms: "Qwen 播放开始", qwen_playback_completed_ms: "Qwen 播放完成",
  qwen_tool_span_ms: "Qwen 工具跨度", tool_span_ms: "工具跨度", tool_count: "工具次数",
};
const label = (value) => LABELS[value] ?? value ?? "—";
const duration = (value) => value == null ? "—" : value < 1000 ? `${value} ms` : `${(value / 1000).toFixed(2)} s`;
const timestamp = (value, timeZone) => {
  if (!value) return "—";
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? "—" : date.toLocaleString("zh-CN", { timeZone, hour12: false });
};
const badge = (status) => `<span class="badge ${["ready", "success", "offline", "failed"].includes(status) ? status : "other"}">${escapeHTML(label(status))}</span>`;

class TivooControlCenter extends HTMLElement {
  constructor() {
    super();
    this.attachShadow({ mode: "open" });
    this._view = "status";
    this._filters = { kind: "conversation", source: "", route: "", result: "", time: "hour", search: "", level: "", turn_id: "" };
    this._rows = [];
    this._cursors = [undefined];
    this._page = 0;
    this._details = new Map();
    this._statusAt = -Infinity;
    this._logRequest = 0;
    this._workflows = [];
    this._workflowDetail = null;
    this._workflowDraft = null;
    this._workflowError = "";
    this._workflowFeedback = "";
    this._workflowLoading = false;
    this._workflowBusy = false;
    this._workflowPollToken = 0;
    this._visibility = () => this._syncPolling();
    this.shadowRoot.addEventListener("click", (event) => this._click(event));
    this.shadowRoot.addEventListener("submit", (event) => this._submit(event));
    this.shadowRoot.addEventListener("change", (event) => this._change(event));
    this.shadowRoot.addEventListener("toggle", (event) => this._expand(event), true);
  }

  set hass(value) {
    const changed = this._hass?.connection !== value?.connection;
    this._hass = value;
    if (changed) {
      this._statusAt = -Infinity;
      this._syncPolling();
      if (this._view === "logs" && this.isConnected && !document.hidden) this._loadLogs();
      if (this._view === "workflows" && this.isConnected) this._loadWorkflows();
    }
    if (!this.shadowRoot.childNodes.length) this._render();
  }

  set panel(value) { this._panel = value; }

  connectedCallback() {
    document.addEventListener("visibilitychange", this._visibility);
    this._render();
    this._syncPolling();
    if (this._view === "logs") this._loadLogs();
    if (this._view === "workflows") this._loadWorkflows();
  }

  disconnectedCallback() {
    document.removeEventListener("visibilitychange", this._visibility);
    clearTimeout(this._timer);
    this._logRequest += 1;
    this._workflowPollToken += 1;
    this._logsLoading = false;
  }

  _activeStatus() {
    return this.isConnected && !document.hidden && this._view === "status" && !!this._hass;
  }

  _syncPolling() {
    clearTimeout(this._timer);
    if (!this._activeStatus() || this._statusLoading) return;
    const wait = STATUS_INTERVAL - (Date.now() - this._statusAt);
    if (wait <= 0) this._loadStatus();
    else this._timer = setTimeout(() => this._loadStatus(), wait);
  }

  async _loadStatus() {
    if (!this._activeStatus() || this._statusLoading) return;
    this._statusLoading = true;
    this._statusAt = Date.now();
    this._renderStatus();
    try {
      this._status = await this._hass.callWS({ type: "tivoo/control_center/status" });
      this._statusError = "";
    } catch (error) {
      this._statusError = `状态读取失败：${error.message || error.code || "连接不可用"}`;
    } finally {
      this._statusLoading = false;
      this._renderStatus();
      this._syncPolling();
    }
  }

  // Use HA's configured timezone for calendar-day filters (including DST).
  _since() {
    const now = new Date();
    if (this._filters.time === "hour") return new Date(now.getTime() - 3600000).toISOString();
    const timeZone = this._hass?.config?.time_zone || "UTC";
    const parts = (date) => Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
      timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", second: "2-digit", hourCycle: "h23",
    }).formatToParts(date).filter((part) => part.type !== "literal").map((part) => [part.type, Number(part.value)]));
    const local = parts(now);
    const target = Date.UTC(local.year, local.month - 1, local.day - (this._filters.time === "week" ? 6 : 0));
    let candidate = target;
    for (let i = 0; i < 4; i += 1) {
      const p = parts(new Date(candidate));
      const wall = Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second);
      const correction = target - wall;
      candidate += correction;
      if (!correction) break;
    }
    return new Date(candidate).toISOString();
  }

  async _loadLogs() {
    if (!this._hass || !this.isConnected || document.hidden || this._view !== "logs") return;
    const request = ++this._logRequest;
    this._logsLoading = true;
    this._logsError = "";
    this._renderLogs();
    const technical = this._filters.kind === "technical";
    const query = { type: technical ? "tivoo/control_center/technical_logs" : "tivoo/control_center/turns", limit: technical ? 500 : PAGE_SIZE };
    const fields = technical ? ["source", "level", "turn_id", "search"] : ["kind", "source", "route", "result", "search"];
    for (const field of fields) if (this._filters[field]) query[field] = this._filters[field];
    query["since"] = this._since();
    if (!technical && this._cursors[this._page]) query["before"] = this._cursors[this._page];
    try {
      const rows = await this._hass.callWS(query);
      if (request !== this._logRequest) return;
      this._rows = rows;
      this._details.clear();
    } catch (error) {
      if (request !== this._logRequest) return;
      this._rows = [];
      this._logsError = `日志读取失败：${error.message || error.code || "连接不可用"}`;
    } finally {
      if (request === this._logRequest) {
        this._logsLoading = false;
        this._renderLogs();
      }
    }
  }

  _navigate(view) {
    if (this._view === view) return;
    this._view = view;
    this._logRequest += 1;
    this._logsLoading = false;
    this._render();
    this._syncPolling();
    if (view === "logs") this._loadLogs();
    if (view === "workflows") this._loadWorkflows();
  }

  _click(event) {
    const button = event.target.closest("button");
    if (!button || button.disabled) return;
    if (button.dataset.view) this._navigate(button.dataset.view);
    if (button.dataset.action === "refresh-status") this._syncPolling();
    if (button.dataset.action === "refresh-logs") this._loadLogs();
    if (button.dataset.page) {
      const technical = this._filters.kind === "technical";
      if (button.dataset.page === "next") {
        if (!technical) this._cursors[this._page + 1] = this._rows.at(-1)?.turn_id;
        this._page += 1;
      } else this._page = Math.max(0, this._page - 1);
      if (technical) this._renderLogs();
      else this._loadLogs();
    }
    const workflowAction = button.dataset.workflowAction;
    const entityId = button.dataset.entity;
    if (workflowAction === "refresh") this._loadWorkflows();
    if (workflowAction === "detail" && entityId) this._loadWorkflowDetail(entityId);
    if (workflowAction === "back") {
      this._workflowDetail = null;
      this._renderWorkflows();
    }
    if (["enable", "disable", "run", "delete"].includes(workflowAction) && entityId) {
      this._manageWorkflow(workflowAction, entityId);
    }
    if (workflowAction === "select") this._selectWorkflowDraft(button.dataset.presentation);
    if (workflowAction === "confirm") this._confirmWorkflowDraft();
    if (workflowAction === "cancel-draft") this._cancelWorkflowDraft();
  }

  _change(event) {
    if (event.target.name === "kind") {
      const form = event.target.form;
      this._filters = { ...this._filters, ...Object.fromEntries(new FormData(form)), source: "", route: "", result: "", level: "", turn_id: "" };
      this._page = 0;
      this._cursors = [undefined];
      this._renderFilters();
      this._loadLogs();
    }
  }

  async _submit(event) {
    event.preventDefault();
    const form = event.target;
    if (form.id === "filters") {
      this._filters = { ...this._filters, ...Object.fromEntries(new FormData(form)) };
      this._page = 0;
      this._cursors = [undefined];
      this._loadLogs();
      return;
    }
    if (form.dataset.workflowPlan) {
      const data = Object.fromEntries(new FormData(form));
      await this._startWorkflowPlan(data.text, form.dataset.entity || null);
      return;
    }
    const service = form.dataset.service;
    if (!service || !this._hass || this._serviceBusy) return;
    const data = Object.fromEntries(new FormData(form));
    if (service === "set_volume") data.volume = Number(data.volume);
    if (service === "set_brightness") data.value = Number(data.value);
    if (service === "set_screen_power") data.value = data.value === "true";
    if (service === "set_expression" && data.duration !== undefined) data.duration = Number(data.duration);
    this._serviceBusy = true;
    this.shadowRoot.querySelectorAll("form[data-service] button").forEach((button) => { button.disabled = true; });
    this._setServiceFeedback("正在发送…");
    try {
      await this._hass.callService("tivoo", service, data);
      this._setServiceFeedback("服务调用已完成");
    } catch (error) {
      this._setServiceFeedback(`控制失败：${error.message || error.code || "连接不可用"}`);
    } finally {
      this._serviceBusy = false;
      this.shadowRoot.querySelectorAll("form[data-service] button").forEach((button) => { button.disabled = false; });
    }
  }

  async _loadWorkflows() {
    if (!this._hass || !this.isConnected || this._workflowLoading) return;
    this._workflowLoading = true;
    this._renderWorkflows();
    try {
      const rows = await this._hass.callWS({ type: "tivoo/workflows/list" });
      this._workflows = Array.isArray(rows) ? rows : [];
      this._workflowError = "";
    } catch (error) {
      this._workflowError = `工作流管理暂不可用：${error.message || error.code || "连接不可用"}`;
    } finally {
      this._workflowLoading = false;
      this._renderWorkflows();
    }
  }

  async _loadWorkflowDetail(entityId) {
    if (!this._hass || !entityId) return;
    this._workflowFeedback = "正在读取工作流详情…";
    this._renderWorkflows();
    try {
      this._workflowDetail = await this._hass.callWS({
        type: "tivoo/workflows/detail",
        entity_id: entityId,
      });
      this._workflowFeedback = "";
    } catch (error) {
      this._workflowFeedback = `详情读取失败：${error.message || error.code || "连接不可用"}`;
    }
    this._renderWorkflows();
  }

  _workflowCard(row) {
    const enabled = row.enabled === true ? "已启用" : row.enabled === false ? "已停用" : "状态未知";
    const validation = row.validation_status === "error" ? "校验异常" : "校验正常";
    const trace = row.recent_trace;
    const traceText = trace
      ? `${trace.state || "状态未知"} · ${this._time(trace.timestamp)}`
      : "HA 当前没有可用 Trace";
    return `<article class="workflow-card">
      <div class="section-heading"><h3>${escapeHTML(row.alias || row.entity_id)}</h3>${badge(row.enabled === true ? "ready" : row.enabled === false ? "offline" : "unknown")}</div>
      <p class="meta">${escapeHTML(enabled)} · ${escapeHTML(validation)}</p>
      <p><strong>触发：</strong>${escapeHTML(row.trigger_summary || "—")}</p>
      <p class="meta">最近执行：${escapeHTML(traceText)}</p>
      <button data-workflow-action="detail" data-entity="${escapeHTML(row.entity_id)}">查看详情</button>
    </article>`;
  }

  async _startWorkflowPlan(text, entityId = null) {
    const value = String(text || "").trim();
    if (!value || !this._hass || this._workflowBusy) return;
    this._workflowBusy = true;
    this._workflowFeedback = entityId ? "正在后台规划修改…" : "正在后台规划新工作流…";
    this._renderWorkflows();
    try {
      const query = entityId
        ? { type: "tivoo/workflows/revise", entity_id: entityId, text: value }
        : { type: "tivoo/workflows/plan", text: value };
      const started = await this._hass.callWS(query);
      this._workflowDraft = started;
      this._workflowFeedback = "后台规划已开始。";
      const token = ++this._workflowPollToken;
      await this._refreshWorkflowDraft(started.draft_id, token);
    } catch (error) {
      this._workflowFeedback = `规划失败：${error.message || error.code || "连接不可用"}`;
    } finally {
      this._workflowBusy = false;
      this._renderWorkflows();
    }
  }

  async _refreshWorkflowDraft(draftId, token = this._workflowPollToken) {
    if (!draftId || token !== this._workflowPollToken || !this._hass) return;
    try {
      const draft = await this._hass.callWS({ type: "tivoo/workflows/draft", draft_id: draftId });
      if (token !== this._workflowPollToken) return;
      this._workflowDraft = draft;
      this._workflowFeedback = draft.status === "validating" ? "正在后台规划…" : "";
      this._renderWorkflows();
      if (["editing", "validating"].includes(draft.status)) {
        setTimeout(() => this._refreshWorkflowDraft(draftId, token), WORKFLOW_DRAFT_INTERVAL);
      }
    } catch (error) {
      if (token !== this._workflowPollToken) return;
      this._workflowFeedback = `草稿读取失败：${error.message || error.code || "连接不可用"}`;
      this._renderWorkflows();
    }
  }

  async _selectWorkflowDraft(presentationId) {
    const selection = this._workflowDraft?.selection;
    if (!selection || !presentationId || !this._hass || this._workflowBusy) return;
    this._workflowBusy = true;
    this._workflowFeedback = "正在根据选择重新规划…";
    this._renderWorkflows();
    try {
      const started = await this._hass.callWS({
        type: "tivoo/workflows/select",
        draft_id: this._workflowDraft.draft_id,
        selection_id: selection.selection_id,
        presentation_id: presentationId,
      });
      this._workflowDraft = started;
      const token = ++this._workflowPollToken;
      await this._refreshWorkflowDraft(started.draft_id, token);
    } catch (error) {
      this._workflowFeedback = `选择失败：${error.message || error.code || "连接不可用"}`;
    } finally {
      this._workflowBusy = false;
      this._renderWorkflows();
    }
  }

  async _confirmWorkflowDraft() {
    const confirmation = this._workflowDraft?.confirmation;
    if (!confirmation || !this._hass || this._workflowBusy) return;
    this._workflowBusy = true;
    this._workflowFeedback = "正在提交并回读 HA…";
    this._renderWorkflows();
    try {
      const result = await this._hass.callWS({
        type: "tivoo/workflows/confirm",
        draft_id: this._workflowDraft.draft_id,
        confirmation_id: confirmation.confirmation_id,
      });
      this._workflowPollToken += 1;
      this._workflowDraft = null;
      this._workflowFeedback = `已保存到 HA${result.commit_ms == null ? "" : ` · 提交 ${duration(result.commit_ms)}`}`;
      await this._loadWorkflows();
      if (this._workflowDetail?.entity_id) {
        await this._loadWorkflowDetail(this._workflowDetail.entity_id);
      }
    } catch (error) {
      if (error.code === "conflict") {
        this._workflowFeedback = "检测到外部修改，已保留当前 HA 版本；请刷新后重新修改。";
        await this._loadWorkflows();
        if (this._workflowDetail?.entity_id) {
          await this._loadWorkflowDetail(this._workflowDetail.entity_id);
        }
      } else {
        this._workflowFeedback = `保存失败：${error.message || error.code || "连接不可用"}`;
      }
    } finally {
      this._workflowBusy = false;
      this._renderWorkflows();
    }
  }

  async _cancelWorkflowDraft() {
    if (!this._workflowDraft?.draft_id || !this._hass || this._workflowBusy) return;
    this._workflowBusy = true;
    try {
      await this._hass.callWS({
        type: "tivoo/workflows/cancel",
        draft_id: this._workflowDraft.draft_id,
      });
      this._workflowPollToken += 1;
      this._workflowDraft = null;
      this._workflowFeedback = "已取消工作流草稿。";
    } catch (error) {
      this._workflowFeedback = `取消失败：${error.message || error.code || "连接不可用"}`;
    } finally {
      this._workflowBusy = false;
      this._renderWorkflows();
    }
  }

  async _manageWorkflow(action, entityId) {
    if (!this._hass || this._workflowBusy) return;
    const row = this._workflows.find((item) => item.entity_id === entityId);
    const detail = this._workflowDetail?.entity_id === entityId ? this._workflowDetail : null;
    const query = { type: `tivoo/workflows/${action}`, entity_id: entityId };
    if (action === "delete") {
      const configHash = detail?.config_hash || row?.config_hash;
      if (!configHash) {
        this._workflowFeedback = "删除前需要重新读取当前 HA 配置。";
        this._renderWorkflows();
        return;
      }
      if (!globalThis.confirm?.("确定删除这个 Tivoo 工作流？")) return;
      query.config_hash = configHash;
      query.confirm = true;
    }
    this._workflowBusy = true;
    this._workflowFeedback = "正在提交并回读 HA…";
    this._renderWorkflows();
    try {
      await this._hass.callWS(query);
      this._workflowFeedback = action === "run" ? "已请求 HA 运行。" : "HA 已确认操作结果。";
      if (action === "delete") this._workflowDetail = null;
      await this._loadWorkflows();
      if (this._workflowDetail?.entity_id) {
        await this._loadWorkflowDetail(this._workflowDetail.entity_id);
      }
    } catch (error) {
      this._workflowFeedback = error.code === "conflict"
        ? "检测到外部修改，当前 HA 版本未被覆盖。"
        : `操作失败：${error.message || error.code || "连接不可用"}`;
      if (error.code === "conflict") {
        await this._loadWorkflows();
        if (this._workflowDetail?.entity_id) {
          await this._loadWorkflowDetail(this._workflowDetail.entity_id);
        }
      }
    } finally {
      this._workflowBusy = false;
      this._renderWorkflows();
    }
  }

  _workflowDraftView() {
    const draft = this._workflowDraft;
    if (!draft) return "";
    const planning = ["planning_started", "editing", "validating"].includes(draft.status);
    const warnings = (draft.warnings || []).map((item) => `<li>${escapeHTML(item)}</li>`).join("");
    const choices = (draft.selection?.choices || []).map((item) =>
      `<button data-workflow-action="select" data-presentation="${escapeHTML(item.presentation_id)}">${escapeHTML(item.display_summary?.name || item.display_summary?.alias || item.presentation_id)}</button>`
    ).join("");
    return `<article class="workflow-draft">
      <div class="section-heading"><h3>工作流草稿</h3>${badge(planning ? "unknown" : draft.status)}</div>
      <p>${planning ? "后台规划中…" : escapeHTML(draft.summary || "等待下一步")}</p>
      ${draft.planner_ms == null ? "" : `<p class="meta">Planner ${escapeHTML(duration(draft.planner_ms))}</p>`}
      ${warnings ? `<ul>${warnings}</ul>` : ""}
      ${choices ? `<div class="workflow-actions">${choices}</div>` : ""}
      ${draft.confirmation ? '<button data-workflow-action="confirm">确认保存到 HA</button>' : ""}
      <button data-workflow-action="cancel-draft">取消草稿</button>
    </article>`;
  }

  _workflowDetailView() {
    const detail = this._workflowDetail;
    if (!detail) return "";
    const config = detail.config || {};
    const traces = (detail.traces || []).map((trace) =>
      `<li>${escapeHTML(this._time(trace.timestamp))} · ${escapeHTML(trace.state || "状态未知")}</li>`
    ).join("");
    const entity = escapeHTML(detail.entity_id);
    return `<div>
      <button data-workflow-action="back">返回列表</button>
      <article>
        <div class="section-heading"><h2>${escapeHTML(config.alias || detail.entity_id)}</h2>${badge(detail.enabled === true ? "ready" : detail.enabled === false ? "offline" : "unknown")}</div>
        <p class="meta">Config hash：${escapeHTML(detail.config_hash || "—")}</p>
        <h3>触发 / 条件 / 动作</h3>
        <pre>${escapeHTML(JSON.stringify({ triggers: config.triggers || config.trigger || [], conditions: config.conditions || config.condition || [], actions: config.actions || config.action || [] }, null, 2))}</pre>
        <h3>References</h3><pre>${escapeHTML(JSON.stringify(detail.references || [], null, 2))}</pre>
        <h3>最近 HA Traces</h3><ul class="events">${traces || "<li>HA 当前没有可用 Trace</li>"}</ul>
        <form data-workflow-plan="revise" data-entity="${entity}">
          <label>用自然语言修改<input name="text" maxlength="1000" required placeholder="例如：改成每天早上七点"></label>
          <button type="submit" ${this._workflowBusy ? "disabled" : ""}>规划修改</button>
        </form>
        <div class="workflow-actions">
          <button data-workflow-action="${detail.enabled === false ? "enable" : "disable"}" data-entity="${entity}">${detail.enabled === false ? "启用" : "停用"}</button>
          <button data-workflow-action="run" data-entity="${entity}">运行</button>
          <button data-workflow-action="delete" data-entity="${entity}">删除</button>
        </div>
        <details><summary>HA 原生配置</summary><pre>${escapeHTML(JSON.stringify(config, null, 2))}</pre></details>
      </article>
    </div>`;
  }

  _renderWorkflows() {
    const area = this.shadowRoot.querySelector("#workflow-content");
    if (!area) return;
    const rows = this._workflows.map((row) => this._workflowCard(row)).join("");
    area.innerHTML = `<div class="section-heading"><h2>工作流</h2><button data-workflow-action="refresh" ${this._workflowLoading ? "disabled" : ""}>刷新</button></div>
      <p class="meta">仅管理带 Tivoo ownership Label 的 Home Assistant Automation；页面不维护第二份工作流状态。</p>
      ${this._workflowError ? `<p role="alert">${escapeHTML(this._workflowError)}</p>` : ""}
      <p role="status" aria-live="polite">${escapeHTML(this._workflowFeedback)}</p>
      ${this._workflowDraftView()}
      ${this._workflowDetail ? this._workflowDetailView() : `
        <form data-workflow-plan="create">
          <label>新建工作流<input name="text" maxlength="1000" required placeholder="例如：每天早上七点打开书房灯"></label>
          <button type="submit" ${this._workflowBusy ? "disabled" : ""}>开始规划</button>
        </form>
        ${this._workflowLoading ? '<p role="status">正在读取 HA 工作流…</p>' : ""}
        ${rows || (!this._workflowLoading && !this._workflowError ? '<p class="muted">当前没有 Tivoo 工作流</p>' : "")}
      `}`;
  }

  _setServiceFeedback(message) {
    this._serviceFeedback = message;
    const feedback = this.shadowRoot.querySelector("#service-feedback");
    if (feedback) feedback.textContent = message;
  }

  async _expand(event) {
    const item = event.target;
    if (!item.matches("details[data-turn]") || !item.open) return;
    const id = item.dataset.turn;
    const body = item.querySelector(".turn-detail");
    const request = this._logRequest;
    body.textContent = "正在读取详情…";
    try {
      let turn = this._details.get(id);
      if (!turn) {
        turn = await this._hass.callWS({ type: "tivoo/control_center/turn", turn_id: id });
        if (request !== this._logRequest || !this.isConnected) return;
        this._details.set(id, turn);
      }
      body.innerHTML = this._turnDetail(turn);
    } catch (error) {
      body.textContent = `详情读取失败：${error.message || error.code || "记录已过期"}`;
    }
  }

  _time(value) { return timestamp(value, this._hass?.config?.time_zone); }

  _turnSummary(turn) {
    if (!turn) return '<p class="muted">暂无记录</p>';
    return `<p class="meta">${escapeHTML(this._time(turn.started_at))} · ${escapeHTML(label(turn.route))} · ${escapeHTML(duration(turn.total_ms))}</p>
      <p>${escapeHTML(turn.user_text || "（无有效文本）")}</p>${badge(turn.status)}`;
  }

  _guardDetail(milestones) {
    const guard = milestones?.guard;
    const endpointSource = milestones?.endpoint_source;
    if ((!guard || typeof guard !== "object") && !endpointSource) return "";

    const rows = [];
    const row = (name, value) => {
      if (value == null || value === "") return;
      rows.push(`<div class="timing"><span>${escapeHTML(name)}</span><strong>${escapeHTML(value)}</strong></div>`);
    };
    const endpointLabels = {
      device: "设备结束", server_target: "Guard 主动结束", timeout: "超时", cancel: "取消",
    };
    const anchor = guard?.anchor && typeof guard.anchor === "object" ? guard.anchor : {};
    const backend = guard?.backend && typeof guard.backend === "object" ? guard.backend : {};

    row("结束方式", endpointLabels[endpointSource] || endpointSource);
    if (guard?.first_target_ms != null) row("确认目标", duration(guard.first_target_ms));
    if (guard?.target_ended_ms != null) row("完成封口", duration(guard.target_ended_ms));
    if (
      guard?.target_grace_ms != null
      && guard?.target_ended_ms != null
      && guard.target_ended_ms >= guard.target_grace_ms
    ) {
      row("尾音确认", duration(guard.target_ended_ms - guard.target_grace_ms));
    }

    const decisions = backend.decisions && typeof backend.decisions === "object" ? backend.decisions : {};
    const decisionParts = [];
    for (const [key, name] of [["target", "目标"], ["non_target", "非目标"], ["uncertain", "不确定"]]) {
      if (Number.isInteger(decisions[key]) && decisions[key] > 0) decisionParts.push(`${name} ${decisions[key]}`);
    }
    row("窗口判断", decisionParts.join(" · "));

    const score = backend.score;
    if (score && typeof score === "object" && Number.isFinite(score.max)) {
      row("最高相似度", Number(score.max).toFixed(2));
    }
    const inference = backend.inference_ms;
    if (inference && typeof inference === "object" && Number.isFinite(inference.p95)) {
      row("推理 P95", duration(inference.p95));
    }

    if (guard?.fallback_reason) row("Guard 回退", guard.fallback_reason);
    if (anchor.status === "failed") row("Guard 异常", anchor.reason || "Anchor 建立失败");

    return `<h3>目标说话者 Guard</h3>${rows.join("")}`;
  }

  _turnDetail(turn) {
    const events = (turn.events || []).map((entry) => {
      const at = turn.started_at && entry.offset_ms != null ? new Date(new Date(turn.started_at).getTime() + entry.offset_ms).toISOString() : null;
      return `<li><span class="meta">${escapeHTML(this._time(at))} · ${escapeHTML(label(entry.kind === "tool" ? "tool" : entry.source))}</span><p>${escapeHTML(entry.text)} ${entry.result ? badge(entry.result) : ""}</p></li>`;
    }).join("");
    const timings = (entries) => entries.map(([key, value]) => `<div class="timing"><span>${escapeHTML(label(key))}</span><strong>${escapeHTML(key.endsWith("_ms") ? duration(value) : value)}</strong></div>`).join("");
    const tools = (turn.tools || []).map((tool) => `<li>${escapeHTML(tool.display_text)} ${badge(tool.result)}<p class="meta">${escapeHTML(duration(tool.duration_ms))}${tool.result_summary ? ` · ${escapeHTML(tool.result_summary)}` : ""}</p></li>`).join("");
    return `<ol class="events">${events || "<li>暂无流水</li>"}</ol>
      <h3>主时间线</h3><p class="meta">可加和分段 · 总耗时 ${escapeHTML(duration(turn.total_ms))}</p>
      ${turn.milestones?.breakdown_partial ? '<p class="notice">分段不完整，缺失耗时保留为未知。</p>' : ""}
      ${timings(Object.entries(turn.segments || {})) || '<p class="muted">暂无分段</p>'}
      <h3>辅助里程碑 / 工具</h3><p class="meta">内部区间可能重叠，不与主时间线相加。</p>
      ${timings(Object.entries(turn.milestones || {}).filter(([key]) => !["breakdown_partial", "guard", "endpoint_source"].includes(key)))}
      ${this._guardDetail(turn.milestones)}
      <ul class="events">${tools || "<li>本轮无工具调用</li>"}</ul>
      <details><summary>技术详情</summary><pre>${escapeHTML(JSON.stringify({ turn_id: turn.turn_id, session_id: turn.session_id, parent_turn_id: turn.parent_turn_id, tools: turn.tools, failure: turn.failure }, null, 2))}</pre></details>`;
  }

  _renderStatus() {
    const area = this.shadowRoot.querySelector("#status-content");
    if (!area) return;
    const health = this._status?.health || {};
    const names = { s3: "ESP32-S3", spp: "Tivoo / SPP", sherpa: "Sherpa STT", qwen: "Qwen Gateway", mcp: "Qwen→HA MCP", ha: "HA Tivoo" };
    area.innerHTML = `<div class="section-heading"><h2>项目状态</h2><button data-action="refresh-status" ${this._statusLoading ? "disabled" : ""}>刷新</button></div>
      <p class="meta">仅本页可见时每 15 秒刷新；刷新按钮沿用相同间隔。${this._statusLoading ? "读取中…" : ""}</p>
      ${this._statusError ? `<p role="alert">${escapeHTML(this._statusError)}${this._status ? "（保留上次结果）" : ""}</p>` : ""}
      <div class="health-grid">${Object.entries(names).map(([key, name]) => {
        const item = health[key];
        return `<article><div class="section-heading"><h3>${name}</h3>${badge(item?.status || "unknown")}</div>
          <p class="meta">检查时间 ${escapeHTML(this._time(item?.checked_at))}</p>
          ${item ? `<details><summary>能力详情</summary><p>${escapeHTML(item.summary)}</p><pre>${escapeHTML(JSON.stringify(item.details, null, 2))}</pre></details>` : ""}</article>`;
      }).join("")}</div>
      <article><h3>最近一轮</h3>${this._turnSummary(this._status?.recent_turn)}</article>
      <article><h3>最近异常</h3>${this._turnSummary(this._status?.recent_error)}${this._status?.recent_error?.failure ? `<p>${escapeHTML(this._status.recent_error.failure.summary || this._status.recent_error.failure.message || this._status.recent_error.failure.reason || "")}</p>` : ""}</article>`;
  }

  _select(name, title, options) {
    return `<label>${title}<select name="${name}">${options.map(([value, text]) => `<option value="${value}" ${this._filters[name] === value ? "selected" : ""}>${text}</option>`).join("")}</select></label>`;
  }

  _renderFilters() {
    const area = this.shadowRoot.querySelector("#filter-content");
    if (!area) return;
    const technical = this._filters.kind === "technical";
    area.innerHTML = `<form id="filters" class="filters">
      ${this._select("kind", "类型", [["conversation", "对话"], ["", "全部流水"], ["tool", "工具"], ["error", "异常"], ["technical", "技术"]])}
      ${this._select("source", "来源", technical ? [["", "全部"], ["tivoo", "Tivoo"], ["esp32", "S3"], ["sherpa", "Sherpa"], ["qwen", "Qwen"], ["audio", "音频"], ["health", "健康"]] : [["", "全部"], ["local", "本地"], ["qwen", "Qwen"], ["s3", "S3"], ["sherpa", "Sherpa"], ["ha", "HA"]])}
      ${technical ? this._select("level", "级别", [["", "全部"], ["INFO", "INFO"], ["WARNING", "WARNING"], ["ERROR", "ERROR"]]) + `<label>关联轮次<input name="turn_id" value="${escapeHTML(this._filters.turn_id)}" placeholder="可选 turn id"></label>` : this._select("route", "路径", [["", "全部"], ["local", "本地处理"], ["qwen", "Qwen 处理"], ["unresolved", "未确定"]]) + this._select("result", "结果", [["", "全部"], ["success", "成功"], ["failed", "失败"], ["cancelled", "已取消"], ["interrupted", "已中断"]])}
      ${this._select("time", "时间", [["hour", "最近 1 小时"], ["today", "今天"], ["week", "7 天"]])}
      <label>文本搜索<input name="search" type="search" value="${escapeHTML(this._filters.search)}" maxlength="500" placeholder="搜索对话或工具"></label>
      <button type="submit">应用筛选</button></form>`;
  }

  _renderLogs() {
    const area = this.shadowRoot.querySelector("#log-content");
    if (!area) return;
    const technical = this._filters.kind === "technical";
    const rows = technical ? this._rows.slice(this._page * PAGE_SIZE, (this._page + 1) * PAGE_SIZE) : this._rows;
    area.innerHTML = `<div class="section-heading"><h2>${technical ? "技术日志" : "对话流水"}</h2><button data-action="refresh-logs" ${this._logsLoading ? "disabled" : ""}>刷新</button></div>
      ${technical ? '<p class="meta">仅保留最近 500 条项目诊断；每页 50 条。</p>' : ""}
      ${this._logsError ? `<p role="alert">${escapeHTML(this._logsError)}</p>` : ""}
      ${this._logsLoading ? '<p role="status">正在读取…</p>' : rows.map((row) => technical
        ? `<article><p class="meta">${escapeHTML(this._time(row.timestamp))} · ${escapeHTML(row.source)} · ${escapeHTML(row.level)}</p><p>${escapeHTML(row.message)}</p>${row.turn_id ? `<details><summary>技术详情</summary><p>${escapeHTML(row.turn_id)}</p></details>` : ""}</article>`
        : `<details class="turn" data-turn="${escapeHTML(row.turn_id)}"><summary>${this._turnSummary(row)}</summary><div class="turn-detail"></div></details>`).join("") || '<p class="muted">当前筛选下暂无记录</p>'}
      <div class="pagination"><button data-page="previous" ${!this._page || this._logsLoading ? "disabled" : ""}>上一页</button><span>第 ${this._page + 1} 页</span>
      <button data-page="next" ${this._logsLoading || (technical ? (this._page + 1) * PAGE_SIZE >= this._rows.length : rows.length < PAGE_SIZE) ? "disabled" : ""}>下一页</button></div>`;
  }

  _controls() {
    return `<h2>Tivoo 基础控制</h2><p class="meta">调整后点击发送。结果表示 HA 服务调用完成。</p>
      <p id="service-feedback" role="status" aria-live="polite">${escapeHTML(this._serviceFeedback)}</p><div class="control-grid">
      <form data-service="set_volume"><h3>音量</h3><label>音量（0–100%）<input name="volume" type="number" min="0" max="100" step="1" value="30" required></label><button>设置音量</button></form>
      <form data-service="set_audio_source"><h3>音源</h3><label>播放来源<select name="value"><option value="bluetooth">蓝牙</option><option value="linein">AUX / Line-in</option><option value="sdcard">TF 卡（插卡后可用）</option></select></label><p class="meta">原版 Tivoo 仅支持蓝牙、AUX 和 TF 卡；这里只发送切换命令，不表示当前实际音源。</p><button>切换音源</button></form>
      <form data-service="set_brightness"><h3>亮度</h3><label>亮度（0–100%）<input name="value" type="number" min="0" max="100" step="1" value="50" required></label><button>设置亮度</button></form>
      <form data-service="set_screen_power"><h3>屏幕</h3><label>屏幕状态<select name="value"><option value="true">开启</option><option value="false">关闭</option></select></label><button>设置屏幕</button></form>
      <form data-service="set_expression"><h3>心情</h3><input type="hidden" name="duration" value="5"><label>表情<select name="name">${[["happy", "开心"], ["sad", "难过"], ["angry", "生气"], ["love", "喜欢"], ["cool", "酷"], ["cry", "哭泣"], ["laugh", "大笑"], ["sleepy", "困倦"], ["shock", "惊讶"], ["wink", "眨眼"], ["sick", "不适"], ["party", "派对"], ["kiss", "亲吻"], ["oops", "哎呀"]].map(([value, text]) => `<option value="${value}">${text}</option>`).join("")}</select></label><button>设置心情</button></form>
      <form data-service="show_text"><h3>显示文字</h3><label>文字<input name="value" maxlength="500" required placeholder="你好，Tivoo"></label><button>显示文字</button></form>
      <form data-service="start_countdown"><h3>倒计时</h3><label>分:秒<input name="countdown" value="05:00" pattern="[0-9]{2}:[0-5][0-9]" maxlength="5" title="00:00 至 99:59" required></label><button>开始倒计时</button></form>
      <form data-service="stop_countdown"><h3>停止倒计时</h3><button>停止倒计时</button></form></div>`;
  }

  _render() {
    this.shadowRoot.innerHTML = `<style>
      :host { display: block; height: 100%; color: var(--primary-text-color); background: var(--primary-background-color); font-family: var(--paper-font-body1_-_font-family, sans-serif); }
      * { box-sizing: border-box; } .shell { max-width: 960px; margin: auto; padding: 20px 16px 100px; min-width: 0; overflow-wrap: anywhere; }
      h1 { font-size: 23px; margin: 0 0 8px; } h2 { font-size: 19px; } h3 { font-size: 16px; margin: 8px 0 12px; } p { margin: 8px 0; } .meta, .muted { color: var(--secondary-text-color); font-size: 13px; }
      article, .turn, form[data-service], form[data-workflow-plan] { padding: 16px; border: 1px solid var(--divider-color, #ccc); background: var(--card-background-color); border-radius: 12px; margin: 12px 0; min-width: 0; }
      nav { position: fixed; bottom: 0; left: 0; right: 0; z-index: 2; display: flex; padding: 8px 12px max(8px, env(safe-area-inset-bottom)); gap: 8px; background: var(--card-background-color); border-top: 1px solid var(--divider-color, #ccc); }
      nav button { flex: 1; } button { min-height: 44px; padding: 8px 14px; border-radius: 8px; border: 1px solid var(--divider-color, #aaa); background: var(--card-background-color); color: var(--primary-text-color); font: inherit; cursor: pointer; }
      nav button[aria-current="page"], button[type="submit"] { background: var(--primary-color); color: var(--text-primary-color, white); } button:disabled { opacity: .5; cursor: default; }
      button:focus-visible, summary:focus-visible, input:focus-visible, select:focus-visible { outline: 2px solid var(--primary-color); outline-offset: 2px; }
      .section-heading, .timing, .pagination { display: flex; justify-content: space-between; gap: 12px; align-items: center; } .timing { padding: 8px 0; border-bottom: 1px solid var(--divider-color, #ddd); } .timing strong { white-space: nowrap; }
      .health-grid, .control-grid, .filters { display: grid; grid-template-columns: minmax(0, 1fr); gap: 12px; } .health-grid article, .control-grid form { margin: 0; } .health-grid { margin-bottom: 12px; }
      label { display: grid; gap: 6px; min-width: 0; font-size: 14px; } input, select { width: 100%; min-width: 0; min-height: 44px; border: 1px solid var(--divider-color, #aaa); border-radius: 6px; padding: 10px; background: var(--card-background-color); color: var(--primary-text-color); font: inherit; }
      form[data-service] button, form[data-workflow-plan] button { margin-top: 12px; width: 100%; } .workflow-actions { display: flex; flex-wrap: wrap; gap: 8px; margin: 12px 0; } .workflow-actions button { flex: 1 1 110px; } .badge { display: inline-block; border: 1px solid currentColor; border-radius: 20px; padding: 3px 9px; font-size: 12px; } .ready, .success { color: var(--success-color, #16834a); } .offline, .failed { color: var(--error-color, #c43737); } .other { color: var(--secondary-text-color); }
      summary { cursor: pointer; min-height: 44px; } .events { padding-left: 20px; } .events li { margin: 12px 0; } pre { white-space: pre-wrap; overflow-wrap: anywhere; font-size: 12px; } .notice { color: var(--warning-color, #936400); }
      [hidden] { display: none !important; } @media (min-width: 650px) { .health-grid, .control-grid { grid-template-columns: repeat(2, minmax(0, 1fr)); } .filters { grid-template-columns: repeat(3, minmax(0, 1fr)); } nav { position: sticky; top: 0; bottom: auto; border-bottom: 1px solid var(--divider-color, #ccc); } .shell { padding-bottom: 30px; } }
      </style><nav aria-label="主导航">
      <button data-view="status" ${this._view === "status" ? 'aria-current="page"' : ""}>状态</button>
      <button data-view="workflows" ${this._view === "workflows" ? 'aria-current="page"' : ""}>工作流</button>
      <button data-view="logs" ${this._view === "logs" ? 'aria-current="page"' : ""}>日志</button>
      <button data-view="tivoo" ${this._view === "tivoo" ? 'aria-current="page"' : ""}>Tivoo</button></nav>
      <main class="shell"><h1>Tivoo Control Center</h1>
      <section ${this._view !== "status" ? "hidden" : ""} id="status-content" aria-live="polite"></section>
      <section ${this._view !== "workflows" ? "hidden" : ""} id="workflow-content" aria-live="polite"></section>
      <section ${this._view !== "logs" ? "hidden" : ""}><div id="filter-content"></div><div id="log-content" aria-live="polite"></div></section>
      <section ${this._view !== "tivoo" ? "hidden" : ""}>${this._controls()}</section></main>`;
    this._renderStatus();
    this._renderWorkflows();
    this._renderFilters();
    this._renderLogs();
    if (this._serviceBusy) this.shadowRoot.querySelectorAll("form[data-service] button").forEach((button) => { button.disabled = true; });
  }
}

customElements.define("tivoo-control-center", TivooControlCenter);
