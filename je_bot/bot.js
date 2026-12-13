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

function extractNbtText(node) {
  if (node == null) return "";
  if (typeof node === "string") return node;
  if (Array.isArray(node)) return node.map(extractNbtText).join("");
  if (typeof node === "object") {
    if (typeof node.type === "string" && "value" in node) {
      if (node.type === "string") return String(node.value);
      if (node.type === "list") return extractNbtText(node.value && node.value.value ? node.value.value : node.value);
      if (node.type === "compound") return extractNbtText(node.value);
      return "";
    }
    let out = "";
    if (node.text !== undefined) out += extractNbtText(node.text);
    if (node[""] !== undefined) out += extractNbtText(node[""]);
    if (node.extra !== undefined) out += extractNbtText(node.extra);
    return out;
  }
  return String(node);
}

function formatReason(reason) {
  if (typeof reason === "string") return reason;
  const extracted = extractNbtText(reason).replace(/\s+/g, " ").trim();
  if (extracted) return extracted;
  try {
    return JSON.stringify(reason);
  } catch (_) {
    return String(reason);
  }
}

function attachFabricSpoof(client) {
  if (!client) return;
  const coreFabricChannels = [
    "fabric:registry/sync/direct",
    "fabric:registry/sync/complete",
    "fabric:registry/sync",
    "fabric:attachment_sync_v1",
  ];

  let brandSentInConfig = false;
  let registerLogged = false;
  let registrySyncDone = false;
  let syncFallbackTimer = null;

  const sendCustomPayload = (channel, data) => {
    if (client.state !== "configuration" && client.state !== "play") return;
    try {
      client.write("custom_payload", { channel, data });
    } catch (err) {
      log("warn", `发送 Fabric 通道 (${channel}) 失败: ${err && err.message ? err.message : err}`);
    }
  };

  const sendBrand = () => {
    if (brandSentInConfig || client.state !== "configuration") return;
    brandSentInConfig = true;
    const brandBytes = Buffer.from("fabric", "utf8");
    const payload = Buffer.concat([Buffer.from([brandBytes.length]), brandBytes]);
    sendCustomPayload("minecraft:brand", payload);
  };

  const sendRegistryComplete = () => {
    if (registrySyncDone) return;
    registrySyncDone = true;
    if (syncFallbackTimer) {
      clearTimeout(syncFallbackTimer);
      syncFallbackTimer = null;
    }
    sendCustomPayload("fabric:registry/sync/complete", Buffer.alloc(0));
  };

  const resetPhaseFlags = () => {
    brandSentInConfig = false;
    registerLogged = false;
    registrySyncDone = false;
    if (syncFallbackTimer) {
      clearTimeout(syncFallbackTimer);
      syncFallbackTimer = null;
    }
  };

  client.on("start_configuration", resetPhaseFlags);
  client.on("finish_configuration", () => {
    if (syncFallbackTimer) {
      clearTimeout(syncFallbackTimer);
      syncFallbackTimer = null;
    }
  });

  client.on("custom_payload", (packet) => {
    if (!packet || !packet.channel) return;
    const channel = String(packet.channel);
    const data = Buffer.isBuffer(packet.data) ? packet.data : Buffer.from(packet.data || []);

    if (channel === "minecraft:register" || channel === "REGISTER") {
      sendBrand();
      const incoming = data
        .toString("utf8")
        .split("\0")
        .map((s) => s.trim())
        .filter(Boolean);
      const merged = Array.from(new Set([...coreFabricChannels, ...incoming]));
      const replyBuf = Buffer.from(merged.join("\0"), "utf8");
      sendCustomPayload(channel, replyBuf);
      if (!registerLogged) {
        registerLogged = true;
        log("info", `已伪装回传 Fabric/Mod 通道 (${merged.length} 个)`);
      }
      return;
    }

    if (channel === "fabric:registry/sync/direct") {
      // Fabric sends a terminator packet with 0 entries (single 0x00 byte or empty)
      if (data.length === 0 || (data.length === 1 && data[0] === 0)) {
        sendRegistryComplete();
      } else {
        if (syncFallbackTimer) clearTimeout(syncFallbackTimer);
        syncFallbackTimer = setTimeout(sendRegistryComplete, 120);
      }
      return;
    }

    if (channel === "fabric:registry/sync") {
      sendRegistryComplete();
    }
  });
}

function connectBot(cfg) {
  currentConfig = cfg;
  if (reconnectTimer) {
    clearTimeout(reconnectTimer);
    reconnectTimer = null;
  }
  cleanupBot();

  const fabricSpoof = cfg.fabricSpoof !== false;
  const options = {
    host: cfg.host || "127.0.0.1",
    port: Number(cfg.port || 25565),
    username: cfg.username || "EnderLinkBot",
    auth: cfg.auth || "offline",
  };
  if (fabricSpoof) {
    options.brand = "fabric";
  }
  if (cfg.version) {
    options.version = cfg.version;
  }

  log("info", `正在连接 MCJE 服务器 ${options.host}:${options.port} (用户: ${options.username}, auth: ${options.auth}, fabricSpoof: ${fabricSpoof})`);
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
  if (fabricSpoof && activeBot._client) {
    attachFabricSpoof(activeBot._client);
  }

  activeBot.once("spawn", () => {
    if (bot !== activeBot || stopped) return;
    emit({ type: "ready", username: activeBot.username });
    emit({ type: "status", connected: true, detail: `已进入服务器 ${options.host}:${options.port}` });
  });

  let lastChatSender = "";
  let lastChatText = "";
  let lastChatAt = 0;

  const emitChatOnce = (sender, text) => {
    if (!sender || !text || sender === activeBot.username) return;
    if (sender === "Server" || sender === "server") return;
    lastChatSender = sender;
    lastChatText = text;
    lastChatAt = Date.now();
    emit({ type: "chat", sender, message: text });
  };

  activeBot.on("chat", (username, message) => {
    if (bot !== activeBot || stopped) return;
    emitChatOnce(String(username || "").trim(), String(message || ""));
  });

  activeBot.on("messagestr", (msg, position) => {
    if (bot !== activeBot || stopped) return;
    if (position === "game_info") return;
    const cleanLine = String(msg || "").replace(/§./g, "").trim();
    if (!cleanLine) return;

    const match =
      cleanLine.match(/^(?:\[[^\]]{1,24}\]\s*|\([^)]{1,24}\)\s*)*<([^<>]+)>\s+(.+)$/) ||
      cleanLine.match(/^(?:\[[^\]]{1,24}\]\s*|\([^)]{1,24}\)\s*)*([^\s<>:\[\]()]+)\s*(?:[:：»>])\s+(.+)$/);
    if (!match) return;

    const sender = match[1].trim();
    const content = match[2];
    setTimeout(() => {
      if (bot !== activeBot || stopped) return;
      const now = Date.now();
      if (lastChatSender === sender && lastChatText === content && now - lastChatAt < 250) {
        return;
      }
      emitChatOnce(sender, content);
    }, 20);
  });

  activeBot.on("kicked", (reason) => {
    if (bot !== activeBot) return;
    const reasonStr = formatReason(reason);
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
