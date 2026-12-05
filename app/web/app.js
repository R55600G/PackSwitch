/* ==========================================================================
   PackSwitch — Interactive Controller
   ========================================================================== */

(() => {
  "use strict";

  const QUICK_TARGETS = ["26.3", "26.1.2", "1.21.11", "1.21.4", "1.21.1", "1.20.1", "1.16.5", "1.12.2", "1.8.9", "1.7.10"];

  const state = {
    versions: [],
    versionById: {},
    outputDir: "",
    minecraftDirs: [],
    queue: [],
    selectedId: null,
    modalMode: "target",
    options: {
      outputFormat: "zip",
      shaderPolicy: "auto",
      guiLight: "none",
      skipEmptySprites: true,
      sanitizeJson: true,
    },
    dragDepth: 0,
  };

  const $ = (id) => document.getElementById(id);

  function showToast(msg, kind = "ok") {
    const host = $("toastHost");
    const el = document.createElement("div");
    el.className = `toast ${kind}`;
    el.textContent = msg;
    host.appendChild(el);
    setTimeout(() => {
      el.style.transition = "opacity 0.2s ease, transform 0.2s ease";
      el.style.opacity = "0";
      el.style.transform = "translateY(-6px)";
      setTimeout(() => el.remove(), 220);
    }, 3000);
  }

  function formatBytes(bytes) {
    if (!bytes) return "0 B";
    const units = ["B", "KB", "MB", "GB"];
    let i = 0;
    let val = bytes;
    while (val >= 1024 && i < units.length - 1) {
      val /= 1024;
      i++;
    }
    return `${val.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
  }

  async function api(url, opts = {}) {
    const resp = await fetch(url, opts);
    const data = await resp.json().catch(() => ({}));
    if (!resp.ok) {
      throw new Error(data.detail || `请求失败 (${resp.status})`);
    }
    return data;
  }

  function initTheme() {
    const saved = localStorage.getItem("packswitch_theme");
    const prefersDark = window.matchMedia && window.matchMedia("(prefers-color-scheme: dark)").matches;
    applyTheme(saved || (prefersDark ? "dark" : "light"));

    $("btnThemeToggle").addEventListener("click", () => {
      const cur = document.documentElement.getAttribute("data-theme");
      applyTheme(cur === "dark" ? "light" : "dark");
    });
  }

  function applyTheme(theme) {
    document.documentElement.setAttribute("data-theme", theme);
    localStorage.setItem("packswitch_theme", theme);
    $("icSun").classList.toggle("hidden", theme === "dark");
    $("icMoon").classList.toggle("hidden", theme !== "dark");
    if (window.pywebview?.api?.set_window_theme) {
      window.pywebview.api.set_window_theme(theme).catch(() => {});
    }
  }

  async function bootstrap() {
    initTheme();
    bindUIEvents();
    bindDragAndDrop();

    try {
      const [health, verData] = await Promise.all([
        api("/api/health"),
        api("/api/versions"),
      ]);
      state.outputDir = health.output_dir || "";
      state.minecraftDirs = health.minecraft_dirs || [];
      $("outputDirDisplay").textContent = state.outputDir;

      state.versions = verData.versions || [];
      state.versionById = {};
      for (const v of state.versions) {
        state.versionById[v.id] = v;
      }
      renderQuickPresets();
    } catch (err) {
      showToast(`服务连接异常: ${err.message}`, "err");
    }
  }

  async function addPackByPath(filePath) {
    try {
      const info = await api("/api/inspect", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ path: filePath }),
      });
      enqueueInspectedPack(info);
    } catch (err) {
      showToast(`导入失败：${err.message}`, "err");
    }
  }

  async function addPackByUpload(file) {
    const fd = new FormData();
    fd.append("file", file);
    try {
      const info = await api("/api/upload", { method: "POST", body: fd });
      enqueueInspectedPack(info);
    } catch (err) {
      showToast(`上传解析失败：${err.message}`, "err");
    }
  }

  function enqueueInspectedPack(info) {
    const existing = state.queue.find((q) => q.info.path === info.path);
    if (existing) {
      selectItem(existing.id);
      showToast(`「${info.name}」已在列表中`);
      return;
    }

    const defaultTarget = info.detected_version === "26.3" ? "1.20.1" : "26.3";
    const item = {
      id: `p_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`,
      info,
      fromVersion: "auto",
      toVersion: defaultTarget,
      status: "idle",
      jobId: null,
      jobState: null,
    };
    state.queue.push(item);
    selectItem(item.id);
    showToast(`已导入「${info.name}」· 识别为 MC ${info.detected_version}`);
  }

  window.__onNativeFileDrop = async (paths) => {
    hideDragOverlay();
    if (!Array.isArray(paths) || !paths.length) return;
    for (const p of paths) {
      await addPackByPath(p);
    }
  };

  function showDragOverlay() { $("dragOverlay").classList.add("visible"); }
  function hideDragOverlay() {
    state.dragDepth = 0;
    $("dragOverlay").classList.remove("visible");
  }

  function bindDragAndDrop() {
    window.addEventListener("dragenter", (e) => {
      e.preventDefault();
      state.dragDepth++;
      showDragOverlay();
    });
    window.addEventListener("dragover", (e) => {
      e.preventDefault();
      if (e.dataTransfer) e.dataTransfer.dropEffect = "copy";
    });
    window.addEventListener("dragleave", (e) => {
      e.preventDefault();
      state.dragDepth = Math.max(0, state.dragDepth - 1);
      if (state.dragDepth === 0) hideDragOverlay();
    });
    window.addEventListener("dragend", hideDragOverlay);
    window.addEventListener("blur", hideDragOverlay);
    window.addEventListener("drop", async (e) => {
      e.preventDefault();
      hideDragOverlay();

      const rawFiles = e.dataTransfer?.files;
      // Fast-path for Windows Edge WebView2: directly forward native CoreWebView2File handles
      // with zero DOM serialization and instant overlay dismissal.
      if (
        window.pywebview?.platform === "edgechromium" &&
        window.chrome?.webview?.postMessageWithAdditionalObjects &&
        window.pywebview?.api?.consume_dropped_paths
      ) {
        if (rawFiles && rawFiles.length) {
          try {
            window.chrome.webview.postMessageWithAdditionalObjects("FilesDropped", rawFiles);
            const paths = await window.pywebview.api.consume_dropped_paths();
            if (Array.isArray(paths) && paths.length) {
              for (const p of paths) await addPackByPath(p);
              return;
            }
          } catch {
            // Fall through to upload fallback for zip files
          }
        }
        const zipFiles = Array.from(rawFiles || []).filter(
          (f) => f.size > 0 && f.name.toLowerCase().endsWith(".zip")
        );
        for (const f of zipFiles) await addPackByUpload(f);
        return;
      }

      if (window.pywebview) return;
      const files = Array.from(rawFiles || []);
      for (const f of files) await addPackByUpload(f);
    });
  }

  function getSelectedItem() {
    return state.queue.find((q) => q.id === state.selectedId) || null;
  }

  function selectItem(id) {
    state.selectedId = id;
    renderAll();
  }

  function removeItem(id) {
    const idx = state.queue.findIndex((q) => q.id === id);
    if (idx === -1) return;
    state.queue.splice(idx, 1);
    if (state.selectedId === id) {
      state.selectedId = state.queue[idx]?.id || state.queue[idx - 1]?.id || null;
    }
    renderAll();
  }

  function renderAll() {
    renderQueue();
    renderWorkbench();
  }

  function renderQueue() {
    const list = $("queueList");
    const empty = $("sidebarEmpty");
    $("queueCount").textContent = String(state.queue.length);
    $("btnClearQueue").classList.toggle("hidden", state.queue.length === 0);

    Array.from(list.querySelectorAll(".queue-item")).forEach((n) => n.remove());

    if (state.queue.length === 0) {
      empty.classList.remove("hidden");
      return;
    }
    empty.classList.add("hidden");

    for (const item of state.queue) {
      const el = document.createElement("div");
      el.className = `queue-item${item.id === state.selectedId ? " active" : ""}`;
      el.addEventListener("click", () => selectItem(item.id));

      const srcLabel = item.fromVersion === "auto" ? item.info.detected_version : item.fromVersion;
      const thumbHtml = item.info.icon_data_url
        ? `<img src="${item.info.icon_data_url}" alt="" />`
        : `<svg width="20" height="20" viewBox="0 0 28 28" fill="none" stroke="currentColor" stroke-width="1.6" style="opacity:0.45"><path d="M14 4L24 9.5V18.5L14 24L4 18.5V9.5L14 4Z"/></svg>`;

      el.innerHTML = `
        <div class="qi-thumb">${thumbHtml}</div>
        <div class="qi-body">
          <div class="qi-name" title="${escapeHtml(item.info.name)}">${escapeHtml(item.info.name)}</div>
          <div class="qi-meta">
            <span class="qi-status-dot ${item.status}"></span>
            <span>${escapeHtml(srcLabel)} → ${escapeHtml(item.toVersion)}</span>
            <span>·</span>
            <span>${formatBytes(item.info.size_bytes)}</span>
          </div>
        </div>
        <button class="qi-remove" type="button" title="移除">
          <svg width="13" height="13" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round">
            <line x1="4" y1="4" x2="12" y2="12"/><line x1="12" y1="4" x2="4" y2="12"/>
          </svg>
        </button>
      `;

      el.querySelector(".qi-remove").addEventListener("click", (e) => {
        e.stopPropagation();
        removeItem(item.id);
      });

      list.appendChild(el);
    }
  }

  function renderWorkbench() {
    const item = getSelectedItem();
    const hasItem = Boolean(item);
    $("heroView").classList.toggle("hidden", hasItem);
    $("workbenchView").classList.toggle("hidden", !hasItem);
    if (!item) return;

    const info = item.info;

    if (info.icon_data_url) {
      $("packIconImg").src = info.icon_data_url;
      $("packIconImg").classList.remove("hidden");
      $("packIconFallback").classList.add("hidden");
    } else {
      $("packIconImg").classList.add("hidden");
      $("packIconFallback").classList.remove("hidden");
    }

    $("packTitle").textContent = info.name;
    $("packDesc").textContent = info.description || info.path;
    $("packDetectedBadge").textContent = `识别为 ${info.detected_version}`;

    const pills = [
      { text: `${formatBytes(info.size_bytes)}` },
      { text: `${info.texture_count} 张贴图` },
      { text: `${info.model_count} 个模型` },
    ];
    if (info.sound_count > 0) pills.push({ text: `${info.sound_count} 个音效` });
    if (info.has_optifine || info.has_mcpatcher) {
      pills.push({ text: info.has_mcpatcher ? "MCPatcher / CIT" : "OptiFine / CIT", cls: "indigo" });
    }
    if (info.has_shaders) {
      pills.push({ text: `${info.shader_count} 个着色器`, cls: "amber" });
    }
    $("packStatsRow").innerHTML = pills
      .map((p) => `<span class="stat-item ${p.cls || ""}">${escapeHtml(p.text)}</span>`)
      .join("");

    const warnBox = $("packWarningsBox");
    if (info.warnings && info.warnings.length > 0) {
      warnBox.innerHTML = info.warnings.map((w) => `<div>• ${escapeHtml(w)}</div>`).join("");
      warnBox.classList.remove("hidden");
    } else {
      warnBox.classList.add("hidden");
    }

    const effectiveFromId = item.fromVersion === "auto" ? info.detected_version : item.fromVersion;
    const fromObj = state.versionById[effectiveFromId];
    const toObj = state.versionById[item.toVersion];

    if (item.fromVersion === "auto") {
      $("sourceVerValue").textContent = `自动 · ${info.detected_version}`;
      $("sourceVerSub").textContent = `${fromObj ? fromObj.group : ""} · format ${fromObj ? fromObj.format_label : "?"}`;
    } else {
      $("sourceVerValue").textContent = item.fromVersion;
      $("sourceVerSub").textContent = `${fromObj ? fromObj.group : ""} · format ${fromObj ? fromObj.format_label : "?"}`;
    }

    $("targetVerValue").textContent = item.toVersion;
    $("targetVerSub").textContent = `${toObj ? toObj.group : ""} · format ${toObj ? toObj.format_label : "?"}`;

    const pill = $("directionPill");
    if (fromObj && toObj) {
      if (toObj.order > fromObj.order) {
        pill.textContent = `升级迁移 · ${fromObj.id} → ${toObj.id}`;
        pill.className = "direction-badge upgrade";
      } else if (toObj.order < fromObj.order) {
        pill.textContent = `降级兼容 · ${fromObj.id} → ${toObj.id}`;
        pill.className = "direction-badge downgrade";
      } else {
        pill.textContent = `同版本规范修复 · ${toObj.id}`;
        pill.className = "direction-badge normalize";
      }
    }

    Array.from($("quickTargetChips").children).forEach((btn) => {
      btn.classList.toggle("active", btn.dataset.ver === item.toVersion);
    });

    const isRunning = item.status === "running";
    $("btnConvertCurrent").disabled = isRunning;
    $("btnConvertCurrentText").textContent = isRunning
      ? "正在转换中…"
      : item.status === "done"
      ? "重新转换材质包"
      : "开始转换材质包";

    const showBatch = state.queue.length > 1;
    $("btnConvertAll").classList.toggle("hidden", !showBatch);
    $("convertAllCount").textContent = String(state.queue.length);
    $("btnConvertAll").disabled = state.queue.some((q) => q.status === "running");

    renderJobCard(item);
  }

  function renderJobCard(item) {
    const card = $("jobCard");
    if (!item.jobState) {
      card.classList.add("hidden");
      return;
    }
    card.classList.remove("hidden");

    const j = item.jobState;
    const isRun = j.status === "running";
    const isDone = j.status === "completed";
    const isFail = j.status === "failed";

    $("jobSpinner").classList.toggle("hidden", !isRun);
    $("jobCheckIcon").classList.toggle("hidden", !isDone);
    $("jobFailIcon").classList.toggle("hidden", !isFail);

    const bar = $("jobProgressBar");
    bar.style.width = `${j.progress || 0}%`;
    bar.className = `progress-fill${isDone ? " done" : isFail ? " fail" : ""}`;
    $("jobPercent").textContent = `${j.progress || 0}%`;

    if (isRun) {
      $("jobTitle").textContent = j.current_step_name || "正在转换…";
      $("jobSubtitle").textContent = j.current_detail || "";
    } else if (isDone && j.result) {
      $("jobTitle").textContent = `转换完成 · ${j.result.from_version} → ${j.result.to_version}`;
      $("jobSubtitle").textContent = `耗时 ${(j.result.elapsed_ms / 1000).toFixed(2)} 秒 · ${j.result.output_path}`;
    } else if (isFail) {
      $("jobTitle").textContent = "转换失败";
      $("jobSubtitle").textContent = j.result?.error || "发生未知错误";
    }

    const actionsEl = $("jobActions");
    if (isDone && j.result) {
      actionsEl.classList.remove("hidden");
      const val = j.result.validation;
      const vp = $("validationPill");
      if (val) {
        if (val.status === "ready") {
          vp.textContent = `✓ 自检通过 (${val.json_checked} JSON · ${val.png_checked} PNG)`;
          vp.className = "validation-badge";
        } else if (val.status === "issues_found") {
          vp.textContent = `✕ 自检发现异常 (${(val.json_errors?.length || 0) + (val.png_errors?.length || 0)} 项)`;
          vp.className = "validation-badge warn";
        } else {
          vp.textContent = `⚠ 自检完成（含提示，${val.json_checked} JSON · ${val.png_checked} PNG）`;
          vp.className = "validation-badge warn";
        }
      }
    } else {
      actionsEl.classList.add("hidden");
    }

    const jw = $("jobWarnings");
    const val = j.result?.validation;
    const valNotes = [];
    if (val?.json_errors?.length) valNotes.push(`JSON 异常：${val.json_errors.slice(0, 3).join("；")}`);
    if (val?.png_errors?.length) valNotes.push(`贴图异常：${val.png_errors.slice(0, 3).join("；")}`);
    if (val?.path_warnings?.length) valNotes.push(`路径提示（${val.path_warnings.length} 项）：${val.path_warnings.slice(0, 3).join("、")}`);
    const warns = [...(j.result?.notes || []), ...(j.result?.warnings || []), ...valNotes];
    if (!isRun && warns.length > 0) {
      jw.innerHTML = warns.map((w) => `<div>• ${escapeHtml(w)}</div>`).join("");
      jw.classList.remove("hidden");
    } else {
      jw.classList.add("hidden");
    }

    const tl = $("jobTimeline");
    const steps = j.result?.steps_log || j.steps || [];
    tl.innerHTML = steps
      .map(
        (s) => `
      <div class="tl-item">
        <span class="tl-num">${String(s.step).padStart(2, "0")}</span>
        <span class="tl-name">${escapeHtml(s.name)}</span>
        <span class="tl-detail" title="${escapeHtml(s.detail)}">${escapeHtml(s.detail)}</span>
      </div>`
      )
      .join("");
    tl.scrollTop = tl.scrollHeight;
  }

  function renderQuickPresets() {
    const host = $("quickTargetChips");
    host.innerHTML = "";
    for (const vid of QUICK_TARGETS) {
      if (!state.versionById[vid]) continue;
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "qp-chip";
      btn.dataset.ver = vid;
      btn.textContent = vid === "26.3" ? "26.3 最新" : vid;
      btn.addEventListener("click", () => {
        const item = getSelectedItem();
        if (!item) return;
        item.toVersion = vid;
        renderAll();
      });
      host.appendChild(btn);
    }
  }

  function openVersionModal(mode) {
    const item = getSelectedItem();
    if (!item) return;
    state.modalMode = mode;
    $("modalTitle").textContent = mode === "source" ? "选择当前版本" : "选择目标版本";
    $("modalAutoRow").classList.toggle("hidden", mode !== "source");
    $("versionSearchInput").value = "";
    renderVersionGrid("");
    $("versionModal").classList.remove("hidden");
    setTimeout(() => $("versionSearchInput").focus(), 40);
  }

  function closeVersionModal() { $("versionModal").classList.add("hidden"); }

  function renderVersionGrid(query) {
    const host = $("versionGridHost");
    const item = getSelectedItem();
    const curVal = item ? (state.modalMode === "source" ? item.fromVersion : item.toVersion) : "";
    const q = query.trim().toLowerCase();

    const buckets = [
      { title: "26.x 最新时代（2026 年度版）", filter: (v) => v.order >= 260 },
      { title: "1.21.x 现代架构（物品定义 / 装备 / 天体）", filter: (v) => v.order >= 240 && v.order < 260 },
      { title: "1.20.x GUI 精灵切片时代", filter: (v) => v.order >= 230 && v.order < 240 },
      { title: "1.17 – 1.19.4 图集与洞穴更新", filter: (v) => v.order >= 200 && v.order < 230 },
      { title: "1.13 – 1.16.5 扁平化与箱子更新", filter: (v) => v.order >= 160 && v.order < 200 },
      { title: "1.7 – 1.12.2 经典旧版", filter: (v) => v.order < 160 },
    ];

    host.innerHTML = "";
    for (const b of buckets) {
      const matches = state.versions.filter(
        (v) => b.filter(v) && (!q || v.id.toLowerCase().includes(q) || v.group.toLowerCase().includes(q))
      );
      if (!matches.length) continue;

      const sec = document.createElement("div");
      sec.innerHTML = `<div class="era-heading">${escapeHtml(b.title)}</div><div class="ver-grid"></div>`;
      const grid = sec.querySelector(".ver-grid");

      for (const v of matches) {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `ver-item${curVal === v.id ? " selected" : ""}`;
        btn.innerHTML = `
          <div>
            <div class="ver-item-id">${escapeHtml(v.id)}</div>
            <div class="ver-item-meta">${escapeHtml(v.is_snapshot ? "预览版" : v.release_date || v.group)}</div>
          </div>
          <span class="ver-tag">F${escapeHtml(v.format_label)}</span>
        `;
        btn.addEventListener("click", () => {
          if (item) {
            if (state.modalMode === "source") item.fromVersion = v.id;
            else item.toVersion = v.id;
            renderAll();
          }
          closeVersionModal();
        });
        grid.appendChild(btn);
      }
      host.appendChild(sec);
    }

    $("btnSelectAuto").classList.toggle("selected", curVal === "auto");
  }

  async function startConversionForItem(item) {
    if (!item || item.status === "running") return;
    item.status = "running";
    item.jobState = {
      status: "running",
      progress: 4,
      current_step_name: "正在启动转换任务",
      current_detail: `${item.info.name} → MC ${item.toVersion}`,
      steps: [],
      result: null,
    };
    renderAll();

    try {
      const resp = await api("/api/convert", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          source_path: item.info.path,
          from_version: item.fromVersion,
          to_version: item.toVersion,
          output_dir: state.outputDir || null,
          output_as_folder: state.options.outputFormat === "folder",
          shader_policy: state.options.shaderPolicy,
          gui_light: state.options.guiLight,
          skip_empty_sprites: state.options.skipEmptySprites,
          sanitize_json: state.options.sanitizeJson,
        }),
      });
      item.jobId = resp.job_id;
      await pollJob(item);
    } catch (err) {
      item.status = "fail";
      item.jobState = { status: "failed", progress: 0, result: { error: err.message }, steps: [] };
      renderAll();
      showToast(`转换失败：${err.message}`, "err");
    }
  }

  async function pollJob(item) {
    while (item.jobId) {
      await new Promise((r) => setTimeout(r, 120));
      if (!state.queue.includes(item)) return;
      try {
        const js = await api(`/api/jobs/${item.jobId}`);
        if (!state.queue.includes(item)) return;
        item.jobState = js;
        if (js.status === "completed") {
          item.status = "done";
          renderAll();
          showToast(`「${item.info.name}」已成功转换为 MC ${item.toVersion}`);
          return;
        }
        if (js.status === "failed") {
          item.status = "fail";
          renderAll();
          showToast(`转换失败：${js.result?.error || "未知错误"}`, "err");
          return;
        }
        if (state.selectedId === item.id) renderJobCard(item);
      } catch {
        item.status = "fail";
        renderAll();
        return;
      }
    }
  }

  async function pickNativeDialog(mode) {
    try {
      const res = await api("/api/dialog/pick", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ mode }),
      });
      return res.paths || [];
    } catch (err) {
      if (mode === "files") {
        $("hiddenFileInput").click();
        return [];
      }
      showToast(`打开选择器失败: ${err.message}`, "err");
      return [];
    }
  }

  function bindUIEvents() {
    const pickZips = async () => {
      const paths = await pickNativeDialog("files");
      for (const p of paths) await addPackByPath(p);
    };
    const pickFolder = async () => {
      const paths = await pickNativeDialog("folder");
      for (const p of paths) await addPackByPath(p);
    };

    $("btnAddFiles").addEventListener("click", pickZips);
    $("heroBtnZip").addEventListener("click", pickZips);
    $("btnSidebarAdd").addEventListener("click", pickZips);
    $("btnAddFolder").addEventListener("click", pickFolder);
    $("heroBtnFolder").addEventListener("click", pickFolder);

    $("hiddenFileInput").addEventListener("change", async (e) => {
      const files = Array.from(e.target.files || []);
      for (const f of files) await addPackByUpload(f);
      e.target.value = "";
    });

    $("btnClearQueue").addEventListener("click", () => {
      state.queue = [];
      state.selectedId = null;
      renderAll();
    });

    $("btnOpenOutputDir").addEventListener("click", async () => {
      if (!state.outputDir) return;
      try {
        await api("/api/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: state.outputDir, select: false }),
        });
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    $("btnChangeOutputDir").addEventListener("click", async () => {
      const paths = await pickNativeDialog("output_dir");
      if (paths.length) {
        state.outputDir = paths[0];
        $("outputDirDisplay").textContent = state.outputDir;
        showToast("已更改输出目录");
      }
    });

    $("btnPickSource").addEventListener("click", () => openVersionModal("source"));
    $("btnPickTarget").addEventListener("click", () => openVersionModal("target"));
    $("btnCloseModal").addEventListener("click", closeVersionModal);
    $("versionModal").addEventListener("click", (e) => {
      if (e.target === $("versionModal")) closeVersionModal();
    });
    $("versionSearchInput").addEventListener("input", (e) => renderVersionGrid(e.target.value));
    $("btnSelectAuto").addEventListener("click", () => {
      const item = getSelectedItem();
      if (item) {
        item.fromVersion = "auto";
        renderAll();
      }
      closeVersionModal();
    });
    window.addEventListener("keydown", (e) => {
      if (e.key === "Escape") closeVersionModal();
    });

    $("btnSwapVersions").addEventListener("click", () => {
      const item = getSelectedItem();
      if (!item) return;
      const btn = $("btnSwapVersions");
      btn.classList.add("spun");
      setTimeout(() => btn.classList.remove("spun"), 330);

      const curFrom = item.fromVersion === "auto" ? item.info.detected_version : item.fromVersion;
      const curTo = item.toVersion;
      item.fromVersion = curTo;
      item.toVersion = curFrom;
      renderAll();
    });

    $("btnToggleOptions").addEventListener("click", () => {
      const body = $("optionsBody");
      const isCollapsed = body.classList.toggle("collapsed");
      $("btnToggleOptions").setAttribute("aria-expanded", String(!isCollapsed));
      $("optionsChevron").style.transform = isCollapsed ? "rotate(0deg)" : "rotate(180deg)";
    });

    document.querySelectorAll(".segmented").forEach((group) => {
      const optKey = group.dataset.opt;
      group.querySelectorAll(".seg-btn").forEach((btn) => {
        btn.addEventListener("click", () => {
          group.querySelectorAll(".seg-btn").forEach((b) => b.classList.remove("active"));
          btn.classList.add("active");
          state.options[optKey] = btn.dataset.val;
        });
      });
    });

    $("optSkipEmpty").addEventListener("change", (e) => {
      state.options.skipEmptySprites = e.target.checked;
    });
    $("optSanitizeJson").addEventListener("change", (e) => {
      state.options.sanitizeJson = e.target.checked;
    });

    $("btnConvertCurrent").addEventListener("click", () => {
      startConversionForItem(getSelectedItem());
    });

    $("btnConvertAll").addEventListener("click", async () => {
      const target = getSelectedItem()?.toVersion;
      const snapshot = [...state.queue];
      let okCount = 0;
      let failCount = 0;
      for (const item of snapshot) {
        if (!state.queue.includes(item)) continue;
        if (target && item.status === "idle") item.toVersion = target;
        await startConversionForItem(item);
        if (item.status === "done") okCount++;
        else if (item.status === "fail") failCount++;
      }
      if (failCount === 0) {
        showToast(`全部 ${okCount} 个材质包转换完成`);
      } else {
        showToast(`批量转换结束：成功 ${okCount} 个，失败 ${failCount} 个`, "err");
      }
    });

    $("btnRevealOutput").addEventListener("click", async () => {
      const outPath = getSelectedItem()?.jobState?.result?.output_path;
      if (!outPath) return;
      try {
        await api("/api/open", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ path: outPath, select: true }),
        });
      } catch (err) {
        showToast(err.message, "err");
      }
    });

    $("btnInstallGame").addEventListener("click", async () => {
      const outPath = getSelectedItem()?.jobState?.result?.output_path;
      if (!outPath) return;
      try {
        const res = await api("/api/install-to-game", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ pack_path: outPath }),
        });
        if (res.ok) showToast("已一键安装到游戏材质包目录！");
      } catch (err) {
        showToast(`安装失败：${err.message}`, "err");
      }
    });

    const watermarkLink = $("authorWatermark");
    if (watermarkLink) {
      watermarkLink.addEventListener("click", async (e) => {
        e.preventDefault();
        const url = watermarkLink.getAttribute("href");
        if (!url) return;
        try {
          await api("/api/open-url", {
            method: "POST",
            headers: { "Content-Type": "application/json" },
            body: JSON.stringify({ url }),
          });
        } catch {
          window.open(url, "_blank", "noopener,noreferrer");
        }
      });
    }
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  document.addEventListener("DOMContentLoaded", bootstrap);
})();
