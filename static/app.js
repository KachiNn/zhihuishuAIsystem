(() => {
  const $ = (id) => document.getElementById(id);

  let currentConfig = null;
  let ws = null;
  let lastPageDiagnostics = null;

  const STATE_LABELS = {
    IDLE: ["空闲", "pill-idle"],
    RUNNING_COURSE: ["刷课中", "pill-run"],
    RUNNING_QUIZ: ["刷题中", "pill-run"],
    RUNNING_MASTERY: ["批量刷题中", "pill-run"],
    PAUSED: ["已暂停", "pill-warn"],
    WAITING_HUMAN: ["等待人工", "pill-warn"],
    STOPPING: ["停止中", "pill-warn"],
    ERROR: ["异常", "pill-err"],
  };

  const PAGE_KIND_LABELS = {
    none: "未打开",
    login: "登录页",
    overview: "掌握度总览页",
    course: "课程学习页",
    quiz: "在线答题页",
    review: "掌握度/解析页",
    shared_course: "共享课学习页",
    shared_overview: "共享课掌握度分析",
    shared_quiz: "共享课知识点答题页",
    shared_result: "共享课掌握度结果",
    shared_review: "共享课作答解析",
    fusion_course: "融合课学习页",
    fusion_overview: "融合课掌握度总览",
    fusion_quiz: "融合课答题页",
    fusion_result: "融合课掌握度结果",
    fusion_review: "融合课作答解析",
    learning_candidate: "候选学习页（未验证）",
    video_detail: "视频详情页（未验证）",
    other: "其他页面",
  };

  const DIAG_KIND_LABELS = {
    shared_candidate: "共享课候选（未验证）",
    learning_candidate: "学习页候选（未验证）",
    video_detail: "视频详情页（未验证）",
    question_candidate: "题目页候选（未验证）",
    homework_list_candidate: "作业列表候选（未验证）",
    homework_detail_candidate: "作业答题页候选（未验证）",
    mastery_overview_candidate: "掌握度总览候选（未验证）",
    mastery_practice_candidate: "掌握度练习候选（未验证）",
    shared_review: "共享课作答解析页",
    shared_result: "共享课掌握度结果页",
    task_review_candidate: "作答结果候选（未验证）",
    task_ambiguous: "作业和掌握度信号冲突",
    video_candidate: "视频页候选（未验证）",
    home_candidate: "课程主页候选（未验证）",
    unknown: "未识别页面",
  };

  const DIAG_ROUTE_LABELS = {
    shared_review: "共享课解析路径",
    shared_result: "共享课成绩路径",
    study: "学习页路由",
    study_missing_id: "学习页路由（缺课程ID）",
    video_detail: "视频详情路由",
    fusion: "融合课路由",
    learn: "学习路径",
    other: "其他路由",
  };

  const DIAG_SITE_LABELS = {
    "wisdom-mooc.zhihuishu.com": "智慧慕课",
    "studywisdomh5.zhihuishu.com": "共享课学习端",
    "wisdomvid.zhihuishu.com": "视频站",
    "fusioncourseh5.zhihuishu.com": "融合课端",
    "onlineweb.zhihuishu.com": "在线课程端",
    "www.zhihuishu.com": "智慧树主站",
    other_zhihuishu: "其他智慧树子域",
  };

  const DIAG_FEATURE_LABELS = {
    catalog: "课程目录",
    lessons: "课时列表",
    video: "视频元素",
    player: "播放器容器",
    course_id: "课程ID",
    category_tree: "分类树目录",
    chapter_test: "章节测验",
    progress: "进度标记",
    active: "当前课时",
    homework: "作业入口",
    homework_list: "作业列表",
    homework_context: "当前作业标题或提交入口",
    mastery: "掌握度入口",
    mastery_context: "当前掌握度标题或模块",
    mastery_cards: "知识点卡片",
    mastery_progress: "掌握度进度",
    task_rows: "带截止时间或提交状态的任务",
    answer_controls: "作答控件",
    task_submit: "提交控件",
    task_feedback: "答案反馈",
    task_conflict: "任务类型待确认",
    quiz_blocked: "随堂题控件被遮挡或暂不可用",
    tree_group: "目录分组",
    repeated_lessons: "重复课时结构",
    lesson_focus: "目录当前项",
    media_region: "视频控制区域",
    overlay_present: "可见浮层",
    overlay_action: "浮层有可点击控件",
    overlay_blocked: "浮层控件不可点击",
    questions: "题目元素",
    embedded_quiz: "内嵌随堂题（当前可见）",
    quiz_reminder: "随堂题提醒",
    quiz_loading: "正在加载题目",
    quiz_review: "答题结果待返回视频",
    quiz_ambiguous: "多个题面或操作冲突",
    nav: "导航栏",
    chapters: "章节标识",
    exam: "考试/测验",
    next: "下一节按钮",
    loaded: "已加载",
    visible: "当前可见",
  };

  const DIAG_LAYOUT_LABELS = {
    category_tree: "分类树结构",
    chapter: "章节结构",
  };

  const DIAG_UNVERIFIED_FEATURES = [
    ["homework", "作业入口信号"],
    ["homework_list", "作业列表信号"],
    ["mastery", "掌握度入口信号"],
    ["mastery_cards", "知识点卡片信号"],
    ["questions", "题目元素信号"],
    ["exam", "考试/测验信号"],
    ["chapter_test", "章节测验信号"],
    ["category_tree", "分类树目录信号"],
    ["next", "下一节跳转信号"],
    ["progress", "进度标记信号"],
  ];

  function diagLabelList(keys) {
    if (!keys || !keys.length) return "无";
    return keys.map((k) => DIAG_FEATURE_LABELS[k] || k).join("、");
  }

  function collectUnverifiedSignals(item) {
    const out = [];
    const f = item.features || {};
    if (item.kind === "video_detail" || item.route === "video_detail") {
      out.push("视频详情页路由（非完整课程目录）");
    } else if (item.kind && item.kind !== "unknown") {
      out.push(DIAG_KIND_LABELS[item.kind] || item.kind);
    }
    if (item.template === "shared") {
      out.push("共享课模板候选");
    }
    for (const [key, label] of DIAG_UNVERIFIED_FEATURES) {
      if (f[key]) out.push(label);
    }
    return Array.from(new Set(out));
  }

  function renderDiagnosticsError(message) {
    lastPageDiagnostics = null;
    $("btnExportDiagnostics").disabled = true;
    $("diagPanel").classList.remove("hidden");
    $("diagSummary").textContent = `诊断未完成：${message}`;
    $("diagPages").innerHTML = `<div class="empty-tip">${escapeHtml(message)}</div>`;
  }

  function renderPageDiagnostics(report) {
    lastPageDiagnostics = report;
    $("btnExportDiagnostics").disabled = false;
    $("diagPanel").classList.remove("hidden");

    const pages = Array.isArray(report.pages) ? report.pages : [];
    const skipped = report.skipped || 0;
    const failures = report.failures || 0;
    const layoutCount = Object.keys(report.layouts || {}).length;
    $("diagSummary").textContent = pages.length
      ? `共探测 ${pages.length} 个智慧树页面（跳过非智慧树页 ${skipped} 个，失败 ${failures} 项，结构指纹 ${layoutCount} 种）。以下仅反映只读结构探测，候选页型均未验证自动化能力，也不会自动上传。`
      : `未探测到受信任的智慧树页面（跳过 ${skipped} 个，失败 ${failures} 项）。请先在 Edge 中打开智慧树页面后重试；仍可导出本次原始脱敏 JSON。`;

    if (!pages.length) {
      $("diagPages").innerHTML = `<div class="empty-tip">暂无可分析的智慧树标签页。</div>`;
      return;
    }

    $("diagPages").innerHTML = pages.map((page, idx) => {
      const siteText = DIAG_SITE_LABELS[page.site] || page.site || "未知站点";
      const routeText = DIAG_ROUTE_LABELS[page.route] || page.route || "-";
      const kindText = DIAG_KIND_LABELS[page.kind] || page.kind || "未识别";
      const kindPillClass = page.kind === "unknown" ? "pill-muted" : "pill-warn";
      const layoutText = page.catalog_layout ? (DIAG_LAYOUT_LABELS[page.catalog_layout] || page.catalog_layout) : "无";
      const matchedText = diagLabelList(page.matched);
      const names = { catalog: "目录", player: "播放器", sheet: "题卡", assignment: "作业", mastery: "掌握度", overlay: "浮层" };
      const components = (page.components || []).filter(item => item.score >= item.threshold)
        .map(item => names[item.name]).filter(Boolean).join("、");
      const missingList = Array.isArray(page.missing) ? page.missing : [];
      const missingText = missingList.length ? diagLabelList(missingList) : "无";

      const frames = Array.isArray(page.frames) ? page.frames : [];
      const frameCount = typeof page.frame_count === "number" ? page.frame_count : frames.length;
      const frameSummary = frameCount === 0 && frames.length === 0
        ? "无 iframe"
        : `共 ${frameCount} 个子框架（已探测 ${frames.length} 个智慧树框架）`;
      const frameRows = frames.map((frame, fIdx) => {
        const fSite = DIAG_SITE_LABELS[frame.site] || frame.site || "-";
        const fKind = DIAG_KIND_LABELS[frame.kind] || frame.kind || "未识别";
        const fMatched = diagLabelList(frame.matched);
        const fMissing = Array.isArray(frame.missing) && frame.missing.length ? diagLabelList(frame.missing) : "无";
        return `<div class="diag-frame-row">#${fIdx + 1} ${escapeHtml(fSite)} · ${escapeHtml(fKind)} · 已识别：${escapeHtml(fMatched)} · 缺项：${escapeHtml(fMissing)}</div>`;
      }).join("");

      const unverified = collectUnverifiedSignals(page);
      frames.forEach((f) => {
        collectUnverifiedSignals(f).forEach((sig) => {
          if (!unverified.includes(sig)) unverified.push(sig);
        });
      });
      const unverifiedText = unverified.length
        ? unverified.join("、")
        : "仅基础页面信号（所有能力均未验证）";

      return `
        <div class="diag-page-item">
          <div class="diag-page-head">
            <div class="diag-page-title">
              <span>页面 ${idx + 1} · ${escapeHtml(siteText)}</span>
              <span class="hint">${escapeHtml(routeText)}</span>
              <span class="pill ${kindPillClass}">${escapeHtml(kindText)}</span>
            </div>
            <span class="mono">目录：${escapeHtml(layoutText)} · 指纹 ${escapeHtml(page.fingerprint || "-")}</span>
          </div>
          <div class="kv-list">
            <div class="kv"><span>候选组件</span><strong>${escapeHtml(components || "证据不足")}</strong></div>
            <div class="kv"><span>识别与缺项</span><strong>已识别：${escapeHtml(matchedText)} ｜ 缺项：${escapeHtml(missingText)}</strong></div>
            <div class="kv"><span>iframe</span><div><strong>${escapeHtml(frameSummary)}</strong>${frameRows ? `<div class="diag-frames">${frameRows}</div>` : ""}</div></div>
            <div class="kv"><span>未验证能力</span><strong>${escapeHtml(unverifiedText)}</strong></div>
          </div>
        </div>
      `;
    }).join("");
  }

  async function api(path, options = {}) {
    const resp = await fetch(path, {
      headers: { "Content-Type": "application/json" },
      ...options,
    });
    const text = await resp.text();
    let data = {};
    try { data = text ? JSON.parse(text) : {}; } catch { data = { detail: text }; }
    if (!resp.ok) {
      throw new Error(data.detail || `HTTP ${resp.status}`);
    }
    return data;
  }

  function appendLog(entry) {
    const body = $("logBody");
    const div = document.createElement("div");
    div.className = `log-line log-${entry.level || "INFO"}`;
    const timePart = (entry.ts || "").split(" ")[1] || entry.ts || "";
    div.innerHTML =
      `<span class="log-ts">[${escapeHtml(timePart)}]</span>` +
      `<span class="log-mod">[${escapeHtml(entry.module || "ui")}]</span>` +
      `<span>${escapeHtml(entry.message || "")}</span>`;
    body.appendChild(div);
    while (body.children.length > 300) {
      body.removeChild(body.firstChild);
    }
    body.scrollTop = body.scrollHeight;
  }

  function localLog(level, message) {
    const now = new Date();
    const pad = (n) => String(n).padStart(2, "0");
    const ts = `${now.getFullYear()}-${pad(now.getMonth() + 1)}-${pad(now.getDate())} ${pad(now.getHours())}:${pad(now.getMinutes())}:${pad(now.getSeconds())}`;
    appendLog({ ts, level, module: "ui", message });
  }

  function escapeHtml(str) {
    return String(str)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function renderStatus(st) {
    if (!st) return;
    const [label, cls] = STATE_LABELS[st.engine_state] || [st.engine_state, "pill-idle"];
    const pill = $("engineStatePill");
    pill.textContent = label;
    pill.className = `pill ${cls}`;

    const auto = st.autopilot || {};
    const autoState = $("autoPilotState");
    if (autoState) {
      const text = auto.state || "待机";
      autoState.textContent = `自动巡航：${auto.enabled === false ? "已关闭" : text}`;
    }
    const taskPage = $("taskPageInfo");
    if (taskPage) {
      const saved = auto.entry_url || "";
      taskPage.textContent = saved
        ? `任务页：${saved.split(/[?#]/)[0]}`
        : "任务页：未记录（会在你打开过的课程页上找未完成项）";
    }

    // Human banner
    const banner = $("humanBanner");
    if (st.engine_state === "WAITING_HUMAN" || st.engine_state === "PAUSED") {
      banner.classList.remove("hidden");
      $("humanTitle").textContent = st.engine_state === "WAITING_HUMAN" ? "需要人工处理（浏览器保持打开）" : "任务已暂停";
      if (st.engine_state === "WAITING_HUMAN" && /^captcha:|检测到验证码或安全验证/.test(st.human_reason || "")) {
        $("humanTitle").textContent = "请在 Edge 完成人机验证";
        $("humanReason").textContent = "请保留原课程页。验证后若未自动继续，请点击「我已处理，继续」。";
      } else {
        $("humanReason").textContent = st.human_reason || "处理完成后点击「我已处理，继续」。";
      }
    } else {
      banner.classList.add("hidden");
    }

    // Browser strip
    const b = st.browser || {};
    const bPill = $("browserPill");
    const kindText = PAGE_KIND_LABELS[b.page_kind] || b.page_kind || "未打开";
    if (b.open) {
      bPill.textContent = `Edge 已打开 · ${kindText}`;
      bPill.className = "pill pill-ok";
      $("activePageInfo").textContent = b.active_url
        ? `${b.page_title ? b.page_title + " · " : ""}${b.active_url.split(/[?#]/)[0]}`
        : "Edge 已打开，请登录并进入智慧树课程或答题页。";
    } else {
      bPill.textContent = "Edge 未打开";
      bPill.className = "pill pill-muted";
      $("activePageInfo").textContent = "尚未连接课程页面";
    }
    $("directNetTag").textContent = b.direct_no_proxy
      ? (b.doh_enabled ? "直连无代理 + DoH" : "直连无代理")
      : "跟随系统代理";

    // Course card
    const c = st.course || {};
    $("courseCounts").textContent = `已学 ${c.done_leaves || 0} / 已扫 ${c.scanned_leaves || 0} / 总计 ${c.total_leaves || 0}`;
    $("courseLeaf").textContent = c.current_leaf || "等待选择课程";
    const phases = { observe:"观察课程页", verification:"等待本人验证", manual:"等待人工处理",
      read:"核对随堂题", review_only:"仅处理结果页", uncertain:"提交结果待确认",
      choice:"确认选项", submit:"等待提交反馈", review:"核对结果页", existing_review:"检测到已有结果",
      notice:"确认提醒", return:"等待结果页关闭", closed:"弹窗已关闭，待确认播放",
      play:"等待视频播放", lesson:"等待课时切换", advancing:"已确认播放", ended:"视频结束", stalled:"播放停滞" };
    $("coursePhase").textContent = phases[c.runtime_phase] || (c.current_leaf ? "就绪" : "打开 Edge 后进入课程学习页");
    $("courseItem").textContent = c.current_item
      ? `${c.current_item}${c.current_item_type ? ` [${c.current_item_type}]` : ""}`
      : "";
    const vp = c.video_progress || { ct: 0, dur: 0, pct: 0 };
    const pct = Math.max(0, Math.min(100, Math.round(vp.pct || 0)));
    $("videoProgressFill").style.width = `${pct}%`;
    $("videoProgressText").textContent = `${Math.round(vp.ct || 0)}s / ${Math.round(vp.dur || 0)}s (${pct}%)`;

    // Quiz card
    const q = st.quiz || {};
    const masteryPart = q.mastery_pct !== null && q.mastery_pct !== undefined ? ` · 掌握度 ${q.mastery_pct}%` : "";
    const attemptPart = q.max_attempts ? ` · 已交卷 ${q.attempt_no || 0}/${q.max_attempts} 轮` : "";
    $("quizNode").textContent = (q.node_name || "-") + masteryPart + attemptPart;
    $("quizProgress").textContent =
      `${q.current_index || 0} / ${q.total_questions || 0}（库命中 ${q.bank_hits || 0} · AI ${q.ai_solved || 0}）`;
    $("quizLastQ").textContent = q.last_question_preview || "-";
    $("quizLastA").textContent = q.last_answer_preview
      ? `${q.last_answer_preview}${q.last_source ? ` [${q.last_source}]` : ""}`
      : "-";

    // Bank stats
    const bs = st.bank_stats || { total: 0, verified: 0 };
    $("bankStatsText").textContent = `总计 ${bs.total || 0} · 官方确认 ${bs.verified || 0}`;
  }

  const API_PROVIDER_PRESETS = {
    deepseek_v4_pro: { base_url: "https://api.deepseek.com/v1", model: "deepseek-v4-pro", effort: "medium", net: "direct" },
    deepseek_flash: { base_url: "https://api.deepseek.com/v1", model: "deepseek-flash", effort: "low", net: "direct" },
    glm: { base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-5.3-flash", effort: "low", net: "direct" },
    qwen: { base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen-plus", effort: "", net: "direct" },
    kimi: { base_url: "https://api.moonshot.cn/v1", model: "moonshot-v1-8k", effort: "", net: "direct" },
    siliconflow: { base_url: "https://api.siliconflow.cn/v1", model: "deepseek-ai/DeepSeek-V3", effort: "", net: "direct" },
    openai: { base_url: "https://api.openai.com/v1", model: "gpt-4o-mini", effort: "", net: "system" },
  };

  const VISION_PROVIDER_PRESETS = {
    glm_5_3_flash: { base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-5.3-flash", effort: "low" },
    glm_4_6v_flash: { base_url: "https://open.bigmodel.cn/api/paas/v4", model: "glm-4.6v-flash", effort: "" },
    qwen_vl: { base_url: "https://dashscope.aliyuncs.com/compatible-mode/v1", model: "qwen3-vl-plus", effort: "" },
  };

  function applyApiPreset(presetKey) {
    const p = API_PROVIDER_PRESETS[presetKey];
    if (!p) return;
    $("sApiBaseUrl").value = p.base_url;
    $("sApiModel").value = p.model;
    $("sApiEffort").value = p.effort ?? "";
    $("sNetMode").value = p.net;
    updateSolverVisibility();
  }

  function updateSolverVisibility() {
    const channel = $("sChannel").value;
    $("apiConfigBlock").classList.toggle("hidden", channel !== "llm_api");
    $("agentConfigBlock").classList.toggle("hidden", channel !== "agent");

    const preset = $("sAgentPreset").value;
    document.querySelectorAll(".agent-opt").forEach((el) => {
      el.classList.toggle("hidden", el.dataset.preset !== preset);
    });

    const netMode = $("sNetMode").value;
    $("sProxyUrlWrap").classList.toggle("hidden", netMode !== "custom");
    $("sVisionProxyWrap").classList.toggle("hidden", $("sVisionNetMode").value !== "custom");

    const netLabel = netMode === "direct" ? "直连" : netMode === "custom" ? "自定义代理" : "系统代理";
    const chLabel = channel === "llm_api"
      ? `API (${$("sApiModel").value || "未填模型"})`
      : `Agent (${preset})`;
    $("solverSummaryPill").textContent = `本地库优先 → ${chLabel} · ${netLabel}`;
  }

  function fillConfigForm(cfg) {
    currentConfig = cfg;
    const b = cfg.browser || {};
    const c = cfg.course || {};
    const q = cfg.quiz || {};
    const s = cfg.solver || {};
    const sn = s.network || {};
    const apiCfg = s.llm_api || {};
    const vision = s.vision || {};
    const ag = s.agent || {};
    const knowledge = cfg.knowledge || {};

    $("knowledgeEnabled").checked = knowledge.enabled !== false;
    $("knowledgeSimilar").checked = knowledge.recall_similar_bank !== false;
    $("knowledgeWrong").checked = knowledge.use_wrong_exclusion !== false;
    $("knowledgeDocs").checked = knowledge.use_knowledge_docs !== false;
    $("knowledgeSubject").value = knowledge.subject || "auto";
    $("knowledgePrompt").value = knowledge.custom_subject_prompt || "";

    $("cMuteVideo").checked = Boolean(c.mute_video);
    $("cAutoPopupQuiz").checked = c.auto_answer_popup_quiz !== false;
    $("cCaptchaAlert").checked = c.captcha_alert !== false;
    $("cCaptchaResume").checked = c.captcha_auto_resume !== false;
    $("cTimingMode").value = c.timing_mode || "adaptive";
    $("cPptWait").value = c.ppt_max_wait_sec ?? 5;
    $("cMaxUnits").value = c.max_units ?? 0;
    $("cStartAt").value = c.start_at || "";

    $("qPauseBeforeSubmit").checked = !q.auto_submit;
    $("qResumeProgress").checked = q.resume_progress !== false;
    $("qMasteryTarget").value = q.mastery_target_pct ?? 85;
    $("qMaxRetries").value = q.max_retries_per_node ?? 3;
    $("qAfterTaskUrl").value = q.after_task_url || "";
    $("qAutoHarvest").checked = q.auto_harvest_review !== false;

    $("sChannel").value = s.channel || "llm_api";
    $("sTimeout").value = s.timeout_sec ?? 120;
    $("sApiPreset").value = apiCfg.provider_preset || "deepseek_flash";
    $("sApiBaseUrl").value = apiCfg.base_url || "";
    $("sApiModel").value = apiCfg.model || "";
    $("sApiEffort").value = apiCfg.reasoning_effort ?? "low";
    $("sApiKey").value = apiCfg.api_key || "";

    const visionDefault = VISION_PROVIDER_PRESETS.glm_5_3_flash;
    $("sVisionEnabled").checked = vision.enabled === true;
    $("sVisionMode").value = vision.mode || "auto";
    $("sVisionPreset").value = vision.provider_preset || "glm_5_3_flash";
    $("sVisionBaseUrl").value = vision.base_url ?? visionDefault.base_url;
    $("sVisionModel").value = vision.model ?? visionDefault.model;
    $("sVisionEffort").value = vision.reasoning_effort ?? visionDefault.effort;
    $("sVisionKey").value = vision.api_key || "";
    $("sVisionNetMode").value = vision.network?.mode || "direct";
    $("sVisionProxy").value = vision.network?.proxy_url || "";

    $("sAgentPreset").value = ag.preset || "agy_cli";
    $("sAgyCmd").value = ag.agy_cmd || "agy";
    $("sAgyModel").value = ag.agy_model || "gemini-4-hydrogen-low";
    $("sCodexCmd").value = ag.codex_cmd || "codex";
    $("sCodexModel").value = ag.codex_model || "";
    $("sDshCmd").value = ag.dsh_cmd || "dsh";
    $("sWebhookUrl").value = ag.webhook_url || "";
    $("sWebhookToken").value = ag.webhook_token || "";
    $("sCustomCmd").value = ag.custom_cmd_template || "";

    $("sNetMode").value = sn.mode || "system";
    $("sProxyUrl").value = sn.proxy_url || "";

    $("bProfileMode").value = b.profile_mode || "reuse_legacy";
    $("bStartUrl").value = b.start_url || "https://www.zhihuishu.com/";
    $("bDirectNoProxy").checked = b.direct_no_proxy !== false;
    $("bDohEnabled").checked = Boolean(b.doh_enabled);

    updateSolverVisibility();
  }

  function collectConfigPatch() {
    return {
      browser: {
        profile_mode: $("bProfileMode").value,
        start_url: $("bStartUrl").value.trim(),
        direct_no_proxy: $("bDirectNoProxy").checked,
        doh_enabled: $("bDohEnabled").checked,
      },
      course: {
        mute_video: $("cMuteVideo").checked,
        auto_answer_popup_quiz: $("cAutoPopupQuiz").checked,
        captcha_alert: $("cCaptchaAlert").checked,
        captcha_auto_resume: $("cCaptchaResume").checked,
        timing_mode: $("cTimingMode").value,
        ppt_max_wait_sec: parseFloat($("cPptWait").value) || 5.0,
        max_units: parseInt($("cMaxUnits").value, 10) || 0,
        start_at: $("cStartAt").value.trim(),
      },
      quiz: {
        auto_submit: !$("qPauseBeforeSubmit").checked,
        resume_progress: $("qResumeProgress").checked,
        mastery_target_pct: parseFloat($("qMasteryTarget").value) || 85,
        max_retries_per_node: parseInt($("qMaxRetries").value, 10) || 3,
        auto_harvest_review: $("qAutoHarvest").checked,
        after_task_url: $("qAfterTaskUrl").value.trim(),
      },
      knowledge: {
        enabled: $("knowledgeEnabled").checked,
        subject: $("knowledgeSubject").value || "auto",
        custom_subject_prompt: $("knowledgePrompt").value.trim(),
        recall_similar_bank: $("knowledgeSimilar").checked,
        use_wrong_exclusion: $("knowledgeWrong").checked,
        use_knowledge_docs: $("knowledgeDocs").checked,
      },
      solver: {
        channel: $("sChannel").value,
        timeout_sec: parseInt($("sTimeout").value, 10) || 60,
        network: {
          mode: $("sNetMode").value,
          proxy_url: $("sProxyUrl").value.trim(),
        },
        llm_api: {
          provider_preset: $("sApiPreset").value,
          base_url: $("sApiBaseUrl").value.trim(),
          model: $("sApiModel").value.trim(),
          reasoning_effort: $("sApiEffort").value,
          api_key: $("sApiKey").value.trim(),
        },
        vision: {
          enabled: $("sVisionEnabled").checked,
          mode: $("sVisionMode").value,
          provider_preset: $("sVisionPreset").value,
          base_url: $("sVisionBaseUrl").value.trim(),
          model: $("sVisionModel").value.trim(),
          reasoning_effort: $("sVisionEffort").value,
          api_key: $("sVisionKey").value.trim(),
          network: {
            mode: $("sVisionNetMode").value,
            proxy_url: $("sVisionProxy").value.trim(),
          },
        },
        agent: {
          preset: $("sAgentPreset").value,
          agy_cmd: $("sAgyCmd").value.trim(),
          agy_model: $("sAgyModel").value.trim(),
          codex_cmd: $("sCodexCmd").value.trim(),
          codex_model: $("sCodexModel").value.trim(),
          dsh_cmd: $("sDshCmd").value.trim(),
          webhook_url: $("sWebhookUrl").value.trim(),
          webhook_token: $("sWebhookToken").value.trim(),
          custom_cmd_template: $("sCustomCmd").value.trim(),
        },
      },
    };
  }

  async function saveConfig(silent = false) {
    const patch = collectConfigPatch();
    const updated = await api("/api/config", { method: "PUT", body: JSON.stringify(patch) });
    currentConfig = updated;
    updateSolverVisibility();
    if (!silent) {
      $("saveHint").textContent = "已保存到 data/config.json";
      setTimeout(() => { $("saveHint").textContent = ""; }, 2500);
    }
  }

  async function loadBank() {
    const q = encodeURIComponent($("bankSearch").value.trim());
    const ver = $("bankVerifiedOnly").checked ? "true" : "false";
    const data = await api(`/api/bank/questions?q=${q}&verified_only=${ver}&limit=50`);
    const list = $("bankList");
    if (!data.items || data.items.length === 0) {
      list.innerHTML = `<div class="empty-tip">暂无匹配题目。</div>`;
      return;
    }
    list.innerHTML = data.items.map((it) => {
      const badge = it.verified ? "官方确认" : "AI暂存";
      const ans = (it.answers || []).join(", ");
      return `
        <div class="bank-item">
          <div>
            <div class="bank-stem">[${escapeHtml(it.q_type)}] ${escapeHtml(it.stem.slice(0, 90))}</div>
            <div class="bank-meta">${badge} · 答案: ${escapeHtml(ans)} · 来源: ${escapeHtml(it.source)} · 命中 ${it.hit_count} 次</div>
          </div>
          <button class="btn btn-ghost btn-xs" data-del-id="${it.id}">删除</button>
        </div>
      `;
    }).join("");
    list.querySelectorAll("[data-del-id]").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const id = btn.dataset.delId;
        await api(`/api/bank/questions/${id}`, { method: "DELETE" });
        loadBank();
      });
    });
  }

  function subjectLabel(subject) {
    return Array.from($("knowledgeSubject").options).find((opt) => opt.value === subject)?.text || subject;
  }

  async function runKnowledgeAction(statusId, task, button) {
    const status = $(statusId);
    if (button) button.disabled = true;
    status.textContent = "处理中…";
    try {
      status.textContent = await task() || "";
    } catch (err) {
      status.textContent = err.message || String(err);
    } finally {
      if (button) button.disabled = false;
    }
  }

  const knowledgePageSize = 50;
  let knowledgeOffset = 0;
  let knowledgeListVersion = 0;

  async function loadKnowledge(offset = 0) {
    const version = ++knowledgeListVersion;
    const subject = $("knowledgeFilter").value;
    const [data, stats] = await Promise.all([
      api(`/api/knowledge/docs?subject=${encodeURIComponent(subject)}&limit=${knowledgePageSize}&offset=${offset}`),
      api("/api/knowledge/stats"),
    ]);
    if (version !== knowledgeListVersion) return;
    if (offset && !data.items.length) {
      await loadKnowledge(Math.max(0, offset - knowledgePageSize));
      return;
    }
    knowledgeOffset = offset;
    $("knowledgeStatsText").textContent = `${stats.doc_count} 份资料 · ${stats.chunk_count} 个切片`;
    const list = $("knowledgeList");
    list.innerHTML = data.items.map((item) => `
      <div class="bank-item">
        <div>
          <div class="bank-stem">${escapeHtml(item.title)}</div>
          <div class="bank-meta">${escapeHtml(subjectLabel(item.subject))} · ${escapeHtml(item.file_format.toUpperCase())} · ${item.chunk_count} 片 · ${item.char_count} 字符</div>
        </div>
        <button class="btn btn-ghost btn-xs" data-doc-id="${item.id}">删除</button>
      </div>`).join("") || '<div class="empty-tip">暂无已导入资料。</div>';
    $("knowledgePagination").hidden = data.total <= knowledgePageSize;
    $("knowledgePageInfo").textContent = `${offset + 1}–${offset + data.items.length} / ${data.total}`;
    $("btnKnowledgePrev").disabled = offset === 0;
    $("btnKnowledgeNext").disabled = offset + data.items.length >= data.total;
    list.querySelectorAll("[data-doc-id]").forEach((button) => {
      button.addEventListener("click", () => {
        if (!window.confirm("删除这份资料及其切片？")) return;
        runKnowledgeAction("knowledgeListStatus", async () => {
          await api(`/api/knowledge/docs/${button.dataset.docId}`, { method: "DELETE" });
          await loadKnowledge(knowledgeOffset);
          return "资料已删除。";
        }, button);
      });
    });
  }

  function fileAsBase64(file) {
    return new Promise((resolve, reject) => {
      const reader = new FileReader();
      reader.onload = () => resolve(String(reader.result).split(",", 2)[1]);
      reader.onerror = () => reject(new Error("无法读取所选文件。"));
      reader.readAsDataURL(file);
    });
  }

  async function importKnowledgeFile() {
    const input = $("knowledgeFile");
    const file = input.files[0];
    if (!file) throw new Error("请选择资料文件。");
    if (file.size > 50 * 1024 * 1024) throw new Error("资料文件不能超过 50 MB。");
    const extension = file.name.lastIndexOf(".");
    if (extension <= 0) throw new Error("无法识别资料文件格式。");
    const format = file.name.slice(extension + 1).toLowerCase();
    const body = {
      title: file.name.slice(0, extension), subject: $("knowledgeImportSubject").value, file_format: format,
    };
    if (["pdf", "docx", "epub"].includes(format)) {
      body.content_base64 = await fileAsBase64(file);
    } else {
      const data = await file.arrayBuffer();
      try {
        body.content = new TextDecoder("utf-8", { fatal: true }).decode(data);
      } catch {
        // Preserve original bytes so the server can decode GB18030 and check the byte limit.
        body.content_base64 = await fileAsBase64(file);
      }
    }
    const item = await api("/api/knowledge/import", { method: "POST", body: JSON.stringify(body) });
    input.value = "";
    await loadKnowledge();
    return `已导入《${item.title}》，${item.chunk_count} 个切片。`;
  }

  async function searchKnowledge() {
    const stem = $("knowledgeSearch").value.trim();
    if (!stem) throw new Error("请输入题干或关键词。");
    const result = await api("/api/knowledge/search", {
      method: "POST", body: JSON.stringify({ stem, subject: $("knowledgeSubject").value }),
    });
    const target = $("knowledgeResults");
    const row = (title, body) => `
      <div class="bank-item"><div class="knowledge-result">
        <div class="bank-stem">${escapeHtml(title)}</div>
        <div class="bank-meta">${escapeHtml(body)}</div>
      </div></div>`;
    const chunks = result.knowledge_chunks.map((item) =>
      row([item.title, item.heading].filter(Boolean).join(" · "), item.content));
    const similar = result.similar_questions.map((item) =>
      row(item.stem, [item.answer_texts.join("；"), item.explanation].filter(Boolean).join("\n")));
    target.innerHTML = [
      ...chunks, ...similar,
      ...(result.context ? [row("最终注入上下文", result.context)] : []),
    ].join("");
    target.hidden = !target.innerHTML;
    return `识别学科：${subjectLabel(result.subject)} · 教材片段 ${chunks.length} · 相似真题 ${similar.length}`;
  }

  function bindKnowledgeEvents() {
    const filter = $("knowledgeFilter");
    filter.add(new Option("全部学科", ""));
    Array.from($("knowledgeSubject").options).filter((opt) => opt.value !== "auto").forEach((opt) => {
      $("knowledgeImportSubject").add(new Option(opt.text, opt.value));
      filter.add(new Option(opt.text, opt.value));
    });

    const bind = (id, status, task) => {
      const button = $(id);
      button.addEventListener("click", () => runKnowledgeAction(status, task, button));
    };
    bind("btnKnowledgeImport", "knowledgeImportStatus", importKnowledgeFile);
    bind("btnKnowledgePath", "knowledgeImportStatus", async () => {
      const pathInput = $("knowledgePath");
      const file_path = pathInput.value.trim().replace(/^"(.*)"$/, "$1");
      if (!file_path) throw new Error("请输入本机资料的绝对路径。");
      const item = await api("/api/knowledge/import-path", {
        method: "POST", body: JSON.stringify({ file_path, subject: $("knowledgeImportSubject").value }),
      });
      pathInput.value = "";
      await loadKnowledge();
      return `已导入《${item.title}》，${item.chunk_count} 个切片。`;
    });
    bind("btnKnowledgeSearch", "knowledgeSearchStatus", searchKnowledge);
    $("knowledgeSearch").addEventListener("keydown", (event) => {
      if (event.key === "Enter") $("btnKnowledgeSearch").click();
    });
    bind("btnKnowledgeRefresh", "knowledgeListStatus", () => loadKnowledge(knowledgeOffset));
    $("btnKnowledgePrev").addEventListener("click", () =>
      runKnowledgeAction("knowledgeListStatus", () => loadKnowledge(knowledgeOffset - knowledgePageSize)));
    $("btnKnowledgeNext").addEventListener("click", () =>
      runKnowledgeAction("knowledgeListStatus", () => loadKnowledge(knowledgeOffset + knowledgePageSize)));
    filter.addEventListener("change", () => {
      $("btnKnowledgeClear").disabled = !filter.value;
      runKnowledgeAction("knowledgeListStatus", () => loadKnowledge());
    });
    $("btnKnowledgeClear").addEventListener("click", () => {
      const subject = filter.value;
      if (!subject || !window.confirm(`清空「${subjectLabel(subject)}」的全部资料及切片？`)) return;
      runKnowledgeAction("knowledgeListStatus", async () => {
        const data = await api(`/api/knowledge/docs?subject=${encodeURIComponent(subject)}`, { method: "DELETE" });
        await loadKnowledge();
        return `已删除 ${data.deleted} 份资料。`;
      });
    });
  }

  function connectWS() {
    const proto = location.protocol === "https:" ? "wss" : "ws";
    ws = new WebSocket(`${proto}://${location.host}/ws/events`);
    ws.onopen = () => { $("wsDot").classList.add("online"); };
    ws.onclose = () => {
      $("wsDot").classList.remove("online");
      setTimeout(connectWS, 2000);
    };
    ws.onmessage = (ev) => {
      try {
        const msg = JSON.parse(ev.data);
        if (msg.type === "status") renderStatus(msg.data);
        else if (msg.type === "log") appendLog(msg.data);
        else if (msg.type === "human_required") {
          $("humanBanner").classList.remove("hidden");
          $("humanReason").textContent = msg.data.reason || msg.data.action_hint || "";
        }
      } catch {}
    };
  }

  async function runAction(fn) {
    try {
      await fn();
    } catch (err) {
      localLog("WARN", err.message || String(err));
    }
  }

  let traceTimer;
  let traceFilename;
  function showTrace(status) {
    clearTimeout(traceTimer);
    const seconds = Math.floor(status.ms / 1000);
    const time = Math.floor(seconds / 60) + " 分 " + (seconds % 60) + " 秒";
    const labels = { idle: "未记录", recording: "正在记录", stopped: "已停止",
      ended: "页面变化或已达上限，记录结束", disconnected: "页面已断开，保留已收到的记录" };
    traceFilename = status.filename;
    const mode = status.mode === "course" ? "刷课旁路" : "手动";
    $("traceStatus").textContent = [mode, labels[status.reason], time, status.count + " 条事件"].join(" · ");
    $("tracePath").textContent = status.saved ? "本机文件  data/traces/" + traceFilename :
      (status.count ? "尚未保存到磁盘，请停止后导出" : "");
    $("traceStart").disabled = status.active;
    $("traceStop").disabled = !status.active;
    $("traceExport").disabled = status.active || !status.count;
    if (status.active) traceTimer = setTimeout(() => updateTrace(), 2000);
  }

  let traceVersion = 0;
  async function updateTrace(action = "") {
    const version = ++traceVersion;
    clearTimeout(traceTimer);
    try {
      const status = await api("/api/trace" + action, action ? { method: "POST" } : {});
      if (version === traceVersion) showTrace(status);
    } catch (err) {
      if (version !== traceVersion) return;
      $("traceStatus").textContent = err.message;
      if (!action || action === "/stop") traceTimer = setTimeout(() => updateTrace(), 3000);
    }
  }

  function bindEvents() {
    $("traceStart").addEventListener("click", () => updateTrace("/start"));
    $("traceStop").addEventListener("click", () => updateTrace("/stop"));
    $("traceExport").addEventListener("click", () => runAction(async () => {
      const report = await api("/api/trace/export");
      const link = document.createElement("a");
      link.href = URL.createObjectURL(new Blob([JSON.stringify(report, null, 2)], {type: "application/json"}));
      link.download = traceFilename || "zhs_trace.json";
      link.click();
      setTimeout(() => URL.revokeObjectURL(link.href), 2000);
    }));
    updateTrace();
    // Tabs
    document.querySelectorAll(".tab").forEach((btn) => {
      btn.addEventListener("click", () => {
        document.querySelectorAll(".tab").forEach((b) => b.classList.remove("active"));
        document.querySelectorAll(".tab-panel").forEach((p) => p.classList.remove("active"));
        btn.classList.add("active");
        $(`tab-${btn.dataset.tab}`).classList.add("active");
        document.querySelector(".main-content").scrollTop = 0;
        if (btn.dataset.tab === "runs") window.recap?.open();
        if (btn.dataset.tab === "settings") {
          loadBank().catch(() => {});
          runKnowledgeAction("knowledgeListStatus", () => loadKnowledge());
        }
      });
    });

    document.querySelectorAll("[data-setting]").forEach(button => {
      button.onclick = () => {
        document.querySelectorAll("[data-setting]").forEach(b => b.setAttribute("aria-pressed", String(b===button)));
        document.querySelectorAll("[data-group]").forEach(group => group.hidden = group.dataset.group!==button.dataset.setting);
        document.querySelector(".main-content").scrollTop=0;
      };
    });
    $("logSize").onclick = () => {
      const compact = document.querySelector(".log-panel").classList.toggle("compact");
      $("logSize").setAttribute("aria-expanded", String(!compact));
      $("logSize").querySelector("span").textContent = compact ? "展开 ↑" : "收起 ↓";
      $("logBody").scrollTop=$("logBody").scrollHeight;
    };
    // Browser controls
    $("btnOpenBrowser").addEventListener("click", () => runAction(async () => {
      await saveConfig(true);
      await api("/api/browser/open", { method: "POST" });
    }));
    $("btnDetectBrowser").addEventListener("click", () => runAction(() => api("/api/browser/detect", { method: "POST" })));
    $("btnPageDiagnostics").addEventListener("click", async () => {
      const btn = $("btnPageDiagnostics");
      btn.disabled = true;
      try {
        const report = await api("/api/diagnostics/pages", { method: "POST" });
        renderPageDiagnostics(report);
        window.recap?.remember(report);
        document.querySelector(".main-content").scrollTop = 0;
        const count = Array.isArray(report.pages) ? report.pages.length : 0;
        localLog("INFO", `页面诊断完成：探测 ${count} 个页面，跳过 ${report.skipped || 0} 个（候选不代表已验证）`);
      } catch (err) {
        const msg = err.message || String(err);
        renderDiagnosticsError(msg);
        localLog("WARN", `页面诊断失败：${msg}`);
      } finally {
        btn.disabled = false;
      }
    });
    $("btnExportDiagnostics").addEventListener("click", () => {
      if (!lastPageDiagnostics) return;
      const blob = new Blob([JSON.stringify(lastPageDiagnostics, null, 2)], { type: "application/json;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `zhs_page_diagnostics_${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      localLog("SUCCESS", "已导出脱敏页面诊断 JSON（未自动上传）");
    });
    $("btnCloseDiagnostics").addEventListener("click", () => {
      $("diagPanel").classList.add("hidden");
    });
    $("btnCloseBrowser").addEventListener("click", () => runAction(() => api("/api/browser/close", { method: "POST" })));

    // 移交清理 / 恢复默认设置
    const privacyStatus = (msg, isError = false) => {
      const el = $("privacyStatus");
      if (!el) return;
      el.textContent = msg || "";
      el.style.color = isError ? "#e39b9b" : "";
    };

    $("btnClearAuth").addEventListener("click", async () => {
      const wipe = $("privacyWipeProfile").checked;
      if (!window.confirm(
        "将停止当前任务、关闭内置 Edge，并清除本机智慧树登录状态"
        + (wipe ? "和独立浏览器配置目录" : "")
        + "。\n\n清除后下一位使用者需要重新登录，确定继续？",
      )) return;
      const btn = $("btnClearAuth");
      btn.disabled = true;
      privacyStatus("正在关闭浏览器并清除登录数据…");
      try {
        const res = await api("/api/system/clear-auth", {
          method: "POST",
          body: JSON.stringify({ wipe_profile: wipe }),
        });
        const warn = (res.warnings || []).join("；");
        privacyStatus("登录状态已清除。" + (warn ? ` 注意：${warn}` : ""), Boolean(warn));
        localLog("SUCCESS", "已清除本机登录 Cookie 与登录状态");
        try { renderStatus(await api("/api/status")); } catch { /* 状态刷新失败不影响清理结果 */ }
      } catch (err) {
        privacyStatus(`清除失败：${err.message || err}`, true);
      } finally {
        btn.disabled = false;
      }
    });

    $("btnClearRecords").addEventListener("click", async () => {
      if (!window.confirm("将永久删除本机答题记录、掌握度进度、错题、题库、导入资料、日志和保存的课程入口，且无法恢复。确定？")) return;
      if (!window.confirm("再次确认：真的要清空全部学习记录吗？此操作不可撤销。")) return;
      const btn = $("btnClearRecords");
      btn.disabled = true;
      privacyStatus("正在清空学习记录…");
      try {
        const res = await api("/api/system/clear-records", {
          method: "POST",
          body: JSON.stringify({ confirm: true }),
        });
        const total = Object.values(res.counts || {}).reduce((sum, n) => sum + Number(n || 0), 0);
        privacyStatus(`学习记录已清空（约 ${total} 条）。建议重启服务后再交给下一位使用者。`);
        localLog("SUCCESS", "已清空本机学习记录、题库与课程入口");
        try { loadBank().catch(() => {}); } catch { /* 题库页未初始化时忽略 */ }
      } catch (err) {
        privacyStatus(`清空失败：${err.message || err}`, true);
      } finally {
        btn.disabled = false;
      }
    });

    $("btnResetSettings").addEventListener("click", async () => {
      if (!window.confirm("确定把全部设置恢复为默认值？\n\nAPI Key、网络代理、课程与刷题偏好都会清空；旧配置会在 data 目录自动备份。")) return;
      const btn = $("btnResetSettings");
      btn.disabled = true;
      privacyStatus("正在恢复默认设置…");
      try {
        const res = await api("/api/system/reset-settings", { method: "POST" });
        if (res.config) fillConfigForm(res.config);
        privacyStatus(`设置已恢复默认${res.backup ? `；旧配置备份：${res.backup}` : ""}。建议重启服务。`);
        localLog("SUCCESS", "设置已恢复默认值");
        window.alert("设置已恢复默认。\n建议关闭服务后重新运行「启动.bat」，让所有模块使用新配置。");
      } catch (err) {
        privacyStatus(`恢复失败：${err.message || err}`, true);
      } finally {
        btn.disabled = false;
      }
    });

    // Human banner
    $("btnHumanResume").addEventListener("click", () => runAction(() => api("/api/course/resume", { method: "POST" })));
    $("btnHumanStop").addEventListener("click", () => runAction(() => api("/api/course/stop", { method: "POST" })));

    // Course controls
    $("btnCourseStart").addEventListener("click", () => runAction(async () => {
      if ($("cResumeCheckpoint").checked && $("cStartAt").value.trim()) {
        $("cStartAt").focus();
        throw new Error("请清空指定小节，或取消从未完成课时继续。");
      }
      await saveConfig(true);
      await api("/api/course/start", {
        method: "POST",
        body: JSON.stringify({
          max_units: parseInt($("cMaxUnits").value, 10) || 0,
          start_at: $("cStartAt").value.trim(),
          mute_video: $("cMuteVideo").checked,
          auto_answer_popup_quiz: $("cAutoPopupQuiz").checked,
          captcha_alert: $("cCaptchaAlert").checked,
          captcha_auto_resume: $("cCaptchaResume").checked,
          record_session: $("cRecordSession").checked,
          resume_checkpoint: $("cResumeCheckpoint").checked,
        }),
      });
      $("cRecordSession").checked = false;
      $("cResumeCheckpoint").checked = false;
      await updateTrace();
    }));
    $("btnCoursePause").addEventListener("click", () => runAction(() => api("/api/course/pause", { method: "POST" })));
    $("btnCourseResume").addEventListener("click", () => runAction(() => api("/api/course/resume", { method: "POST" })));
    $("btnCourseStop").addEventListener("click", () => runAction(() => api("/api/course/stop", { method: "POST" })));

    // Quiz controls
    $("btnQuizSingle").addEventListener("click", () => runAction(async () => {
      await saveConfig(true);
      await api("/api/quiz/start-single", {
        method: "POST",
        body: JSON.stringify({
          auto_submit: !$("qPauseBeforeSubmit").checked,
          resume_progress: $("qResumeProgress").checked,
          mastery_target_pct: parseFloat($("qMasteryTarget").value) || 85,
          max_retries_per_node: parseInt($("qMaxRetries").value, 10) || 3,
        }),
      });
    }));
    $("btnQuizMastery").addEventListener("click", () => runAction(async () => {
      await saveConfig(true);
      await api("/api/quiz/start-mastery", {
        method: "POST",
        body: JSON.stringify({
          auto_submit: !$("qPauseBeforeSubmit").checked,
          resume_progress: $("qResumeProgress").checked,
          mastery_target_pct: parseFloat($("qMasteryTarget").value) || 85,
          max_retries_per_node: parseInt($("qMaxRetries").value, 10) || 3,
        }),
      });
    }));
    $("btnQuizHarvest").addEventListener("click", () => runAction(() => api("/api/quiz/harvest-review", { method: "POST" })));
    $("btnQuizStop").addEventListener("click", () => runAction(() => api("/api/quiz/stop", { method: "POST" })));
    $("qAutoPilot").addEventListener("change", () => runAction(async () => {
      await api("/api/autopilot", {
        method: "POST",
        body: JSON.stringify({ enabled: $("qAutoPilot").checked }),
      });
      $("autoPilotState").textContent = $("qAutoPilot").checked
        ? "自动巡航：已开启（点开始后接管）"
        : "自动巡航：已关闭";
    }));
    $("btnTaskPage").addEventListener("click", () => runAction(async () => {
      const res = await api("/api/quiz/task-page", { method: "POST" });
      $("taskPageInfo").textContent = `任务页：${res.url || "未记录"}`;
      localLog("SUCCESS", `已把当前页面记为每次任务的网页：${res.url || ""}`);
    }));
    $("btnSolverTest").addEventListener("click", () => runAction(async () => {
      await saveConfig(true);
      const res = await api("/api/solver/test", { method: "POST" });
      localLog("SUCCESS", `解题通道测试通过：${JSON.stringify(res.result)}`);
    }));

    // Settings
    $("sApiPreset").addEventListener("change", () => applyApiPreset($("sApiPreset").value));
    $("sVisionPreset").addEventListener("change", () => {
      const preset = VISION_PROVIDER_PRESETS[$("sVisionPreset").value];
      if (!preset) return;
      $("sVisionBaseUrl").value = preset.base_url;
      $("sVisionModel").value = preset.model;
      $("sVisionEffort").value = preset.effort;
      $("sVisionNetMode").value = "direct";
      updateSolverVisibility();
    });
    $("btnVisionTest").addEventListener("click", () => runAction(async () => {
      await saveConfig(true);
      const res = await api("/api/solver/test-vision", { method: "POST" });
      localLog("SUCCESS", '视觉通道测试通过，识别到 ' + res.result.answers.join("、"));
    }));
    ["sChannel", "sAgentPreset", "sNetMode", "sApiModel", "sVisionNetMode"].forEach((id) => {
      $(id).addEventListener("change", updateSolverVisibility);
    });
    $("btnSaveConfig").addEventListener("click", () => runAction(() => saveConfig(false)));

    bindKnowledgeEvents();

    // Bank
    $("btnBankRefresh").addEventListener("click", () => runAction(loadBank));
    $("btnBankExport").addEventListener("click", () => runAction(async () => {
      const ver = $("bankVerifiedOnly").checked ? "true" : "false";
      const data = await api(`/api/bank/export?verified_only=${ver}`);
      const blob = new Blob([JSON.stringify(data, null, 2)], { type: "application/json;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `zhs_bank_${new Date().toISOString().slice(0, 10)}.json`;
      a.click();
      URL.revokeObjectURL(a.href);
      localLog("SUCCESS", `已导出本地题库（${data.total || 0} 题）`);
    }));
    $("bankSearch").addEventListener("keydown", (e) => { if (e.key === "Enter") runAction(loadBank); });
    $("bankVerifiedOnly").addEventListener("change", () => runAction(loadBank));

    // Logs
    $("btnExportLogs").addEventListener("click", () => runAction(async () => {
      const resp = await fetch("/api/logs/export");
      if (!resp.ok) throw new Error(`HTTP ${resp.status}`);
      const text = await resp.text();
      const blob = new Blob([text], { type: "text/plain;charset=utf-8" });
      const a = document.createElement("a");
      a.href = URL.createObjectURL(blob);
      a.download = `zhs_diagnostic_${new Date().toISOString().slice(0, 10)}.log`;
      a.click();
      URL.revokeObjectURL(a.href);
      localLog("SUCCESS", "已导出脱敏诊断日志（可直接发送用于排查问题）");
    }));
    $("btnClearLogs").addEventListener("click", () => { $("logBody").innerHTML = ""; });
  }

  async function init() {
    bindEvents();
    try {
      const [health, cfg, st, logs, auto] = await Promise.all([
        api("/api/health"),
        api("/api/config"),
        api("/api/status"),
        api("/api/logs?limit=80"),
        api("/api/autopilot"),
      ]);
      if (health && health.version) {
        $("appVersionTag").textContent = `v${health.version}`;
      }
      fillConfigForm(cfg);
      $("qAutoPilot").checked = auto.enabled !== false;
      renderStatus(st);
      (logs.items || []).forEach(appendLog);
    } catch (err) {
      localLog("ERROR", `初始化加载失败：${err.message}`);
    }
    connectWS();
  }

  init();
})();
