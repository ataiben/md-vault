"use strict";

window.createOrganization = function ({
  $, state, api, escapeHtml: esc, openModal, closeModal, showToast, workspaceResult, sessionResult,
  openEditorById, openBatchEdit, applyOrganization, openConflictModal, formatUpgradeHint,
}) {
  const tabs = { archived: "已归档", closed: "已注销", trash: "回收站" };
  const cancel = { label: "取消", onClick: closeModal };
  const upgrade = () => state.vaultVersion < 4 ? `<p class="binding-help">${formatUpgradeHint}</p>` : "";

  function notify(message, undoId) {
    showToast(message, "success", "organization", undoId ? {
      label: "撤销",
      run: async () => {
        if (state.editorSession || !$("modal-overlay").classList.contains("hidden")) {
          return showToast("请先结束当前操作，再从归档或历史快照中恢复。");
        }
        const res = await workspaceResult(api().undo_organization(undoId), "已撤销整理");
        if (!res) return;
        if (!res.ok) return showToast(res.error, "error");
        applyOrganization(res);
        showToast("已撤销上次整理", "success");
      },
    } : null);
  }

  async function commit(write, message, selectedId = null, mode = "abort", mergeable = false) {
    const button = $("modal-footer").lastElementChild;
    button.disabled = true;
    const res = await workspaceResult(write(mode), message);
    button.disabled = false;
    if (!res) return;
    if (res.conflict && mergeable) return openConflictModal(res, choice => commit(write, message, selectedId, choice, true));
    if (!res.ok) return showToast(res.error, "error");
    applyOrganization(res, selectedId);
    notify(message, res.undo_id);
  }

  function move(entries, dest) {
    const ids = entries.map(e => e.id);
    const single = ids.length === 1;
    const title = single ? entries[0].title : ids.length + " 个账号";
    const bin = dest === "trash";
    const action = bin ? "移入回收站" : "归档";
    const message = bin ? "已移入回收站" : "已归档";
    const submit = dest => commit(
      mode => bin && single ? api().delete_entry(ids[0], mode) : api().move_accounts(ids, dest, mode),
      dest === "closed" ? "已标为注销" : message, null, "abort", true
    );
    openModal({
      title: action + " · " + title,
      bodyHtml: `<p class="selection-summary">${bin
        ? "记录将从日常列表和登录查找中移除。可以在回收站恢复，不会自动清空。"
        : "账号会退出日常列表、登录查找和体检，可在「归档与回收站」恢复。"}</p>
        ${bin ? "" : '<p class="binding-help">如果已在网站注销，可标为「已注销」。这里只记录状态，不会联系网站。</p>'}
        ${upgrade()}`,
      footerButtons: [cancel,
        ...(!bin && single ? [{ label: "标为已注销", onClick: () => submit("closed") }] : []),
        { label: action, className: bin ? "btn-danger" : "btn-primary", onClick: () => submit(dest) }],
    });
  }

  function purge(entry) {
    openModal({
      title: "从回收站永久删除？",
      bodyHtml: `<p class="selection-summary">将从当前库彻底删除「${esc(entry.title)}」及其凭据，不能直接撤销。</p>
        <p class="binding-help">原有快照和独立备份仍保留历史数据。操作前也会生成快照。</p>`,
      footerButtons: [
        { label: "取消", onClick: () => collection("trash") },
        { label: "永久删除", className: "btn-danger",
          onClick: () => commit(() => api().purge_trash_entry(entry.id), "已从当前密码库删除") },
      ],
    });
  }

  function switchTabs(groups, active, counts, select) {
    const nav = $("organize-tabs");
    for (const [key, label] of Object.entries(groups)) {
      const button = document.createElement("button");
      button.type = "button";
      button.dataset.tab = key;
      button.className = "btn btn-ghost btn-sm";
      button.textContent = label + " · " + counts[key];
      button.setAttribute("aria-pressed", String(key === active));
      button.onclick = () => select(key);
      nav.appendChild(button);
    }
  }

  function addRow(title, info, actions) {
    const row = document.createElement("div");
    row.className = "field-row";
    row.innerHTML = `<div class="field-meta">
        <strong>${esc(title)}</strong>
        <div class="field-label">${esc(info)}</div>
      </div><div class="field-ops"></div>`;
    for (const [text, run, danger] of actions) {
      const btn = document.createElement("button");
      btn.type = "button";
      btn.className = "btn btn-xs " + (danger ? "btn-danger-ghost" : "btn-ghost");
      btn.textContent = text;
      btn.onclick = run;
      row.lastElementChild.appendChild(btn);
    }
    $("organize-rows").appendChild(row);
  }

  function empty(message) {
    const rows = $("organize-rows");
    if (!rows.childElementCount) rows.innerHTML = `<div class="organize-empty">${esc(message)}</div>`;
  }

  function collection(tab = state.inactive[0]?.status || "archived") {
    openModal({
      title: "归档与回收站", wide: true,
      bodyHtml: `<div class="organize-tabs" id="organize-tabs"></div>
        <input id="inactive-filter" type="text" aria-label="查找历史账号" placeholder="查找名称、平台、账号或分类">
        <div class="organize-rows" id="organize-rows"></div>
        <p class="binding-help">恢复后可重新查看和复制凭据。「已注销」只记录状态，恢复此记录不会重新开通网站账号。</p>`,
      footerButtons: [{ label: "关闭", onClick: closeModal }],
    });
    const byStatus = {};
    for (const key of Object.keys(tabs)) byStatus[key] = state.inactive.filter(e => e.status === key).length;
    switchTabs(tabs, tab, byStatus, collection);
    const input = $("inactive-filter");
    function render() {
      const term = input.value.toLowerCase().trim();
      $("organize-rows").replaceChildren();
      for (const entry of state.inactive) {
        if (entry.status !== tab) continue;
        const label = [entry.username, entry.platform, entry.category].filter(Boolean).join(" · ");
        if (!(entry.title + " " + label).toLowerCase().includes(term)) continue;
        const actions = [["恢复", () => commit(mode => api().move_accounts([entry.id], "active", mode),
          "已恢复账号", entry.id, "abort", true)]];
        if (tab === "trash") actions.push(["永久删除", () => purge(entry), true]);
        addRow(entry.title, label, actions);
      }
      empty(term ? "没有匹配的记录" : "这里还没有记录");
    }
    input.oninput = render;
    render();
    input.focus();
  }

  function assistant(tab = "duplicates") {
    const entries = state.entries;
    const byId = new Map(entries.map(e => [e.id, e]));
    const platforms = new Map();
    const providers = new Set();
    for (const e of entries) {
      if (e.username) providers.add(((e.platform || e.title) + " · " + e.username).toLowerCase());
      if (!e.platform) continue;
      const key = e.platform.normalize("NFKC").toLowerCase().replace(/[\s._-]/g, "");
      if (!platforms.has(key)) platforms.set(key, []);
      platforms.get(key).push(e);
    }
    const labels = {
      duplicates: "疑似重复", urls: "缺少网址", categories: "未分类",
      names: "平台名称", links: "登录关联", stale: "长期未维护",
    };
    const groups = {
      duplicates: state.duplicateGroups.map(ids => ids.map(id => byId.get(id))),
      urls: entries.filter(e => !e.url),
      categories: entries.filter(e => e.category === "未分类"),
      names: [...platforms.values()].filter(group => new Set(group.map(e => e.platform)).size > 1),
      links: entries.filter(e => e.login_via.includes(" · ") && !providers.has(e.login_via.toLowerCase())),
      stale: entries.filter(e => Date.parse(e.updated_at.slice(0, 10)) < Date.now() - 365 * 86400000),
    };
    const help = {
      duplicates: "登录名相同且主机匹配的记录会在这里列出。缺少网址时按标题匹配，请核对后再合并。",
      urls: "补充 HTTPS 登录网址后，可通过浏览器助手查找。",
      categories: "可以一次为这些账号指定分类，或逐个编辑。",
      names: "这些平台的名称仅大小写、空格或标点有区别。请先核对，再选择统一写法。",
      links: "这些第三方登录来源在使用中的账号里没有找到对应记录。请核对平台名称或登录账号。",
      stale: "以下记录已有一年未修改。修改日期不代表登录日期，请确认用途后再归档。",
    };
    openModal({
      title: "整理助手", wide: true,
      bodyHtml: `<div class="organize-tabs" id="organize-tabs"></div>
        <p class="binding-help">${help[tab]}</p><div class="organize-rows" id="organize-rows"></div>`,
      footerButtons: [
        ...(tab === "categories" && groups.categories.length ?
          [{ label: "批量分配分类", onClick: () => openBatchEdit(groups.categories) }] : []),
        { label: "关闭", onClick: closeModal },
      ],
    });
    const counts = Object.fromEntries(Object.entries(groups).map(([key, group]) => [key, group.length]));
    switchTabs(labels, tab, counts, assistant);
    for (const item of groups[tab]) {
      if (tab === "duplicates") {
        for (const other of item.slice(1)) {
          addRow(item[0].title + "  /  " + other.title, item[0].username + " · " + item[0].category + " / " + other.category,
            [["对比", () => compare(item[0], other)]]);
        }
      } else if (tab === "names") {
        addRow([...new Set(item.map(e => e.platform))].join(" / "), item.length + " 个账号", [["统一名称", () => rename(item)]]);
      } else {
        const fields = { links: "field-login-via", urls: "field-url", categories: "field-category" };
        const actions = [["编辑", () => {
          closeModal(false);
          openEditorById(item.id, false, fields[tab] || "field-title");
        }]];
        if (tab === "stale") actions.push(["归档", () => move([item], "archived")]);
        addRow(item.title, [item.username, tab === "links" ? item.login_via : item.updated_at].filter(Boolean).join(" · "), actions);
      }
    }
    empty("暂无需要处理的记录");
  }

  async function compare(left, right) {
    const list = $("organize-rows");
    const result = await sessionResult(api().preview_duplicate(left.id, right.id));
    if (!result || !list.isConnected) return;
    if (!result.ok) return showToast(result.error, "error");
    const fields = result.fields.map((field, i) => `
      <div class="merge-row duplicate-row">
        <strong>${esc(field.label)}</strong>
        ${["left", "right"].map(side => `<label><input type="radio" name="merge-${i}" value="${side}"
          ${side === field.default ? "checked" : ""}><span>${esc(field[side])}</span></label>`).join("")}
      </div>`).join("");
    openModal({
      title: "合并前核对", wide: true,
      bodyHtml: `<p class="selection-summary">保留第一条账号，第二条移入回收站。星标、标签、别名和不同名称的自定义字段会合并。</p>
        <p class="binding-help">只列出有差异的字段。凭据始终隐藏，请核对登录网址与来源。</p>
        ${upgrade()}
        <div class="merge-row duplicate-row"><span>选择保留项</span>
          <strong>A · ${esc(left.title)}<br>${esc(left.updated_at)}</strong>
          <strong>B · ${esc(right.title)}<br>${esc(right.updated_at)}</strong></div>
        <div id="merge-options">${fields || '<p class="binding-help">没有需要选择的不同字段。</p>'}</div>`,
      footerButtons: [
        { label: "返回", onClick: () => assistant() },
        { label: "确认合并", className: "btn-primary", onClick: () => {
          const values = result.fields.map((field, i) => [
            field.key, $("merge-options").querySelector(`input[name="merge-${i}"]:checked`).value,
          ]);
          commit(() => api().merge_duplicate(result.preview_id, Object.fromEntries(values)), "已合并，第二条记录已移入回收站", left.id);
        } },
      ],
    });
  }

  function rename(group) {
    const options = [...new Set(group.map(e => e.platform))];
    openModal({
      title: "统一平台名称",
      bodyHtml: `<p class="binding-help">将更新以下 ${group.length} 条记录，并同步修改明确引用它们的第三方登录来源。</p>
        <div class="form-group"><label for="platform-choice">统一为</label>
        <select id="platform-choice">${options.map(value => `<option>${esc(value)}</option>`).join("")}</select></div>
        <div class="organize-rows" id="organize-rows"></div>`,
      footerButtons: [
        { label: "返回", onClick: () => assistant("names") },
        { label: "确认统一", className: "btn-primary", onClick: () => {
          const name = $("platform-choice").value;
          commit(() => api().unify_platform(group.map(e => e.id), name), "已统一平台名称");
        } },
      ],
    });
    for (const entry of group) addRow(entry.title, entry.platform + " · " + entry.username, []);
  }

  return { notify, move, collection, assistant };
};
