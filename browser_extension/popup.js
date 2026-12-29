"use strict";

const originBox = document.getElementById("origin");
const statusBox = document.getElementById("status");
const button = document.getElementById("lookup");
const testButton = document.getElementById("test");
const guide = document.querySelector("details");
document.getElementById("extension").textContent = chrome.runtime.id;

function report(message, type = "") {
  statusBox.className = type;
  statusBox.textContent = message;
}

async function currentOrigin() {
  const [tab] = await chrome.tabs.query({ active: true, currentWindow: true });
  if (!tab?.url) return "";
  const url = new URL(tab.url);
  if (url.protocol !== "https:" || url.username || url.password) return "";
  return url.origin;
}

async function refresh() {
  try {
    const origin = await currentOrigin();
    if (origin) {
      originBox.textContent = origin;
      button.disabled = false;
      return;
    }
    originBox.textContent = "此页不支持查找";
    document.getElementById("hint").textContent = "请打开 HTTPS 登录页再查找。你也可以在这里配对或测试连接。";
  } catch {
    originBox.textContent = "无法读取当前站点";
    document.getElementById("hint").textContent = "请检查扩展的站点权限，再重新打开扩展。";
  }
  guide.open = true;
}

document.getElementById("copy-id").addEventListener("click", async () => {
  try {
    await navigator.clipboard.writeText(chrome.runtime.id);
    report("ID 已复制。请粘贴到桌面端「设置 → 浏览器助手」中配对。", "success");
  } catch {
    guide.open = true;
    report("浏览器未允许复制，请选中下方扩展 ID 手动复制。", "error");
  }
});

async function send(request) {
  report("正在联系本机 MD-Vault…");
  try {
    const reply = await chrome.runtime.sendNativeMessage("io.github.ataiben.mdvault", request);
    const messages = {
      connected: "已连接。关闭桌面端的设置窗口，即可在 HTTPS 登录页查找。",
      opened: "已转到 MD-Vault。请在桌面端核对站点，按提示解锁或选择账号。",
      unavailable: request.action === "ping" ? "未联系到客户端。请启动 MD-Vault 后重试。" :
        "请启动 MD-Vault，关闭客户端里的其他弹窗后重试。",
      unpaired: "未配对。请复制扩展 ID，在桌面端选择当前浏览器并配对。",
      invalid: "请求未被接受，请检查客户端和扩展是否已更新。",
    };
    const success = reply.status === "connected" || reply.status === "opened";
    report(messages[reply.status] || "未收到有效响应，请检查客户端版本。", success ? "success" : "error");
    if (reply.status === "unpaired") guide.open = true;
  } catch {
    report("无法连接。请先配对。若已移动或更换客户端，请重新配对。", "error");
    guide.open = true;
  }
}

testButton.addEventListener("click", async () => {
  testButton.disabled = true;
  await send({ action: "ping" });
  testButton.disabled = false;
});

button.addEventListener("click", async () => {
  button.disabled = true;
  let origin;
  try {
    origin = await currentOrigin();
  } catch {
    report("无法重新读取站点，请重新打开扩展。", "error");
    return;
  }
  if (!origin || origin !== originBox.textContent) {
    report("当前站点已变化，请重新打开扩展核对。", "error");
    return;
  }
  await send({ origin });
  button.disabled = false;
});

refresh();
