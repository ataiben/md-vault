/* MD-Vault Desktop Frontend Controller */
(function () {
  "use strict";

  const state = {
    vaultName: "我的账号密码库",
    vaultPath: "",
    vaultVersion: 2,
    categories: [],
    entries: [],
    tagCounts: {},
    savedTags: {},
    editingCustomFields: null,
    recentIds: [],
    selectedContact: "",
    checkedBindings: new Set(),
    globalSearchEnabled: false,
    globalSearchSupported: false,
    globalSearchActive: false,
    filterType: "all", // "all" | "favorite" | "health" | "category" | "expiry"
    today: localDay(),
    filterCategory: "",
    filterTag: "",
    searchQuery: "",
    selectedId: null,
    mode: "view", // "view" | "edit"
    editorSession: null,
    vaultSession: 0,
    revealedSecrets: new Map(),
    totpTimer: null,
    totpState: null,
    healthReport: null,
    appVersion: "",
    autoCheckUpdates: true,
    autoLockMinutes: 15,
    lockOnMinimize: false,
    lastActivityAt: Date.now(),
    lockingInProgress: false,
    updateInfo: null,
    startupUpdateChecked: false,
  };

  const $ = (id) => document.getElementById(id);

  function api() {
    if (window.pywebview && window.pywebview.api) {
      return window.pywebview.api;
    }
    throw new Error("桌面桥接接口尚未就绪");
  }

  function escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  }

  function showToast(message, type = "info") {
    const container = $("toast-container");
    const el = document.createElement("div");
    el.className = `toast ${type}`;
    el.textContent = message;
    container.appendChild(el);
    setTimeout(() => {
      el.style.opacity = "0";
      el.style.transition = "opacity 0.25s ease";
      setTimeout(() => el.remove(), 260);
    }, 2800);
  }

  function pickAvatarLabel(entry) {
    const combined = `${entry.platform || ""} ${entry.title || ""} ${entry.category || ""}`.toLowerCase();
    if (combined.includes("apple") || combined.includes("icloud") || combined.includes("苹果")) return "🍎";
    if (
      combined.includes("mail") ||
      combined.includes("outlook") ||
      combined.includes("邮箱") ||
      combined.includes("qq") ||
      combined.includes("163")
    ) {
      return "✉️";
    }
    if (combined.includes("github") || combined.includes("aws") || combined.includes("开发") || combined.includes("云")) {
      return "💻";
    }
    if (combined.includes("steam") || combined.includes("游戏") || combined.includes("epic")) {
      return "🎮";
    }
    const clean = (entry.platform || entry.title || "?").trim();
    return clean.charAt(0).toUpperCase();
  }

  // ==================== MODAL HELPER ====================
  function openModal({ title, bodyHtml, footerButtons = [], wide = false }) {
    const card = $("modal-card");
    if (card) card.classList.toggle("wide", Boolean(wide));
    $("modal-title").textContent = title;
    $("modal-body").innerHTML = bodyHtml;
    $("modal-body").scrollTop = 0;
    const footer = $("modal-footer");
    footer.innerHTML = "";
    footerButtons.forEach((btnCfg) => {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = `btn ${btnCfg.className || "btn-ghost"}`;
      btn.textContent = btnCfg.label;
      btn.addEventListener("click", () => {
        if (btnCfg.onClick) btnCfg.onClick();
      });
      footer.appendChild(btn);
    });
    $("modal-overlay").classList.remove("hidden");
  }

  function closeModal(returnFocus = true) {
    if ($("csv-preview")) api().cancel_csv_import($("csv-preview").dataset.previewId);
    if ($("quick-query") && state.globalSearchActive) finishGlobalSearch(returnFocus !== false);
    $("modal-overlay").classList.add("hidden");
    const card = $("modal-card");
    if (card) card.classList.remove("wide");
    $("modal-body").innerHTML = "";
    $("modal-footer").innerHTML = "";
  }

  // ==================== SECURITY, AUTO-LOCK & CONFLICT HELPERS ====================
  function isWorkspaceUnlocked() {
    const ws = $("app-workspace");
    return Boolean(ws && !ws.classList.contains("hidden"));
  }

  function syncAutoLockLabel() {
    const labelEl = $("settings-autolock-label");
    if (!labelEl) return;
    if (!state.autoLockMinutes || state.autoLockMinutes <= 0) {
      labelEl.textContent = state.lockOnMinimize ? "仅最小化" : "关闭";
    } else if (state.autoLockMinutes >= 60 && state.autoLockMinutes % 60 === 0) {
      labelEl.textContent = `${state.autoLockMinutes / 60} 小时`;
    } else {
      labelEl.textContent = `${state.autoLockMinutes} 分钟`;
    }
  }

  function clearTotpIntervalOnly() {
    if (state.totpTimer) {
      clearInterval(state.totpTimer);
      state.totpTimer = null;
    }
  }

  function stopTotpTimer() {
    clearTotpIntervalOnly();
    state.totpState = null;
  }

  function formatTotpCode(code) {
    const s = String(code || "").trim();
    if (s.length === 6) return `${s.slice(0, 3)} ${s.slice(3)}`;
    if (s.length === 8) return `${s.slice(0, 4)} ${s.slice(4)}`;
    return s;
  }

  function syncTotpDomElements() {
    const t = state.totpState;
    if (!t || t.noTotp) return;
    const codeEl = $("totp-code-val");
    const countEl = $("totp-countdown-val");
    const fillEl = $("totp-progress-fill");
    if (!codeEl || !countEl || !fillEl) return;
    if (t.error) {
      codeEl.textContent = "配置无效";
      codeEl.classList.add("expiring");
      countEl.textContent = "请检查密钥";
      fillEl.style.width = "0%";
      return;
    }
    const rem = Math.max(0, Number(t.remaining) || 0);
    const period = Math.max(1, Number(t.period) || 30);
    const expiring = rem <= 5;
    codeEl.textContent = formatTotpCode(t.code);
    codeEl.classList.toggle("expiring", expiring);
    countEl.textContent = `${rem}s 后刷新`;
    countEl.classList.toggle("expiring", expiring);
    fillEl.style.width = `${Math.min(100, Math.max(0, (rem / period) * 100))}%`;
    fillEl.classList.toggle("expiring", expiring);
  }

  function ensureTotpInterval(entryId) {
    if (state.totpTimer) return;
    state.totpTimer = setInterval(() => {
      if (
        !isWorkspaceUnlocked() ||
        state.mode !== "view" ||
        state.filterType === "health" ||
        state.selectedId !== entryId
      ) {
        stopTotpTimer();
        return;
      }
      if (!state.totpState || state.totpState.error || state.totpState.noTotp) {
        clearTotpIntervalOnly();
        return;
      }
      state.totpState.remaining = (Number(state.totpState.remaining) || 1) - 1;
      if (state.totpState.remaining <= 0) {
        refreshTotpFromBackend(entryId);
      } else {
        syncTotpDomElements();
      }
    }, 1000);
  }

  async function refreshTotpFromBackend(entryId) {
    try {
      const res = await sessionResult(api().get_entry_totp(entryId));
      if (!res) return;
      if (state.selectedId !== entryId || state.mode !== "view" || state.filterType === "health") {
        return;
      }
      if (res && res.ok) {
        const hadLiveDom = Boolean($("totp-code-val"));
        state.totpState = {
          entryId,
          code: res.code,
          remaining: res.remaining,
          period: res.period,
          digits: res.digits,
          source: res.source || "totp_secret",
          noTotp: false,
          error: null,
        };
        ensureTotpInterval(entryId);
        if (!hadLiveDom) {
          renderRightPane();
        } else {
          syncTotpDomElements();
        }
      } else if (res && res.no_totp) {
        clearTotpIntervalOnly();
        state.totpState = { entryId, noTotp: true, error: null };
      } else {
        clearTotpIntervalOnly();
        state.totpState = {
          entryId,
          noTotp: false,
          error: (res && res.error) || "无效密钥",
        };
        syncTotpDomElements();
      }
    } catch (_) {
      // Ignore transient errors while locked
    }
  }

  function startTotpLoop(entryId) {
    stopTotpTimer();
    refreshTotpFromBackend(entryId);
    ensureTotpInterval(entryId);
  }

  async function importTotpQr(image = null) {
    const input = $("field-2fa");
    const original = input.value;
    const session = state.editorSession;
    const active = () => state.mode === "edit" && state.editorSession === session && !state.lockingInProgress;
    try {
      let pasted = null;
      if (image) {
        if (image.size > 32 * 1024 * 1024) return showToast("图片超过 32 MB，请先裁剪至二维码区域", "error");
        pasted = await new Promise((resolve, reject) => {
          const reader = new FileReader();
          reader.onerror = () => reject(reader.error);
          reader.onload = () => resolve(reader.result.split(",")[1]);
          reader.readAsDataURL(image);
        });
      }
      if (!active()) return;
      const res = await api().import_totp_qr(original, pasted);
      if (!active() || res.cancelled) return;
      if (!res.ok) return showToast(res.error, "error");
      if (input.value !== original) return showToast("内容已更改，请重新导入二维码", "info");
      if (res.replacing && !window.confirm("替换当前动态码密钥？其他恢复信息将保留，保存账号后生效。")) return;
      input.value = res.value;
      updateEditorTotpPreview();
      showToast("已识别动态码，请核对后保存账号", "success");
    } catch (error) {
      if (active()) showToast("读取二维码失败 · " + error.message, "error");
    }
  }

  function addRecoveryCodes() {
    const input = $("field-2fa");
    const append = () => {
      const codes = $("recovery-input").value.split(/\r?\n/).map(line => line.trim()).filter(Boolean);
      if (!codes.length) return showToast("请填写恢复码，每行一条", "error");
      if (codes.some(code => /otpauth:\/\/|^- \[[ x]\]|^(?:totp|otp|2fa|secret|动态码|密钥)\s*[:：=]/i.test(code))) {
        return showToast("这里只需粘贴恢复码，请移除动态码配置和清单标记", "error");
      }
      const existing = new Set(input.value.split("\n").map(line => line.trim().replace(/^- \[[ x]\] /i, "")));
      const additions = [...new Set(codes)].filter(code => !existing.has(code));
      if (!additions.length) return showToast("这些恢复码已经在列表中", "info");
      input.value = [input.value.trim(), ...additions.map(code => "- [ ] " + code)].filter(Boolean).join("\n");
      closeModal();
      updateEditorTotpPreview();
      showToast("已添加 " + additions.length + " 条恢复码，保存账号后生效", "success");
    };
    openModal({
      title: "添加一次性恢复码",
      bodyHtml: '<div class="form-group"><label for="recovery-input">每行一条，重复项会跳过。使用后可在账号详情中标记。</label>' +
        '<textarea id="recovery-input" rows="7" autocomplete="off" spellcheck="false"></textarea></div>',
      footerButtons: [
        { label: "取消", onClick: closeModal },
        { label: "添加到账号", className: "btn-primary", onClick: append },
      ],
    });
    $("recovery-input").focus();
  }

  async function updateEditorTotpPreview() {
    const inputEl = $("field-2fa");
    const previewEl = $("totp-editor-preview");
    if (!inputEl || !previewEl) return;
    const val = inputEl.value.trim();
    if (!val) {
      previewEl.classList.add("hidden");
      previewEl.innerHTML = "";
      return;
    }
    try {
      const res = await api().preview_totp_secret(val);
      if ($("field-2fa").value.trim() !== val) return;
      previewEl.classList.remove("hidden");
      if (res && res.ok) {
        previewEl.innerHTML = `<span style="color:var(--success);font-weight:600">✓ 已识别 TOTP 动态码密钥 · 实时验证码：${escapeHtml(
          formatTotpCode(res.code)
        )}</span><span>每 ${Number(res.period) || 30}s 刷新（剩余 ${Number(res.remaining) || 0}s）</span>`;
      } else if (res && res.invalid_uri) {
        previewEl.innerHTML = `<span style="color:var(--danger);font-weight:600">✕ ${escapeHtml(
          res.error || "otpauth:// 链接格式无效"
        )}</span><span>请检查链接中的 secret 参数</span>`;
      } else {
        previewEl.innerHTML = `<span style="color:var(--text-muted)">ℹ 将作为加密备用恢复码保存（如需自动生成 6 位动态码，可填入 Base32 密钥或 otpauth:// 链接）</span>`;
      }
    } catch (_) {
      previewEl.classList.add("hidden");
    }
  }

  async function updateStrengthMeter(password, wrapId, fillId, hintId) {
    const wrap = $(wrapId);
    const fill = $(fillId);
    const hint = $(hintId);
    if (!wrap || !fill || !hint) return;
    if (!password) {
      wrap.classList.add("hidden");
      return;
    }
    wrap.classList.remove("hidden");
    try {
      const res = await api().check_password_strength(password, "");
      if (!res || !res.ok) return;
      const pctMap = { 0: 14, 1: 32, 2: 58, 3: 82, 4: 100 };
      const colorMap = {
        0: "var(--danger)",
        1: "var(--danger)",
        2: "var(--warning)",
        3: "var(--accent)",
        4: "var(--success)",
      };
      const sc = Number(res.score) || 0;
      fill.style.width = `${pctMap[sc] || 20}%`;
      fill.style.backgroundColor = colorMap[sc] || "var(--accent)";
      const warnText =
        res.warnings && res.warnings.length > 0
          ? res.warnings[0]
          : `约 ${res.entropy_bits} bits 熵值`;
      hint.innerHTML = `<span style="color:${colorMap[sc]};font-weight:600">强度：${escapeHtml(
        res.label
      )}</span><span>${escapeHtml(warnText)}</span>`;
    } catch (_) {
      wrap.classList.add("hidden");
    }
  }

  function clearEditorSecrets() {
    state.editorSession = null;
    $("field-password").value = "";
    $("field-2fa").value = "";
    $("login-options").replaceChildren();
    $("field-private-notes").value = "";
    $("private-rows").replaceChildren();
    $("qa-rows-container").replaceChildren();
    $("totp-editor-preview").textContent = "";
  }

  function clearSensitiveDomInputs() {
    clearEditorSecrets();
    [
      "unlock-password",
      "create-password",
      "create-password-confirm",
    ].forEach((id) => {
      const el = $(id);
      if (el) el.value = "";
    });
    const detailEl = $("detail-view");
    if (detailEl) detailEl.innerHTML = "";
    const healthEl = $("health-view");
    if (healthEl) healthEl.innerHTML = "";
  }

  // pywebview can deliver a completed operation after a lock or vault switch.
  async function sessionResult(pending) {
    const session = state.vaultSession;
    const result = await pending;
    return session === state.vaultSession && !state.lockingInProgress ? result : null;
  }

  async function lockWorkspaceWithReason(reason = "密码库已安全锁定", backendLocked = false) {
    if (state.lockingInProgress) return;
    state.lockingInProgress = true;
    try {
      closeModal();
      closeSettingsPopover();
      clearVaultView();
      const status = await (backendLocked ? api().get_status() : api().lock_vault());
      renderAuthStatus(status);
      if (reason) showToast(reason, "info");
    } catch (error) {
      showToast("锁定状态确认失败，请重新启动客户端 · " + error.message, "error");
    } finally {
      state.lockingInProgress = false;
    }
  }

  function touchActivity() {
    if (isWorkspaceUnlocked() && !state.lockingInProgress) {
      const mins = Number(state.autoLockMinutes) || 0;
      if (mins > 0 && Date.now() - state.lastActivityAt >= mins * 60 * 1000) {
        checkIdleAutoLock();
        return;
      }
    }
    const now = Date.now();
    if (now - state.lastActivityAt > 1000) {
      state.lastActivityAt = now;
    }
  }

  function checkIdleAutoLock() {
    if (!isWorkspaceUnlocked() || state.lockingInProgress) return;
    const mins = Number(state.autoLockMinutes) || 0;
    if (mins <= 0) return;
    const elapsedMs = Date.now() - state.lastActivityAt;
    if (elapsedMs >= mins * 60 * 1000) {
      lockWorkspaceWithReason(`已超过 ${mins} 分钟未操作，密码库已自动安全锁定`);
    }
  }

  function openFieldChoices(result, retryWithMode) {
    const rows = result.field_conflicts.map((item, index) => `
      <fieldset class="merge-row">
        <legend>${escapeHtml(item.title)} · ${escapeHtml(item.label)}</legend>
        ${["local", "remote"].map(side => `<label>
          <input type="radio" name="choice-${index}" value="${side}">
          <span><strong>${side === "local" ? "当前窗口" : "外部文件"}</strong>
            <span class="merge-value">${escapeHtml(item[side])}</span>
          </span>
        </label>`).join("")}
      </fieldset>`).join("");
    openModal({
      title: "选择要保留的修改", wide: true,
      bodyHtml: `<p class="quick-hint">以下字段在两处都有修改。请逐项选择，其余改动会自动合并。密码、私密字段和恢复信息仅显示是否已设置。</p>
        <div id="merge-choices">${rows}</div>`,
      footerButtons: [
        { label: "取消", onClick: closeModal },
        { label: "合并并保存", className: "btn-primary", onClick: async () => {
          const choices = {};
          for (const [i, field] of result.field_conflicts.entries()) {
            const checked = document.querySelector(`#merge-choices input[name="choice-${i}"]:checked`);
            if (!checked) {
              document.querySelector(`#merge-choices input[name="choice-${i}"]`).focus();
              return showToast("请先为每个冲突字段选择版本", "error");
            }
            choices[field.key] = checked.value;
          }
          closeModal();
          await retryWithMode({ revision: result.revision, choices });
        } },
      ],
    });
  }

  function openConflictModal(result, retryWithMode) {
    if (result.field_conflicts) return openFieldChoices(result, retryWithMode);
    const syncBtn = $("btn-sync-external");
    if (syncBtn) syncBtn.classList.remove("hidden");

    openModal({
      title: "⚠️ 检测到外部文件修改冲突",
      wide: true,
      bodyHtml: `
        <p style="font-size:13px;line-height:1.65;color:var(--text-primary);margin-bottom:10px">
          ${escapeHtml(result.error)}
        </p>
        <div style="font-size:12.5px;line-height:1.6;color:var(--text-secondary);background:var(--bg-elevated);border:1px solid var(--border-subtle);border-radius:var(--radius-sm);padding:10px 12px">
          <div>• <strong>智能合并并保存（推荐）</strong>：保留双方独立修改的字段。遇到同一字段冲突或一方删除、另一方修改，会先让您选择。</div>
          <div>• <strong>强制覆盖文件</strong>：先将外部版本自动备份至 <code>.vault_backups/</code>，再写入当前窗口数据。</div>
          <div>• <strong>重新加载外部版本</strong>：放弃本次未落盘修改，同步读取磁盘最新文件。</div>
        </div>
      `,
      footerButtons: [
        {
          label: "重新加载外部版本",
          className: "btn-ghost",
          onClick: async () => {
            closeModal();
            const res = await sessionResult(api().reload_from_disk());
            if (!res) return;
            if (res.ok) {
              showToast("已重新加载外部最新 .md 文件内容", "info");
              applyUnlockedState(res, state.selectedId);
            } else {
              showToast(res.error || "重新加载失败", "error");
            }
          },
        },
        {
          label: "强制覆盖文件",
          className: "btn-danger-ghost",
          onClick: async () => {
            closeModal();
            await retryWithMode("overwrite");
          },
        },
        {
          label: "智能合并并保存",
          className: "btn-primary",
          onClick: async () => {
            closeModal();
            await retryWithMode("merge");
          },
        },
      ],
    });
  }

  // ==================== BOOT & AUTH ====================
  function syncThemeLabel() {
    const labelEl = $("settings-theme-label");
    if (labelEl) {
      const cur = document.documentElement.getAttribute("data-theme") || "dark";
      labelEl.textContent = cur === "light" ? "浅色" : "深色";
    }
  }

  function closeSettingsPopover() {
    const pop = $("settings-popover");
    const btn = $("btn-sidebar-settings");
    if (pop) pop.classList.add("hidden");
    if (btn) btn.classList.remove("active");
  }

  function renderUpdateIndicators() {
    const verText = state.appVersion ? `v${state.appVersion}` : "…";
    const authBtn = $("btn-auth-update");
    const menuBadge = $("topbar-update-label");
    const sidebarBadge = $("sidebar-version-badge");
    const hasUpd = Boolean(state.updateInfo && state.updateInfo.has_update);

    if (authBtn) {
      authBtn.classList.toggle("has-update", hasUpd);
      authBtn.textContent = hasUpd
        ? `⬆ 新版 v${state.updateInfo.latest_version}`
        : verText;
      authBtn.title = hasUpd
        ? `发现新版本 v${state.updateInfo.latest_version}，点击一键更新`
        : `当前版本 ${verText} · 点击检查软件更新`;
    }

    if (menuBadge) {
      menuBadge.classList.toggle("has-update", hasUpd);
      menuBadge.textContent = hasUpd
        ? `⬆ v${state.updateInfo.latest_version}`
        : verText;
    }

    if (sidebarBadge) {
      sidebarBadge.classList.toggle("has-update", hasUpd);
      sidebarBadge.textContent = hasUpd
        ? `⬆ 新版 v${state.updateInfo.latest_version}`
        : verText;
    }
  }

  async function runSilentStartupUpdateCheck() {
    if (state.startupUpdateChecked || !state.autoCheckUpdates) return;
    state.startupUpdateChecked = true;
    try {
      const res = await api().check_app_update();
      if (res && res.ok) {
        state.updateInfo = res;
        renderUpdateIndicators();
        if (res.has_update) {
          showToast(
            `发现新版本 v${res.latest_version}，可在左下角「设置」中一键更新`,
            "success"
          );
        }
      }
    } catch (_) {
      // Silent background check: ignore offline errors
    }
  }

  async function refreshBootStatus() {
    try {
      const status = await api().get_status();
      setQuickKey(status.quick_search_shortcut);
      state.globalSearchSupported = status.global_search_supported;
      state.globalSearchEnabled = status.global_search_enabled && state.globalSearchSupported;
      if (state.globalSearchEnabled) {
        const registration = await api().set_quick_search_shortcut(quickKey, true);
        if (!registration.ok) {
          state.globalSearchEnabled = false;
          showToast(registration.error, "error");
        }
      }
      $("btn-quit-app").classList.toggle("hidden", !state.globalSearchEnabled);
      if (status.app_version) state.appVersion = status.app_version;
      if (typeof status.auto_check_updates === "boolean") {
        state.autoCheckUpdates = status.auto_check_updates;
      }
      renderAuthStatus(status);
      if (status.exists && status.quick_unlock?.automatic) await unlockWithDevice();
      renderUpdateIndicators();
      if (state.autoCheckUpdates && !state.startupUpdateChecked) {
        setTimeout(runSilentStartupUpdateCheck, 1200);
      }
    } catch (err) {
      showToast("初始化状态读取失败: " + err.message, "error");
    }
  }

  function clearVaultView() {
    state.vaultSession++;
    $("app-workspace").classList.add("hidden");
    clearSensitiveDomInputs();
    $("entry-editor").reset();
    $("field-id").value = "";
    $("field-category").replaceChildren();
    $("preset-tags-bar").replaceChildren();
    state.categories = [];
    state.savedTags = {};
    state.tagCounts = {};
    state.entries = [];
    state.revealedSecrets.clear();
    state.recentIds = [];
    state.selectedContact = "";
    state.checkedBindings.clear();
    state.selectedId = null;
    state.mode = "view";
    state.filterType = "all";
    state.filterCategory = state.filterTag = "";
    state.healthReport = null;
    state.editingCustomFields = null;
    stopTotpTimer();
    clearSearch();
    $("account-list").replaceChildren();
    $("category-nav-list").replaceChildren();
    $("sidebar-tag-cloud").replaceChildren();
  }

  function renderAuthStatus(status) {
    if (!state.lockingInProgress) clearVaultView();
    if (state.globalSearchActive && state.vaultPath !== status.vault_path) finishGlobalSearch(false);
    if (status.app_version) state.appVersion = status.app_version;
    if (typeof status.auto_check_updates === "boolean") {
      state.autoCheckUpdates = status.auto_check_updates;
    }
    if (typeof status.auto_lock_minutes === "number") {
      state.autoLockMinutes = status.auto_lock_minutes;
    }
    if (typeof status.lock_on_minimize === "boolean") {
      state.lockOnMinimize = status.lock_on_minimize;
    }
    state.vaultPath = status.vault_path || "";
    state.vaultName = status.vault_name || "我的账号密码库";
    $("auth-vault-path").textContent = state.vaultPath;
    const device = status.quick_unlock;
    $("btn-device-settings").classList.toggle("hidden", !device?.label);
    $("btn-device-unlock").classList.toggle("hidden", !device?.enabled);
    $("btn-device-unlock").textContent = device?.enabled ? `使用 ${device.label} 解锁` : "";
    renderUpdateIndicators();
    syncAutoLockLabel();

    $("auth-screen").classList.remove("hidden");
    $("app-workspace").classList.add("hidden");
    $("unlock-error").classList.add("hidden");
    $("create-error").classList.add("hidden");

    if (status.exists) {
      $("unlock-form").classList.remove("hidden");
      $("create-form").classList.add("hidden");
      $("unlock-vault-name").textContent = state.vaultName;
      $("unlock-password").value = "";
      setTimeout(() => $("unlock-password").focus(), 60);
    } else {
      $("unlock-form").classList.add("hidden");
      $("create-form").classList.remove("hidden");
      $("create-password").value = "";
      $("create-password-confirm").value = "";
      if ($("create-pwd-meter")) $("create-pwd-meter").classList.add("hidden");
      setTimeout(() => $("create-password").focus(), 60);
    }
  }

  function applyUnlockedState(res, preferredId = null) {
    if (res.app_version) state.appVersion = res.app_version;
    if (typeof res.auto_check_updates === "boolean") {
      state.autoCheckUpdates = res.auto_check_updates;
    }
    if (typeof res.auto_lock_minutes === "number") {
      state.autoLockMinutes = res.auto_lock_minutes;
    }
    if (typeof res.lock_on_minimize === "boolean") {
      state.lockOnMinimize = res.lock_on_minimize;
    }
    state.lastActivityAt = Date.now();
    state.vaultName = res.vault_name || "我的账号密码库";
    state.vaultVersion = res.vault_version;
    state.vaultPath = res.vault_path || "";
    state.categories = res.categories || [];
    state.entries = res.entries || [];
    state.today = localDay();
    state.tagCounts = res.tag_counts || {};
    state.savedTags = res.saved_tags || {};
    state.healthReport = null;
    renderUpdateIndicators();
    syncAutoLockLabel();

    $("auth-screen").classList.add("hidden");
    $("app-workspace").classList.remove("hidden");
    $("header-vault-name").textContent = state.vaultName;
    $("header-vault-path").textContent = state.vaultPath;

    if (res.external_changed) {
      $("btn-sync-external").classList.remove("hidden");
    } else {
      $("btn-sync-external").classList.add("hidden");
    }

    if (res.auto_sealed) {
      showToast("已识别外部编辑器填写的明文凭据，并自动使用 AES-256-GCM 加密落盘", "success");
    }

    if (state.filterType === "expiry" && !getFilteredEntries().some(e => e.id === (preferredId || state.selectedId))) {
      state.selectedId = getFilteredEntries()[0]?.id || null;
    } else if (preferredId && state.entries.some((e) => e.id === preferredId)) {
      state.selectedId = preferredId;
      if (state.filterType === "health") state.filterType = "all";
    } else if (!state.selectedId || !state.entries.some((e) => e.id === state.selectedId)) {
      const visible = getFilteredEntries();
      state.selectedId = visible.length > 0 ? visible[0].id : null;
    }

    state.mode = "view";
    state.revealedSecrets.clear();
    stopTotpTimer();
    renderWorkspace();
    if (state.globalSearchActive) openQuickSearch();
  }

  // ==================== FILTERING & RENDERING ====================
  let quickKey = "K";

  function shortcutLabel(key) {
    return (isMac ? "⌘" : "Ctrl+") + key;
  }

  function setQuickKey(key) {
    quickKey = key;
    $("quick-key").textContent = shortcutLabel(key);
    $("settings-quick-key").textContent = shortcutLabel(key);
    $("btn-quick-search").title = "全库查找 " + shortcutLabel(key);
  }

  function shortcutFromEvent(ev) {
    if (ev.isComposing || ev.altKey || !(isMac ? ev.metaKey && !ev.ctrlKey : ev.ctrlKey && !ev.metaKey)) return null;
    const match = /^(?:Key([A-Z])|Digit([0-9]))$/.exec(ev.code);
    return match ? (ev.shiftKey ? "Shift+" : "") + (match[1] || match[2]) : null;
  }

  function configureQuickKey() {
    closeSettingsPopover();
    let pending = quickKey;
    openModal({
      title: "全库查找快捷键",
      bodyHtml: `
        <label for="quick-record">按下 ${isMac ? "⌘" : "Ctrl"} 和一个字母或数字，可加 Shift</label>
        <input id="quick-record" type="text" readonly>
        <div class="quick-hint" id="quick-feedback" role="status"></div>
        <label class="checkbox-row ${state.globalSearchSupported ? "" : "hidden"}">
          <input id="global-search-enabled" type="checkbox" ${state.globalSearchEnabled ? "checked" : ""}>
          <span>允许在其他应用中按 ${isMac ? "⌘ + ⌥ + K" : "Ctrl + Alt + K"} 呼出查找<br>
          ${isMac ? "点关闭按钮后最小化到程序坞，按 ⌘ + Q 退出。" : "点 × 收到系统托盘，右键托盘图标可打开、锁定或退出。"}<br>隐藏后仍按「自动锁定」设置保护密码库。</span>
        </label>`,
      footerButtons: [
        { label: "恢复默认", onClick: () => record("K") },
        { label: "取消", onClick: closeModal },
        { label: "保存", className: "btn-primary", onClick: async () => {
          if (!pending) return;
          const key = pending;
          const enabled = $("global-search-enabled").checked && state.globalSearchSupported;
          const result = await api().set_quick_search_shortcut(key, enabled);
          if (result.ok) {
            state.globalSearchEnabled = enabled;
            $("btn-quit-app").classList.toggle("hidden", !enabled);
            setQuickKey(key);
            if (input.isConnected) closeModal();
          } else {
            feedback.textContent = result.error;
          }
        } },
      ],
    });
    const input = $("quick-record");
    const feedback = $("quick-feedback");
    function record(key) {
      pending = key;
      input.value = key ? shortcutLabel(key) : "";
      feedback.textContent = key ? "" : "请按下有效的组合键";
      input.focus();
    }
    input.addEventListener("keydown", (ev) => {
      if (ev.isComposing || ["Tab", "Escape", "Control", "Meta", "Shift", "Alt"].includes(ev.key)) return;
      ev.preventDefault();
      ev.stopPropagation();
      record(shortcutFromEvent(ev));
    });
    record(pending);
  }

  function searchText(entry) {
    return [
      entry.title, entry.category, entry.platform, entry.username, entry.phone,
      entry.recovery_email, entry.login_via, entry.expires_on, entry.url, entry.notes, ...(entry.tags || []),
    ].join(" ").toLowerCase();
  }

  function rememberEntry(entry) {
    if (!state.entries.includes(entry) || !isWorkspaceUnlocked()) return;
    state.recentIds = [entry.id, ...state.recentIds.filter((id) => id !== entry.id)].slice(0, 10);
  }

  async function openBrowserSettings() {
    closeSettingsPopover();
    let settings = await api().browser_settings();
    if (!isWorkspaceUnlocked() || state.lockingInProgress) return;
    if (!settings.available) {
      openModal({
        title: "浏览器助手",
        bodyHtml: "<p>配对需要 Windows 或 macOS 打包版。浏览器会直接启动该应用的可执行文件来转交站点请求。</p>" +
          "<p class='quick-hint'>打开打包版，在「设置 → 浏览器助手」中加载扩展并配对。源码模式可继续使用系统快捷键查找账号。</p>",
        footerButtons: [{ label: "关闭", onClick: closeModal }],
      });
      return;
    }
    openModal({
      title: "浏览器助手 · 本站查找",
      bodyHtml: `
        <div class="browser-guide">
          <div class="browser-row">
            <label for="pair-browser">浏览器</label>
            <select id="pair-browser"><option>Chrome</option><option>Edge</option></select>
            <strong id="pairing-status" role="status"></strong>
            <button type="button" class="link-btn" id="unpair-browser">解除配对</button>
          </div>
          <p id="pair-error" role="alert"></p>
          <p>在登录页点击扩展，回到 MD-Vault 选择账号并复制。扩展不会自动填表。</p>
          <ol id="pair-steps">
            <li>
              <strong>打开扩展管理页，开启「开发者模式」</strong>
              <div class="browser-row">
                <code id="extensions-url"></code>
                <button type="button" class="link-btn" id="copy-manager">复制管理页地址</button>
              </div>
            </li>
            <li>
              <strong>先复制路径，再点浏览器里的「<span id="load-extension"></span>」</strong>
              <p>${isMac ? "按 ⇧⌘G 粘贴路径并回车" : "在文件选择框的地址栏粘贴路径并回车"}，选中整个文件夹。</p>
              <div class="browser-row">
                <button type="button" class="btn btn-ghost btn-sm" id="copy-folder">复制扩展文件夹路径</button>
                <button type="button" class="link-btn" id="prepare-extension">打开扩展文件夹</button>
              </div>
            </li>
            <li>
              <label for="pair-id"><strong>从刚安装的 MD-Vault 扩展复制 ID</strong></label>
              <p>点浏览器工具栏的拼图图标，打开 MD-Vault，点击「复制扩展 ID」。</p>
              <input id="pair-id" type="text" autocomplete="off" spellcheck="false" placeholder="在这里粘贴 32 位扩展 ID">
            </li>
          </ol>
          <div id="pair-ready">
            <ol>
              <li><strong>在扩展里点「测试连接」</strong>
                <p>测试只检查本机连接，不会发送网址。连接成功后，关闭此设置窗口。</p></li>
              <li><strong>保持客户端解锁，在 HTTPS 登录页打开扩展</strong>
                <p>核对网址，点「在桌面端查找账号」。账号的「登录网址」需与当前网站的域名和端口一致。</p></li>
            </ol>
            <div class="browser-row">
              <button type="button" class="btn btn-ghost btn-sm" id="update-extension">更新扩展文件</button>
              <button type="button" class="link-btn" id="copy-update-manager">复制管理页地址</button>
              <button type="button" class="link-btn" id="repair-browser">重新配对</button>
            </div>
            <p id="update-hint" role="status"></p>
          </div>
        </div>`,
      footerButtons: [
        { label: "关闭", onClick: closeModal },
        { label: "配对此浏览器", className: "btn-primary", onClick: () => save(false) },
      ],
    });
    const picker = $("pair-browser");
    const id = $("pair-id");
    const status = $("pairing-status");
    const pairButton = $("modal-footer").querySelector(".btn-primary");
    picker.value = Object.keys(settings.pairs)[0] || Object.keys(settings.errors)[0] || "Chrome";

    function refresh(repair = false) {
      const paired = settings.pairs[picker.value];
      const error = settings.errors[picker.value];
      const ready = paired && !error && !repair;
      id.value = paired || "";
      status.textContent = error ? "需要修复" : paired ? "已配对" : "未配对";
      $("pair-error").textContent = error || "";
      $("extensions-url").textContent = picker.value.toLowerCase() + "://extensions/";
      $("load-extension").textContent = picker.value === "Edge" ? "加载解压缩的扩展" : "加载已解压的扩展程序";
      $("update-hint").textContent = "更新文件后，请在浏览器的扩展管理页重新加载 MD-Vault。";
      $("unpair-browser").classList.toggle("hidden", !paired && !error);
      $("pair-steps").classList.toggle("hidden", !!ready);
      $("pair-ready").classList.toggle("hidden", !ready);
      pairButton.classList.toggle("hidden", !!ready);
      pairButton.textContent = paired || error ? "重新配对" : "配对此浏览器";
      $("modal-body").scrollTop = 0;
    }

    async function save(remove) {
      const requested = remove ? "" : id.value.trim();
      if (!remove && !/^[a-p]{32}$/.test(requested)) {
        id.focus();
        return showToast("请从 MD-Vault 扩展复制完整的 32 位 ID", "error");
      }
      if (remove && !window.confirm("解除 " + picker.value + " 的扩展配对？")) return;
      const result = await api().set_browser_pairing(picker.value, requested);
      if (!picker.isConnected) return;
      if (!result.ok) return showToast(result.error, "error");
      settings = result;
      refresh();
      showToast(remove ? "已解除配对" : "已配对，请在扩展里点「测试连接」", "success");
    }

    async function copy(value, message) {
      const result = await api().copy_to_clipboard(value, 0, false);
      showToast(result.ok ? message : result.error, result.ok ? "success" : "error");
    }

    async function prepare(action) {
      const result = await api().prepare_browser_extension(action === "open");
      if (!picker.isConnected) return;
      if (!result.ok) return showToast(result.error, "error");
      if (action === "copy") await copy(result.folder, "已复制路径，请粘贴到浏览器的文件选择框");
      if (action === "update") {
        $("update-hint").textContent = "已更新文件。请到 " + $("extensions-url").textContent + " 点击 MD-Vault 的重新加载按钮。";
      }
    }

    picker.addEventListener("change", () => refresh());
    for (const button of [$("copy-manager"), $("copy-update-manager")]) {
      button.addEventListener("click", () => copy($("extensions-url").textContent, "已复制，请粘贴到浏览器地址栏并回车"));
    }
    $("copy-folder").addEventListener("click", () => prepare("copy"));
    $("prepare-extension").addEventListener("click", () => prepare("open"));
    $("update-extension").addEventListener("click", () => prepare("update"));
    $("repair-browser").addEventListener("click", () => refresh(true));
    $("unpair-browser").addEventListener("click", () => save(true));
    refresh();
  }

  function finishGlobalSearch(returnFocus) {
    state.globalSearchActive = false;
    api().finish_global_search(returnFocus);
  }

  window.onWindowHidden = function () {
    closeSettingsPopover();
    if ($("quick-query") || $("site-empty")) closeModal(false);
    else if (state.globalSearchActive) finishGlobalSearch(false);
    $("unlock-password").value = "";
    $("field-password").type = "password";
    if (state.revealedSecrets.size) {
      state.revealedSecrets.clear();
      if (state.mode === "view") renderRightPane();
    }
  };

  window.onGlobalSearch = function () {
    checkIdleAutoLock();
    if (state.lockingInProgress || (!$("modal-overlay").classList.contains("hidden") && !$("quick-query"))) {
      finishGlobalSearch(false);
      return;
    }
    if (isWorkspaceUnlocked()) {
      state.globalSearchActive = true;
      if ($("quick-query")) $("quick-query").focus();
      else openQuickSearch();
    } else if (!$("unlock-form").classList.contains("hidden")) {
      state.globalSearchActive = true;
      $("unlock-password").focus();
      showToast("解锁后继续全库查找，Esc 取消");
    } else {
      finishGlobalSearch(false);
    }
  };

  function matchesSite(url, origin) {
    // Limit site suggestions to a single HTTPS origin. Paths and queries never reach the extension.
    if (!/^https:\/\//i.test(url) || /[\\\s]/.test(url)) return false;
    try {
      const parsed = new URL(url);
      return !parsed.username && !parsed.password && parsed.origin === origin;
    } catch {
      return false;
    }
  }

  window.onBrowserSearch = function (origin) {
    checkIdleAutoLock();
    if (!isWorkspaceUnlocked() || state.lockingInProgress || !$("modal-overlay").classList.contains("hidden")) {
      return false;
    }
    openQuickSearch(origin);
    return !!$("site-origin");
  };

  function openMissingSite(origin) {
    const unlinked = state.entries.filter(entry => !entry.url);
    openModal({
      title: "本站还没有匹配的账号",
      wide: true,
      bodyHtml: `
        <div id="site-origin">当前站点 <bdi dir="ltr">${escapeHtml(origin)}</bdi></div>
        <div id="site-empty">
          <p>「登录网址」须使用 HTTPS，域名和端口都要一致。子域名也要相同。</p>
          <p>请先核对上方站点。预填的网址只有在你点击保存后才会写入密码库。</p>
          ${unlinked.length ? `
            <details>
              <summary>给已有账号补填网址</summary>
              <div class="browser-row">
                <select id="site-entry" aria-label="选择还没有登录网址的账号">
                  <option value="">选择还没有登录网址的账号</option>
                </select>
                <button class="btn btn-ghost" type="button" id="site-link" disabled>预填网址</button>
              </div>
            </details>` : ""}
        </div>`,
      footerButtons: [
        { label: "关闭", onClick: closeModal },
        { label: "新建本站账号", className: "btn-primary", onClick: () => startEdit() },
      ],
    });

    function startEdit(entryId) {
      if (state.mode === "edit" && !window.confirm("这会放弃当前未保存的编辑，继续吗？")) return;
      closeModal(false);
      if (entryId) {
        openEditorById(entryId, false, "field-url", origin);
      } else {
        openEditor();
        $("field-url").value = origin;
      }
    }

    if (unlinked.length) {
      const picker = $("site-entry");
      for (const entry of unlinked) {
        const label = [entry.title, entry.username, entry.category].filter(Boolean).join(" · ");
        picker.add(new Option(label, entry.id));
      }
      $("site-link").addEventListener("click", () => startEdit(picker.value));
      picker.addEventListener("change", () => { $("site-link").disabled = !picker.value; });
    }
  }

  function openQuickSearch(origin = "") {
    checkIdleAutoLock();
    if (!isWorkspaceUnlocked() || state.lockingInProgress || !$("modal-overlay").classList.contains("hidden")) return;
    closeSettingsPopover();
    if (origin && !state.entries.some(entry => matchesSite(entry.url, origin))) {
      return openMissingSite(origin);
    }
    const actions = [
      { key: "Enter", label: "复制密码", available: e => e.has_password, run: e => api().copy_entry_secret(e.id, "password", 30) },
      { key: "U", label: "复制账号", available: e => e.username, run: e => api().copy_to_clipboard(e.username, 30, true) },
      { key: "T", label: "复制动态码", available: e => e.has_totp, run: e => api().copy_entry_totp(e.id, 30) },
      { key: "O", label: "打开网站", available: e => e.url, run: e => api().open_external_url(e.url) },
    ];
    openModal({
      title: origin ? "浏览器 · 本站查找" : "全库查找",
      wide: true,
      bodyHtml: `
        ${origin ? `<div id="site-origin">仅匹配 <bdi dir="ltr">${escapeHtml(origin)}</bdi>
          <div class="quick-hint">先核对站点，用 ↑ ↓ 选择账号，再点下方按钮复制。点击账号可打开详情。</div></div>` : ""}
        <input id="quick-query" type="text" autocomplete="off" spellcheck="false"
          aria-label="${origin ? "本站查找" : "全库查找"}" placeholder="${origin ? "在本站账号中筛选" : "输入标题、账号、分类、标签或备注，空格分隔关键词"}">
        <div class="quick-hint"><span id="quick-count" aria-live="polite"></span> · ↑ ↓ 选择 · Enter 打开 · Esc 取消</div>
        <div id="quick-results"></div>`,
      footerButtons: actions.map((action) => ({
        label: action.label + "  " + shortcutLabel(action.key),
        className: "quick-action btn-xs " + (action.key === "Enter" ? "btn-primary" : "btn-ghost"),
        onClick: () => perform(action),
      })),
    });
    const input = $("quick-query");
    const list = $("quick-results");
    const buttons = $("modal-footer").querySelectorAll(".quick-action");
    let active = 0;
    let matches = [];
    let busy = false;

    function syncActions() {
      const entry = matches[active];
      buttons.forEach((button, i) => {
        button.disabled = busy || !entry || !actions[i].available(entry);
      });
    }

    async function perform(action) {
      checkIdleAutoLock();
      const entry = matches[active];
      if (busy || !entry || state.lockingInProgress || !action.available(entry)) return;
      busy = true;
      syncActions();
      try {
        const result = await action.run(entry);
        if (!input.isConnected) return;
        if (!result.ok) throw new Error(result.error);
        rememberEntry(entry);
        closeModal(action.key !== "O");
        showToast(action.key === "O" ? "已打开网站" : "已复制，30 秒后自动清空", "success");
      } catch (err) {
        if (input.isConnected) showToast(err.message, "error");
      } finally {
        busy = false;
        syncActions();
      }
    }

    function render() {
      const terms = input.value.toLowerCase().split(/\s+/).filter(Boolean);
      matches = state.entries.filter((entry) => {
        if (origin && !matchesSite(entry.url, origin)) return false;
        const text = searchText(entry);
        return terms.every((term) => text.includes(term));
      });
      const recent = new Map(state.recentIds.map((id, i) => [id, i]));
      matches.sort((a, b) => (recent.get(a.id) ?? 10) - (recent.get(b.id) ?? 10));
      active = 0;
      syncActions();
      list.replaceChildren();
      list.scrollTop = 0;
      $("quick-count").textContent = matches.length ? `${matches.length} 条记录` : "没有匹配的账号";
      matches.forEach((entry, index) => {
        const row = document.createElement("button");
        row.type = "button";
        row.className = index ? "account-card" : "account-card active";
        row.innerHTML = `
          <span class="card-avatar">${escapeHtml(pickAvatarLabel(entry))}</span>
          <div class="card-main">
            <div class="card-title">${escapeHtml(entry.title)}</div>
            <div class="card-username">${escapeHtml([entry.username, entry.platform, entry.category].filter(Boolean).join(" · "))}</div>
          </div>
          ${recent.has(entry.id) ? '<span class="quick-hint">最近使用</span>' : ""}`;
        row.addEventListener("click", () => openAccountFromModal(entry));
        list.appendChild(row);
      });
    }

    input.addEventListener("input", render);
    input.addEventListener("keydown", (ev) => {
      if (ev.isComposing) return;
      if ((isMac ? ev.metaKey : ev.ctrlKey) && !ev.shiftKey && !ev.altKey) {
        const action = actions.find((a) => a.key.toLowerCase() === ev.key.toLowerCase());
        if (action) {
          ev.preventDefault();
          ev.stopPropagation();
          if (!ev.repeat) perform(action);
          return;
        }
      }
      if (!list.children.length) return;
      if (ev.key === "Enter") {
        ev.preventDefault();
        list.children[active].click();
      } else if (ev.key === "ArrowDown" || ev.key === "ArrowUp") {
        ev.preventDefault();
        list.children[active].classList.remove("active");
        const count = list.children.length;
        active = (active + (ev.key === "ArrowDown" ? 1 : -1) + count) % count;
        list.children[active].classList.add("active");
        syncActions();
        list.children[active].scrollIntoView({ block: "nearest" });
      }
    });
    render();
    input.focus();
  }

  function openAccountFromModal(entry) {
    if (state.mode === "edit" && !window.confirm("打开账号将放弃当前未保存的编辑，继续吗？")) return;
    rememberEntry(entry);
    closeModal(false);
    state.filterType = "all";
    state.filterCategory = "";
    state.filterTag = "";
    clearSearch();
    renderSidebar();
    selectAccount(entry.id);
    $("account-list").querySelector(".active").scrollIntoView({ block: "nearest" });
  }

  function normalizePhone(text) {
    return text.normalize("NFKC").replace(/[\s()‐‑–—-]/g, "");
  }

  function loginOption(entry) {
    return (entry.platform || entry.title) + " · " + entry.username;
  }

  function providerKey(value) {
    const key = value.trim().toLowerCase();
    return /^[^\s@]+@[^\s@]+$/.test(key) ? key : "provider:" + key;
  }

  function collectBindings(entries) {
    const contacts = new Map();
    function add(entry, value, role, type = "email") {
      const phone = type === "phone";
      const normalized = phone ? normalizePhone(value) : value.trim().toLowerCase();
      if (phone && !/^\+?\d+$/.test(normalized)) return;
      if (type === "email" && !/^[^\s@]+@[^\s@]+$/.test(normalized)) return;
      const key = type === "provider" ? providerKey(value) : normalized;
      if (!contacts.has(key)) contacts.set(key, { key, value, phone, accounts: new Map() });
      const accounts = contacts.get(key).accounts;
      if (!accounts.has(entry.id)) accounts.set(entry.id, { entry, roles: [] });
      accounts.get(entry.id).roles.push(role);
    }
    for (const entry of entries) {
      add(entry, entry.username, "登录邮箱");
      add(entry, entry.recovery_email, "辅助邮箱");
      add(entry, entry.phone, "绑定手机", "phone");
      if (entry.login_via) {
        const via = entry.login_via;
        add(entry, via, "第三方登录", "provider");
        const mail = via.match(/ · ([^\s@]+@[^\s@]+)$/);
        if (mail) add(entry, mail[1], "第三方登录");
      }
    }
    for (const entry of entries) {
      const via = loginOption(entry);
      if (entry.username && contacts.has(providerKey(via))) add(entry, via, "登录来源", "provider");
    }
    return Array.from(contacts.values()).sort((a, b) => b.accounts.size - a.accounts.size);
  }

  function openBindings() {
    checkIdleAutoLock();
    if (!isWorkspaceUnlocked() || state.lockingInProgress) return;
    closeSettingsPopover();
    const contacts = collectBindings(state.entries);
    openModal({
      title: "换绑检查",
      bodyHtml: `
        <div id="bindings">
          <div class="contact-pane">
            <input id="contact-query" type="text" placeholder="查找邮箱、手机或登录平台" aria-label="查找邮箱、手机或登录平台" autocomplete="off" spellcheck="false">
            <div id="contact-list"></div>
          </div>
          <div class="binding-pane">
            <strong id="binding-title"></strong>
            <p id="binding-progress" role="status"></p>
            <div id="binding-list"></div>
          </div>
        </div>
        <p class="binding-help">仅统计已登记的邮箱、手机和第三方登录。换绑需到相应平台操作，勾选进度在锁定或切换库时清空。</p>`,
      footerButtons: [{ label: "完成", className: "btn-primary", onClick: closeModal }],
    });
    const query = $("contact-query");
    const list = $("contact-list");
    const details = $("binding-list");

    function select(contact, button) {
      state.selectedContact = contact.key;
      list.querySelector('[aria-pressed="true"]')?.setAttribute("aria-pressed", "false");
      button.setAttribute("aria-pressed", "true");
      $("binding-title").textContent = contact.value;
      details.replaceChildren();
      details.scrollTop = 0;
      function updateProgress() {
        const done = details.querySelectorAll("input:checked").length;
        $("binding-progress").textContent = `关联 ${contact.accounts.size} 个账号 · 已处理 ${done} 个`;
      }
      for (const { entry, roles } of contact.accounts.values()) {
        const checkId = JSON.stringify([contact.key, entry.id, roles]);
        const row = document.createElement("div");
        row.className = "field-row";
        row.innerHTML = `
          <label>
            <input type="checkbox" aria-label="已处理 ${escapeHtml(entry.title)}">
            <span class="card-main">
              <span class="card-title">${escapeHtml(entry.title)}</span>
              <span class="card-username">${escapeHtml([entry.category, entry.username].filter(Boolean).join(" · "))}</span>
              <span class="binding-role">${roles.join(" · ")}</span>
            </span>
          </label>
          <button type="button" class="btn btn-ghost btn-xs">查看账号</button>`;
        const checkbox = row.querySelector("input");
        checkbox.checked = state.checkedBindings.has(checkId);
        checkbox.addEventListener("change", () => {
          if (checkbox.checked) state.checkedBindings.add(checkId);
          else state.checkedBindings.delete(checkId);
          updateProgress();
        });
        row.querySelector("button").addEventListener("click", () => openAccountFromModal(entry));
        details.appendChild(row);
      }
      updateProgress();
    }

    function renderContacts() {
      const term = query.value.trim().toLowerCase();
      const phoneTerm = normalizePhone(term);
      const matches = contacts.filter(c => c.phone
        ? (!term || (phoneTerm && c.key.includes(phoneTerm)))
        : c.value.toLowerCase().includes(term));
      list.replaceChildren();
      if (!matches.length) {
        details.replaceChildren();
        $("binding-title").textContent = term ? "没有匹配的联系方式" : "暂无关联信息";
        $("binding-progress").textContent = term ? "请更换搜索词。" : "请先在账号编辑页登记邮箱、手机号或第三方登录。";
        return;
      }
      const selected = matches.find(c => c.key === state.selectedContact) || matches[0];
      for (const contact of matches) {
        const button = document.createElement("button");
        button.type = "button";
        button.title = contact.value;
        button.setAttribute("aria-pressed", "false");
        button.innerHTML = `<span class="nav-label">${escapeHtml(contact.value)}</span>
          <span class="nav-count">${contact.accounts.size}</span>`;
        button.addEventListener("click", () => select(contact, button));
        list.appendChild(button);
        if (contact === selected) select(contact, button);
      }
      list.querySelector('[aria-pressed="true"]').scrollIntoView({ block: "nearest" });
    }
    query.addEventListener("input", renderContacts);
    renderContacts();
    query.focus();
  }

  function clearSearch() {
    state.searchQuery = "";
    $("search-input").value = "";
    $("btn-clear-search").classList.add("hidden");
  }

  // Compare calendar days, including across daylight-saving changes.
  function localDay() {
    const now = new Date();
    return Date.UTC(now.getFullYear(), now.getMonth(), now.getDate());
  }

  function expiryDays(value) {
    if (!value) return Infinity;
    const date = new Date(value + "T00:00:00Z");
    if (!Number.isFinite(date.getTime()) || date.toISOString().slice(0, 10) !== value) return NaN;
    return (date.getTime() - state.today) / 86400000;
  }

  function needsReminder(entry) {
    const days = expiryDays(entry.expires_on);
    return days <= 30 || Number.isNaN(days);
  }

  function expiryStatus(entry) {
    if (!needsReminder(entry)) return "";
    const days = expiryDays(entry.expires_on);
    const label = Number.isNaN(days) ? "请检查到期日期" : days < 0 ? `已过期 ${-days} 天`
      : days === 0 ? "今天到期" : `还有 ${days} 天到期`;
    return `<div class="expiry-status${days <= 0 ? " overdue" : ""}">${label}</div>`;
  }

  function getFilteredEntries() {
    const q = state.searchQuery.trim().toLowerCase();
    const entries = state.entries.filter((entry) => {
      if (state.filterType === "expiry" && !needsReminder(entry)) return false;
      if (state.filterType === "favorite" && !entry.favorite) return false;
      if (state.filterType === "category" && entry.category !== state.filterCategory) return false;
      if (state.filterTag && !(entry.tags || []).includes(state.filterTag)) return false;

      return !q || searchText(entry).includes(q);
    });
    if (state.filterType === "expiry") entries.sort((a, b) => a.expires_on.localeCompare(b.expires_on));
    return entries;
  }

  function renderWorkspace() {
    renderSidebar();
    renderAccountList();
    renderRightPane();
  }

  function syncHealthSidebarBadge() {
    const badge = $("count-health");
    if (!badge) return;
    if (!state.healthReport || !state.healthReport.summary) {
      badge.classList.add("hidden");
      return;
    }
    const issues = Number(state.healthReport.summary.total_issues) || 0;
    badge.textContent = String(issues);
    badge.classList.remove("hidden");
    badge.classList.toggle("warn", issues > 0);
  }

  function renderSidebar() {
    $("count-all").textContent = state.entries.length;
    $("count-fav").textContent = state.entries.filter((e) => e.favorite).length;
    const due = state.entries.filter(needsReminder);
    $("count-expiry").textContent = due.length;
    $("count-expiry").classList.toggle("warn", due.length > 0);
    syncHealthSidebarBadge();

    document.querySelectorAll("#quick-nav-list .nav-item").forEach((li) => {
      const ft = li.getAttribute("data-filter-type");
      li.classList.toggle("active", state.filterType === ft);
    });

    // Category counts
    const catCountMap = {};
    state.entries.forEach((e) => {
      catCountMap[e.category] = (catCountMap[e.category] || 0) + 1;
    });

    const catUl = $("category-nav-list");
    catUl.innerHTML = "";
    state.categories.forEach((cat) => {
      const li = document.createElement("li");
      const isActive = state.filterType === "category" && state.filterCategory === cat;
      li.className = `nav-item${isActive ? " active" : ""}`;
      li.innerHTML = `
        <span class="nav-label" title="${escapeHtml(cat)}">📁 ${escapeHtml(cat)}</span>
        <div class="nav-right-group">
          <span class="cat-ops">
            <button type="button" class="cat-op-btn" data-action="rename" title="重命名分类">✎</button>
            <button type="button" class="cat-op-btn" data-action="delete" title="删除分类">🗑</button>
          </span>
          <span class="nav-count">${catCountMap[cat] || 0}</span>
        </div>
      `;
      li.addEventListener("click", (ev) => {
        const actionBtn = ev.target.closest(".cat-op-btn");
        if (actionBtn) {
          ev.stopPropagation();
          const act = actionBtn.getAttribute("data-action");
          if (act === "rename") openRenameCategoryModal(cat);
          if (act === "delete") openDeleteCategoryModal(cat, catCountMap[cat] || 0);
          return;
        }
        state.filterType = "category";
        state.filterCategory = cat;
        state.filterTag = "";
        const filtered = getFilteredEntries();
        if (!filtered.some((e) => e.id === state.selectedId)) {
          state.selectedId = filtered.length ? filtered[0].id : null;
        }
        if (state.mode === "view") {
          state.revealedSecrets.clear();
          stopTotpTimer();
        }
        renderWorkspace();
      });
      catUl.appendChild(li);
    });

    // Scoped Tag Cloud: only load tags belonging to the currently selected category / view
    let scopedEntries = state.entries;
    const tagsTitleEl = $("sidebar-tags-title");
    if (state.filterType === "category") {
      scopedEntries = state.entries.filter((e) => e.category === state.filterCategory);
      if (tagsTitleEl) tagsTitleEl.textContent = "当前分类标签";
    } else if (state.filterType === "expiry") {
      scopedEntries = due;
      tagsTitleEl.textContent = "到期账号标签";
    } else if (state.filterType === "favorite") {
      scopedEntries = state.entries.filter((e) => e.favorite);
      if (tagsTitleEl) tagsTitleEl.textContent = "星标账号标签";
    } else {
      if (tagsTitleEl) tagsTitleEl.textContent = "快捷筛选标签";
    }

    const scopedTagCounts = {};
    scopedEntries.forEach((e) => {
      (e.tags || []).forEach((t) => {
        scopedTagCounts[t] = (scopedTagCounts[t] || 0) + 1;
      });
    });

    if (state.filterTag && !scopedTagCounts[state.filterTag]) {
      state.filterTag = "";
    }

    const tagCloud = $("sidebar-tag-cloud");
    tagCloud.innerHTML = "";
    const tagEntries = Object.entries(scopedTagCounts);
    $("btn-clear-tag").classList.toggle("hidden", !state.filterTag);

    if (tagEntries.length === 0) {
      tagCloud.innerHTML = `<span style="font-size:12px;color:var(--text-muted)">当前分类暂无标签</span>`;
    } else {
      tagEntries.forEach(([tag, cnt]) => {
        const btn = document.createElement("button");
        btn.type = "button";
        btn.className = `tag-pill${state.filterTag === tag ? " active" : ""}`;
        btn.textContent = `${tag} · ${cnt}`;
        btn.addEventListener("click", () => {
          if (state.filterType === "health") state.filterType = "all";
          state.filterTag = state.filterTag === tag ? "" : tag;
          const filtered = getFilteredEntries();
          if (!filtered.some((e) => e.id === state.selectedId)) {
            state.selectedId = filtered.length ? filtered[0].id : null;
          }
          renderWorkspace();
        });
        tagCloud.appendChild(btn);
      });
    }
  }

  function selectAccount(id) {
    state.selectedId = id;
    state.mode = "view";
    state.revealedSecrets.clear();
    stopTotpTimer();
    renderAccountList();
    renderRightPane();
  }

  function renderAccountList() {
    const filtered = getFilteredEntries();
    let label = "全部账号";
    if (state.filterType === "favorite") label = "⭐ 星标常用";
    if (state.filterType === "expiry") label = "到期提醒";
    if (state.filterType === "health") label = "🛡 安全体检 · 全部账号";
    if (state.filterType === "category") label = `📁 ${state.filterCategory}`;
    if (state.filterTag) label += ` · #${state.filterTag}`;
    $("list-filter-label").textContent = label;
    $("list-result-count").textContent = `${filtered.length} 条记录`;
    $("btn-batch").disabled = !filtered.length;

    const listEl = $("account-list");
    listEl.innerHTML = "";

    if (filtered.length === 0) {
      if (state.filterType === "expiry" && !state.searchQuery && !state.filterTag) {
        listEl.innerHTML = '<div class="list-empty-hint">暂无过期或 30 天内到期的凭据<br>可在编辑页设置到期日</div>';
        return;
      }
      listEl.innerHTML = `
        <div class="list-empty-hint">
          当前筛选下没有匹配的账号记录<br/>
          点击右上角 <strong>+ 新建账号</strong> 添加
        </div>
      `;
      return;
    }

    filtered.forEach((entry) => {
      const card = document.createElement("div");
      const isSelected = state.filterType !== "health" && entry.id === state.selectedId;
      card.className = `account-card${isSelected ? " active" : ""}`;
      const tagsHtml = (entry.tags || [])
        .slice(0, 4)
        .map((t) => `<span class="mini-tag">${escapeHtml(t)}</span>`)
        .join("");

      card.innerHTML = `
        <div class="card-avatar">${escapeHtml(pickAvatarLabel(entry))}</div>
        <div class="card-main">
          <div class="card-title-row">
            <span class="card-title">${escapeHtml(entry.title)}</span>
            ${entry.favorite ? '<span class="card-star">⭐</span>' : ""}
          </div>
          <div class="card-username">${escapeHtml(entry.username || entry.platform || entry.category)}</div>
          ${expiryStatus(entry)}
          ${tagsHtml ? `<div class="card-tags">${tagsHtml}</div>` : ""}
        </div>
      `;
      card.addEventListener("click", () => {
        if (state.filterType === "health") {
          state.filterType = "all";
          renderSidebar();
        }
        selectAccount(entry.id);
      });
      listEl.appendChild(card);
    });
  }

  async function openEditorById(entryId, isDuplicate = false, focusFieldId = "field-title", suggestedUrl = "") {
    const entries = state.entries;
    const res = await api().get_entry_for_edit(entryId);
    if (state.lockingInProgress || state.entries !== entries) return;
    if (!res || !res.ok || !res.entry) {
      showToast((res && res.error) || "读取账号加密详情失败", "error");
      return;
    }
    if (suggestedUrl && !res.entry.url) res.entry.url = suggestedUrl;
    openEditor(res.entry, isDuplicate, focusFieldId);
    if (isDuplicate) {
      showToast("已解密并复制当前账号内容，修改差异项后点击保存即可创建", "info");
    }
  }

  async function renderHealthDashboard(forceRefresh = false) {
    const healthEl = $("health-view");
    if (!healthEl) return;

    if (forceRefresh || !state.healthReport) {
      healthEl.innerHTML = `<div style="padding:28px;color:var(--text-muted);font-size:13.5px">正在本地离线分析密码熵值、复用特征与 2FA 覆盖率...</div>`;
      const res = await sessionResult(api().get_password_health_report(180));
      if (!res) return;
      if (!res || !res.ok || !res.report) {
        healthEl.innerHTML = `<div class="form-error">${escapeHtml(
          (res && res.error) || "密码安全体检失败"
        )}</div>`;
        return;
      }
      state.healthReport = res.report;
      syncHealthSidebarBadge();
    }

    const rpt = state.healthReport;
    const sum = rpt.summary || {};
    const score = Number(rpt.score) || 0;
    const scoreColor =
      score >= 85 ? "var(--success)" : score >= 60 ? "var(--warning)" : "var(--danger)";
    const scoreDesc =
      score >= 85
        ? "整体凭据健康状况良好，请继续保持独立强密码与双重认证习惯。"
        : score >= 60
        ? "存在部分复用密码或弱口令风险，建议优先处理下方高危提醒。"
        : "检测到较多共用密码或高危弱口令，建议立即逐项使用密码生成器更换。";

    const reusedHtml =
      (rpt.reused_groups || []).length === 0
        ? `<div class="health-issue-row"><span style="font-size:12.5px;color:var(--success)">✅ 未发现多账号共用同一密码</span></div>`
        : (rpt.reused_groups || [])
            .map(
              (grp) => `
              <div class="health-cluster-box">
                <span class="health-cluster-badge">同一密码被 ${grp.count} 个账号共用</span>
                ${(grp.entries || [])
                  .map(
                    (it) => `
                    <div class="health-issue-row" style="padding-left:0;padding-right:0">
                      <div class="health-issue-main">
                        <div class="health-issue-title">${escapeHtml(it.title)}</div>
                        <div class="health-issue-sub">${escapeHtml(it.category)}${
                      it.username ? ` · ${escapeHtml(it.username)}` : ""
                    }</div>
                      </div>
                      <div class="field-ops">
                        <button type="button" class="btn btn-ghost btn-xs btn-health-view" data-id="${escapeHtml(
                          it.id
                        )}">查看</button>
                        <button type="button" class="btn btn-primary btn-xs btn-health-edit" data-id="${escapeHtml(
                          it.id
                        )}">去改密</button>
                      </div>
                    </div>`
                  )
                  .join("")}
              </div>`
            )
            .join("");

    const weakHtml =
      (rpt.weak_entries || []).length === 0
        ? `<div class="health-issue-row"><span style="font-size:12.5px;color:var(--success)">✅ 未发现弱口令或过短密码</span></div>`
        : (rpt.weak_entries || [])
            .map(
              (it) => `
              <div class="health-issue-row">
                <div class="health-issue-main">
                  <div class="health-issue-title">${escapeHtml(it.title)} <span style="font-size:11.5px;color:var(--danger);font-weight:500">· ${escapeHtml(
                it.strength_label
              )} (${it.length} 位)</span></div>
                  <div class="health-issue-sub">${escapeHtml(
                    (it.reasons || []).join("；") || "建议提升密码长度与字符复杂度"
                  )}</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs btn-health-view" data-id="${escapeHtml(
                    it.id
                  )}">查看</button>
                  <button type="button" class="btn btn-primary btn-xs btn-health-edit" data-id="${escapeHtml(
                    it.id
                  )}">去改密</button>
                </div>
              </div>`
            )
            .join("");

    const no2faHtml =
      (rpt.unprotected_2fa_entries || []).length === 0
        ? `<div class="health-issue-row"><span style="font-size:12.5px;color:var(--success)">✅ 所有已设密账号均已记录 TOTP 动态码或 2FA 恢复码</span></div>`
        : (rpt.unprotected_2fa_entries || [])
            .map(
              (it) => `
              <div class="health-issue-row">
                <div class="health-issue-main">
                  <div class="health-issue-title">${escapeHtml(it.title)}</div>
                  <div class="health-issue-sub">${escapeHtml(it.category)}${
                it.username ? ` · ${escapeHtml(it.username)}` : ""
              } · 未绑定 TOTP 或 2FA 恢复码</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs btn-health-edit" data-id="${escapeHtml(
                    it.id
                  )}">补充 2FA</button>
                </div>
              </div>`
            )
            .join("");

    const staleHtml =
      (rpt.stale_entries || []).length === 0
        ? `<div class="health-issue-row"><span style="font-size:12.5px;color:var(--success)">在已知改密时间的记录中，暂无达到 ${
            rpt.stale_threshold_days || 180
          } 天的密码记录</span></div>`
        : (rpt.stale_entries || [])
            .map(
              (it) => `
              <div class="health-issue-row">
                <div class="health-issue-main">
                  <div class="health-issue-title">${escapeHtml(it.title)}</div>
                  <div class="health-issue-sub">距上次改密已 ${it.age_days} 天（${escapeHtml(
                it.password_changed_at
              )}）</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs btn-health-edit" data-id="${escapeHtml(
                    it.id
                  )}">轮换密码</button>
                </div>
              </div>`
            )
            .join("");

    healthEl.innerHTML = `
      <div class="detail-top">
        <div>
          <div class="detail-breadcrumb">🛡 纯本地离线安全审计 · 零联网零上传</div>
          <h2 class="detail-title">账号密码安全体检报告</h2>
        </div>
        <div class="detail-actions">
          <button type="button" class="btn btn-ghost btn-sm" id="btn-health-refresh">↻ 重新扫描</button>
        </div>
      </div>

      <div class="health-hero">
        <div>
          <div style="font-size:12.5px;color:var(--text-secondary);margin-bottom:4px">密码库综合安全评分（共检测 ${
            sum.total_entries || 0
          } 条账号）</div>
          <div style="font-size:13px;color:var(--text-primary);line-height:1.5">${escapeHtml(
            scoreDesc
          )}</div>
        </div>
        <div class="health-score-box">
          <span class="health-score-num" style="color:${scoreColor}">${score}</span>
          <span class="health-score-unit">/ 100 分</span>
        </div>
      </div>

      <div class="health-stats-grid">
        <div class="health-stat-card">
          <div class="health-stat-val" style="color:${
            sum.reused_entry_count > 0 ? "var(--danger)" : "var(--success)"
          }">${sum.reused_entry_count || 0}</div>
          <div class="health-stat-label">重复共用密码账号</div>
        </div>
        <div class="health-stat-card">
          <div class="health-stat-val" style="color:${
            sum.weak_count > 0 ? "var(--danger)" : "var(--success)"
          }">${sum.weak_count || 0}</div>
          <div class="health-stat-label">弱口令 / 长度不足</div>
        </div>
        <div class="health-stat-card">
          <div class="health-stat-val" style="color:${
            sum.unprotected_2fa_count > 0 ? "var(--warning)" : "var(--success)"
          }">${sum.unprotected_2fa_count || 0}</div>
          <div class="health-stat-label">未配置 2FA / TOTP</div>
        </div>
        <div class="health-stat-card">
          <div class="health-stat-val" style="color:${
            sum.stale_count > 0 ? "var(--warning)" : "var(--success)"
          }">${sum.stale_count || 0}</div>
          <div class="health-stat-label">至少 ${rpt.stale_threshold_days} 天未改密</div>
        </div>
      </div>

      <div class="info-panel">
        <div class="info-panel-header"><span>🚨 重复共用密码（高危：一处撞库危及多处）</span></div>
        ${reusedHtml}
      </div>

      <div class="info-panel">
        <div class="info-panel-header"><span>⚠️ 弱口令与高风险密码</span></div>
        ${weakHtml}
      </div>

      <div class="info-panel">
        <div class="info-panel-header"><span>🔐 未记录双重认证 (TOTP / 2FA 恢复码)</span></div>
        ${no2faHtml}
      </div>

      <div class="info-panel">
        <div class="info-panel-header"><span>⏳ 长期未轮换密码记录</span></div>
        ${staleHtml}
        ${sum.unknown_password_age_count ? `<div class="notes-body">另有 ${sum.unknown_password_age_count} 个账号的改密时间未知，未计入长期未改密统计。</div>` : ""}
      </div>
    `;

    const refreshBtn = $("btn-health-refresh");
    if (refreshBtn) {
      refreshBtn.addEventListener("click", () => renderHealthDashboard(true));
    }

    healthEl.querySelectorAll(".btn-health-view").forEach((btn) => {
      btn.addEventListener("click", () => {
        const targetId = btn.getAttribute("data-id");
        state.selectedId = targetId;
        state.filterType = "all";
        state.mode = "view";
        state.revealedSecrets.clear();
        stopTotpTimer();
        renderWorkspace();
      });
    });

    healthEl.querySelectorAll(".btn-health-edit").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetId = btn.getAttribute("data-id");
        state.selectedId = targetId;
        await openEditorById(targetId, false);
      });
    });
  }

  function renderRightPane() {
    const emptyEl = $("detail-empty");
    const viewEl = $("detail-view");
    const healthEl = $("health-view");
    const editorEl = $("entry-editor");

    if (state.mode === "edit") {
      stopTotpTimer();
      emptyEl.classList.add("hidden");
      viewEl.classList.add("hidden");
      if (healthEl) healthEl.classList.add("hidden");
      editorEl.classList.remove("hidden");
      return;
    }

    if (!editorEl.classList.contains("hidden")) clearEditorSecrets();
    editorEl.classList.add("hidden");

    if (state.filterType === "health") {
      stopTotpTimer();
      emptyEl.classList.add("hidden");
      viewEl.classList.add("hidden");
      if (healthEl) {
        healthEl.classList.remove("hidden");
        renderHealthDashboard(false);
      }
      return;
    }

    if (healthEl) healthEl.classList.add("hidden");

    const entry = state.entries.find((e) => e.id === state.selectedId);
    if (!entry) {
      stopTotpTimer();
      emptyEl.classList.remove("hidden");
      viewEl.classList.add("hidden");
      return;
    }

    emptyEl.classList.add("hidden");
    viewEl.classList.remove("hidden");

    const hasPassword = Boolean(entry.has_password || entry.password);
    const hasTotp = Boolean(entry.has_totp);
    const hasTwoFa = Boolean(entry.has_two_fa || entry.two_fa_recovery);

    const isPwdShown = state.revealedSecrets.has("password");
    const isTotpSeedShown = state.revealedSecrets.has("totp_secret");
    const is2faShown = state.revealedSecrets.has("recovery_text");
    const codeStatus = entry.recovery_code_used;

    const tagsRowHtml =
      entry.tags && entry.tags.length
        ? `<div class="detail-tags-bar">${entry.tags
            .map((t) => `<span class="detail-tag-chip"># ${escapeHtml(t)}</span>`)
            .join("")}</div>`
        : "";

    const customRowsHtml = Object.entries(entry.custom_fields || {})
      .map(
        ([k, v]) => `
        <div class="field-row">
          <div class="field-meta">
            <div class="field-label">${escapeHtml(k)}</div>
            <div class="field-value selectable">${escapeHtml(v)}</div>
          </div>
          <div class="field-ops">
            <button type="button" class="btn btn-ghost btn-xs copy-trigger" data-copy="${escapeHtml(v)}" data-secret="0">复制</button>
          </div>
        </div>`
      )
      .join("");

    const cachedTotp =
      state.totpState && state.totpState.entryId === entry.id ? state.totpState : null;
    const showLiveTotp = Boolean(
      hasTotp || (cachedTotp && !cachedTotp.noTotp && (cachedTotp.code || cachedTotp.error))
    );

    const totpRowHtml = showLiveTotp
      ? `
        <div class="field-row" id="totp-live-row">
          <div class="field-meta">
            <div class="field-label">双重认证动态验证码 (TOTP · RFC 6238)</div>
            <div class="totp-live-wrap">
              <span class="totp-code-display selectable" id="totp-code-val">••• •••</span>
              <span class="totp-countdown-pill" id="totp-countdown-val">计算中...</span>
            </div>
            <div class="totp-progress-track">
              <div class="totp-progress-fill" id="totp-progress-fill" style="width:100%"></div>
            </div>
            ${
              isTotpSeedShown
                ? `<div class="field-value mono selectable" style="margin-top:6px;font-size:12px;color:var(--text-secondary)">密钥种子：${escapeHtml(
                    state.revealedSecrets.get("totp_secret")
                  )}</div>`
                : ""
            }
          </div>
          <div class="field-ops">
            <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="totp_secret">${
              isTotpSeedShown ? "隐藏密钥" : "显示密钥"
            }</button>
            <button type="button" class="btn btn-primary btn-xs" id="btn-copy-totp">复制动态码</button>
          </div>
        </div>
      `
      : "";

    const hasSecurity =
      (entry.security_questions && entry.security_questions.length > 0) || hasTwoFa || codeStatus.length;

    let securityPanelHtml = "";
    if (hasSecurity) {
      const qaHtml = (entry.security_questions || [])
        .map((qa, idx) => {
          const key = `qa_${idx}`;
          const hasAns = Boolean(qa.has_answer || qa.answer);
          const shown = state.revealedSecrets.has(key);
          return `
            <div class="field-row">
              <div class="field-meta">
                <div class="field-label">密保问题 ${idx + 1}：${escapeHtml(qa.question)}</div>
                <div class="field-value mono selectable">${
                  hasAns
                    ? shown
                      ? escapeHtml(state.revealedSecrets.get(key))
                      : "••••••••••••"
                    : "<span style='color:var(--text-muted)'>未填写答案</span>"
                }</div>
              </div>
              ${
                hasAns
                  ? `<div class="field-ops">
                      <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="${key}">${shown ? "隐藏" : "显示"}</button>
                      <button type="button" class="btn btn-ghost btn-xs secret-copy-trigger" data-field-key="${key}">复制答案</button>
                    </div>`
                  : ""
              }
            </div>
          `;
        })
        .join("");

      const twoFaHtml = hasTwoFa
        ? `
          <div class="field-row">
            <div class="field-meta">
              <div class="field-label">其他双重认证信息</div>
              <div class="field-value mono selectable" style="white-space:pre-wrap">${
                is2faShown ? escapeHtml(state.revealedSecrets.get("recovery_text")) : "••••-••••-••••-••••"
              }</div>
            </div>
            <div class="field-ops">
              <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="recovery_text">${is2faShown ? "隐藏" : "显示"}</button>
              <button type="button" class="btn btn-ghost btn-xs secret-copy-trigger" data-field-key="recovery_text">复制内容</button>
            </div>
          </div>
        `
        : "";

      const codesHtml = codeStatus.map((used, index) => {
        const key = `recovery:${index}`;
        const shown = state.revealedSecrets.has(key);
        return `<div class="field-row">
          <div class="field-meta">
            <div class="field-label">恢复码 ${index + 1} · ${used ? "已使用" : "可用"}</div>
            <div class="field-value mono selectable">${shown ? escapeHtml(state.revealedSecrets.get(key)) : "••••-••••"}</div>
          </div>
          <div class="field-ops">
            <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="${key}">${shown ? "隐藏" : "显示"}</button>
            ${used ? "" : `<button type="button" class="btn btn-ghost btn-xs secret-copy-trigger" data-field-key="${key}">复制</button>`}
            <button type="button" class="btn btn-ghost btn-xs mark-recovery" data-index="${index}">${used ? "撤销已用" : "标记已用"}</button>
          </div>
        </div>`;
      }).join("");

      securityPanelHtml = `
        <div class="info-panel">
          <div class="info-panel-header">
            <span>🛡 密保问题与双重认证恢复信息</span>
          </div>
          ${qaHtml}
          ${twoFaHtml}
          ${codeStatus.length ? `<div class="info-panel-header" id="recovery-count">一次性恢复码 · 剩余 ${codeStatus.filter(used => !used).length} / ${codeStatus.length}</div>${codesHtml}` : ""}
        </div>
      `;
    }

    const privateRows = entry.private_field_names.map((name) => {
      const key = "private:" + name;
      const shown = state.revealedSecrets.has(key);
      return `<div class="field-row">
        <div class="field-meta">
          <div class="field-label">${escapeHtml(name)}</div>
          <div class="field-value mono selectable" style="white-space:pre-wrap">${shown ? escapeHtml(state.revealedSecrets.get(key)) : "••••••••"}</div>
        </div>
        <div class="field-ops">
          <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="${escapeHtml(key)}">${shown ? "隐藏" : "显示"}</button>
          <button type="button" class="btn btn-ghost btn-xs secret-copy-trigger" data-field-key="${escapeHtml(key)}">复制</button>
        </div>
      </div>`;
    }).join("");

    const notesPanelHtml = entry.notes
      ? `
        <div class="info-panel">
          <div class="info-panel-header"><span>📝 备注说明</span></div>
          <div class="notes-body selectable">${escapeHtml(entry.notes)}</div>
        </div>
      `
      : "";

    viewEl.innerHTML = `
      <div class="detail-top">
        <div>
          <div class="detail-breadcrumb">📁 ${escapeHtml(entry.category)}${
            entry.platform ? ` · ${escapeHtml(entry.platform)}` : ""
          }</div>
          <h2 class="detail-title selectable">${escapeHtml(entry.title)}</h2>
        </div>
        <div class="detail-actions">
          <button type="button" class="btn btn-ghost btn-sm" id="btn-detail-fav" title="切换星标">
            <svg viewBox="0 0 24 24" fill="${entry.favorite ? "currentColor" : "none"}" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><polygon points="12 2 15.09 8.26 22 9.27 17 14.14 18.18 21.02 12 17.77 5.82 21.02 7 14.14 2 9.27 8.91 8.26 12 2"></polygon></svg>
            <span>${entry.favorite ? "已星标" : "星标"}</span>
          </button>
          <button type="button" class="btn btn-ghost btn-sm" id="btn-detail-duplicate" title="基于此账号复制新建一条记录">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><rect x="9" y="9" width="13" height="13" rx="2" ry="2"></rect><path d="M5 15H4a2 2 0 0 1-2-2V4a2 2 0 0 1 2-2h9a2 2 0 0 1 2 2v1"></path></svg>
            <span>复制账号</span>
          </button>
          <button type="button" class="btn btn-primary btn-sm" id="btn-detail-edit">
            <svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M12 20h9"></path><path d="M16.5 3.5a2.121 2.121 0 0 1 3 3L7 19l-4 1 1-4L16.5 3.5z"></path></svg>
            <span>编辑</span>
          </button>
          <button type="button" class="btn btn-danger-ghost btn-sm" id="btn-detail-delete">删除</button>
        </div>
      </div>

      ${tagsRowHtml}

      <div class="info-panel">
        <div class="info-panel-header"><span>🔑 登录凭据与绑定信息</span></div>
        ${
          entry.username
            ? `<div class="field-row">
                <div class="field-meta">
                  <div class="field-label">登录账号 / 用户名</div>
                  <div class="field-value mono selectable">${escapeHtml(entry.username)}</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs copy-trigger" data-copy="${escapeHtml(entry.username)}" data-secret="0">复制账号</button>
                </div>
              </div>`
            : ""
        }
        <div class="field-row">
          <div class="field-meta">
            <div class="field-label">登录密码（按需解密 · AES-256-GCM 上下文绑定加密）</div>
            <div class="field-value mono selectable">${
              hasPassword
                ? isPwdShown
                  ? escapeHtml(state.revealedSecrets.get("password"))
                  : "••••••••••••••••"
                : "<span style='color:var(--text-muted)'>未设置密码</span>"
            }</div>
          </div>
          ${
            hasPassword
              ? `<div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs reveal-trigger" data-field-key="password">${isPwdShown ? "隐藏" : "显示"}</button>
                  <button type="button" class="btn btn-primary btn-xs secret-copy-trigger" data-field-key="password">复制密码</button>
                </div>`
              : ""
          }
        </div>
        ${totpRowHtml}
        ${
          entry.phone
            ? `<div class="field-row">
                <div class="field-meta">
                  <div class="field-label">绑定手机号</div>
                  <div class="field-value mono selectable">${escapeHtml(entry.phone)}</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs copy-trigger" data-copy="${escapeHtml(entry.phone)}" data-secret="0">复制</button>
                </div>
              </div>`
            : ""
        }
        ${
          entry.recovery_email
            ? `<div class="field-row">
                <div class="field-meta">
                  <div class="field-label">辅助 / 恢复邮箱</div>
                  <div class="field-value mono selectable">${escapeHtml(entry.recovery_email)}</div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs copy-trigger" data-copy="${escapeHtml(entry.recovery_email)}" data-secret="0">复制</button>
                </div>
              </div>`
            : ""
        }
        ${
          entry.url
            ? `<div class="field-row">
                <div class="field-meta">
                  <div class="field-label">服务网址 / 登录入口</div>
                  <div class="field-value selectable">
                    <button type="button" class="url-inline-link open-url-trigger" data-url="${escapeHtml(entry.url)}" title="点击在默认浏览器中打开">${escapeHtml(entry.url)}</button>
                  </div>
                </div>
                <div class="field-ops">
                  <button type="button" class="btn btn-ghost btn-xs copy-trigger" data-copy="${escapeHtml(entry.url)}" data-secret="0">复制链接</button>
                </div>
              </div>`
            : ""
        }
        ${entry.login_via ? `<div class="field-row">
          <div class="field-meta">
            <div class="field-label">第三方登录</div>
            <div class="field-value selectable">${escapeHtml(entry.login_via)}</div>
          </div>
          <button type="button" class="btn btn-ghost btn-xs" id="view-provider">查看关联</button>
        </div>` : ""}
        ${entry.expires_on ? `<div class="field-row">
          <div class="field-meta">
            <div class="field-label">凭据到期日</div>
            <div class="field-value selectable">${escapeHtml(entry.expires_on)}</div>
            ${expiryStatus(entry)}
          </div>
        </div>` : ""}
        ${customRowsHtml}
      </div>

      ${securityPanelHtml}
      ${privateRows ? `<div class="info-panel">
        <div class="info-panel-header"><span>🔒 私密字段</span></div>
        ${privateRows}
      </div>` : ""}
      ${notesPanelHtml}

      <div class="detail-footer-meta">
        <button type="button" class="link-btn" id="btn-detail-history">查看账号历史</button><br>
        记录 ID: <code>${escapeHtml(entry.id)}</code> · 最后更新: ${escapeHtml(entry.updated_at || "-")}
        ${hasPassword ? `<br>密码变更时间 · ${escapeHtml(entry.password_changed_at || "未知")}` : ""}
      </div>
    `;

    if (showLiveTotp) {
      if (cachedTotp && (cachedTotp.code || cachedTotp.error)) {
        syncTotpDomElements();
        ensureTotpInterval(entry.id);
      } else {
        startTotpLoop(entry.id);
      }
    } else {
      stopTotpTimer();
    }

    // Bind detail button actions
    $("btn-detail-fav").addEventListener("click", async () => {
      const doToggle = async (mode = "abort") => {
        const res = await sessionResult(api().toggle_favorite(entry.id, mode));
        if (!res) return;
        if (res.conflict) return openConflictModal(res, doToggle);
        if (res.ok) applyUnlockedState(res, entry.id);
        else showToast(res.error || "更新星标失败", "error");
      };
      await doToggle("abort");
    });

    $("btn-detail-duplicate").addEventListener("click", () => openEditorById(entry.id, true));
    $("btn-detail-edit").addEventListener("click", () => openEditorById(entry.id, false));
    $("btn-detail-delete").addEventListener("click", () => confirmDeleteEntry(entry));
    $("btn-detail-history").addEventListener("click", () => openBackupHistoryModal(entry.id));
    $("view-provider")?.addEventListener("click", () => {
      state.selectedContact = providerKey(entry.login_via);
      openBindings();
    });

    const copyTotpBtn = $("btn-copy-totp");
    if (copyTotpBtn) {
      copyTotpBtn.addEventListener("click", async () => {
        const res = await api().copy_entry_totp(entry.id, 30);
        if (res && res.ok) {
          rememberEntry(entry);
          showToast("动态验证码已复制（已屏蔽剪贴板历史，30 秒后自动清空）", "success");
        } else {
          showToast((res && res.error) || "复制动态码失败", "error");
        }
      });
    }

    viewEl.querySelectorAll(".open-url-trigger").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const targetUrl = btn.getAttribute("data-url");
        const res = await api().open_external_url(targetUrl);
        if (res.ok) {
          rememberEntry(entry);
          showToast("已在系统浏览器中打开链接", "info");
        } else {
          showToast(res.error || "无法打开该链接", "error");
        }
      });
    });

    viewEl.querySelectorAll(".reveal-trigger").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.getAttribute("data-field-key");
        if (state.revealedSecrets.has(key)) {
          state.revealedSecrets.delete(key);
          renderRightPane();
          return;
        }
        const res = await api().reveal_entry_secret(entry.id, key);
        if (!btn.isConnected || state.mode !== "view" || state.lockingInProgress) return;
        if (res && res.ok) {
          state.revealedSecrets.set(key, res.value || "");
          renderRightPane();
        } else {
          showToast((res && res.error) || "解密失败", "error");
        }
      });
    });

    viewEl.querySelectorAll(".mark-recovery").forEach((btn) => {
      const index = Number(btn.dataset.index);
      const mark = async (mode = "abort") => {
        const res = await sessionResult(api().mark_recovery_code(entry.id, index, !codeStatus[index], mode));
        if (!res) return;
        if (res.conflict) return openConflictModal(res, mark);
        if (res.ok) applyUnlockedState(res, entry.id);
        else showToast(res.error, "error");
      };
      btn.addEventListener("click", () => mark());
    });

    viewEl.querySelectorAll(".secret-copy-trigger").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const key = btn.getAttribute("data-field-key");
        const res = await api().copy_entry_secret(entry.id, key, 30);
        if (res && res.ok) {
          rememberEntry(entry);
          showToast("敏感凭据已直接从后端复制（不经前端缓存，30 秒后自动清空）", "success");
        } else {
          showToast((res && res.error) || "复制失败", "error");
        }
      });
    });

    viewEl.querySelectorAll(".copy-trigger").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const val = btn.getAttribute("data-copy");
        const res = await api().copy_to_clipboard(val, 0, false);
        if (res.ok) {
          rememberEntry(entry);
          showToast("已复制到剪贴板", "success");
        } else {
          showToast(res.error || "复制失败", "error");
        }
      });
    });
  }

  // ==================== EDITOR FORM ====================
  function populateCategorySelect(selectedCat) {
    const sel = $("field-category");
    sel.innerHTML = "";
    const cats = state.categories.length ? [...state.categories] : ["开发与云服务", "工作与个人邮箱", "未分类"];
    if (selectedCat && !cats.includes(selectedCat)) cats.push(selectedCat);
    cats.forEach((c) => {
      const opt = document.createElement("option");
      opt.value = c;
      opt.textContent = c;
      if (c === selectedCat) opt.selected = true;
      sel.appendChild(opt);
    });
  }

  function addQaRow(question = "", answer = "") {
    const container = $("qa-rows-container");
    const row = document.createElement("div");
    row.className = "qa-edit-row";
    row.innerHTML = `
      <input type="text" class="qa-q-input" placeholder="密保问题（例如：你少年时代最好的朋友叫什么名字？）" value="${escapeHtml(question)}" />
      <input type="text" class="qa-a-input" placeholder="密保答案（落盘自动加密）" value="${escapeHtml(answer)}" />
      <button type="button" class="icon-btn btn-remove-qa" title="移除此条">✕</button>
    `;
    row.querySelector(".btn-remove-qa").addEventListener("click", () => row.remove());
    container.appendChild(row);
  }

  function applyPrivateTemplate() {
    const picker = $("private-template");
    const fields = {
      api: ["API Key", "API Secret", "访问令牌"],
      server: ["主机与端口", "SSH 私钥", "私钥口令"],
      database: ["连接字符串", "数据库名", "访问凭据"],
      license: ["授权码", "激活邮箱", "订单编号"],
    }[picker.value];
    if (!fields) return;
    picker.value = "";
    const existing = new Set(Array.from($("private-rows").querySelectorAll(".private-name"), el => el.value.trim()));
    const missing = fields.filter(name => !existing.has(name));
    if (!missing.length) return showToast("模板中的字段已全部添加", "info");
    for (const name of missing) addPrivateRow(name, "", true);
    $("private-rows").children[$("private-rows").children.length - missing.length].querySelector("textarea").focus();
  }

  function addPrivateRow(name = "", value = "", template = false) {
    const row = document.createElement("div");
    row.className = "qa-edit-row";
    row.innerHTML = `
      <input type="text" class="private-name" aria-label="私密字段名称" placeholder="名称，如 API Token" required autocomplete="off">
      <textarea rows="2" class="private-value" aria-label="私密字段内容" placeholder="加密内容" required autocomplete="off" spellcheck="false"></textarea>
      <button type="button" class="icon-btn" title="移除私密字段">✕</button>`;
    row.querySelector("input").value = name;
    const input = row.querySelector("textarea");
    input.value = value;
    if (template) {
      input.required = false;
      input.placeholder = "选填，空白项不保存";
    }
    row.querySelector("button").addEventListener("click", () => row.remove());
    $("private-rows").appendChild(row);
    if (!name) row.querySelector("input").focus();
  }

  function parseTagsInput() {
    return $("field-tags")
      .value.replace(/，/g, ",")
      .split(",")
      .map((s) => s.trim())
      .filter(Boolean);
  }

  function syncPresetTagHighlights() {
    const current = parseTagsInput();
    document.querySelectorAll("#preset-tags-bar .preset-chip").forEach((chip) => {
      const tag = chip.getAttribute("data-tag");
      chip.classList.toggle("selected", current.includes(tag));
    });
  }

  function renderPresetTagsBar() {
    const bar = $("preset-tags-bar");
    if (!bar) return;
    const currentCat = ($("field-category").value || "").trim();
    const savedList = (state.savedTags && state.savedTags[currentCat]) || [];

    bar.innerHTML = `<span class="preset-hint">快捷标签：</span>`;
    if (savedList.length === 0) {
      const emptyHint = document.createElement("span");
      emptyHint.className = "preset-hint";
      emptyHint.textContent = "暂无（上方输入标签后按 Enter 或保存账号即自动记录）";
      bar.appendChild(emptyHint);
      return;
    }

    const activeTags = parseTagsInput();
    savedList.forEach((tag) => {
      const chip = document.createElement("span");
      chip.className = `preset-chip${activeTags.includes(tag) ? " selected" : ""}`;
      chip.setAttribute("data-tag", tag);

      const labelBtn = document.createElement("button");
      labelBtn.type = "button";
      labelBtn.className = "preset-chip-label";
      labelBtn.textContent = tag;
      labelBtn.title = "点击选用或取消该标签";
      labelBtn.addEventListener("click", () => {
        const list = parseTagsInput();
        const idx = list.indexOf(tag);
        if (idx >= 0) list.splice(idx, 1);
        else list.push(tag);
        $("field-tags").value = list.join(", ");
        syncPresetTagHighlights();
      });

      const delBtn = document.createElement("button");
      delBtn.type = "button";
      delBtn.className = "preset-chip-del";
      delBtn.textContent = "×";
      delBtn.title = `删除快捷标签「${tag}」`;
      delBtn.addEventListener("click", async (ev) => {
        ev.stopPropagation();
        const doDelTag = async (mode = "abort") => {
          const res = await sessionResult(api().delete_saved_tag(currentCat, tag, mode));
          if (!res) return;
          if (res.conflict) return openConflictModal(res, doDelTag);
          if (res.ok) {
            state.savedTags = res.saved_tags || {};
            renderPresetTagsBar();
            showToast(`已删除快捷标签「${tag}」`, "info");
          } else {
            showToast(res.error || "删除标签失败", "error");
          }
        };
        await doDelTag("abort");
      });

      chip.appendChild(labelBtn);
      chip.appendChild(delBtn);
      bar.appendChild(chip);
    });
  }

  function openEditor(entry = null, isDuplicate = false, focusFieldId = "field-title") {
    state.mode = "edit";
    state.editorSession = Symbol();
    const hasSource = Boolean(entry);
    const isEdit = hasSource && !isDuplicate;
    $("editor-heading").textContent = isDuplicate
      ? "复制新建账号"
      : isEdit
      ? "编辑账号记录"
      : "新建账号记录";
    $("field-id").value = isEdit ? entry.id : "";
    $("field-favorite").checked = hasSource ? Boolean(entry.favorite) : false;
    state.editingCustomFields =
      isDuplicate && entry.custom_fields ? { ...entry.custom_fields } : null;

    const defaultCat = hasSource
      ? entry.category
      : state.filterType === "category" && state.filterCategory
      ? state.filterCategory
      : state.categories[0] || "开发与云服务";

    populateCategorySelect(defaultCat);
    $("field-platform").value = hasSource ? entry.platform || "" : "";
    $("field-title").value = hasSource
      ? isDuplicate
        ? `${entry.title} (副本)`
        : entry.title || ""
      : "";
    $("field-tags").value = hasSource ? (entry.tags || []).join(", ") : state.filterTag || "";
    $("field-username").value = hasSource ? entry.username || "" : "";
    $("field-password").value = hasSource ? entry.password || "" : "";
    $("field-password").type = "password";
    $("field-phone").value = hasSource ? entry.phone || "" : "";
    $("field-recovery-email").value = hasSource ? entry.recovery_email || "" : "";
    $("field-login-via").value = hasSource ? entry.login_via : "";
    const options = new Set(["Google", "Apple", "GitHub", "Microsoft", "微信", "QQ"]);
    for (const other of state.entries) {
      if (other.login_via) options.add(other.login_via);
      if (other.id !== entry?.id && other.username) options.add(loginOption(other));
    }
    $("login-options").replaceChildren(...Array.from(options, value => new Option(value, value)));
    const date = hasSource ? entry.expires_on : "";
    $("field-expires").type = Number.isNaN(expiryDays(date)) ? "text" : "date";
    $("field-expires").value = date;
    $("field-url").value = hasSource ? entry.url || "" : "";
    $("field-2fa").value = hasSource ? entry.two_fa_recovery || entry.totp_secret || "" : "";
    $("field-notes").value = hasSource ? entry.notes || "" : "";
    $("private-upgrade").classList.toggle("hidden", state.vaultVersion >= 3);
    $("private-rows").replaceChildren();
    const fields = hasSource ? entry.private_fields : {};
    $("field-private-notes").value = fields["私密备注"] || "";
    for (const [name, value] of Object.entries(fields)) {
      if (name !== "私密备注") addPrivateRow(name, value);
    }
    $("inline-pwgen-box").classList.add("hidden");

    const qaContainer = $("qa-rows-container");
    qaContainer.innerHTML = "";
    if (hasSource && entry.security_questions && entry.security_questions.length > 0) {
      entry.security_questions.forEach((qa) => addQaRow(qa.question, qa.answer));
    }

    updateEditorTotpPreview();
    renderPresetTagsBar();
    renderRightPane();
    setTimeout(() => {
      const targetEl = $(focusFieldId) || $("field-title");
      if (targetEl) {
        targetEl.focus();
        if (isDuplicate && targetEl === $("field-title")) targetEl.select();
      }
    }, 40);
  }

  function openNotesRiskModal(risks, onConfirmSaveAnyway) {
    const itemsHtml = (risks || [])
      .map((r) => {
        if (typeof r === "string") {
          return `<div class="risk-item"><strong>• ${escapeHtml(r)}</strong></div>`;
        }
        return `
        <div class="risk-item">
          <div><strong>• ${escapeHtml(r.label)}</strong></div>
          <div style="color:var(--text-secondary);margin-top:2px">${escapeHtml(r.detail || "")}</div>
        </div>`;
      })
      .join("");

    openModal({
      title: "⚠️ 备注栏疑似包含高敏感密钥或密码",
      wide: true,
      bodyHtml: `
        <p style="font-size:13px;line-height:1.65;color:var(--text-primary)">
          为了支持在 Obsidian / VS Code 中直接阅读说明，「<strong>备注说明</strong>」字段在本地 <code>.md</code> 文件中是<strong>明文存储</strong>的。系统检测到您在备注中填写了以下疑似敏感凭据：
        </p>
        <div class="risk-list">${itemsHtml}</div>
        <p style="font-size:12.5px;color:var(--text-secondary);line-height:1.55">
          可以将整段内容移到「私密备注」，检查后再保存。
        </p>
      `,
      footerButtons: [
        {
          label: "移到私密备注",
          className: "btn-primary",
          onClick: () => {
            const notes = $("field-private-notes");
            notes.value = [notes.value, $("field-notes").value].filter(Boolean).join("\n\n");
            $("field-notes").value = "";
            closeModal();
            notes.focus();
          },
        },
        {
          label: "返回修改",
          onClick: closeModal,
        },
        {
          label: "知晓风险，仍明文保存",
          className: "btn-danger-ghost",
          onClick: async () => {
            closeModal();
            await onConfirmSaveAnyway();
          },
        },
      ],
    });
  }

  async function submitEditorForm(ev) {
    ev.preventDefault();
    const qaRows = [];
    document.querySelectorAll("#qa-rows-container .qa-edit-row").forEach((row) => {
      const q = row.querySelector(".qa-q-input").value.trim();
      const a = row.querySelector(".qa-a-input").value.trim();
      if (q || a) qaRows.push({ question: q, answer: a });
    });

    const privateFields = new Map();
    for (const row of $("private-rows").children) {
      const name = row.querySelector("input").value.trim();
      const value = row.querySelector("textarea");
      if (!value.required && !value.value) continue;
      if (!name || name === "私密备注" || privateFields.has(name)) {
        showToast("请使用不重复的字段名，「私密备注」为保留名称", "error");
        row.querySelector("input").focus();
        return;
      }
      privateFields.set(name, value.value);
    }
    const privateNotes = $("field-private-notes").value;
    if (privateNotes) privateFields.set("私密备注", privateNotes);

    const payload = {
      id: $("field-id").value.trim(),
      private_fields: Object.fromEntries(privateFields),
      category: $("field-category").value.trim(),
      platform: $("field-platform").value.trim(),
      title: $("field-title").value.trim(),
      favorite: $("field-favorite").checked,
      tags: $("field-tags").value,
      username: $("field-username").value.trim(),
      password: $("field-password").value,
      totp_secret: "",
      phone: $("field-phone").value.trim(),
      recovery_email: $("field-recovery-email").value.trim(),
      login_via: $("field-login-via").value.trim(),
      expires_on: $("field-expires").value,
      url: $("field-url").value.trim(),
      security_questions: qaRows,
      two_fa_recovery: $("field-2fa").value.trim(),
      notes: $("field-notes").value,
      custom_fields: state.editingCustomFields,
    };

    const doSave = async (mode = "abort", allowRiskyNotes = false) => {
      const res = await sessionResult(api().save_entry(payload, mode, allowRiskyNotes));
      if (!res) return;
      if (res.notes_warning) {
        return openNotesRiskModal(res.risks, () => doSave(mode, true));
      }
      if (res.conflict) {
        return openConflictModal(res, (resolvedMode) => doSave(resolvedMode, allowRiskyNotes));
      }
      if (!res.ok) {
        showToast(res.error || "保存失败", "error");
        return;
      }
      showToast(
        mode === "merge" || typeof mode === "object"
          ? "已合并选定的修改并加密保存至本地 .md 文件"
          : "已加密保存并更新至本地 .md 文件",
        "success"
      );
      applyUnlockedState(res, res.saved_id);
    };

    await doSave("abort", false);
  }

  function confirmDeleteEntry(entry) {
    openModal({
      title: "确认删除账号",
      bodyHtml: `<p style="line-height:1.6">确定要从本地 Markdown 密码库中删除 <strong>${escapeHtml(
        entry.title
      )}</strong> 吗？<br/><span style="font-size:12px;color:var(--text-muted)">删除前系统会自动在 .vault_backups 目录保留分层历史快照。</span></p>`,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "确认删除",
          className: "btn-danger",
          onClick: async () => {
            closeModal();
            const doDelete = async (mode = "abort") => {
              const res = await sessionResult(api().delete_entry(entry.id, mode));
              if (!res) return;
              if (res.conflict) return openConflictModal(res, doDelete);
              if (res.ok) {
                showToast("账号记录已删除", "info");
                state.selectedId = null;
                applyUnlockedState(res);
              } else {
                showToast(res.error || "删除失败", "error");
              }
            };
            await doDelete("abort");
          },
        },
      ],
    });
  }

  // ==================== CATEGORY MODALS ====================
  function openAddCategoryModal(onCreatedCallback = null) {
    openModal({
      title: "新建分类目录",
      bodyHtml: `
        <div class="form-group">
          <label>分类名称（对应 Markdown 中的 ## 二级标题）</label>
          <input type="text" id="modal-cat-name" placeholder="例如：游戏平台 / 银行金融 / AI工具" />
        </div>
      `,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "创建分类",
          className: "btn-primary",
          onClick: async () => {
            const name = $("modal-cat-name").value.trim();
            if (!name) return showToast("请输入分类名称", "error");
            const doAddCat = async (mode = "abort") => {
              const res = await sessionResult(api().add_category(name, mode));
              if (!res) return;
              if (res.conflict) return openConflictModal(res, doAddCat);
              if (!res.ok) return showToast(res.error, "error");
              closeModal();
              showToast(`已添加分类「${name}」`, "success");
              if (onCreatedCallback) {
                state.categories = res.categories || [];
                onCreatedCallback(name);
                renderSidebar();
              } else {
                state.filterType = "category";
                state.filterCategory = name;
                applyUnlockedState(res, state.selectedId);
              }
            };
            await doAddCat("abort");
          },
        },
      ],
    });
    setTimeout(() => $("modal-cat-name") && $("modal-cat-name").focus(), 50);
  }

  function openRenameCategoryModal(oldName) {
    openModal({
      title: "重命名分类",
      bodyHtml: `
        <div class="form-group">
          <label>将「${escapeHtml(oldName)}」修改为：</label>
          <input type="text" id="modal-rename-cat" value="${escapeHtml(oldName)}" />
        </div>
      `,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "保存修改",
          className: "btn-primary",
          onClick: async () => {
            const newName = $("modal-rename-cat").value.trim();
            if (!newName) return showToast("分类名称不能为空", "error");
            const doRename = async (mode = "abort") => {
              const res = await sessionResult(api().rename_category(oldName, newName, mode));
              if (!res) return;
              if (res.conflict) return openConflictModal(res, doRename);
              if (!res.ok) return showToast(res.error, "error");
              closeModal();
              if (state.filterType === "category" && state.filterCategory === oldName) {
                state.filterCategory = newName;
              }
              showToast("分类已重命名", "success");
              applyUnlockedState(res, state.selectedId);
            };
            await doRename("abort");
          },
        },
      ],
    });
    setTimeout(() => $("modal-rename-cat") && $("modal-rename-cat").select(), 50);
  }

  function openDeleteCategoryModal(catName, count) {
    const hint =
      count > 0
        ? `该分类下包含 <strong>${count}</strong> 条账号记录，删除分类后这些账号将自动移入「<strong>未分类</strong>」，数据不会丢失。`
        : `该分类下当前没有账号记录，可直接移除。`;
    openModal({
      title: `移除分类「${catName}」`,
      bodyHtml: `<p style="line-height:1.6">${hint}</p>`,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "确认移除",
          className: "btn-danger",
          onClick: async () => {
            closeModal();
            const doDelCat = async (mode = "abort") => {
              const res = await sessionResult(api().delete_category(catName, "未分类", mode));
              if (!res) return;
              if (res.conflict) return openConflictModal(res, doDelCat);
              if (res.ok) {
                if (state.filterType === "category" && state.filterCategory === catName) {
                  state.filterType = "all";
                  state.filterCategory = "";
                }
                showToast(`分类「${catName}」已移除`, "info");
                applyUnlockedState(res, state.selectedId);
              } else {
                showToast(res.error || "操作失败", "error");
              }
            };
            await doDelCat("abort");
          },
        },
      ],
    });
  }

  // ==================== PASSWORD GENERATOR & SETTINGS MODALS ====================
  async function openStandalonePasswordModal() {
    openModal({
      title: "🎲 随机强密码生成器",
      bodyHtml: `
        <div class="pw-preview-box selectable" id="modal-pw-output">生成中...</div>
        <div class="form-group">
          <label>密码长度: <strong id="modal-pw-len-label">20</strong> 位</label>
          <input type="range" id="modal-pw-len" min="8" max="64" value="20" style="width:100%" />
        </div>
        <div class="pwgen-row" style="margin-top:8px">
          <label class="chk-inline"><input type="checkbox" id="m-pw-upper" checked /> 大写字母</label>
          <label class="chk-inline"><input type="checkbox" id="m-pw-lower" checked /> 小写字母</label>
          <label class="chk-inline"><input type="checkbox" id="m-pw-digits" checked /> 数字</label>
          <label class="chk-inline"><input type="checkbox" id="m-pw-symbols" checked /> 特殊符号</label>
          <label class="chk-inline"><input type="checkbox" id="m-pw-noamb" checked /> 排除易混淆字符(0O1lI)</label>
        </div>
      `,
      footerButtons: [
        { label: "关闭", className: "btn-ghost", onClick: closeModal },
        {
          label: "重新生成",
          className: "btn-ghost",
          onClick: () => refreshModalPassword(),
        },
        {
          label: "复制密码",
          className: "btn-primary",
          onClick: async () => {
            const val = $("modal-pw-output").textContent;
            const result = await api().copy_to_clipboard(val, 30, true);
            if (!result.ok) return showToast(result.error, "error");
            showToast("强密码已复制（已屏蔽剪贴板历史，30 秒后自动清空）", "success");
          },
        },
      ],
    });

    async function refreshModalPassword() {
      const output = $("modal-pw-output");
      const len = parseInt($("modal-pw-len").value, 10);
      $("modal-pw-len-label").textContent = len;
      const res = await api().generate_random_password({
        length: len,
        use_upper: $("m-pw-upper").checked,
        use_lower: $("m-pw-lower").checked,
        use_digits: $("m-pw-digits").checked,
        use_symbols: $("m-pw-symbols").checked,
        exclude_ambiguous: $("m-pw-noamb").checked,
      });
      if (res.ok && output.isConnected) output.textContent = res.password;
    }

    ["modal-pw-len", "m-pw-upper", "m-pw-lower", "m-pw-digits", "m-pw-symbols", "m-pw-noamb"].forEach(
      (id) => $(id).addEventListener("input", refreshModalPassword)
    );
    await refreshModalPassword();
  }

  function openChangeMasterPasswordModal() {
    openModal({
      title: "🔑 修改主密码",
      bodyHtml: `
        <p style="font-size:12.5px;color:var(--text-secondary);margin-bottom:14px;line-height:1.5">
          修改主密码将重新生成随机盐值 (Salt)，并对全库所有密码、TOTP 密钥、密保答案与恢复码重新执行 AES-256-GCM 上下文绑定加密。
        </p>
        <div class="form-group">
          <label>当前主密码</label>
          <input type="password" id="mpw-old" placeholder="输入当前主密码校验身份" />
        </div>
        <div class="form-group">
          <label>新主密码</label>
          <input type="password" id="mpw-new" placeholder="输入新主密码（至少 8 位字符）" />
          <div id="mpw-pwd-meter" class="pwd-meter-wrap hidden">
            <div class="pwd-meter-track"><div id="mpw-pwd-fill" class="pwd-meter-fill"></div></div>
            <div id="mpw-pwd-hint" class="pwd-meter-hint"></div>
          </div>
        </div>
        <div class="form-group">
          <label>确认新主密码</label>
          <input type="password" id="mpw-confirm" placeholder="再次输入新主密码" />
        </div>
      `,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "确认重加密并保存",
          className: "btn-primary",
          onClick: async () => {
            const oldP = $("mpw-old").value;
            const newP = $("mpw-new").value;
            const cfmP = $("mpw-confirm").value;
            if (!oldP || !newP) return showToast("请填写完整密码信息", "error");
            if (newP.length < 8) return showToast("新主密码长度至少需要 8 个字符", "error");
            if (newP !== cfmP) return showToast("两次输入的新主密码不一致", "error");
            const doRotate = async (mode = "abort") => {
              const res = await sessionResult(api().change_master_password(oldP, newP, mode));
              if (!res) return;
              if (res.conflict) return openConflictModal(res, doRotate);
              if (!res.ok) return showToast(res.error || "修改失败", "error");
              closeModal();
              showToast(res.warning || "主密码已更新，快捷解锁需重新开启", res.warning ? "error" : "success");
              applyUnlockedState(res, state.selectedId);
            };
            await doRotate("abort");
          },
        },
      ],
    });

    const mpwNewEl = $("mpw-new");
    if (mpwNewEl) {
      mpwNewEl.addEventListener("input", () => {
        updateStrengthMeter(mpwNewEl.value, "mpw-pwd-meter", "mpw-pwd-fill", "mpw-pwd-hint");
      });
    }
  }

  async function unlockWithDevice() {
    const button = $("btn-device-unlock");
    if (button.disabled) return;
    const label = button.textContent;
    button.disabled = $("btn-unlock-submit").disabled = $("unlock-password").disabled = true;
    button.textContent = "正在等待系统验证…";
    $("unlock-error").classList.add("hidden");
    try {
      const res = await sessionResult(api().unlock_with_device());
      if (!res) return;
      if (!res.ok) throw new Error(res.error);
      $("unlock-password").value = "";
      applyUnlockedState(res);
    } catch (err) {
      $("unlock-error").textContent = err.message;
      $("unlock-error").classList.remove("hidden");
    } finally {
      button.disabled = $("btn-unlock-submit").disabled = $("unlock-password").disabled = false;
      button.textContent = label;
      if (!isWorkspaceUnlocked()) $("unlock-password").focus();
    }
  }

  async function openDeviceSettings() {
    closeSettingsPopover();
    const status = await sessionResult(api().get_status());
    if (!status) return;
    const device = status.quick_unlock;
    if (!isWorkspaceUnlocked()) return;
    const save = async (enabled) => {
      const field = $("device-password");
      const password = field ? field.value : "";
      if (enabled && field && !password) return showToast("请输入当前主密码", "error");
      if (field) field.value = "";
      const buttons = $("modal-footer").querySelectorAll("button");
      buttons.forEach((b) => b.disabled = true);
      try {
        const result = await api().configure_quick_unlock(enabled, $("device-auto").checked, password);
        if (!result.ok) return showToast(result.error, "error");
        if ($("device-auto")) closeModal();
        showToast(enabled ? "快捷解锁设置已保存" : "本机快捷解锁已关闭", "success");
      } catch (err) {
        showToast(err.message, "error");
      } finally {
        buttons.forEach((b) => b.disabled = false);
      }
    };
    openModal({
      title: "快捷解锁 · " + device.label,
      bodyHtml: `
        <p class="device-hint">能通过此系统账号验证的人都能打开当前密码库。请仅在个人账号上开启。</p>
        ${device.error ? '<p class="form-error">' + escapeHtml(device.error) + '</p>' : ""}
        ${device.enabled ? "" : `
          <div class="form-group">
            <label for="device-password">验证当前主密码</label>
            <input type="password" id="device-password" autocomplete="off" placeholder="输入主密码后完成一次系统验证" />
          </div>`}
        <label class="checkbox-row">
          <input type="checkbox" id="device-auto" ${!device.enabled || device.automatic ? "checked" : ""} />
          <span>启动时自动请求系统验证</span>
        </label>
        <p class="device-hint">锁定后可选择系统验证或主密码。改密后需重新开启。</p>`,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        ...(device.enabled ? [{ label: "关闭快捷解锁", className: "btn-ghost", onClick: () => save(false) }] : []),
        { label: device.enabled ? "保存" : "开启快捷解锁", className: "btn-primary", onClick: () => save(true) },
      ],
    });
  }

  function openAutoLockModal() {
    const presets = [
      { value: 0, label: "关闭闲置自动锁定" },
      { value: 1, label: "闲置 1 分钟后自动锁定" },
      { value: 5, label: "闲置 5 分钟后自动锁定" },
      { value: 15, label: "闲置 15 分钟后自动锁定（推荐）" },
      { value: 30, label: "闲置 30 分钟后自动锁定" },
      { value: 60, label: "闲置 1 小时后自动锁定" },
      { value: 120, label: "闲置 2 小时后自动锁定" },
    ];
    const curMins = Number(state.autoLockMinutes) || 0;
    const hasPreset = presets.some((p) => p.value === curMins);
    const optionsHtml = [
      ...presets,
      ...(hasPreset ? [] : [{ value: curMins, label: `闲置 ${curMins} 分钟后自动锁定` }]),
    ]
      .map(
        (opt) =>
          `<option value="${opt.value}" ${opt.value === curMins ? "selected" : ""}>${escapeHtml(
            opt.label
          )}</option>`
      )
      .join("");

    openModal({
      title: "🔒 自动锁定安全策略",
      bodyHtml: `
        <p style="font-size:12.5px;color:var(--text-secondary);margin-bottom:14px;line-height:1.55">
          自动锁定触发时，应用会立即清除内存中的派生密钥与明文凭据，并清空编辑区输入项（包括电脑休眠唤醒超时场景）。
        </p>
        <div class="form-group">
          <label for="modal-autolock-minutes">闲置超时锁定时间</label>
          <select id="modal-autolock-minutes">${optionsHtml}</select>
        </div>
        <label class="checkbox-row" style="margin-top:12px;margin-bottom:0">
          <input type="checkbox" id="modal-lock-minimize" ${state.lockOnMinimize ? "checked" : ""} />
          <span>窗口最小化或切入后台隐藏时立即锁定密码库</span>
        </label>
      `,
      footerButtons: [
        { label: "取消", className: "btn-ghost", onClick: closeModal },
        {
          label: "保存设置",
          className: "btn-primary",
          onClick: async () => {
            const mins = parseInt($("modal-autolock-minutes").value, 10) || 0;
            const minLock = $("modal-lock-minimize").checked;
            const res = await api().set_auto_lock_prefs(mins, minLock);
            if (!res.ok) return showToast(res.error || "保存失败", "error");
            state.autoLockMinutes = res.auto_lock_minutes;
            state.lockOnMinimize = res.lock_on_minimize;
            state.lastActivityAt = Date.now();
            syncAutoLockLabel();
            closeModal();
            showToast("自动锁定策略已更新", "success");
          },
        },
      ],
    });
  }

  async function openBackupHistoryModal(entryId = "") {
    const title = entryId ? "账号历史版本" : "历史快照与误删恢复";
    openModal({
      title, wide: true,
      bodyHtml: '<p id="backup-loading" class="quick-hint">正在读取历史快照…</p>',
      footerButtons: [{ label: "关闭", onClick: closeModal }],
    });
    const loading = $("backup-loading");
    const result = await api().list_backups(entryId);
    if (!loading.isConnected) return;
    if (!result.ok) {
      loading.textContent = result.error;
      return;
    }
    const list = document.createElement("div");
    list.className = "backup-list";
    loading.textContent = entryId
      ? "仅显示此账号的不同版本。可单独恢复密码，也可恢复该账号的全部字段。"
      : "选择快照预览差异。找回误删的账号时，无需回退整个密码库。";
    if (!result.backups.length) loading.textContent = entryId ? "未找到该账号的其他版本。" : "当前密码库还没有快照。";
    for (const item of result.backups) {
      const row = document.createElement("div");
      row.className = "backup-item";
      const summary = item.error || (item.requires_password ? "需要历史主密码"
        : item.fields ? item.fields.join("、") : `${item.entry_count} 条记录 · ${(item.size_bytes / 1024).toFixed(1)} KB`);
      row.innerHTML = `
        <div class="backup-item-main">
          <div class="backup-item-time">${escapeHtml(item.created_at)}</div>
          <div class="backup-item-sub">${escapeHtml(summary)}</div>
        </div>
        <button type="button" class="btn btn-ghost btn-xs preview-snapshot">预览</button>`;
      row.title = item.filename;
      row.querySelector("button").disabled = !!item.error;
      row.querySelector("button").addEventListener("click", () => previewSnapshot(item, entryId));
      list.appendChild(row);
    }
    loading.after(list);
  }

  async function previewSnapshot(item, entryId, password = "") {
    const back = { label: "返回列表", onClick: () => openBackupHistoryModal(entryId) };
    openModal({
      title: "检查历史快照", wide: true,
      bodyHtml: '<p class="quick-hint" id="snapshot-status">正在验证快照…</p>',
      footerButtons: [back],
    });
    const status = $("snapshot-status");
    const result = await api().preview_backup(item.filename, password);
    if (!status.isConnected) return;
    if (!result.ok) {
      if (!result.requires_backup_password) {
        status.textContent = result.error;
        return;
      }
      const submit = () => {
        const input = $("snapshot-password");
        const old = input.value;
        input.value = "";
        if (old) previewSnapshot(item, entryId, old);
      };
      openModal({
        title: "验证历史主密码",
        bodyHtml: `<label for="snapshot-password">${escapeHtml(result.error)}</label>
          <input type="password" autocomplete="off" id="snapshot-password">
          <p class="quick-hint">仅用于解锁这份快照。恢复后仍使用当前主密码。</p>`,
        footerButtons: [back, { label: "验证并预览", className: "btn-primary", onClick: submit }],
      });
      $("snapshot-password").addEventListener("keydown", (ev) => {
        if (ev.key === "Enter" && !ev.isComposing) submit();
      });
      $("snapshot-password").focus();
      return;
    }
    showSnapshotChanges(item, result, entryId);
  }

  function showSnapshotChanges(item, preview, entryId) {
    const changes = preview.changes.filter(change => !entryId || change.id === entryId);
    const footerButtons = [{ label: "返回列表", onClick: () => openBackupHistoryModal(entryId) }];
    if (!entryId) {
      footerButtons.push({ label: "恢复整个密码库…", className: "btn-danger-ghost", onClick: () => confirmRestore() });
    }
    openModal({
      title: `快照预览 · ${item.created_at}`, wide: true,
      bodyHtml: `<p class="quick-hint">${escapeHtml(preview.vault_name)} · 共 ${preview.entry_count} 条账号记录。仅列出差异，敏感内容不显示。</p>
        <input id="snapshot-query" type="text" placeholder="查找账号、分类或变更字段" aria-label="搜索快照差异" autocomplete="off">
        <div class="backup-list" id="snapshot-changes"></div>`,
      footerButtons,
    });
    const list = $("snapshot-changes");
    const query = $("snapshot-query");
    function render() {
      list.replaceChildren();
      for (const change of changes) {
        const summary = change.kind === "deleted" ? "当前库已删除" : change.kind === "current_only"
          ? "仅当前库存在，整库恢复将移除" : change.fields.join("、");
        if (![change.title, change.category, summary].join(" ").toLowerCase().includes(query.value.toLowerCase().trim())) continue;
        const row = document.createElement("div");
        row.className = "backup-item";
        row.innerHTML = `<div class="backup-item-main">
          <div class="backup-item-time">${escapeHtml(change.title)}</div>
          <div class="backup-item-sub">${escapeHtml(change.category)} · ${escapeHtml(summary)}</div>
        </div>`;
        if (change.kind !== "current_only") {
          if (change.can_restore_password) {
            const password = document.createElement("button");
            password.className = "btn btn-ghost btn-xs restore-password";
            password.textContent = "只恢复密码";
            password.addEventListener("click", () => confirmRestore(change, true));
            row.appendChild(password);
          }
          const restore = document.createElement("button");
          restore.className = "btn btn-primary btn-xs restore-entry";
          restore.textContent = change.kind === "deleted" ? "找回账号" : "恢复此账号";
          restore.addEventListener("click", () => confirmRestore(change));
          row.appendChild(restore);
        }
        list.appendChild(row);
      }
      if (!list.children.length) list.textContent = query.value ? "未找到匹配的差异。" : "账号内容与当前版本一致。";
    }
    query.addEventListener("input", render);
    render();

    function confirmRestore(change, passwordOnly = false) {
      const action = !change ? "恢复整个密码库" : passwordOnly ? "只恢复登录密码" : "恢复单个账号";
      const scope = !change ? "分类、标签和全部账号都将替换为快照版本。"
        : passwordOnly ? "该账号的其他字段和所有其他账号都将保留。" : "其他账号及其最新修改都将保留。";
      openModal({
        title: action,
        bodyHtml: `<p id="restore-confirm">${escapeHtml(change ? change.title : preview.vault_name)} · ${escapeHtml(item.created_at)}</p>
          <p class="binding-help">${scope}写入前会备份当前文件，主密码保持不变。${state.mode === "edit" ? "未保存的编辑将丢失。" : ""}</p>`,
        footerButtons: [
          { label: "取消", onClick: () => showSnapshotChanges(item, preview, entryId) },
          { label: "确认恢复", className: change ? "btn-primary" : "btn-danger", onClick: async () => {
            const panel = $("restore-confirm");
            const entries = state.entries;
            const submit = $("modal-footer").lastElementChild;
            submit.disabled = true;
            const result = await api().restore_backup(item.filename, change ? change.id : "", passwordOnly, preview.preview_id);
            if (state.lockingInProgress || state.entries !== entries) return;
            if (!result.ok) {
              showToast(result.error, "error");
              if (panel.isConnected) openBackupHistoryModal(entryId);
              return;
            }
            closeModal();
            state.filterType = "all";
            state.filterCategory = state.filterTag = "";
            clearSearch();
            applyUnlockedState(result, result.saved_id);
            showToast("已恢复，仍使用当前主密码", "success");
          } },
        ],
      });
    }
  }

  function openBatchEdit() {
    const entries = state.entries;
    const visible = getFilteredEntries();
    const categoryOptions = state.categories.map(c =>
      `<option value="${escapeHtml(c)}">${escapeHtml(c)}</option>`).join("");
    const selected = new Set();
    openModal({
      title: "批量整理账号", wide: true,
      bodyHtml: `
        <div class="selection-tools">
          <button type="button" class="link-btn" id="batch-all">全选筛选结果（${visible.length}）</button>
          <button type="button" class="link-btn" id="batch-none">清空选择</button>
        </div>
        <div class="selection-list" id="batch-rows"></div>
        <div class="selection-tools"><label for="batch-category">目标分类</label>
          <select id="batch-category"><option value="">保持原分类</option>${categoryOptions}</select></div>
        <div class="form-grid-2">
          <div class="form-group"><label for="batch-add">添加标签</label>
            <input id="batch-add" type="text" placeholder="用逗号分隔" autocomplete="off"></div>
          <div class="form-group"><label for="batch-remove">从选中账号移除标签</label>
            <input id="batch-remove" type="text" placeholder="用逗号分隔" autocomplete="off"></div>
        </div>
        <p class="binding-help">仅修改勾选账号的分类和标签，保存前自动生成一份历史快照。</p>`,
      footerButtons: [
        { label: "取消", onClick: closeModal },
        { label: "保存修改", className: "btn-primary", onClick: submit },
      ],
    });
    const list = $("batch-rows");
    const save = $("modal-footer").lastElementChild;
    const boxes = [];
    function sync() {
      save.disabled = !selected.size;
      save.textContent = `保存修改（${selected.size}）`;
    }
    for (const entry of visible) {
      const row = document.createElement("label");
      row.innerHTML = `<input type="checkbox">
        <span class="card-main"><strong>${escapeHtml(entry.title)}</strong>
          <span class="backup-item-sub">${escapeHtml([entry.username, entry.category, ...entry.tags].filter(Boolean).join(" · "))}</span>
        </span>`;
      const box = row.querySelector("input");
      box.onchange = () => {
        if (box.checked) selected.add(entry.id);
        else selected.delete(entry.id);
        sync();
      };
      boxes.push(box);
      list.appendChild(row);
    }
    $("batch-all").onclick = () => {
      visible.forEach((entry, i) => { selected.add(entry.id); boxes[i].checked = true; });
      sync();
    };
    $("batch-none").onclick = () => { selected.clear(); boxes.forEach(box => box.checked = false); sync(); };
    sync();

    function submit() {
      if (state.mode === "edit" && !window.confirm("整理账号会放弃当前未保存的编辑，继续吗？")) return;
      const ids = [...selected];
      const category = $("batch-category").value;
      const parse = id => $(id).value.split(/[,，]/).map(s => s.trim()).filter(Boolean);
      const add = parse("batch-add");
      const remove = parse("batch-remove");
      const commit = async (mode = "abort") => {
        save.disabled = true;
        const result = await api().batch_update_entries(ids, category, add, remove, mode);
        save.disabled = false;
        if (state.entries !== entries || state.lockingInProgress) return;
        if (result.conflict) return openConflictModal(result, commit);
        if (!result.ok) return showToast(result.error, "error");
        closeModal();
        state.filterType = category ? "category" : "all";
        state.filterCategory = category;
        state.filterTag = "";
        clearSearch();
        applyUnlockedState(result, ids[0]);
        showToast(`已整理 ${result.changed_count} 个账号`, "success");
      };
      commit();
    }
  }

  function showImportPreview(preview) {
    const rows = preview.rows;
    const fresh = rows.filter(row => row.kind === "new");
    const conflicts = rows.filter(row => row.kind === "conflict");
    const selected = new Set(fresh.map(row => row.id));
    const entries = state.entries;
    openModal({
      title: "确认导入 · " + preview.detected_source, wide: true,
      bodyHtml: `<div id="csv-preview">
        <p class="selection-summary">新增 ${fresh.length} · 疑似重复 ${conflicts.length} · 完全重复 ${preview.skipped_duplicates} · 空行 ${preview.skipped_empty}</p>
        <p class="binding-help">疑似重复项默认跳过，勾选后将另存为新账号。完全重复项不再导入。</p>
        <div class="selection-tools">
          <input type="text" id="csv-filter" placeholder="查找名称或账号" aria-label="筛选导入记录" autocomplete="off">
          <select id="csv-kind" aria-label="按导入状态筛选">
            <option value="">全部记录</option><option value="new">新增</option>
            <option value="conflict">疑似重复</option><option value="duplicate">完全重复</option>
          </select>
          <button type="button" class="link-btn" id="csv-only-new">只选新增</button>
          <button type="button" class="link-btn" id="csv-none">清空选择</button>
        </div>
        <div class="selection-list" id="csv-rows"></div>
        <div class="selection-tools" id="csv-navigation">
          <button type="button" class="link-btn" id="csv-prev">上一页</button>
          <span id="csv-page"></span><button type="button" class="link-btn" id="csv-next">下一页</button>
        </div>
        <p class="binding-help" id="csv-warning" role="status"></p>
      </div>`,
      footerButtons: [
        { label: "取消", onClick: closeModal },
        { label: "导入", className: "btn-primary", onClick: () => {
          if (state.mode === "edit" && !window.confirm("导入会放弃当前未保存的编辑，继续吗？")) return;
          const ids = [...selected];
          const commit = async (mode = "abort") => {
            const submit = $("modal-footer").lastElementChild;
            if (submit) submit.disabled = true;
            const result = await api().confirm_csv_import(preview.preview_id, ids, mode);
            if (submit) submit.disabled = false;
            if (state.entries !== entries || state.lockingInProgress) return;
            if (result.conflict) return openConflictModal(result, commit);
            if (!result.ok) return showToast(result.error, "error");
            closeModal();
            state.filterType = "all";
            state.filterCategory = state.filterTag = "";
            clearSearch();
            applyUnlockedState(result, ids[0]);
            showToast(`已导入 ${result.imported_count} 条账号，${result.protected_notes} 条备注已移入私密备注`, "success");
          };
          commit();
        } },
      ],
    });
    $("csv-preview").dataset.previewId = preview.preview_id;
    const list = $("csv-rows");
    const submit = $("modal-footer").lastElementChild;
    const pageSize = 50;
    let page = 0;
    function updateSummary() {
      submit.disabled = !selected.size;
      submit.textContent = `导入选中项（${selected.size}）`;
      const upgrade = state.vaultVersion < 3 && rows.some(r => selected.has(r.id) && r.has_private_fields);
      $("csv-warning").textContent = upgrade
        ? "选中项包含私密内容，保存将升级密码库。请先升级其他设备，已发布的 v0.4.0 无法解锁新版库。"
        : "只写入勾选的记录。请在导入完成后妥善处理原始明文 CSV。";
    }
    function render() {
      const term = $("csv-filter").value.trim().toLowerCase();
      const kind = $("csv-kind").value;
      const visible = rows.filter(row => (!kind || row.kind === kind)
        && [row.title, row.username].join(" ").toLowerCase().includes(term));
      list.replaceChildren();
      list.scrollTop = 0;
      for (const row of visible.slice(page * pageSize, (page + 1) * pageSize)) {
        const label = document.createElement("label");
        const stateLabel = { new: "新增", duplicate: "完全重复", conflict: "疑似重复" }[row.kind];
        const description = [row.category, row.username, row.protected_notes ? "敏感备注将加密" : "",
          row.different.length ? "差异 · " + row.different.join("、") : ""].filter(Boolean).join(" · ");
        label.innerHTML = `<input type="checkbox">
          <span class="card-main"><strong>${escapeHtml(row.title)}</strong>
            <span class="backup-item-sub">${escapeHtml(description)}</span></span>
          <span class="row-status ${row.kind}">${stateLabel}</span>`;
        const check = label.querySelector("input");
        check.checked = selected.has(row.id);
        check.disabled = row.kind === "duplicate";
        check.onchange = () => {
          if (check.checked) selected.add(row.id);
          else selected.delete(row.id);
          updateSummary();
        };
        list.appendChild(label);
      }
      if (!visible.length) list.textContent = "没有匹配的记录";
      const pages = Math.ceil(visible.length / pageSize);
      $("csv-navigation").classList.toggle("hidden", pages < 2);
      $("csv-page").textContent = `${page + 1} / ${pages}`;
      $("csv-prev").disabled = page === 0;
      $("csv-next").disabled = page + 1 >= pages;
      updateSummary();
    }
    $("csv-kind").onchange = $("csv-filter").oninput = () => { page = 0; render(); };
    $("csv-prev").onclick = () => { page--; render(); };
    $("csv-next").onclick = () => { page++; render(); };
    $("csv-only-new").onclick = () => { selected.clear(); fresh.forEach(r => selected.add(r.id)); render(); };
    $("csv-none").onclick = () => { selected.clear(); render(); };
    render();
  }

  function openImportExportModal() {
    openModal({
      title: "📥 批量导入与安全导出",
      wide: true,
      bodyHtml: `
        <div class="ie-section-card">
          <div class="ie-section-title">📥 从浏览器或其他密码管家导入 CSV</div>
          <p style="font-size:12.5px;color:var(--text-secondary);line-height:1.55;margin-bottom:10px">
            支持 Chrome、Edge、Firefox、Bitwarden、1Password 和 MD-Vault。疑似敏感的备注会整段转入加密的私密备注。
            ${state.vaultVersion < 3 ? "导入私密内容将升级此库，v0.4.0 及更早版本无法再解锁。" : ""}
          </p>
          <div class="form-group" style="margin-bottom:10px">
            <label for="ie-import-cat">默认归入分类（若 CSV 自带文件夹/分组列则优先保留原分组）</label>
            <input type="text" id="ie-import-cat" value="外部导入" placeholder="例如：外部导入 / 浏览器迁入" />
          </div>
          <button type="button" class="btn btn-primary btn-sm" id="btn-ie-do-import">选择 CSV 并预览…</button>
        </div>

        <div class="ie-section-card" style="margin-bottom:0">
          <div class="ie-section-title">📤 导出当前密码库备份</div>
          <p style="font-size:12.5px;color:var(--text-secondary);line-height:1.55;margin-bottom:10px">
            完整备份请使用加密 Markdown。<strong>明文 CSV 包含密码、动态码密钥、恢复码、密保答案和全部私密字段</strong>。导出需再次验证主密码。为保留原始内容未转义公式，请勿直接用表格软件打开。
          </p>
          <div style="margin-bottom:12px">
            <button type="button" class="btn btn-ghost btn-sm" id="btn-ie-export-md">🔒 导出加密 Markdown 备份 (.md)</button>
          </div>
          <div class="form-group" style="margin-bottom:8px">
            <label for="ie-export-mpw">导出明文 CSV 二次身份校验（输入当前主密码）</label>
            <div class="category-select-row">
              <input type="password" id="ie-export-mpw" placeholder="输入主密码以解锁明文 CSV 导出..." autocomplete="off" />
              <button type="button" class="btn btn-danger-ghost btn-sm" id="btn-ie-export-csv">导出明文 CSV</button>
            </div>
          </div>
        </div>
      `,
      footerButtons: [{ label: "关闭", className: "btn-ghost", onClick: closeModal }],
    });

    const importBtn = $("btn-ie-do-import");
    importBtn.addEventListener("click", async () => {
      importBtn.disabled = true;
      const preview = await api().preview_csv_file($("ie-import-cat").value.trim() || "外部导入");
      importBtn.disabled = false;
      if (!importBtn.isConnected || preview.cancelled) return;
      if (!preview.ok) return showToast(preview.error, "error");
      showImportPreview(preview);
    });

    const exportMdBtn = $("btn-ie-export-md");
    if (exportMdBtn) {
      exportMdBtn.addEventListener("click", async () => {
        const res = await api().export_vault_file("encrypted_md", "");
        if (!res || res.cancelled) return;
        if (res.ok) {
          closeModal();
          showToast(`加密 Markdown 备份已导出（共 ${res.entry_count} 条记录）`, "success");
        } else {
          showToast(res.error || "导出失败", "error");
        }
      });
    }

    const exportCsvBtn = $("btn-ie-export-csv");
    if (exportCsvBtn) {
      exportCsvBtn.addEventListener("click", async () => {
        const mpw = $("ie-export-mpw").value;
        if (!mpw) {
          showToast("请先输入当前主密码进行安全验证", "error");
          $("ie-export-mpw").focus();
          return;
        }
        const res = await api().export_vault_file("plaintext_csv", mpw);
        if (!res || res.cancelled) return;
        if (res.ok) {
          $("ie-export-mpw").value = "";
          closeModal();
          showToast(
            `已导出 ${res.entry_count} 条记录至明文 CSV，使用完毕后请及时彻底删除该 CSV 文件`,
            "info"
          );
        } else {
          showToast(res.error || "验证或导出失败", "error");
        }
      });
    }
  }

  async function openSwitchVaultModal() {
    async function switchTo(open) {
      if (state.mode === "edit" && !window.confirm("切换密码库会放弃未保存的编辑，继续吗？")) return;
      const result = await open();
      if (result.cancelled) return;
      if (!result.ok) return showToast(result.error, "error");
      closeModal();
      renderAuthStatus(result);
    }
    openModal({
      title: "切换密码库", wide: true,
      bodyHtml: `
        <p class="selection-summary">当前密码库 · ${escapeHtml(state.vaultName)}</p>
        <p class="backup-item-sub">${escapeHtml(state.vaultPath)}</p>
        <p class="binding-help">切换时会锁定当前库。本机保留最近 5 条路径，移除记录不会删除文件。</p>
        <div class="backup-list" id="recent-vaults"></div>`,
      footerButtons: [
        { label: "取消", onClick: closeModal },
        { label: "新建密码库", onClick: () => switchTo(() => api().choose_new_vault_location()) },
        { label: "打开已有文件", className: "btn-primary", onClick: () => switchTo(() => api().choose_existing_vault_file()) },
      ],
    });
    const list = $("recent-vaults");
    function render(result) {
      if (!list.isConnected) return;
      if (!result.ok) return showToast(result.error, "error");
      list.replaceChildren();
      for (const path of result.paths) {
        const row = document.createElement("div");
        row.className = "backup-item";
        row.innerHTML = `<div class="backup-item-main">
          <div class="backup-item-time">${escapeHtml(path.split(/[\\/]/).pop())}</div>
          <div class="backup-item-sub">${escapeHtml(path)}</div>
          </div>
          <button type="button" class="btn btn-ghost btn-xs">切换</button>
          <button type="button" class="link-btn">移除</button>`;
        row.querySelector(".btn").onclick = () => switchTo(() => api().switch_recent_vault(path));
        row.querySelector(".link-btn").onclick = async () => render(await api().forget_recent_vault(path));
        list.appendChild(row);
      }
    }
    render(await api().recent_vaults());
  }

  async function openUpdateModal(forceCheck = false) {
    openModal({
      title: "🔄 软件版本与自动更新",
      bodyHtml: `
        <p style="font-size:13px;color:var(--text-secondary)">
          当前本地版本：<code>v${escapeHtml(state.appVersion)}</code><br/>
          <span style="color:var(--text-muted)">正在连接 GitHub Releases 检查最新版本...</span>
        </p>
      `,
      footerButtons: [{ label: "关闭", className: "btn-ghost", onClick: closeModal }],
    });

    let info = !forceCheck && state.updateInfo && state.updateInfo.ok ? state.updateInfo : null;
    if (!info) {
      info = await api().check_app_update();
      if (info && info.ok) {
        state.updateInfo = info;
        if (typeof info.auto_check_updates === "boolean") {
          state.autoCheckUpdates = info.auto_check_updates;
        }
        renderUpdateIndicators();
      }
    }

    // Abort if modal was closed while waiting for network
    if ($("modal-overlay").classList.contains("hidden")) return;

    const autoChkHtml = `
      <label class="checkbox-row" style="margin-top:12px;margin-bottom:0">
        <input type="checkbox" id="chk-auto-update-pref" ${state.autoCheckUpdates ? "checked" : ""} />
        <span>启动软件时在后台自动检查新版本（仅向 GitHub 发起只读查询，不上传任何本地数据）</span>
      </label>
    `;

    function bindAutoUpdateToggle() {
      const chk = $("chk-auto-update-pref");
      if (chk) {
        chk.addEventListener("change", async () => {
          state.autoCheckUpdates = chk.checked;
          await api().set_auto_check_updates(chk.checked);
          showToast(
            chk.checked ? "已开启启动自动检查更新" : "已关闭启动自动检查更新",
            "info"
          );
        });
      }
    }

    if (!info || !info.ok) {
      openModal({
        title: "🔄 软件版本与自动更新",
        bodyHtml: `
          <p style="font-size:13px;line-height:1.6">
            当前本地版本：<code>v${escapeHtml(state.appVersion)}</code>
          </p>
          <div class="form-error" style="margin-top:10px">
            ${escapeHtml((info && info.error) || "检查更新失败，请检查网络连接")}
          </div>
          ${autoChkHtml}
        `,
        footerButtons: [
          { label: "关闭", className: "btn-ghost", onClick: closeModal },
          {
            label: "重试检查",
            className: "btn-ghost",
            onClick: () => openUpdateModal(true),
          },
          {
            label: "前往 GitHub Releases",
            className: "btn-primary",
            onClick: () => api().open_external_url("https://github.com/ataiben/md-vault/releases"),
          },
        ],
      });
      bindAutoUpdateToggle();
      return;
    }

    if (!info.has_update) {
      openModal({
        title: "✅ 当前已是最新版本",
        bodyHtml: `
          <p style="font-size:13.5px;line-height:1.7;color:var(--text-primary)">
            当前运行版本 <code>v${escapeHtml(info.current_version)}</code> 已是最新发布版本（远端最新：<code>${escapeHtml(info.tag_name)}</code>）。
          </p>
          ${autoChkHtml}
        `,
        footerButtons: [
          { label: "关闭", className: "btn-ghost", onClick: closeModal },
          {
            label: "重新检查",
            className: "btn-ghost",
            onClick: () => openUpdateModal(true),
          },
          {
            label: "查看历史版本",
            className: "btn-primary",
            onClick: () => api().open_external_url(info.release_url),
          },
        ],
      });
      bindAutoUpdateToggle();
      return;
    }

    const modeHint =
      info.install_mode === "git_source"
        ? "检测到当前为 Git 源码运行模式，点击下方按钮将自动执行 <code>git pull</code> 拉取最新代码并重启应用（您的本地密码库不受影响）。"
        : info.can_self_update
        ? "点击「一键下载并重启更新」将自动下载新版安装包、校验 SHA-256 完整性、替换本地程序并自动重启（您的本地 <code>.md</code> 密码库数据完全保留）。"
        : "当前运行环境请点击下方按钮前往 GitHub 下载最新安装包。";

    const notesText = info.release_notes || "包含功能体验优化与问题修复。";

    const buttons = [
      { label: "稍后再说", className: "btn-ghost", onClick: closeModal },
      {
        label: "浏览器打开下载页",
        className: "btn-ghost",
        onClick: () => api().open_external_url(info.release_url),
      },
    ];

    if (info.can_self_update) {
      buttons.push({
        label: "🚀 一键下载并重启更新",
        className: "btn-primary",
        onClick: async () => {
          const progWrap = $("update-progress-wrap");
          const progFill = $("update-progress-fill");
          const progText = $("update-progress-text");
          if (progWrap) progWrap.classList.remove("hidden");
          if (progFill) progFill.style.width = "5%";
          if (progText) progText.textContent = "正在准备下载更新...";

          document.querySelectorAll("#modal-footer button").forEach((b) => {
            b.disabled = true;
          });

          const res = await api().install_app_update();
          if (!res || !res.ok) {
            document.querySelectorAll("#modal-footer button").forEach((b) => {
              b.disabled = false;
            });
            showToast((res && res.error) || "自动更新失败，可尝试浏览器手动下载", "error");
            if (progText) {
              progText.textContent = (res && res.error) || "更新失败";
              progText.style.color = "var(--danger)";
            }
            return;
          }
          if (progFill) progFill.style.width = "100%";
          if (progText) progText.textContent = "更新已就绪，正在自动重启进入新版本...";
          showToast("更新完成，正在自动重启应用...", "success");
        },
      });
    } else {
      buttons.push({
        label: "🌐 前往下载新版",
        className: "btn-primary",
        onClick: () => api().open_external_url(info.release_url),
      });
    }

    openModal({
      title: `🎉 发现新版本 v${info.latest_version}`,
      bodyHtml: `
        <p style="font-size:13px;line-height:1.6">
          本地版本：<code>v${escapeHtml(info.current_version)}</code> &nbsp;→&nbsp;
          最新版本：<strong style="color:var(--success)">v${escapeHtml(info.latest_version)}</strong>
        </p>
        <div class="update-notes-box selectable">${escapeHtml(notesText)}</div>
        <p style="font-size:12px;color:var(--text-secondary);line-height:1.55">${modeHint}</p>
        <div id="update-progress-wrap" class="update-progress-wrap hidden">
          <div class="update-progress-bar">
            <div id="update-progress-fill" class="update-progress-fill"></div>
          </div>
          <div id="update-progress-text" class="update-progress-text">准备中...</div>
        </div>
        ${autoChkHtml}
      `,
      footerButtons: buttons,
    });
    bindAutoUpdateToggle();
  }

  // ==================== EVENT BINDINGS ====================
  function bindEvents() {
    // Show/hide password buttons on static forms
    document.querySelectorAll(".toggle-pwd-btn").forEach((btn) => {
      btn.addEventListener("click", () => {
        const target = $(btn.getAttribute("data-target"));
        if (target) {
          target.type = target.type === "password" ? "text" : "password";
        }
      });
    });

    // Auth file chooser actions
    $("btn-auth-open-existing").addEventListener("click", async () => {
      const res = await api().choose_existing_vault_file();
      if (res.ok) renderAuthStatus(res);
      else if (!res.cancelled) showToast(res.error, "error");
    });

    $("btn-auth-choose-new").addEventListener("click", async () => {
      const res = await api().choose_new_vault_location();
      if (res.ok) renderAuthStatus(res);
      else if (!res.cancelled) showToast(res.error, "error");
    });

    $("auth-vault-path").addEventListener("click", () => api().reveal_vault_in_explorer());

    $("btn-device-unlock").addEventListener("click", unlockWithDevice);
    $("btn-device-settings").addEventListener("click", openDeviceSettings);

    // Unlock submit
    $("unlock-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const pwd = $("unlock-password").value;
      if (!pwd) {
        $("unlock-error").textContent = "请输入主密码";
        $("unlock-error").classList.remove("hidden");
        return;
      }
      $("btn-device-unlock").disabled = true;
      $("btn-unlock-submit").disabled = true;
      $("btn-unlock-submit").textContent = "正在验证并解密...";
      try {
        const res = await sessionResult(api().unlock_vault(pwd));
        if (!res) return;
        if (!res.ok) {
          $("unlock-error").textContent = res.error || "解锁失败";
          $("unlock-error").classList.remove("hidden");
        } else {
          $("unlock-password").value = "";
          applyUnlockedState(res);
        }
      } finally {
        $("btn-device-unlock").disabled = false;
        $("btn-unlock-submit").disabled = false;
        $("btn-unlock-submit").textContent = "解锁密码库";
      }
    });

    // Live strength meter on create vault master password
    if ($("create-password")) {
      $("create-password").addEventListener("input", () => {
        updateStrengthMeter(
          $("create-password").value,
          "create-pwd-meter",
          "create-pwd-fill",
          "create-pwd-hint"
        );
      });
    }

    // Create vault submit
    $("create-form").addEventListener("submit", async (ev) => {
      ev.preventDefault();
      const name = $("create-vault-name").value.trim() || "我的账号密码库";
      const p1 = $("create-password").value;
      const p2 = $("create-password-confirm").value;
      const useTpl = $("create-use-template").checked;

      if (p1.length < 8) {
        $("create-error").textContent = "主密码长度至少需要 8 个字符";
        $("create-error").classList.remove("hidden");
        return;
      }
      if (p1 !== p2) {
        $("create-error").textContent = "两次输入的主密码不一致";
        $("create-error").classList.remove("hidden");
        return;
      }

      $("btn-create-submit").disabled = true;
      $("btn-create-submit").textContent = "正在生成加密密钥并写入 .md...";
      try {
        const res = await sessionResult(api().create_vault(p1, name, useTpl));
        if (!res) return;
        if (!res.ok) {
          $("create-error").textContent = res.error || "创建失败";
          $("create-error").classList.remove("hidden");
        } else {
          showToast("加密 Markdown 密码库创建成功！", "success");
          applyUnlockedState(res);
        }
      } finally {
        $("btn-create-submit").disabled = false;
        $("btn-create-submit").textContent = "创建并进入密码库";
      }
    });

    // Topbar buttons
    $("btn-reveal-md").addEventListener("click", () => api().reveal_vault_in_explorer());

    $("btn-sync-external").addEventListener("click", async () => {
      const res = await sessionResult(api().reload_from_disk());
      if (!res) return;
      if (res.ok) {
        showToast("已从本地 .md 文件同步最新内容", "success");
        applyUnlockedState(res, state.selectedId);
      } else {
        showToast(res.error || "同步失败", "error");
      }
    });

    $("btn-new-entry").addEventListener("click", () => openEditor(null));
    $("btn-empty-new").addEventListener("click", () => openEditor(null));
    $("btn-open-pwgen").addEventListener("click", openStandalonePasswordModal);

    if ($("btn-sidebar-settings")) {
      $("btn-sidebar-settings").addEventListener("click", (ev) => {
        ev.stopPropagation();
        const pop = $("settings-popover");
        if (!pop) return;
        const willShow = pop.classList.contains("hidden");
        pop.classList.toggle("hidden", !willShow);
        $("btn-sidebar-settings").classList.toggle("active", willShow);
      });
    }

    document.addEventListener("click", (ev) => {
      const wrap = $("sidebar-settings-wrap");
      if (wrap && !wrap.contains(ev.target)) {
        closeSettingsPopover();
      }
    });

    $("btn-switch-vault").addEventListener("click", () => {
      closeSettingsPopover();
      openSwitchVaultModal();
    });
    if ($("btn-import-export")) {
      $("btn-import-export").addEventListener("click", () => {
        closeSettingsPopover();
        openImportExportModal();
      });
    }
    if ($("btn-backup-history")) {
      $("btn-backup-history").addEventListener("click", () => {
        closeSettingsPopover();
        openBackupHistoryModal();
      });
    }
    if ($("btn-auto-lock")) {
      $("btn-auto-lock").addEventListener("click", () => {
        closeSettingsPopover();
        openAutoLockModal();
      });
    }
    $("btn-change-mpw").addEventListener("click", () => {
      closeSettingsPopover();
      openChangeMasterPasswordModal();
    });

    $("btn-toggle-theme").addEventListener("click", () => {
      const html = document.documentElement;
      const next = html.getAttribute("data-theme") === "dark" ? "light" : "dark";
      html.setAttribute("data-theme", next);
      localStorage.setItem("md_vault_theme", next);
      syncThemeLabel();
    });

    if ($("btn-check-update")) {
      $("btn-check-update").addEventListener("click", () => {
        closeSettingsPopover();
        openUpdateModal(false);
      });
    }
    if ($("btn-auth-update")) {
      $("btn-auth-update").addEventListener("click", () => openUpdateModal(false));
    }

    $("btn-lock-vault").addEventListener("click", async () => {
      await lockWorkspaceWithReason("密码库已安全锁定");
    });

    // Left Sidebar Quick Filters
    document.querySelectorAll("#quick-nav-list .nav-item").forEach((li) => {
      li.addEventListener("click", () => {
        state.filterType = li.getAttribute("data-filter-type");
        state.filterCategory = "";
        state.filterTag = "";
        if (state.mode === "edit") state.mode = "view";
        state.revealedSecrets.clear();
        stopTotpTimer();
        const filtered = getFilteredEntries();
        if (!filtered.some((e) => e.id === state.selectedId)) {
          state.selectedId = filtered.length ? filtered[0].id : null;
        }
        renderWorkspace();
      });
    });

    $("btn-add-category").addEventListener("click", () => openAddCategoryModal());
    $("btn-clear-tag").addEventListener("click", () => {
      state.filterTag = "";
      renderWorkspace();
    });

    $("btn-quick-search").addEventListener("click", () => openQuickSearch());
    $("btn-browser-settings").addEventListener("click", openBrowserSettings);
    $("btn-quick-key").addEventListener("click", configureQuickKey);
    $("btn-quit-app").addEventListener("click", () => {
      if (state.mode === "edit" && !window.confirm("退出会放弃未保存的编辑，继续吗？")) return;
      closeSettingsPopover();
      api().quit_app();
    });
    $("btn-bindings").addEventListener("click", openBindings);
    $("btn-batch").addEventListener("click", openBatchEdit);

    // Search Bar
    $("search-input").addEventListener("input", (ev) => {
      state.searchQuery = ev.target.value;
      $("btn-clear-search").classList.toggle("hidden", !state.searchQuery);
      renderAccountList();
    });

    $("btn-clear-search").addEventListener("click", () => {
      clearSearch();
      renderAccountList();
    });

    // Editor Form Controls
    $("btn-inline-new-cat").addEventListener("click", () => {
      openAddCategoryModal((createdCat) => {
        populateCategorySelect(createdCat);
        renderPresetTagsBar();
      });
    });

    $("field-category").addEventListener("change", () => {
      renderPresetTagsBar();
    });

    $("field-tags").addEventListener("input", syncPresetTagHighlights);

    $("field-tags").addEventListener("keydown", async (ev) => {
      if (ev.key === "Enter") {
        ev.preventDefault();
        const currentCat = ($("field-category").value || "未分类").trim();
        const tags = parseTagsInput();
        if (tags.length === 0) return;
        const doSaveQuickTags = async (mode = "abort") => {
          let lastRes = null;
          for (const t of tags) {
            lastRes = await sessionResult(api().add_saved_tag(currentCat, t, mode));
            if (!lastRes) return;
            if (lastRes && lastRes.conflict) {
              return openConflictModal(lastRes, doSaveQuickTags);
            }
          }
          if (lastRes && lastRes.ok) {
            state.savedTags = lastRes.saved_tags || {};
            renderPresetTagsBar();
            showToast("已将输入标签保存至当前分类快捷标签", "success");
          }
        };
        await doSaveQuickTags("abort");
      }
    });

    // Inline password generator in editor
    async function fillInlineGeneratedPassword() {
      const editor = state.editorSession;
      const len = parseInt($("inline-pw-len").value, 10);
      $("inline-pw-len-val").textContent = len;
      const res = await api().generate_random_password({
        length: len,
        use_upper: $("inline-pw-upper").checked,
        use_lower: $("inline-pw-lower").checked,
        use_digits: $("inline-pw-digits").checked,
        use_symbols: $("inline-pw-symbols").checked,
        exclude_ambiguous: $("inline-pw-noamb").checked,
      });
      if (res.ok && state.editorSession === editor) {
        $("field-password").value = res.password;
        $("field-password").type = "text";
      }
    }

    $("btn-inline-gen-pwd").addEventListener("click", async () => {
      const box = $("inline-pwgen-box");
      box.classList.toggle("hidden");
      if (!box.classList.contains("hidden")) {
        await fillInlineGeneratedPassword();
      }
    });

    $("inline-pw-len").addEventListener("input", () => {
      $("inline-pw-len-val").textContent = $("inline-pw-len").value;
    });
    $("btn-inline-pw-refresh").addEventListener("click", fillInlineGeneratedPassword);

    $("field-2fa").addEventListener("input", updateEditorTotpPreview);
    $("field-2fa").addEventListener("paste", (event) => {
      const image = Array.from(event.clipboardData.files).find(file => file.type.startsWith("image/"));
      if (!image) return;
      event.preventDefault();
      importTotpQr(image);
    });
    $("btn-totp-qr").addEventListener("click", () => importTotpQr());
    $("btn-recovery-codes").addEventListener("click", addRecoveryCodes);

    // Security QA helpers
    $("btn-add-qa-row").addEventListener("click", () => addQaRow("", ""));
    $("btn-add-private").addEventListener("click", () => addPrivateRow());
    $("private-template").addEventListener("change", applyPrivateTemplate);
    $("btn-fill-apple-qa").addEventListener("click", () => {
      const container = $("qa-rows-container");
      if (container.children.length === 0) {
        addQaRow("你少年时代最好的朋友叫什么名字？", "");
        addQaRow("你的第一份工作是在哪个城市？", "");
        addQaRow("你理想的工作是什么？", "");
      } else {
        showToast("当前已有密保问题行，可直接修改或点击 + 添加", "info");
      }
    });

    $("btn-cancel-edit").addEventListener("click", () => {
      state.mode = "view";
      renderRightPane();
    });

    $("entry-editor").addEventListener("submit", submitEditorForm);

    // Modal close
    $("btn-modal-close").addEventListener("click", closeModal);
    $("modal-overlay").addEventListener("click", (ev) => {
      if (ev.target === $("modal-overlay")) closeModal();
    });

    // Global Keyboard Shortcuts
    document.addEventListener("keydown", (ev) => {
      if (ev.isComposing) return;
      const isAppVisible = !$("app-workspace").classList.contains("hidden");
      if (ev.key === "Escape") {
        if (!isAppVisible && state.globalSearchActive) {
          $("unlock-password").value = "";
          finishGlobalSearch(true);
          return;
        }
        if (!$("modal-overlay").classList.contains("hidden")) {
          closeModal();
          return;
        }
        if ($("settings-popover") && !$("settings-popover").classList.contains("hidden")) {
          closeSettingsPopover();
          return;
        }
      }
      if (!isAppVisible) return;
      const shortcut = shortcutFromEvent(ev);
      if (shortcut && shortcut === quickKey) {
        ev.preventDefault();
        openQuickSearch();
        return;
      }
      if (!$("modal-overlay").classList.contains("hidden") && (ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() !== "l") {
        if (["f", "n", "s"].includes(ev.key.toLowerCase())) ev.preventDefault();
        return;
      }

      if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "f") {
        ev.preventDefault();
        $("search-input").focus();
        $("search-input").select();
      } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "n") {
        ev.preventDefault();
        openEditor(null);
      } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "l") {
        ev.preventDefault();
        $("btn-lock-vault").click();
      } else if ((ev.ctrlKey || ev.metaKey) && ev.key.toLowerCase() === "s" && state.mode === "edit") {
        ev.preventDefault();
        $("entry-editor").requestSubmit();
      }
    });

    // Idle & Minimize Auto-Lock Activity Tracking
    ["mousemove", "mousedown", "keydown", "wheel", "touchstart"].forEach((evtName) => {
      document.addEventListener(evtName, touchActivity, { passive: true });
    });

    document.addEventListener("visibilitychange", () => {
      if (document.hidden) {
        if (state.lockOnMinimize && isWorkspaceUnlocked()) {
          lockWorkspaceWithReason("窗口隐藏或最小化，密码库已自动安全锁定");
        }
      } else {
        checkIdleAutoLock();
      }
    });

    window.addEventListener("focus", () => {
      checkIdleAutoLock();
    });

    setInterval(() => {
      checkIdleAutoLock();
      if (isWorkspaceUnlocked() && !state.lockingInProgress && state.today !== localDay()) {
        state.today = localDay();
        renderWorkspace();
      }
    }, 5000);
  }

  // Backend auto-lock hook (e.g. native OS window minimized event)
  window.onBackendAutoLocked = (reason) => lockWorkspaceWithReason(reason, true);

  // External file modification hook invoked from Python FileWatcher
  window.onExternalVaultChanged = function () {
    const syncBtn = $("btn-sync-external");
    if (syncBtn) syncBtn.classList.remove("hidden");
    showToast("检测到外部编辑器更新了 .md 文件，可点击顶部黄色按钮同步", "info");
  };

  // Live download progress hook invoked from Python Auto-Updater
  window.onUpdateProgress = function (payload) {
    if (!payload) return;
    const fill = $("update-progress-fill");
    const txt = $("update-progress-text");
    if (fill && typeof payload.percent === "number") {
      fill.style.width = `${Math.max(0, Math.min(100, payload.percent))}%`;
    }
    if (txt && payload.message) {
      txt.textContent = payload.message;
    }
  };

  // Restore theme & adapt macOS shortcut hints & boot
  const savedTheme = localStorage.getItem("md_vault_theme");
  if (savedTheme === "light" || savedTheme === "dark") {
    document.documentElement.setAttribute("data-theme", savedTheme);
  }
  syncThemeLabel();

  const isMac = /Mac|iPhone|iPad|iPod/i.test(navigator.platform || navigator.userAgent || "");
  if (isMac) {
    if ($("btn-new-entry")) $("btn-new-entry").title = "快捷键 ⌘N";
    if ($("btn-lock-vault")) $("btn-lock-vault").title = "立即锁定密码库 (⌘L)";
    if ($("search-input")) {
      $("search-input").placeholder = "搜索标题、账号、平台、标签、手机、备注... (⌘F)";
    }
  }

  bindEvents();

  if (window.pywebview && window.pywebview.api) {
    refreshBootStatus();
  } else {
    window.addEventListener("pywebviewready", refreshBootStatus);
  }
})();
