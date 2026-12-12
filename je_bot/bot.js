"use strict";

const readline = require("readline");
const mineflayer = require("mineflayer");

let bot = null;
let stopped = false;
let reconnectTimer = null;
let currentConfig = null;
let sendQueue = Promise.resolve();

function emit(payload) {
  process.stdout.write(JSON.stringify(payload) + "\n");
}

function log(level, message) {
  emit({ type: "log", level, message: String(message) });
}

function splitChunks(text, maxChars = 250) {
  const clean = String(text).replace(/[\r\n]+/g, " ").trim();
  if (!clean) return [];
  const chunks = [];
  for (let i = 0; i < clean.length; i += maxChars) {
    chunks.push(clean.slice(i, i + maxChars));
  }
  return chunks;
}

function scheduleReconnect() {
  if (stopped || !currentConfig || reconnectTimer) return;
  const delayMs = Math.max(1000, Number(currentConfig.reconnectDelay || 5) * 1000);
  reconnectTimer = setTimeout(() => {
    reconnectTimer = null;
    if (!stopped) {
      connectBot(currentConfig);
    }
  }, delayMs);
}

function cleanupBot() {
  if (!bot) return;
  try {
    bot.removeAllListeners();
    bot.quit();
  } catch (_) {
    try {
      bot.end();
    } catch (_) {}
  }
  bot = null;
}

function connectBot(cfg) {
  currentConfig = cfg;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  cleanupBot();

  const options = {
    host: cfg.host || "127.0.0.1",
    port: Number(cfg.port || 25565),
    username: cfg.username || "EnderLinkBot",
    auth: cfg.auth || "offline",
  };
  if (cfg.version) {
    options.version = cfg.version;
  }

  log("info", `正在连接 MCJE 服务器 ${options.host}:${options.port} (用户: ${options.username}, auth: ${options.auth})`);
  emit({ type: "status", connected: false, detail: `正在连接 ${options.host}:${options.port}` });

  try {
    bot = mineflayer.createBot(options);
  } catch (err) {
    log("error", `创建 mineflayer 实例失败: ${err && err.message ? err.message : err}`);
    emit({ type: "status", connected: false, detail: "创建机器人失败，等待重连" });
    scheduleReconnect();
    return;
  }

  const activeBot = bot;

  activeBot.once("spawn", () => {
    if (bot !== activeBot || stopped) return;
    emit({ type: "ready", username: activeBot.username });
    emit({ type: "status", connected: true, detail: `已进入服务器 ${options.host}:${options.port}` });
  });

  activeBot.on("chat", (username, message) => {
    if (bot !== activeBot || stopped) return;
    if (!username || username === activeBot.username) return;
    emit({ type: "chat", sender: username, message: String(message) });
  });

  activeBot.on("kicked", (reason) => {
    if (bot !== activeBot) return;
    const reasonStr = typeof reason === "string" ? reason : JSON.stringify(reason);
    log("warn", `MCJE 机器人被踢出: ${reasonStr}`);
    emit({ type: "status", connected: false, detail: `被踢出: ${reasonStr}` });
  });

  activeBot.on("error", (err) => {
    if (bot !== activeBot) return;
    log("error", `MCJE 机器人异常: ${err && err.message ? err.message : err}`);
  });

  activeBot.on("end", (reason) => {
    if (bot !== activeBot) return;
    bot = null;
    emit({ type: "status", connected: false, detail: `连接已断开: ${reason || "unknown"}` });
    scheduleReconnect();
  });
}

function handleChatCommand(text) {
  if (!bot) {
    log("warn", "MCJE 机器人尚未连接，跳过发送消息");
    return;
  }
  const chunks = splitChunks(text, 250);
  for (const chunk of chunks) {
    sendQueue = sendQueue.then(async () => {
      if (!bot || stopped) return;
      bot.chat(chunk);
      await new Promise((resolve) => setTimeout(resolve, 150));
    }).catch((err) => {
      log("error", `发送游戏聊天失败: ${err && err.message ? err.message : err}`);
    });
  }
}

function handleListCommand(requestId) {
  if (!bot || !bot.players) {
    emit({
      type: "list_result",
      requestId,
      connected: false,
      players: [],
      selfUsername: currentConfig ? currentConfig.username : "",
    });
    return;
  }
  const names = Object.keys(bot.players).filter(Boolean);
  emit({
    type: "list_result",
    requestId,
    connected: true,
    players: names,
    selfUsername: bot.username || "",
  });
}

const rl = readline.createInterface({
  input: process.stdin,
  crlfDelay: Infinity,
});

rl.on("line", (line) => {
  const trimmed = line.trim();
  if (!trimmed) return;
  let msg;
  try {
    msg = JSON.parse(trimmed);
  } catch (err) {
    log("warn", `无法解析 stdin 指令: ${err.message}`);
    return;
  }

  switch (msg.cmd) {
    case "connect":
      stopped = false;
      connectBot(msg);
      break;
    case "chat":
      handleChatCommand(msg.text || "");
      break;
    case "list":
      handleListCommand(msg.requestId || "");
      break;
    case "stop":
      stopped = true;
      if (reconnectTimer) {
        clearTimeout(reconnectTimer);
        reconnectTimer = null;
      }
      cleanupBot();
      process.exit(0);
      break;
    default:
      log("warn", `未知指令: ${msg.cmd}`);
  }
});

rl.on("close", () => {
  stopped = true;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  cleanupBot();
  process.exit(0);
});
