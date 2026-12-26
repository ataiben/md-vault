# <img src="ui/assets/icon.png" alt="MD-Vault" width="34" align="top" /> MD-Vault · 本地单文件 Markdown 加密账号管家

[![Release](https://img.shields.io/github/v/release/ataiben/md-vault?label=Download&color=success)](https://github.com/ataiben/md-vault/releases/latest)
[![CI](https://github.com/ataiben/md-vault/actions/workflows/ci.yml/badge.svg)](https://github.com/ataiben/md-vault/actions/workflows/ci.yml)
[![License: MIT](https://img.shields.io/badge/License-MIT-blue.svg)](LICENSE)
[![Python 3.9+](https://img.shields.io/badge/Python-3.9%2B-3776AB.svg)](https://www.python.org/)
[![Platform](https://img.shields.io/badge/Platform-Windows%20%7C%20macOS-lightgrey.svg)](#快速开始)

**MD-Vault** 是一款**纯本地存储、无云端后端、单文件持久化**的桌面账号与密码管理工具（支持 **Windows** 与 **macOS**）。

它将日常分散在各处的网站、工作与个人邮箱、开发与云服务、办公及娱乐平台等账号密码归类整理，统一保存在**单个结构清晰、人类可读的 `.md`（Markdown）文件**中：平时既可以用优雅的三栏桌面客户端管理，也可以随时用 **Obsidian / VS Code / 记事本** 直接打开查阅与编辑。

---

> **v0.5.0 升级提示**　首次保存或导入私密字段时，密码库会升级到格式 3，v0.4.0 及更早版本将无法解锁。请先备份原库，并将所有使用该库的设备升级到 v0.5.0 或更高版本。

## ✨ 核心特性

- **📄 单文件 `.md` 纯本地存储**：所有分类、标签与账号统一保存在单个 Markdown 文件中，无专有黑盒数据库格式，无云端服务器依赖，彻底杜绝格式锁定（Vendor Lock-in）。
- **🛡 上下文绑定强加密与按需解密（`ENC[v2:...]`）**：分类、标题、用途标签、登录账号保持明文便于检索；**登录密码、TOTP 密钥、密保答案、2FA 恢复码**采用 `PBKDF2-HMAC-SHA256 (600,000 次迭代) + AES-256-GCM` 并通过 AAD 绑定条目 ID 与字段名防替换，前端默认仅加载脱敏元数据，按需单字段解密。
- **自定义加密字段与私密备注**　编辑账号时可添加命名凭据和多行私密备注。API、服务器、数据库和软件授权模板只添加缺少的字段，空白模板项不会写入。字段名在 Markdown 中可见，详情页可逐项显示或复制内容。
- **换绑检查**　在侧栏按登录邮箱、辅助邮箱、绑定手机或手动登记的第三方登录逐项核对。可在账号编辑页选用「平台 · 用户名」，从详情的「查看关联」找到依赖同一登录来源的账号。来源按文字匹配，改名后需手动更新。勾选进度在锁定或切换库时清空，实际换绑需在对应平台完成。
- **到期提醒**　在编辑页设置凭据到期日。解锁后，侧栏按本地日期列出已过期和 30 天内到期的记录，按到期日排序。适用于证书、订阅或第三方令牌，独立于密码年龄。
- **快捷解锁（默认关闭）**　用主密码解锁后，进入「设置 → 快捷解锁」，再次输入主密码并完成系统验证。Windows Hello 可使用人脸、指纹或 PIN，支持安全隔区的 Mac 可用 Touch ID 或系统密码。启动时默认自动请求验证，锁定后可手动点击解锁。取消、系统不可用或更换设备时可输入主密码。源码运行 macOS 版的快捷解锁功能需要 Xcode 命令行工具，打包版已内置验证程序。
- **TOTP 与一次性恢复码**　输入 Base32 密钥、`otpauth://totp/` 链接，在编辑框粘贴截图或选择本机二维码图片。识别后请核对动态码再保存。通过「添加恢复码」每行录入一条，详情页可单独显示、复制、标记已用或撤销。已有自由文本不自动拆分，使用 `- [ ] 码值` 和 `- [x] 码值` 可手动登记状态。
- **🩺 纯本地离线密码安全体检**　检查弱密码、重复密码、未记录双重认证和至少 180 天未改密的账号。客户端首次设置或更换登录密码时记录「密码变更时间」，收藏、改备注和修改主密码均不重置。旧记录、外部手写明文密码及未提供改密日期的 CSV 标为未知，不用条目更新时间推算。
- **📥 CSV 导入预览**　支持 Chrome、Edge、Firefox、Bitwarden、1Password 和 MD-Vault。预览默认勾选新增项，疑似重复项可作为独立账号导入。只提交勾选的记录，完全重复项会跳过。可导出加密 Markdown 备份或验证主密码后导出明文 CSV。
- **批量整理与切换密码库**　在账号列表选择「批量整理」，同时更改多个账号的分类、添加或移除标签。「设置 → 切换密码库」显示本机偏好文件中最近的 5 个其他库路径，移除路径不会删除文件。切换后需重新解锁。
- **🔄 外部编辑与字段级三方合并**　检测到外部修改时可选择「智能合并并保存」。同一账号中双方各自修改的字段会合并，标签按增删合并，命名私密字段按名称逐项比较。同字段冲突或一方删除、另一方修改时，请逐项选择版本。凭据内容保持隐藏。保存前会复核磁盘版本。
- **☁️ 天然契合同步盘与笔记库**：支持一键挂载或切换电脑任意路径下的 `.md` 文件（例如直接存放在 **Obsidian 仓库、iCloud Drive、坚果云、OneDrive** 目录中实现多端同步）。
- **🗂 多账号高效归档与安全防护**：内置分类目录、快捷标签沉淀、强随机密码生成器与**备注栏高敏密钥防误填拦截**；支持**闲置超时 / 最小化自动锁定**，复制敏感凭据由后端直接写入剪贴板并**屏蔽系统剪贴板历史（Win+V / 云剪贴板 / macOS Concealed）**，30 秒后自动清空。
- **⏪ 历史版本与误删恢复**　在账号详情选择「查看账号历史」可只恢复登录密码或单个账号。在「设置 → 历史快照恢复」选择快照，预览差异后可找回已删账号或恢复整个库。历史快照位于同级 `.vault_backups/`，按最近 10 次、小时、日、周分层保留。使用旧主密码的快照需先验证旧主密码，恢复后仍用当前主密码。
- **🔄 内置一键在线更新（含 SHA-256 校验）**：支持连接 GitHub Releases 检测新版本，一键下载、校验安装包完整性并在本地自动替换重启升级（支持随时关闭启动自动检查）。
- **🌓 原生轻量桌面体验**：基于 `pywebview` 调用系统原生渲染引擎（Windows Edge WebView2 / macOS WebKit），支持深色与浅色主题切换。

---

## 🔍 存储格式预览（纯文本可读 + 核心凭据加密）

持久化后的 `.md` 文件可直接放入 Obsidian 或任意编辑器查看，结构干净清晰：

```markdown
---
vault_version: 2
vault_name: 我的账号密码库
kdf: pbkdf2-sha256
kdf_iterations: 600000
salt: 9xK2...
verifier: ENC[v2:...]
updated_at: '2026-11-16 11:00:00'
---

# 我的账号密码库

## 开发与云服务

### GitHub · 个人主力账号
<!-- id: acc_8f3a19c2 -->
- **收藏星标**: 是
- **服务/平台**: GitHub
- **分区/标签**: `主力`, `个人`, `开源`
- **登录账号**: `dev_demo@example.com`
- **登录密码**: `ENC[v2:r8Pq9L2...:k9Xm2vQ7...]`
- **辅助邮箱**: `backup_mail@example.com`
- **网址/入口**: https://github.com

#### 密保与恢复信息
- **密保问题 1**: 第一份工作所在的城市？ :: `ENC[v2:...]`
- **2FA / 恢复码**: `ENC[v2:...]`

#### 备注说明
已绑定硬件通行密钥（Passkey）与 TOTP 动态口令，每年定期轮换恢复码。
```

### 字段加密边界一览

| 字段类型 | 包含项 | 磁盘存储形式 |
| :--- | :--- | :--- |
| **明文检索层** | 分类、条目标题、服务平台、标签、登录账号、绑定手机、辅助邮箱、第三方登录、到期日、密码变更时间、网址、普通自定义字段、私密字段名、备注说明 | **明文 Markdown**（支持在外部编辑器快速搜索） |
| **加密保护层** | **登录密码**、**TOTP 密钥**、**密保问题答案**、**2FA 密钥 / 恢复码**、**私密字段内容（含私密备注）** | **`AES-256-GCM + AAD` 认证加密**（`ENC[v2:...]`） |

**多设备使用前请先升级所有客户端**。首次保存或导入私密字段会将密码库升级到 `vault_version: 3`。旧版（含 v0.4.0）无法再正常解锁，删除字段也不会自动降级。原有密码库仍可用当前代码打开。私密字段名参与加密校验，请在客户端改名。

CSV 导入会将检测到的高风险备注整段转入私密备注，并提示数量。明文 CSV 中的 `md_vault_private_fields`、`md_vault_security_questions` 和 `md_vault_custom_fields` 分别保存私密字段、密保问答和普通自定义字段的明文 JSON。CSV 会保留以公式符号开头的原始值，切勿直接用表格软件打开。完整备份请使用加密 Markdown。

编辑页中的多行备注若含可能被误读为账号标题、分类或分隔线的内容，写入时会在「备注说明」标题后添加 `<!-- md-vault:quote -->` 标记并将正文保存在 Markdown 引用块中。外部编辑时请保留该标记和引用前缀。

> ⚠️ **安全提示**：请勿将明文密码、助记词或私钥直接写入明文的「备注说明」栏，高敏恢复信息请填入受加密保护的「2FA 密钥 / 备用恢复码」栏。详见 [SECURITY.md](SECURITY.md)。

---

## 🚀 快速开始

### 方式一：下载免安装版（推荐普通用户）

无需安装 Python 环境，直接下载对应系统的编译成品压缩包：

- **Windows 10 / 11**：下载 [**`MD-Vault-Windows-x64.zip`**](https://github.com/ataiben/md-vault/releases/latest/download/MD-Vault-Windows-x64.zip)，解压后双击里面的 **`MD-Vault.exe`** 即可运行。
- **macOS (Apple Silicon)**：下载 [**`MD-Vault-macOS-arm64.zip`**](https://github.com/ataiben/md-vault/releases/latest/download/MD-Vault-macOS-arm64.zip)，解压后将 **`MD-Vault.app`** 拖入「应用程序」打开。
  > *macOS 首次打开提示*：由于开源构建未附加商业 Apple Developer 付费公证签名，首次打开若提示“无法验证开发者”，可在终端执行 `xattr -cr /Applications/MD-Vault.app` 或在「系统设置 → 隐私与安全性」中点击“仍要打开”。

---

### 方式二：从源码运行（面向开发者）

环境要求：**Python 3.9+**

#### 1. 克隆仓库并安装依赖

**Windows (PowerShell)：**
```powershell
git clone https://github.com/ataiben/md-vault.git
cd md-vault
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
```

**macOS (Terminal)：**
```bash
git clone https://github.com/ataiben/md-vault.git
cd md-vault
python3 -m venv .venv
./.venv/bin/pip install -r requirements.txt
```

#### 2. 启动应用

- **命令行通用启动**：
  ```bash
  python app.py
  ```
- **源码目录双击静默启动（需本地已装 Python 与依赖）**：
  - **Windows**：双击目录中的 `run_vault.vbs` 或 `启动账号管家.bat`（自动识别 `.venv` 虚拟环境）。
  - **macOS**：在 Finder 中双击 `run_macos.command`。

---

## 可选的 Chrome 与 Edge 助手

**在登录页找账号**。例如打开 `https://github.com/login`，点浏览器工具栏的 MD-Vault，核对 `https://github.com`，点击「在桌面端查找账号」。用 ↑ ↓ 选择账号，点击「复制账号」或「复制密码」，回到网页粘贴。扩展不会自动填表，也不会收到账号或密码。

### 第一次安装

1. 打开 Windows 或 macOS 打包版，解锁后进入「设置 → 浏览器助手」。选择 Chrome 或 Edge，点击「复制管理页地址」，粘贴到浏览器地址栏并回车。打开「开发者模式」。管理页地址分别为 `chrome://extensions/` 和 `edge://extensions/`。
2. 在 MD-Vault 点「复制扩展文件夹路径」，回到浏览器管理页，点击「加载已解压的扩展程序」或「加载解压缩的扩展」。Windows 在文件选择框地址栏粘贴路径并回车，macOS 按 ⇧⌘G 后粘贴路径。选中整个文件夹。保留这个文件夹，浏览器会从这里加载扩展。
3. 点浏览器工具栏的扩展图标，打开「MD-Vault · 本站查找」，点击「复制扩展 ID」。只使用刚安装的 MD-Vault 的 ID。回到客户端粘贴，点「配对此浏览器」。建议将扩展固定到工具栏，方便下次使用。

打开扩展，点「测试连接」。测试不发送网址。连接成功后，关闭客户端的设置窗口，保持客户端运行且已解锁，再到 HTTPS 登录页查找。

### 如果没有找到账号

- **提示无法连接**。先确认客户端在运行。移动程序后，在「浏览器助手」中用同一浏览器的扩展 ID 重新配对。连接成功但查找不可用时，请先解锁并关闭客户端里的其他弹窗。
- **本站还没有匹配的账号**。检查账号的「登录网址 / 入口」。必须使用 HTTPS，域名和有效端口要完全一致，路径可以不同。例如 `https://github.com/settings` 可以匹配上例，`https://gist.github.com` 不会匹配。没有填写网址的记录可在「给已有账号补填网址」中选择，也可「新建本站账号」。核对预填的网址，保存后再查找。
- **已经配对旧版扩展**。在新版客户端点「设置 → 浏览器助手 → 更新扩展文件」，然后在扩展管理页找到 MD-Vault 并点击重新加载。若移动程序后看到「需要修复」，点「打开扩展文件夹」也会更新文件。重新加载扩展后，复制 ID 并重新配对。
- **移除助手**。先在客户端选择「解除配对」，再在浏览器移除扩展。源码运行时可继续使用系统快捷键，浏览器主机注册需要打包后的可执行文件。

## ⌨️ 快捷键支持

在已解锁的 MD-Vault 窗口中点击「全库查找」，可跨分类、星标和标签查找账号。空格分隔的关键词可分别匹配标题、分类、平台、账号、手机、恢复邮箱、第三方登录、到期日、网址、备注和标签，不检索密码等加密内容。用 ↑ / ↓ 选择，Enter 打开，Esc 取消并保留原筛选。

「设置 → 查找快捷键」中可开启系统快捷键（默认关闭）。MD-Vault 运行时可从其他应用呼出查找，锁定时需先验证。通过系统快捷键呼出后，复制或取消会尝试将焦点交还原窗口。搜索结果优先列出本次解锁期间最近使用的 10 个账号，锁定时清除。快捷复制的内容会在 30 秒后自动清除，期间被替换的剪贴板内容不受影响。

**关闭窗口与退出程序**　成功启用系统快捷键后，Windows 点 × 或按 Alt+F4 会将主窗口隐藏到系统托盘。单击托盘图标恢复窗口，右键可以打开、锁定密码库或退出。macOS 点红色关闭按钮会将窗口最小化到程序坞，按 ⌘+Q 退出。两平台都可以从「设置 → 退出 MD-Vault」结束程序。关闭系统快捷键后，点 × 恢复正常退出。

从托盘呼出查找后，按 Esc 或完成复制会收回窗口，打开账号详情则保留窗口。后台继续使用「设置 → 自动锁定」中的闲置时限和最小化锁定策略。需要每次收起时锁定的用户，请勾选「窗口最小化或切入后台隐藏时立即锁定密码库」。

| 功能 | Windows / Linux | macOS |
| :--- | :--- | :--- |
| 全库查找（可在设置 → 查找快捷键中修改） | `Ctrl + K` | `⌘ + K` |
| 从其他应用呼出（可选） | `Ctrl + Alt + K`（仅 Windows） | `⌘ + ⌥ + K` |
| 全库查找中复制密码 / 账号 / 动态码 | `Ctrl + Enter` / `Ctrl + U` / `Ctrl + T` | `⌘ + Enter` / `⌘ + U` / `⌘ + T` |
| 全库查找中打开网站 | `Ctrl + O` | `⌘ + O` |
| 在当前筛选范围内搜索 | `Ctrl + F` | `⌘ + F` |
| 新建账号记录 | `Ctrl + N` | `⌘ + N` |
| 编辑状态下保存账号 | `Ctrl + S` | `⌘ + S` |
| 立即锁定密码库 | `Ctrl + L` | `⌘ + L` |
| 关闭弹窗 | `Esc` | `Esc` |

---

## 📦 自行打包独立可执行文件

项目内置跨平台 PyInstaller 打包脚本 `build_app.py`：

```bash
pip install -r requirements-dev.txt
python build_app.py
```

构建产物输出在 `dist/` 目录下：
- **Windows**：生成单文件便携版 `dist/MD-Vault.exe`
- **macOS**：生成原生应用包 `dist/MD-Vault.app`

构建脚本保留现有目录，不覆盖已有同名程序。重复构建可以指定新的输出位置，例如 `python build_app.py --distpath dist/preview`。

---

## 🧪 运行单元测试

```bash
pip install -r requirements-dev.txt
pytest
```

`python -m pytest -q tests/desktop_smoke.py` 在图形桌面用临时库运行交互测试。Windows 另可单独运行 `python -m pytest -q tests/desktop_tray.py`，测试期间需保证 Ctrl+Alt+K 未被占用。Windows 实际剪贴板检查会覆盖并清空系统剪贴板，默认仅在 CI 的临时环境中启用。如需本机运行，请使用专门的测试桌面并设置 `MD_VAULT_LIVE_CLIPBOARD=1`。设备解锁实测需要启用 `MD_VAULT_INTERACTIVE_AUTH=1` 并由本人完成系统验证。

---

## 📄 开源协议与免责声明

本项目基于 [MIT License](LICENSE) 开源。

- 请牢记您的**主密码**——MD-Vault 无任何云端账号体系与后门，遗忘主密码且没有可用的快捷解锁凭据时将无法解密 `ENC[v2:...]` / `ENC[v1:...]` 敏感字段（但您仍可直接打开 `.md` 查看明文账号与备注）。
- 建议将 `.md` 密码库保存在个人同步盘（如 iCloud / OneDrive / 坚果云）并定期备份，**切勿将个人真实密码库提交至公开的 Git 仓库**。
