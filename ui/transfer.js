// A check reads the selected backup only. Switching requires a separate save dialog.
window.createTransferUI = function ({
  $, state, api, escapeHtml: esc, openModal, closeModal, showToast, sessionResult,
  renderAuthStatus, openBackupHistoryModal,
}) {
  const close = { label: "关闭", onClick: () => closeModal() };
  const path = (value) => `<bdi class="transfer-path" dir="ltr">${esc(value)}</bdi>`;
  const when = (value) => esc(value ? value.replace("T", " ").slice(0, 19) : "时间未知");

  async function overview() {
    const revision = state.viewRevision;
    const info = await sessionResult(api().backup_status());
    if (!info || revision !== state.viewRevision) return;
    if (!info.ok) return showToast(info.error, "error");
    const file = info.last_backup;
    openModal({
      title: "备份与换机", wide: true,
      bodyHtml: `<div id="backup-overview" class="transfer">
        <section>
          <div class="transfer-row"><strong>当前密码库 · ${info.entry_count} 条</strong>
            <span>更新于 ${when(info.updated_at)}</span></div>
          ${path(info.vault_path)}
          ${info.available ? "" : '<p class="transfer-alert">原文件已不可用，请立即将当前数据另存备份。</p>'}
        </section>
        <section>
          <div class="transfer-row"><strong>上次独立备份</strong>
            <span>${file ? when(file.time) : "本机暂无备份记录"}</span></div>
          ${file ? path(file.path) : ""}
          ${file && !file.available ? '<p class="transfer-alert">上次的文件不在原位置，请连接设备或重新备份。</p>' : ""}
          <p>建议将 .md 文件存到另一块磁盘。密码等凭据已加密，账号、网址和普通备注可读，请妥善保管。</p>
          <div class="transfer-row">
            <span>本机快照 · ${info.snapshot_count} 份${info.latest_snapshot ? " · 最近 " + when(info.latest_snapshot) : ""}</span>
            ${info.snapshot_count ? '<button type="button" class="link-btn" id="backup-snapshots">查看快照</button>' : ""}
          </div>
        </section>
        <details><summary>如何换到新电脑？</summary>
          <ol>
            <li>点击「立即备份」，再用备份时的主密码检查新文件。</li>
            <li>把这份 .md 文件安全地复制到新电脑，安装最新版 MD-Vault。</li>
            <li>在新电脑的解锁或建库页选「检查或恢复备份」，验证后另存为新库。核对数据后再清理旧设备。</li>
          </ol>
          <p>快捷解锁和浏览器助手需要在新设备上重新设置。</p>
        </details>
      </div>`,
      footerButtons: [close,
        { label: "检查或恢复备份", onClick: () => choose() },
        { label: "立即备份", className: "btn-primary", onClick: () => save($("modal-footer").lastChild, true) },
      ],
    });
    $("backup-snapshots")?.addEventListener("click", () => openBackupHistoryModal());
  }

  async function save(button, refresh = false) {
    if (button.disabled) return;
    button.disabled = true;
    const result = await sessionResult(api().export_vault_file("encrypted_md", ""));
    button.disabled = false;
    if (!result || result.cancelled) return;
    if (!result.ok) return showToast(result.error, "error");
    if (button.isConnected) {
      if (refresh) await overview();
      else closeModal();
    }
    showToast(result.warning || `已另存并回读校验 ${result.entry_count} 条记录，可用主密码检查备份`, result.warning ? "error" : "success");
  }

  async function choose(snapshots = false) {
    const revision = state.viewRevision;
    const selected = await sessionResult(api().choose_backup_file(snapshots));
    if (!selected || selected.cancelled) return;
    if (revision !== state.viewRevision) {
      if (selected.ok) api().cancel_transfer(selected.token);
      return;
    }
    if (!selected.ok) return showToast(selected.error, "error");
    openModal({
      title: snapshots ? "检查本机快照" : "检查备份",
      bodyHtml: `<form id="backup-check" class="transfer">
        ${path(selected.path)}
        <p>只读检查文件及每条凭据，不会切换当前密码库。</p>
        <div class="form-group">
          <label for="backup-key">备份时的主密码</label>
          <input type="password" id="backup-key" required autocomplete="off" />
        </div>
        <div id="backup-error" class="form-error hidden" role="alert"></div>
      </form>`,
      footerButtons: [close, { label: "开始检查", className: "btn-primary", onClick: () => $("backup-check").requestSubmit() }],
    });
    const form = $("backup-check");
    form.dataset.transfer = selected.token;
    const key = $("backup-key");
    key.focus();
    form.addEventListener("submit", async (event) => {
      event.preventDefault();
      const button = $("modal-footer").lastChild;
      if (button.disabled) return;
      button.disabled = true;
      button.textContent = "正在检查…";
      $("backup-error").classList.add("hidden");
      const check = api().check_backup(selected.token, key.value);
      key.value = "";
      const result = await sessionResult(check);
      if (!result || !form.isConnected) return;
      if (!result.ok) {
        button.disabled = false;
        button.textContent = "重新检查";
        $("backup-error").textContent = result.error;
        $("backup-error").classList.remove("hidden");
        key.focus();
        return;
      }
      preview(selected, result);
    });
  }

  function preview(selected, info) {
    openModal({
      title: "备份检查结果",
      bodyHtml: `<div id="backup-preview" class="transfer">
        <section>
          <strong>${esc(info.vault_name)}</strong>
          ${path(selected.path)}
          <p>最近更新于 ${when(info.updated_at)} · 格式 v${info.vault_version}</p>
          <p>共 ${info.entry_count} 条记录，含 ${info.inactive_count} 条非活跃记录，${info.pending_count} 条待确认改密。</p>
        </section>
        <strong class="transfer-pass">主密码验证成功，已检查全部凭据</strong>
        ${info.checksum ? "<p>整份文件的校验值相符。</p>" :
          '<p class="transfer-alert">此文件没有整库校验值，无法判断是否缺失记录。请核对条数和更新时间。</p>'}
        <p>可直接关闭，或选择新文件名保存并切换到该副本。原库和备份都将保留。</p>
      </div>`,
      footerButtons: [close, { label: "恢复为新库…", className: "btn-primary", onClick: async () => {
        const button = $("modal-footer").lastChild;
        button.disabled = true;
        const result = await sessionResult(api().restore_backup_copy(selected.token));
        button.disabled = false;
        if (!result || result.cancelled) return;
        if (!result.ok) return showToast(result.error, "error");
        closeModal(false);
        renderAuthStatus(result);
        showToast("已切换到恢复的副本，请用备份时的主密码解锁", "success");
      } }],
    });
    $("backup-preview").dataset.transfer = selected.token;
  }

  return { overview, save, choose };
};
